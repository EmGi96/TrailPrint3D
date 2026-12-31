import json
import re
import threading
import time
from typing import NamedTuple

import requests

from ..elevation import format_api_error


class OsmFetchSettings(NamedTuple):
    """Snapshot of all bpy.context values needed by fetch_osm_data.

    Read these on the main thread before spawning worker threads so that
    workers never touch bpy.context.
    """

    disable_cache: int
    api_retries: int
    mapsize: float
    road_tiers: "dict[str, bool]"  # {tier_id: active} -- see utils.osm.roads.TIER_TAGS
    water_ponds: bool
    water_small_rivers: bool
    water_big_rivers: bool
    # Trailing default so existing call sites (tests, older callers) that
    # don't know about this option keep working unchanged.
    exclude_alleys: bool = True
    # Overture data instead of Overpass where it has it (overture.options).
    overture: bool = False
    overture_level: int = 0  # how far reduced, 0 = full detail
    overture_ocean: bool = False  # the map gets a sea, see overture._without_seas


# Bumped whenever a kind's Overpass filters change, so cached tiles from the
# old query (which lack the new features) are not reused for up to 30 days.
_CACHE_KIND_VERSIONS = {
    "GREENSPACE": 3,  # 2: + landuse=vineyard/orchard; 3: + landuse/natural=grass relations
    # 2: without the slopes mapped as areas (SKISLOPEAREA)
    **dict.fromkeys(
        ("SKISLOPE", "SKINORDIC", "SKINOVICE", "SKIINTERMEDIATE", "SKIADVANCED", "SKIFREERIDE"), 2
    ),
}


def cache_kind_version(kind: str) -> str:
    """The kind string the Overpass disk cache is keyed on -- shared by
    fetch_solo.fetch_osm_data and fetch_group._make_cache_path so both keep
    hitting the same files."""
    from .extras import cache_signature  # no bpy, no import cycle

    version = _CACHE_KIND_VERSIONS.get(kind)
    key = f"{kind}#v{version}" if version else kind
    # A custom slot's key carries a hash of its current rules.
    signature = cache_signature(kind)
    return f"{key}#{signature}" if signature else key


def resolve_road_tiers(settings) -> "dict[str, bool]":
    """Return {tier_id: active} for every tier in TIER_TAGS.

    Reads from *settings* (worker-thread snapshot) when given, otherwise
    live from bpy.context.scene.tp3d (main thread only).
    """
    from .roads import TIER_TAGS  # deferred -- see roads.py's own deferred imports

    if settings is not None:
        return dict(settings.road_tiers)

    import bpy  # local: only the live-context branch needs it

    from ...props import get_road_active  # deferred to avoid circular import at load time

    tp3d = bpy.context.scene.tp3d
    return {tier: get_road_active(tp3d, tier) for tier in TIER_TAGS}


def allowed_road_tiers(mapsize: float) -> "set[str]":
    """Tiers not dropped for performance at the given map size (km).

    Dense, short-segment tiers (residential/service/footway/pedestrian/
    cycle_bridle/path) are dropped above STREETS_PRIMARY_THRESHOLD to avoid width-scaled
    roads fusing into solid blocks on zoomed-out maps. Sparse, long-segment
    tiers (highways/major/minor/track/raceway) survive up to ROADS_MAXSIZE.
    """
    from ... import constants as const
    from .roads import DENSE_TIERS, SPARSE_TIERS

    if mapsize > const.ROADS_MAXSIZE:
        return {"highways", "major"}
    if mapsize > const.STREETS_PRIMARY_THRESHOLD:
        return set(SPARSE_TIERS)
    return set(SPARSE_TIERS | DENSE_TIERS)


def requested_highway_tags(tier_active: "dict[str, bool]", mapsize: float) -> set:
    """Union of raw OSM highway=* tags to fetch, given tier checkboxes + mapsize."""
    from .roads import TIER_TAGS

    allowed_tiers = allowed_road_tiers(mapsize)
    requested = set()
    for tier, tags in TIER_TAGS.items():
        if tier_active.get(tier) and tier in allowed_tiers:
            requested |= tags
    return requested


def _read_with_progress(response, progress_callback, label):
    """Read a streamed response body, reporting the downloaded size about
    twice a second via *progress_callback*."""
    chunks = []
    received = 0
    last_report = 0.0
    for chunk in response.iter_content(chunk_size=65536):
        chunks.append(chunk)
        received += len(chunk)
        now = time.monotonic()
        if now - last_report >= 0.5:
            progress_callback(f"Downloading{label}… {received / 1e6:.1f} MB")
            last_report = now
    return b"".join(chunks)


# Statuses an overloaded Overpass server answers with (429 rate limit, 502/503/
# 504 "at capacity, request queue full"). It asks clients to back off
# exponentially, so the wait doubles per attempt instead of hammering it.
_OVERLOAD_STATUSES = frozenset({429, 502, 503, 504})
_BACKOFF_BASE_S = 5
_BACKOFF_MAX_S = 60


def _backoff_delay(attempt, response=None):
    """Seconds to wait before attempt *attempt* + 2: the server's Retry-After
    if it sent a usable one, otherwise 5, 10, 20, 40, 60, 60, ..."""
    retry_after = response.headers.get("Retry-After") if response is not None else None
    if isinstance(retry_after, str) and retry_after.strip().isdigit():
        return min(_BACKOFF_MAX_S, max(1, int(retry_after)))
    return min(_BACKOFF_MAX_S, _BACKOFF_BASE_S * 2 ** attempt)


def _runtime_error_remark(data):
    """Overpass reports a query that hit its time or memory limit as HTTP 200
    with a "remark" ("runtime error: Query timed out ...") and whatever
    elements it managed to collect -- an incomplete answer that must not be
    treated (or cached for 30 days) as the full data. Returns the remark or
    None."""
    remark = data.get("remark") if isinstance(data, dict) else None
    if isinstance(remark, str) and "runtime error" in remark.lower():
        return remark
    return None


# The public Overpass server every OSM request goes to first.
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
# Tried when OVERPASS_URL is busy (an overload status, a timeout, a query cut
# off by its limits) or unreachable, before waiting and starting over. Only
# for requests to OVERPASS_URL itself -- a request to any other address
# (tests, a custom server) is never redirected.
# Private.coffee (formerly overpass.kumi.systems): free, no rate limit,
# commercial use allowed. Its terms ask for a User-Agent naming the project
# and a way to reach it (_HEADERS), notice before large-scale use, and a
# reference to its privacy policy: https://overpass.private.coffee/
OVERPASS_FALLBACK_URLS = ("https://overpass.private.coffee/api/interpreter",)
_HEADERS = {"User-Agent": "TrailPrint3D/3.00 (+https://trailprint3d.com)", "Accept": "*/*"}
# Pause before switching to the next server -- it isn't the one that's busy.
_SWITCH_PAUSE_S = 1


def _html_error_text(raw):
    """The error an Overpass server sends as an HTML page with HTTP 200 instead
    of JSON (e.g. "runtime error: open64: 2 No such file or directory
    /opt/osm/db//osm3s_osm_base" while its database is down), shortened for
    the progress line -- or None if *raw* isn't such a page."""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    text = raw[:8000].decode("utf-8", "replace")
    match = re.search(r"Error</strong>:\s*(.*?)</p>", text, re.S)
    if not match:
        return None
    message = re.sub(r"<[^>]+>", "", match.group(1))
    message = re.sub(r"\s+", " ", message).strip()
    return (message[:90] + "…") if len(message) > 90 else (message or None)


# Why this thread's last _overpass_request gave up: (template, fields), the
# template an untranslated sentence for pgettext_rpt. Per thread, because
# tiles are fetched in parallel. Read with failure_reason().
_failure = threading.local()

# Reason templates -- also the translation keys (translation.py).
REASON_BUSY = "the Overpass servers are busy (HTTP {status}). Try again in a few minutes"
REASON_HTTP = "the Overpass server answered with HTTP {status}"
REASON_TIMEOUT = "the Overpass server did not answer in time. Try again later, or make the map smaller"
REASON_OFFLINE = "could not reach the Overpass server. Check your internet connection"
REASON_LIMIT = "the query hit the server's time or memory limit. Try a smaller map or fewer map elements"
REASON_SERVER_ERROR = "the Overpass server reported an error ({error})"
REASON_NO_DATA = "the Overpass server sent no map data"


def _set_failure(template, **fields):
    _failure.reason = (template, fields)


def failure_reason(translate=None):
    """Why this thread's last _overpass_request returned None, as one
    sentence (run through *translate*, e.g. pgettext_rpt, before the fields
    go in) -- or None if it didn't fail or the reason is unknown."""
    reason = getattr(_failure, "reason", None)
    if reason is None:
        return None
    template, fields = reason
    return (translate(template) if translate else template).format(**fields)


def _overpass_request(
    query,
    overpass_url,
    method="POST",
    timeout=60,
    max_retries=3,
    log_callback=None,
    progress_callback=None,
    progress_label="",
):
    """Make one Overpass API request with retry/backoff.

    Parameters
    ----------
    query        : Overpass QL string
    overpass_url : endpoint URL. For OVERPASS_URL, OVERPASS_FALLBACK_URLS are
                   tried in turn when it is busy or unreachable; only after
                   every server failed does it wait (backoff) and start over.
    method       : 'POST' (default) or 'GET'
    timeout      : per-request timeout in seconds
    max_retries  : total attempts before giving up, over all servers
    log_callback : optional callable(str) for progress messages — called from
                   whatever thread this runs on, so keep it thread-safe.
    progress_callback : optional callable(str), same threading rules. When
                   given, the body is streamed and the downloaded size is
                   reported while it arrives; it also receives the retry
                   messages if no log_callback is given.
    progress_label : text appended to "Downloading" in those messages
                   (e.g. " (tile 2/4)").

    Returns the parsed JSON dict on success, or None on failure --
    failure_reason() then says why (the last attempt's reason).
    """
    _failure.reason = None
    log_callback = log_callback or progress_callback
    endpoints = [overpass_url]
    if overpass_url == OVERPASS_URL:
        endpoints += list(OVERPASS_FALLBACK_URLS)
    current = 0       # index into endpoints for the next attempt
    backoffs = 0      # waits so far -- 5, 10, 20 s ...
    last_error = None
    last_status = None

    def report(message):
        print(message)
        if log_callback:
            log_callback(message)

    def before_next(attempt, reason, response=None, busy=True):
        """After a failed *attempt*: say what happens next, then switch to
        the next server (*busy*: the server is overloaded or unreachable) or
        wait. Nothing after the last attempt."""
        nonlocal current, backoffs
        next_attempt = attempt + 2
        if next_attempt > max_retries:
            return
        if busy and current + 1 < len(endpoints):
            current += 1
            report(f"{reason} — trying another Overpass server ({next_attempt}/{max_retries})")
            time.sleep(_SWITCH_PAUSE_S)
            return
        if busy:
            delay = _backoff_delay(backoffs, response)
            backoffs += 1
        else:
            delay = _BACKOFF_BASE_S + attempt
        current = 0
        report(f"{reason} — trying again in {delay} s ({next_attempt}/{max_retries})")
        time.sleep(delay)

    for attempt in range(max_retries):
        url = endpoints[current]
        try:
            stream = progress_callback is not None
            if method == "POST":
                response = requests.post(
                    url,
                    data={"data": query},
                    headers=_HEADERS,
                    timeout=timeout,
                    stream=stream,
                )
            else:
                response = requests.get(
                    url,
                    params={"data": query},
                    headers=_HEADERS,
                    timeout=timeout,
                    stream=stream,
                )

            if response.status_code == 200:
                raw = None
                try:
                    if stream:
                        raw = _read_with_progress(response, progress_callback, progress_label)
                        data = json.loads(raw)
                    else:
                        data = response.json()
                except ValueError as e:
                    last_error = e
                    last_status = response.status_code
                    if raw is None:
                        raw = getattr(response, "content", None)
                    server_error = _html_error_text(raw)
                    print(f"Attempt {attempt + 1}: Invalid JSON response from {url}"
                          + (f": {server_error}" if server_error else ""))
                    data = None
                if data is not None:
                    remark = _runtime_error_remark(data)
                    if remark is None:
                        return data
                    last_error = RuntimeError(remark)
                    _set_failure(REASON_LIMIT)
                    print(f"Overpass API: incomplete answer (attempt {attempt + 1}/{max_retries}): {remark}")
                    if attempt + 1 >= max_retries and log_callback:
                        log_callback(f"Overpass API: query hit the server's limit after {max_retries} attempts")
                    before_next(attempt, "Overpass API: query hit the server's limit")
                else:
                    if server_error:
                        _set_failure(REASON_SERVER_ERROR, error=server_error)
                    else:
                        _set_failure(REASON_NO_DATA)
                    before_next(attempt, f"The Overpass server reported an error ({server_error})"
                                if server_error else "The Overpass server sent no map data")
            else:
                last_status = response.status_code
                busy = response.status_code in _OVERLOAD_STATUSES
                _set_failure(REASON_BUSY if busy else REASON_HTTP, status=response.status_code)
                if attempt + 1 >= max_retries:
                    print(f"Overpass API returned HTTP {response.status_code} after {max_retries} attempts")
                    if log_callback:
                        log_callback(
                            format_api_error(
                                "Overpass API",
                                status_code=response.status_code,
                                extra=f"after {max_retries} attempts",
                            )
                        )
                reason = (f"The Overpass server is busy (HTTP {response.status_code})" if busy
                          else f"Overpass API returned HTTP {response.status_code}")
                before_next(attempt, reason, response, busy=busy)

        except requests.exceptions.Timeout as e:
            last_error = e
            _set_failure(REASON_TIMEOUT)
            print(f"Overpass API timed out (attempt {attempt + 1}/{max_retries})")
            if attempt + 1 >= max_retries:
                if log_callback:
                    log_callback(format_api_error("Overpass API", e, extra=f"after {max_retries} attempts"))
            # A query the client gave up on keeps running on the server and
            # holds one of our (two) rate-limit slots until it finishes --
            # back off (or go elsewhere) instead of queueing straight behind it.
            before_next(attempt, "The Overpass server did not answer in time")
        except requests.RequestException as e:
            last_error = e
            _set_failure(REASON_OFFLINE)
            print(format_api_error("Overpass API", e))
            if attempt + 1 >= max_retries and log_callback:
                log_callback(format_api_error("Overpass API", e))
            before_next(attempt, "Could not reach the Overpass server")

    print(
        format_api_error(
            "Overpass API",
            last_error,
            status_code=last_status,
            extra=f"after {max_retries} attempts",
        )
    )
    return None
