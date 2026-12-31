"""Unit and integration tests for the TrailPrint3D OSM data pipeline.

Covers:
  - Overpass HTTP request logic (retry, error handling, GET vs POST)
  - Per-tile parallel fetcher (_fetch_tiles_parallel)
  - Multi-kind parallel fetcher (_fetch_all_kinds_parallel)
  - Combined-area OSM snapshots and background fetch overlap
  - Union query and element classifier (fetch_osm_combined)
  - coloring_main API surface
  - bmesh flood-fill loose-part splitting
  - bmesh ribbon merge
  - Live Overpass API integration (requires network, ~5-20 s each)

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_osm_pipeline.py
  or
  & "C:\Program Files\Blender Foundation\Blender 5.1\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_osm_pipeline.py

--python-exit-code 1 exits Blender with code 1 on any unhandled exception
(including AssertionError), making failures visible to CI.
"""  # noqa: W605

import os
import sys
import traceback

import bmesh  # type: ignore
import bpy  # type: ignore  — provided by Blender's Python

# ---------------------------------------------------------------------------
# Path setup — makes TrailPrint3D importable as a package from source
# ---------------------------------------------------------------------------
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Live Overpass/coastline tests hit the real, shared Overpass API and can
# fail for reasons outside this addon's control (rate limiting, timeouts,
# upstream outages). They always run when this file is invoked directly.
# When exec'd from run_all_tests.py, that runner injects _TP3D_RUN_OVERPASS
# into this module's globals — False unless it was itself invoked with
# --overpass — so they're skipped there by default.
_RUN_LIVE_OVERPASS = globals().get("_TP3D_RUN_OVERPASS", True)

# ---------------------------------------------------------------------------
# Minimal test runner
# ---------------------------------------------------------------------------
_passed = 0
_failed = 0

def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:  # noqa: BLE001 - test runner needs to catch any failure to keep suite running
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _assert_all_passed():
    print(f"\n{'='*60}")
    print(f"  {_passed} passed, {_failed} failed")
    print(f"{'='*60}\n")
    if _failed:
        raise SystemExit(1)   # non-zero → Blender exits with code 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_response(status_code, body=None):
    """Return a mock requests.Response with the given status and JSON body."""
    from unittest.mock import MagicMock
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = body if body is not None else {"elements": []}
    return r


def test_combined_osm_fetch_snapshots_before_background_work():
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from unittest.mock import patch

    from TrailPrint3D.utils import terrain
    from TrailPrint3D.utils.generation import terrain_gen

    main_thread = threading.get_ident()
    tp3d = SimpleNamespace(elementSource="OSM")
    snapshot_settings = object()
    tasks = [("WATER", [(47.0, 8.0, 47.1, 8.1)])]
    expected = {"WATER": {"tile": ({"elements": []}, False)}}
    osm_started = threading.Event()
    elevation_work = threading.Event()

    def _snapshot(actual_tp3d, map_km):
        assert threading.get_ident() == main_thread
        assert actual_tp3d is tp3d
        assert map_km == 10.0
        return snapshot_settings

    def _fetch(actual_tasks, semaphore, settings=None):
        assert threading.get_ident() != main_thread
        assert actual_tasks is tasks
        assert settings is snapshot_settings
        osm_started.set()
        assert elevation_work.wait(5), "OSM must overlap elevation work"
        return expected

    with (
        patch.object(terrain_gen, "bpy", SimpleNamespace(context=SimpleNamespace(
            scene=SimpleNamespace(tp3d=tp3d)
        ))),
        patch.object(terrain_gen, "_rg_build_osm_kind_tasks", return_value=tasks),
        patch.object(terrain_gen, "_rg_osm_fetch_settings", side_effect=_snapshot),
        patch.object(terrain, "_fetch_all_kinds_parallel", side_effect=_fetch),
    ):
        fetch = terrain_gen.prepare_combined_osm_fetch(47.0, 47.1, 8.0, 8.1, 10.0)
        # The prepared worker must no longer need any Blender context.
        with patch.object(terrain_gen, "bpy", object()):
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(fetch)
                try:
                    assert osm_started.wait(5), "Background OSM fetch did not start"
                    assert not future.done()
                finally:
                    elevation_work.set()
                assert future.result(timeout=5) == expected


def test_combined_osm_fetch_with_no_active_kinds():
    from types import SimpleNamespace
    from unittest.mock import patch

    from TrailPrint3D.utils import terrain
    from TrailPrint3D.utils.generation import terrain_gen

    tp3d = SimpleNamespace(elementSource="OSM")
    with (
        patch.object(terrain_gen, "bpy", SimpleNamespace(context=SimpleNamespace(
            scene=SimpleNamespace(tp3d=tp3d)
        ))),
        patch.object(terrain_gen, "_rg_build_osm_kind_tasks", return_value=[]),
        patch.object(terrain_gen, "_rg_osm_fetch_settings") as snapshot,
        patch.object(terrain, "_fetch_all_kinds_parallel") as fetch,
    ):
        assert terrain_gen.prepare_combined_osm_fetch(47.0, 47.1, 8.0, 8.1, 10.0)() == {}
        assert terrain_gen.fetch_combined_osm_data(47.0, 47.1, 8.0, 8.1, 10.0) == {}
        snapshot.assert_not_called()
        fetch.assert_not_called()


# ---------------------------------------------------------------------------
# Overpass HTTP request — retry and error handling
# ---------------------------------------------------------------------------

def test_overpass_request_success_first_try():
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    data = {"elements": [{"type": "node", "id": 1}]}
    resp = _make_response(200, data)
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", return_value=resp) as mp, \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com", max_retries=3)

    assert result == data, f"Expected data dict, got {result!r}"
    assert mp.call_count == 1, f"Expected 1 POST, got {mp.call_count}"


def test_overpass_request_retries_then_succeeds():
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    data = {"elements": []}
    fail = _make_response(429)
    ok   = _make_response(200, data)
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", side_effect=[fail, fail, ok]), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com", max_retries=5)

    assert result == data, f"Expected data after retry, got {result!r}"


def test_overpass_request_exhausted_returns_none():
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    fail = _make_response(500)
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", return_value=fail), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com", max_retries=3)

    assert result is None, f"Expected None after exhausted retries, got {result!r}"


def test_overpass_request_timeout_triggers_retry():
    from unittest.mock import patch

    import requests as _requests

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    ok = _make_response(200, {"elements": []})
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post",
               side_effect=[_requests.exceptions.Timeout, ok]), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com", max_retries=3)

    assert result is not None, "Expected success after one Timeout, got None"


def test_overpass_request_log_callback_called_on_error():
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    messages = []
    fail = _make_response(503)
    ok   = _make_response(200, {"elements": []})
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", side_effect=[fail, ok]), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        _overpass_request("query", "https://example.com",
                          max_retries=3, log_callback=messages.append)

    assert messages, "log_callback should have been called on HTTP error"


def test_overpass_request_progress_callback_streams_body():
    """progress_callback streams the body and reports the downloaded size."""
    import json
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    data = {"elements": [{"type": "node", "id": 1}]}
    resp = _make_response(200, data)
    body = json.dumps(data).encode("utf-8")
    resp.iter_content.return_value = [body[:10], body[10:]]
    messages = []
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", return_value=resp) as mp, \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com", max_retries=1,
                                   progress_callback=messages.append)

    assert result == data
    assert mp.call_args.kwargs.get("stream") is True
    assert any(m.startswith("Downloading") for m in messages), messages


def test_overpass_request_runtime_error_remark_is_retried():
    """HTTP 200 with a "runtime error" remark is an incomplete answer -- retried, never returned."""
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    partial = _make_response(200, {"elements": [{"type": "node", "id": 1}],
                                   "remark": "runtime error: Query timed out in \"query\" at line 3 after 121 seconds."})
    ok = _make_response(200, {"elements": []})
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", side_effect=[partial, ok]), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com", max_retries=3)
    assert result == {"elements": []}, result

    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", return_value=partial), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com", max_retries=2)
    assert result is None, "a remark on every attempt must count as a failure"


def test_overpass_request_overload_backs_off_exponentially():
    """502/429 "at capacity" answers wait 5, 10, 20 s ... and not after the last attempt."""
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    fail = _make_response(502)
    fail.headers = {}
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", return_value=fail), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep") as sleep:
        _overpass_request("query", "https://example.com", max_retries=4)
    waits = [c.args[0] for c in sleep.call_args_list]
    assert waits == [5, 10, 20], waits


def test_overpass_request_busy_main_server_falls_back():
    """A busy overpass-api.de is followed at once by the fallback server; after
    every server failed, it waits and starts over at the main one."""
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import (
        OVERPASS_FALLBACK_URLS,
        OVERPASS_URL,
        _overpass_request,
    )

    data = {"elements": []}
    busy = _make_response(502)
    busy.headers = {}
    ok = _make_response(200, data)
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", side_effect=[busy, ok]) as post, \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep") as sleep:
        result = _overpass_request("query", OVERPASS_URL, max_retries=5)
    assert result == data, result
    urls = [c.args[0] for c in post.call_args_list]
    assert urls == [OVERPASS_URL, OVERPASS_FALLBACK_URLS[0]], urls
    assert [c.args[0] for c in sleep.call_args_list] == [1]

    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", return_value=busy) as post, \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep") as sleep:
        assert _overpass_request("query", OVERPASS_URL, max_retries=4) is None
    urls = [c.args[0] for c in post.call_args_list]
    assert urls == [OVERPASS_URL, OVERPASS_FALLBACK_URLS[0]] * 2, urls
    assert [c.args[0] for c in sleep.call_args_list] == [1, 5, 1], sleep.call_args_list


def test_overpass_request_html_error_page_is_reported():
    """An HTML error page with HTTP 200 (server's database down) is retried
    elsewhere, and the progress line shows the server's own error text."""
    from unittest.mock import MagicMock, patch

    from TrailPrint3D.utils.osm.fetch_utils import OVERPASS_URL, _overpass_request

    page = MagicMock()
    page.status_code = 200
    page.json.side_effect = ValueError("Expecting value")
    page.content = (b'<html><body><p>The data included in this document is from www.openstreetmap.org.</p>\n'
                    b'<p><strong style="color:#FF0000">Error</strong>: runtime error: open64: 2 No such file '
                    b'or directory /opt/osm/db//osm3s_osm_base Unix_Socket::7 </p></body></html>')
    ok = _make_response(200, {"elements": []})
    messages = []
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.post", side_effect=[page, ok]), \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", OVERPASS_URL, max_retries=3, log_callback=messages.append)
    assert result == {"elements": []}, result
    assert any("runtime error: open64" in m for m in messages), messages


def test_overpass_request_failure_reason():
    """A failed request says why (the last attempt's reason); a later
    successful one clears it."""
    from unittest.mock import patch

    import requests as _requests

    from TrailPrint3D.utils.osm import fetch_utils
    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request, failure_reason

    post = "TrailPrint3D.utils.osm.fetch_utils.requests.post"
    with patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        with patch(post, return_value=_make_response(504)):
            assert _overpass_request("query", "https://example.com", max_retries=2) is None
        assert failure_reason() == fetch_utils.REASON_BUSY.format(status=504), failure_reason()

        with patch(post, return_value=_make_response(500)):
            _overpass_request("query", "https://example.com", max_retries=1)
        assert failure_reason() == fetch_utils.REASON_HTTP.format(status=500), failure_reason()

        with patch(post, side_effect=_requests.exceptions.Timeout):
            _overpass_request("query", "https://example.com", max_retries=1)
        assert failure_reason() == fetch_utils.REASON_TIMEOUT

        with patch(post, side_effect=_requests.exceptions.ConnectionError):
            _overpass_request("query", "https://example.com", max_retries=1)
        assert failure_reason() == fetch_utils.REASON_OFFLINE

        with patch(post, return_value=_make_response(200, {"elements": [], "remark": "runtime error: Query timed out"})):
            _overpass_request("query", "https://example.com", max_retries=1)
        assert failure_reason() == fetch_utils.REASON_LIMIT

        # Translated before the fields go in.
        assert failure_reason(lambda s: s.upper()) == fetch_utils.REASON_LIMIT.upper()

        with patch(post, return_value=_make_response(200, {"elements": []})):
            assert _overpass_request("query", "https://example.com", max_retries=1) is not None
        assert failure_reason() is None


def test_overpass_request_get_method():
    """method='GET' uses requests.get, not requests.post."""
    from unittest.mock import patch

    from TrailPrint3D.utils.osm.fetch_utils import _overpass_request

    data = {"elements": []}
    resp = _make_response(200, data)
    with patch("TrailPrint3D.utils.osm.fetch_utils.requests.get", return_value=resp) as mg, \
         patch("TrailPrint3D.utils.osm.fetch_utils.requests.post") as mp, \
         patch("TrailPrint3D.utils.osm.fetch_utils.time.sleep"):
        result = _overpass_request("query", "https://example.com",
                                   method="GET", max_retries=1)

    assert result == data
    assert mg.call_count == 1, "GET method should use requests.get"
    assert mp.call_count == 0, "GET method should not use requests.post"


# ---------------------------------------------------------------------------
# Per-tile parallel fetcher — _fetch_tiles_parallel
# ---------------------------------------------------------------------------

def test_fetch_tiles_parallel_all_tiles_fetched():
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_tiles_parallel

    tasks = [(0.0, 0.0, 2.0, 2.0), (2.0, 0.0, 4.0, 2.0), (4.0, 0.0, 6.0, 2.0)]
    captured = []

    def _mock_fetch(bbox, kind, return_cache_status=False, settings=None):
        captured.append(bbox)
        return ({"elements": []}, True)

    with patch("TrailPrint3D.utils.osm.fetch_solo.fetch_osm_data", _mock_fetch):
        sem = threading.Semaphore(2)
        result = _fetch_tiles_parallel(tasks, "WATER", sem)

    assert set(captured) == set(tasks), \
        f"Expected {set(tasks)}, got {set(captured)}"
    assert len(result) == 3, f"Expected 3 results, got {len(result)}"


def test_fetch_tiles_parallel_failed_tile_excluded():
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_tiles_parallel

    good = (0.0, 0.0, 2.0, 2.0)
    bad  = (2.0, 0.0, 4.0, 2.0)

    def _mock_fetch(bbox, kind, return_cache_status=False, settings=None):
        if bbox == good:
            return ({"elements": []}, False)
        return None  # simulate failure

    with patch("TrailPrint3D.utils.osm.fetch_solo.fetch_osm_data", _mock_fetch):
        sem = threading.Semaphore(2)
        result = _fetch_tiles_parallel([good, bad], "WATER", sem)

    assert good in result, "Successful tile should be in result"
    assert bad not in result, "Failed tile should not be in result"


def test_fetch_tiles_parallel_result_carries_cache_flag():
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_tiles_parallel

    bbox = (0.0, 0.0, 2.0, 2.0)

    def _mock_fetch(b, kind, return_cache_status=False, settings=None):
        return ({"elements": []}, True)   # from_cache = True

    with patch("TrailPrint3D.utils.osm.fetch_solo.fetch_osm_data", _mock_fetch):
        result = _fetch_tiles_parallel([bbox], "WATER", __import__("threading").Semaphore(1))

    _data, from_cache = result[bbox]
    assert from_cache is True


def test_fetch_tiles_parallel_respects_semaphore():
    """Semaphore(1) must limit concurrency — verify no deadlock and correct output."""
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_tiles_parallel

    tasks = [(float(i), 0.0, float(i + 2), 2.0) for i in range(6)]

    def _mock_fetch(bbox, kind, return_cache_status=False, settings=None):
        return ({"elements": []}, False)

    with patch("TrailPrint3D.utils.osm.fetch_solo.fetch_osm_data", _mock_fetch):
        sem = threading.Semaphore(1)   # strictest rate limit
        result = _fetch_tiles_parallel(tasks, "FOREST", sem)

    assert len(result) == len(tasks), \
        f"Expected {len(tasks)} results with Semaphore(1), got {len(result)}"


def test_fetch_tiles_parallel_actually_concurrent():
    """Prove that multiple fetches genuinely run at the same time.

    Strategy: use a threading.Barrier(3) inside the mock fetch.  The barrier
    only releases when exactly 3 threads call barrier.wait() simultaneously.
    If the pool runs fetches one-at-a-time (sequential), the third thread never
    arrives and barrier.wait() raises BrokenBarrierError — test fails.
    If the pool truly runs at least 3 threads concurrently, all three reach the
    barrier and it releases cleanly — test passes.
    """
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_tiles_parallel

    CONCURRENCY_TARGET = 3
    barrier = threading.Barrier(CONCURRENCY_TARGET, timeout=5)
    tasks = [(float(i), 0.0, float(i + 2), 2.0) for i in range(6)]

    def _mock_fetch(bbox, kind, return_cache_status=False, settings=None):
        barrier.wait()   # blocks until CONCURRENCY_TARGET threads are all here
        return ({"elements": []}, False)

    with patch("TrailPrint3D.utils.osm.fetch_solo.fetch_osm_data", _mock_fetch):
        sem = threading.Semaphore(CONCURRENCY_TARGET + 1)  # not the bottleneck
        result = _fetch_tiles_parallel(tasks, "WATER", sem, max_workers=CONCURRENCY_TARGET + 1)

    assert len(result) == len(tasks)


def test_fetch_tiles_parallel_semaphore_caps_concurrency():
    """Prove that the semaphore actually limits how many fetches run at once.

    Strategy: track peak in-flight count with an atomic counter.  Each mock
    fetch increments on entry, records the peak, then decrements on exit.
    The semaphore is set to 2, so peak must never exceed 2.
    """
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_tiles_parallel

    SEM_LIMIT = 2
    active = [0]          # mutable int (list to allow nonlocal-style mutation)
    peak   = [0]
    lock   = threading.Lock()
    # Barrier forces all threads that get through the semaphore to overlap,
    # so we get a reliable peak reading rather than a lucky sequential one.
    gate   = threading.Barrier(SEM_LIMIT, timeout=5)

    tasks = [(float(i), 0.0, float(i + 2), 2.0) for i in range(6)]

    def _mock_fetch(bbox, kind, return_cache_status=False, settings=None):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        gate.wait()   # wait until SEM_LIMIT threads are in here simultaneously
        with lock:
            active[0] -= 1
        return ({"elements": []}, False)

    with patch("TrailPrint3D.utils.osm.fetch_solo.fetch_osm_data", _mock_fetch):
        sem = threading.Semaphore(SEM_LIMIT)
        result = _fetch_tiles_parallel(tasks, "WATER", sem, max_workers=SEM_LIMIT + 2)

    assert peak[0] <= SEM_LIMIT, \
        f"Semaphore({SEM_LIMIT}) should cap concurrency, but peak was {peak[0]}"
    assert len(result) == len(tasks)


# ---------------------------------------------------------------------------
# coloring_main API surface
# ---------------------------------------------------------------------------

def test_coloring_main_has_prefetched_tiles_param():
    import inspect

    from TrailPrint3D.utils.terrain import coloring_main

    sig = inspect.signature(coloring_main)
    assert "prefetched_tiles" in sig.parameters, \
        "coloring_main is missing the prefetched_tiles parameter"
    assert sig.parameters["prefetched_tiles"].default is None, \
        "prefetched_tiles default should be None"


# ---------------------------------------------------------------------------
# bmesh flood-fill — loose-part splitting
# (mirrors the _split_loose algorithm used in _process_coloring_object)
# ---------------------------------------------------------------------------

def _flood_fill_components(bm_src):
    """Return a list of vertex sets, one per connected component.
    Uses Python object identity as the set key, which avoids the .index
    invalidation that occurs when a bmesh is built directly (without a
    to_mesh / from_mesh round-trip).
    """
    visited = set()   # contains BMVert Python objects (by identity)
    components = []
    for start in bm_src.verts:
        if start in visited:
            continue
        comp = set()
        stack = [start]
        while stack:
            v = stack.pop()
            if v in visited:
                continue
            visited.add(v)
            comp.add(v)
            for edge in v.link_edges:
                other = edge.other_vert(v)
                if other not in visited:
                    stack.append(other)
        components.append(comp)
    return components


def test_split_loose_two_disconnected_triangles():
    bm = bmesh.new()
    # Triangle A
    v0 = bm.verts.new((0.0, 0.0, 0.0))
    v1 = bm.verts.new((1.0, 0.0, 0.0))
    v2 = bm.verts.new((0.0, 1.0, 0.0))
    bm.faces.new([v0, v1, v2])
    # Triangle B — completely disconnected (different position, no shared verts)
    v3 = bm.verts.new((10.0, 0.0, 0.0))
    v4 = bm.verts.new((11.0, 0.0, 0.0))
    v5 = bm.verts.new((10.0, 1.0, 0.0))
    bm.faces.new([v3, v4, v5])

    components = _flood_fill_components(bm)
    bm.free()

    assert len(components) == 2, f"Expected 2 components, got {len(components)}"
    sizes = sorted(len(c) for c in components)
    assert sizes == [3, 3], f"Expected component sizes [3,3], got {sizes}"


def test_split_loose_single_connected_mesh():
    bm = bmesh.new()
    v0 = bm.verts.new((0.0, 0.0, 0.0))
    v1 = bm.verts.new((1.0, 0.0, 0.0))
    v2 = bm.verts.new((1.0, 1.0, 0.0))
    v3 = bm.verts.new((0.0, 1.0, 0.0))
    bm.faces.new([v0, v1, v2, v3])

    components = _flood_fill_components(bm)
    bm.free()

    assert len(components) == 1, f"Expected 1 component, got {len(components)}"


def test_split_loose_three_islands():
    bm = bmesh.new()
    for offset in [0.0, 5.0, 10.0]:
        va = bm.verts.new((offset,       0.0, 0.0))
        vb = bm.verts.new((offset + 1.0, 0.0, 0.0))
        vc = bm.verts.new((offset,       1.0, 0.0))
        bm.faces.new([va, vb, vc])

    components = _flood_fill_components(bm)
    bm.free()

    assert len(components) == 3, f"Expected 3 components, got {len(components)}"


def test_split_loose_produces_correct_objects_in_scene():
    """End-to-end: build mesh object → run _split_loose logic → verify N objects."""
    # Build a mesh with two disconnected quads and link it to the scene
    mesh = bpy.data.meshes.new("_test_split_src")
    bm = bmesh.new()
    for x_off in [0.0, 20.0]:   # 20 units apart = definitely disconnected
        va = bm.verts.new((x_off,       0.0, 0.0))
        vb = bm.verts.new((x_off + 1.0, 0.0, 0.0))
        vc = bm.verts.new((x_off + 1.0, 1.0, 0.0))
        vd = bm.verts.new((x_off,       1.0, 0.0))
        bm.faces.new([va, vb, vc, vd])
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new("_test_split_obj", mesh)
    col = bpy.context.scene.collection
    col.objects.link(obj)

    # --- replicate _split_loose from terrain.py (adapted for object-identity sets) ---
    bm_src = bmesh.new()
    bm_src.from_mesh(obj.data)
    components = _flood_fill_components(bm_src)
    world_matrix = obj.matrix_world.copy()
    parts = []
    for comp_verts in components:
        comp_faces = [f for f in bm_src.faces
                      if all(v in comp_verts for v in f.verts)]
        bm_new = bmesh.new()
        vert_map = {}
        for v in comp_verts:
            nv = bm_new.verts.new(v.co.copy())
            vert_map[v] = nv
        bm_new.verts.ensure_lookup_table()
        for f in comp_faces:
            try:
                bm_new.faces.new([vert_map[v] for v in f.verts])
            except ValueError:
                pass
        new_mesh = bpy.data.meshes.new(obj.name)
        bm_new.to_mesh(new_mesh)
        bm_new.free()
        part = bpy.data.objects.new(obj.name, new_mesh)
        part.matrix_world = world_matrix
        col.objects.link(part)
        parts.append(part)
    bm_src.free()
    bpy.data.objects.remove(obj, do_unlink=True)

    assert len(parts) == 2, f"Expected 2 part objects, got {len(parts)}"
    for p in parts:
        assert len(p.data.vertices) == 4, \
            f"Each part should have 4 verts, got {len(p.data.vertices)}"
        bpy.data.objects.remove(p, do_unlink=True)


# ---------------------------------------------------------------------------
# bmesh ribbon merge
# ---------------------------------------------------------------------------

def _make_quad_object(name, x_offset):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    x = x_offset
    v0 = bm.verts.new((x,       0.0, 0.0))
    v1 = bm.verts.new((x + 1.0, 0.0, 0.0))
    v2 = bm.verts.new((x + 1.0, 1.0, 0.0))
    v3 = bm.verts.new((x,       1.0, 0.0))
    bm.faces.new([v0, v1, v2, v3])
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def test_ribbon_merge_vertex_count():
    """Two 4-vert ribbons merged → 8 verts in the result mesh."""
    r0 = _make_quad_object("_test_ribbon0", 0.0)
    r1 = _make_quad_object("_test_ribbon1", 5.0)

    # --- replicate A2 merge logic from terrain.py ---
    bm_merged = bmesh.new()
    target_world_inv = r0.matrix_world.inverted()
    bm_merged.from_mesh(r0.data)

    bm_part = bmesh.new()
    bm_part.from_mesh(r1.data)
    xform = target_world_inv @ r1.matrix_world
    bmesh.ops.transform(bm_part, verts=bm_part.verts[:], matrix=xform)
    tmp = bpy.data.meshes.new("_test_ribbon_tmp")
    bm_part.to_mesh(tmp)
    bm_part.free()
    bm_merged.from_mesh(tmp)
    bpy.data.meshes.remove(tmp)
    bpy.data.objects.remove(r1, do_unlink=True)

    bm_merged.to_mesh(r0.data)
    bm_merged.free()
    r0.name = "OpenObject_merged"

    assert len(r0.data.vertices) == 8, \
        f"Expected 8 verts after merge, got {len(r0.data.vertices)}"
    assert len(r0.data.polygons) == 2, \
        f"Expected 2 faces after merge, got {len(r0.data.polygons)}"

    bpy.data.objects.remove(r0, do_unlink=True)


def test_ribbon_merge_single_ribbon_is_unchanged():
    """Single ribbon: no merge needed, object renamed and returned as-is."""
    r0 = _make_quad_object("_test_ribbon_single", 0.0)
    original_vert_count = len(r0.data.vertices)

    # Simulate the len == 1 fast path from terrain.py
    valid_ribbons = [r0]
    if len(valid_ribbons) == 1:
        valid_ribbons[0].name = "OpenObject_merged"

    assert r0.name == "OpenObject_merged"
    assert len(r0.data.vertices) == original_vert_count, \
        "Single ribbon should be unchanged"

    bpy.data.objects.remove(r0, do_unlink=True)


# ---------------------------------------------------------------------------
# Live Overpass API integration — real network, no mocks
# ---------------------------------------------------------------------------
# Hits overpass-api.de directly using a small bbox from the München Marathon
# GPX route (English Garden area, ~2×2 km).  Requires internet access.
# Expected duration: 5–20 s each.
#
# Bbox: 48.140–48.160 N, 11.550–11.580 E
# ---------------------------------------------------------------------------

_MUNICH_BBOX = (48.140, 11.550, 48.160, 11.580)  # (south, west, north, east)


def _munich_settings(**overrides):
    """Return an OsmFetchSettings for the Munich integration bbox."""
    from TrailPrint3D.utils.osm.fetch_utils import OsmFetchSettings
    defaults = {
        "disable_cache": True,  # always go to the network; no stale results
        "api_retries": 2,
        "mapsize": 5.0,
        "road_tiers": {
            "highways": True, "major": True, "minor": True,
            "residential": False, "service": False, "footway": False,
            "pedestrian": False, "cycle_bridle": False, "track": False, "path": False,
            "raceway": False,
        },
        "water_ponds": True,
        "water_small_rivers": True,
        "water_big_rivers": True,
    }
    defaults.update(overrides)
    return OsmFetchSettings(**defaults)


def test_real_overpass_union_query():
    """The union QL query must be accepted by the Overpass server and return
    a non-empty elements list for a well-populated urban area (Munich)."""
    import threading

    from TrailPrint3D.utils.osm.fetch_group import fetch_osm_combined

    result = fetch_osm_combined(
        _MUNICH_BBOX,
        ["STREETS", "WATER", "FOREST"],
        settings=_munich_settings(),
        semaphore=threading.Semaphore(1),
    )

    assert result, "Overpass returned no data at all — check network/query syntax"
    print()
    total_elements = 0
    for kind in result:
        data, _ = result[kind]
        elems = data.get("elements", [])
        ways = [e for e in elems if e.get("type") != "node"]
        print(f"    {kind:12s}: {len(elems):4d} elements  ({len(ways)} ways/relations)")
        total_elements += len(elems)
    assert total_elements > 0, "All kinds returned empty element lists"


def test_real_overpass_classifier():
    """Every returned way/relation must be binned into the correct kind.
    Central Munich must yield at least one element in each of the three
    requested kinds — STREETS, WATER, and FOREST."""
    import threading

    from TrailPrint3D.utils.osm.fetch_group import _classify_element, fetch_osm_combined

    settings = _munich_settings(disable_cache=False)
    result = fetch_osm_combined(
        _MUNICH_BBOX,
        ["STREETS", "WATER", "FOREST"],
        settings=settings,
        semaphore=threading.Semaphore(1),
    )

    print()
    for kind in ["STREETS", "WATER", "FOREST"]:
        assert kind in result, (
            f"Kind {kind!r} missing from result — "
            f"got: {list(result.keys())}"
        )
        data, _ = result[kind]
        ways = [e for e in data.get("elements", []) if e.get("type") != "node"]
        assert ways, (
            f"Kind {kind!r} has no ways or relations — classifier may have "
            f"dropped everything.  Check tag filters in _classify_element."
        )
        # Spot-check: every classified way that has tags should round-trip
        # through the classifier back to the same kind. Tag-empty elements are
        # geometry members included by the Overpass '>' recurse operator and
        # are not expected to classify on their own.
        wrong = [
            e for e in ways
            if e.get("tags") and _classify_element(e, [kind], settings) != kind
        ]
        assert not wrong, (
            f"{len(wrong)} element(s) in the {kind!r} bucket failed "
            f"round-trip classification.  First offender tags: "
            f"{wrong[0].get('tags', {})}"
        )
        print(f"    {kind:12s}: {len(ways)} ways/relations — all correctly classified")


# ---------------------------------------------------------------------------
# Multi-kind parallel fetcher — _fetch_all_kinds_parallel
# ---------------------------------------------------------------------------

def test_fetch_all_kinds_fetches_every_kind():
    """Every requested kind must appear in the result dict."""
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_all_kinds_parallel

    bbox = (0.0, 0.0, 2.0, 2.0)
    kinds = ["WATER", "FOREST", "SCREE"]
    kind_task_pairs = [(k, [bbox]) for k in kinds]

    def _mock(b, ks, settings=None, semaphore=None, tile_progress=None):
        return {k: ({"elements": []}, True) for k in ks}

    with patch("TrailPrint3D.utils.osm.fetch_group.fetch_osm_combined", _mock):
        result = _fetch_all_kinds_parallel(kind_task_pairs, threading.Semaphore(4))

    for k in kinds:
        assert k in result, f"Kind {k} missing from result"
        assert bbox in result[k], f"Tile missing for kind {k}"


def test_fetch_all_kinds_failed_kind_excluded():
    """A kind whose fetch returns nothing must have an empty dict in the result."""
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_all_kinds_parallel

    bbox = (0.0, 0.0, 2.0, 2.0)

    def _mock(b, ks, settings=None, semaphore=None, tile_progress=None):
        # Return WATER but silently drop FOREST (simulate no matching elements)
        return {k: ({"elements": []}, False) for k in ks if k == "WATER"}

    with patch("TrailPrint3D.utils.osm.fetch_group.fetch_osm_combined", _mock):
        result = _fetch_all_kinds_parallel(
            [("WATER", [bbox]), ("FOREST", [bbox])],
            threading.Semaphore(4),
        )

    assert bbox in result["WATER"], "Successful kind should have its tile"
    assert result["FOREST"] == {}, "Failed kind should be an empty dict"


def test_fetch_all_kinds_actually_concurrent():
    """All tile tasks must be in-flight simultaneously (barrier proof)."""
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_all_kinds_parallel

    N_TILES = 4
    barrier = threading.Barrier(N_TILES, timeout=5)
    # Use distinct bboxes so each becomes a separate worker task
    tiles = [(float(i), float(i), float(i) + 1.0, float(i) + 1.0) for i in range(N_TILES)]
    kind_task_pairs = [("FOREST", tiles)]

    def _mock(bbox, kinds, settings=None, semaphore=None, tile_progress=None):
        barrier.wait()   # all N_TILES threads must arrive here simultaneously
        return {k: ({"elements": []}, False) for k in kinds}

    with patch("TrailPrint3D.utils.osm.fetch_group.fetch_osm_combined", _mock):
        result = _fetch_all_kinds_parallel(
            kind_task_pairs,
            threading.Semaphore(N_TILES),   # semaphore not the bottleneck
            max_workers=N_TILES,
        )

    assert "FOREST" in result
    assert len(result["FOREST"]) == N_TILES


def test_fetch_all_kinds_semaphore_caps_concurrency():
    """Shared semaphore must limit peak concurrent Overpass requests."""
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils.terrain import _fetch_all_kinds_parallel

    SEM_LIMIT = 2
    active = [0]
    peak   = [0]
    lock   = threading.Lock()
    gate   = threading.Barrier(SEM_LIMIT, timeout=5)

    # 6 distinct tiles × 1 kind = 6 tile tasks; semaphore(2) caps to ≤ 2 concurrent
    tiles = [(float(i), float(i), float(i) + 1.0, float(i) + 1.0) for i in range(6)]
    kind_task_pairs = [("FOREST", tiles)]

    def _mock(bbox, kinds, settings=None, semaphore=None, tile_progress=None):
        # _fetch_tile holds the semaphore while calling us, so active count
        # directly reflects semaphore occupancy.
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        gate.wait()
        with lock:
            active[0] -= 1
        return {k: ({"elements": []}, False) for k in kinds}

    with patch("TrailPrint3D.utils.osm.fetch_group.fetch_osm_combined", _mock):
        result = _fetch_all_kinds_parallel(
            kind_task_pairs,
            threading.Semaphore(SEM_LIMIT),
            max_workers=SEM_LIMIT + 4,
        )

    assert peak[0] <= SEM_LIMIT, \
        f"Semaphore({SEM_LIMIT}) exceeded: peak was {peak[0]}"
    assert len(result["FOREST"]) == 6


# ---------------------------------------------------------------------------
# Coastline pipeline — _stitch_coastline_chains, _close_chain_with_bbox,
# _build_ocean_mesh, fetch_coastline_ways
# ---------------------------------------------------------------------------

# Bbox for "Coastline Check" GPX (Gävle coast, Sweden)
_COASTLINE_BBOX = (60.6419, 17.1906, 60.7008, 17.3296)  # (south, west, north, east)


def test_stitch_empty_input():
    from TrailPrint3D.utils.terrain import _stitch_coastline_chains
    open_chains, closed_loops = _stitch_coastline_chains([])
    assert open_chains == [] and closed_loops == [], "Empty input must return two empty lists"


def test_stitch_already_closed_single_way():
    """A single way whose first ≈ last point is classified as a closed loop."""
    from TrailPrint3D.utils.terrain import _stitch_coastline_chains
    ring = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]
    open_chains, closed_loops = _stitch_coastline_chains([ring])
    assert len(closed_loops) == 1, f"Expected 1 closed loop, got {len(closed_loops)}"
    assert len(open_chains) == 0, f"Expected 0 open chains, got {len(open_chains)}"


def test_stitch_two_fragments_join():
    """Two abutting fragments must be merged into one open chain."""
    from TrailPrint3D.utils.terrain import _stitch_coastline_chains
    a = [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)]   # ends at (2,0)
    b = [(2.0, 0.0), (3.0, 0.0), (4.0, 0.0)]   # starts at (2,0)
    open_chains, closed_loops = _stitch_coastline_chains([a, b])
    assert len(open_chains) == 1, f"Expected 1 merged chain, got {len(open_chains)}"
    assert len(closed_loops) == 0
    merged = open_chains[0]
    assert len(merged) == 5, f"Merged chain should have 5 pts, got {len(merged)}"
    assert merged[0] == (0.0, 0.0) and merged[-1] == (4.0, 0.0)


def test_stitch_reversed_fragment_joins():
    """Fragment B reversed (end meets A's end) must still merge."""
    from TrailPrint3D.utils.terrain import _stitch_coastline_chains
    a = [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)]
    b = [(4.0, 0.0), (3.0, 0.0), (2.0, 0.0)]   # reversed: end=(2,0) matches a's end
    open_chains, _closed_loops = _stitch_coastline_chains([a, b])
    assert len(open_chains) == 1, f"Expected 1 merged chain, got {len(open_chains)}"
    merged = open_chains[0]
    assert merged[0] == (0.0, 0.0) and merged[-1] == (4.0, 0.0), \
        f"Unexpected endpoints: {merged[0]} … {merged[-1]}"


def test_stitch_three_fragments_chain():
    """Three sequential fragments must reduce to one open chain."""
    from TrailPrint3D.utils.terrain import _stitch_coastline_chains
    a = [(0.0, 0.0), (1.0, 0.0)]
    b = [(1.0, 0.0), (2.0, 0.0)]
    c = [(2.0, 0.0), (3.0, 0.0)]
    open_chains, _closed_loops = _stitch_coastline_chains([a, b, c])
    assert len(open_chains) == 1, f"Expected 1 chain, got {len(open_chains)}"
    assert len(open_chains[0]) == 4, \
        f"Expected 4 pts after stitching 3 fragments, got {len(open_chains[0])}"


def test_stitch_disjoint_chains_stay_separate():
    """Two chains with no shared endpoints must remain two open chains."""
    from TrailPrint3D.utils.terrain import _stitch_coastline_chains
    a = [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)]
    b = [(10.0, 0.0), (11.0, 0.0), (12.0, 0.0)]
    open_chains, _closed_loops = _stitch_coastline_chains([a, b])
    assert len(open_chains) == 2, f"Expected 2 separate chains, got {len(open_chains)}"


def test_stitch_fragments_form_closed_ring():
    """Two fragments that together form a closed ring are classified as a loop."""
    from TrailPrint3D.utils.terrain import _stitch_coastline_chains
    a = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]
    b = [(1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]
    open_chains, closed_loops = _stitch_coastline_chains([a, b])
    assert len(closed_loops) == 1, f"Expected 1 closed loop, got {len(closed_loops)}"
    assert len(open_chains) == 0


def test_building_relation_outer_split_across_ways():
    """A building multipolygon whose outer ring is split over three member
    ways (in any order/direction) must stitch into one closed ring; it used to
    take only the first outer way and drop the building."""
    from TrailPrint3D.utils.osm.buildings import _stitch_node_rings
    a = [1, 2, 3]
    b = [5, 4, 3]       # reversed relative to a
    c = [5, 6, 1]
    rings = _stitch_node_rings([a, c, b])
    assert len(rings) == 1, f"Expected 1 ring, got {rings}"
    ring = rings[0]
    assert ring[0] == ring[-1] and sorted(set(ring)) == [1, 2, 3, 4, 5, 6], ring


def test_building_relation_closed_and_open_rings():
    """Already-closed member ways stay separate rings; a chain that never
    closes is dropped instead of becoming a sliver footprint."""
    from TrailPrint3D.utils.osm.buildings import _stitch_node_rings
    outer = [1, 2, 3, 4, 1]
    inner = [10, 11, 12, 10]
    dangling = [20, 21, 22]
    rings = _stitch_node_rings([outer, inner, dangling])
    assert rings == [outer, inner], rings


def test_building_parts_partial_coverage_keeps_rest():
    """A courtyard building with building:parts on only some of it (Dresden's
    Residenzschloss: ~13% covered) must keep the uncovered rest -- the whole
    outline used to be dropped as soon as any part sat inside it."""
    from shapely.geometry import Polygon, box
    from TrailPrint3D.utils.osm.buildings import _uncovered_by_parts
    base = Polygon([(0, 0), (100, 0), (100, 60), (0, 60)], [[(30, 20), (70, 20), (70, 40), (30, 40)]])
    towers = [box(0, 0, 10, 10), box(90, 50, 100, 60)]
    rest = _uncovered_by_parts(base, towers, 0.5)
    assert rest is not None, "uncovered remainder was dropped"
    expected = base.area - 200
    assert abs(rest.area - expected) < 1.0, f"remainder area {rest.area}, expected {expected}"
    assert not rest.contains(box(40, 25, 60, 35)), "courtyard hole was filled"


def test_building_parts_full_coverage_leaves_nothing():
    """Parts that tile the outline (with a hairline gap from rounding) leave
    no remainder, so no sliver wall is extruded between them."""
    from shapely.geometry import box
    from TrailPrint3D.utils.osm.buildings import _uncovered_by_parts
    base = box(0, 0, 100, 50)
    parts = [box(0, 0, 49.99, 50), box(50, 0, 100, 50)]
    assert _uncovered_by_parts(base, parts, 0.5) is None


def _water_surface_fixture(flatten, insert):
    """A 20x20mm sloped terrain grid (z = 5 + x/10) with a water slab over
    its x > 10 half, and the stubbed scene settings water_lowered_surface reads."""
    from types import SimpleNamespace
    from unittest.mock import patch

    import TrailPrint3D.utils.terrain as terrain_mod

    bpy.ops.mesh.primitive_grid_add(x_subdivisions=21, y_subdivisions=21, size=20, location=(10, 10, 0))
    terrain = bpy.context.active_object
    for v in terrain.data.vertices:
        v.co.z = 5.0 + (v.co.x + 10.0) / 10.0
    # A loose vertex standing in for the map's base, so the 0.4mm floor
    # clamp sits far below the water like on a real map.
    terrain.data.vertices.add(1)
    terrain.data.vertices[-1].co = (-10.0, -10.0, 0.0)
    terrain.data.update()
    bpy.ops.mesh.primitive_cube_add(size=1, location=(15.5, 10, 6))
    water = bpy.context.active_object
    water.scale = (9.0, 20.0, 1.0)
    bpy.ops.object.transform_apply(scale=True)
    tp3d = SimpleNamespace(
        col_wFlattenTop=flatten, col_wInsert=insert, minThickness=3.0,
        elementMode="MULTI_EXTRUDER", singleColorMode=False, ownWaterMode="SHARED",
    )
    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(scene=SimpleNamespace(tp3d=tp3d), collection=bpy.context.collection),
        data=bpy.data,
    )
    return terrain, water, patch.object(terrain_mod, "bpy", fake_bpy)


def test_water_lowered_surface_sinks_only_water():
    """Multi Extruder: buildings/roads sample a map copy whose water is sunk
    by the Insert (they floated at the old water level); land is untouched
    and the real map is never modified."""
    from TrailPrint3D.utils.terrain import water_lowered_surface

    terrain, water, stub = _water_surface_fixture(False, 1.5)
    before = [v.co.z for v in terrain.data.vertices]
    with stub:
        surface = water_lowered_surface(terrain, water)
    try:
        assert surface is not None, "no surface built"
        assert [v.co.z for v in terrain.data.vertices] == before, "map was modified"
        for v, z0 in zip(surface.data.vertices, before):
            x = v.co.x + 10.0
            if x > 12.5:
                assert abs(v.co.z - (z0 - 1.5)) < 1e-4, f"water vert at x={x} not sunk: {v.co.z} vs {z0}"
            elif x < 9.5:
                assert abs(v.co.z - z0) < 1e-4, f"land vert at x={x} moved: {v.co.z} vs {z0}"
    finally:
        for o in (surface, terrain, water):
            if o is not None:
                bpy.data.objects.remove(o, do_unlink=True)


def test_water_lowered_surface_flattens_and_noop():
    """With Flatten Water Surface the water is one level (median - Insert);
    with neither setting there is nothing to lower and no copy is made."""
    from TrailPrint3D.utils.terrain import water_lowered_surface

    terrain, water, stub = _water_surface_fixture(True, 1.0)
    with stub:
        surface = water_lowered_surface(terrain, water)
    try:
        assert surface is not None
        water_z = {round(v.co.z, 4) for v in surface.data.vertices if v.co.x + 10.0 > 12.5}
        assert len(water_z) == 1, f"water not flat: {sorted(water_z)[:5]}"
    finally:
        for o in (surface, terrain, water):
            if o is not None:
                bpy.data.objects.remove(o, do_unlink=True)

    terrain, water, stub = _water_surface_fixture(False, 0.0)
    with stub:
        assert water_lowered_surface(terrain, water) is None
    for o in (terrain, water):
        bpy.data.objects.remove(o, do_unlink=True)


def test_close_chain_with_bbox_returns_polygon():
    """An open chain crossing two sides of the bbox must produce a closed polygon."""
    from TrailPrint3D.utils.terrain import _close_chain_with_bbox
    # Chain runs W→E across the bottom of a 10×10 bbox
    chain = [(-5.0, -5.0), (0.0, -5.0), (5.0, -5.0)]
    bbox  = (-5.0, -5.0, 5.0, 5.0)
    poly  = _close_chain_with_bbox(chain, bbox)
    assert poly is not None, "_close_chain_with_bbox returned None"
    assert len(poly) >= 3, f"Polygon needs at least 3 pts, got {len(poly)}"


def test_ocean_probes_do_not_jump_from_island_across_mainland():
    """A small offshore rock must not cause the entire mainland to become ocean."""
    from shapely.geometry import Point

    from TrailPrint3D.utils.terrain import _polygonize_ocean_faces

    coast = [(50.0, -1.0), (50.0, 50.0), (50.0, 101.0)]
    island = [
        (50.001, 40.0), (50.003, 40.0), (50.003, 40.002),
        (50.001, 40.002), (50.001, 40.0),
    ]
    for offset in (0.0, 3600.0):
        for epsilon in (0.0, 0.1):
            polygons = _polygonize_ocean_faces(
                [[(x, y + offset) for x, y in coast]],
                [[(x, y + offset) for x, y in island]],
                (0.0, offset, 100.0, 100.0 + offset),
                rdp_eps=epsilon,
            )
            assert polygons, "Expected an ocean face"
            assert not any(p.covers(Point(25.0, 50.0 + offset)) for p in polygons), \
                "An island's right-side probe jumped over the sea onto mainland"
            assert any(p.covers(Point(75.0, 50.0 + offset)) for p in polygons)
            assert abs(sum(p.area for p in polygons) - 5000.0) < 0.001


def test_ocean_probes_preserve_narrow_channels():
    """Probes must stay in a channel narrower than the default probing distance."""
    from shapely.geometry import Point

    from TrailPrint3D.utils.terrain import _polygonize_ocean_faces

    west = [(50.0, -1.0), (50.0, 500.0), (50.0, 1001.0)]
    east = [(50.02, 1001.0), (50.02, 500.0), (50.02, -1.0)]
    polygons = _polygonize_ocean_faces([west, east], [], (0.0, 0.0, 100.0, 1000.0))
    assert polygons, "Expected the narrow ocean channel"
    assert abs(sum(p.area for p in polygons) - 20.0) < 1e-8
    assert any(p.covers(Point(50.01, 500.0)) for p in polygons)
    assert not any(p.covers(Point(25.0, 500.0)) for p in polygons)
    assert not any(p.covers(Point(75.0, 500.0)) for p in polygons)


def test_coast_simplify_auto_default():
    from TrailPrint3D.utils.terrain import resolve_coast_simplify

    assert resolve_coast_simplify(0.0, 0.0) == 0.1


def test_coast_simplify_auto_midpoint_and_monotonicity():
    from math import isclose

    from TrailPrint3D.utils.terrain import resolve_coast_simplify

    assert isclose(resolve_coast_simplify(0.5, 0.0), 0.15)
    values = [resolve_coast_simplify(i / 100, 0.0) for i in range(101)]
    assert values == sorted(values)


def test_coast_simplify_auto_ceiling_and_clamping():
    from math import isclose

    from TrailPrint3D.utils.terrain import resolve_coast_simplify

    assert isclose(resolve_coast_simplify(1.0, 0.0), 0.2)
    assert isclose(resolve_coast_simplify(5.0, 0.0), 0.2)
    assert resolve_coast_simplify(-1.0, 0.0) == 0.1


def test_coast_simplify_explicit_ignores_smoothing():
    from TrailPrint3D.utils.terrain import resolve_coast_simplify

    assert resolve_coast_simplify(0.0, 0.3) == resolve_coast_simplify(1.0, 0.3) == 0.3


def test_coast_simplify_explicit_uncapped_and_tiny():
    from TrailPrint3D.utils.terrain import resolve_coast_simplify

    for smoothing in (0.0, 0.5, 1.0, 5.0, -1.0):
        assert resolve_coast_simplify(smoothing, 1.5) == 1.5
        assert resolve_coast_simplify(smoothing, 0.001) == 0.001


def test_ocean_rdp_epsilon_uses_scene_settings():
    from types import SimpleNamespace

    from TrailPrint3D.utils.terrain import _ocean_rdp_epsilon

    assert _ocean_rdp_epsilon(None) == 0.1
    assert _ocean_rdp_epsilon(SimpleNamespace(col_osmSmoothing=1.0)) == 0.2
    assert _ocean_rdp_epsilon(SimpleNamespace(
        col_osmSmoothing=1.0, el_oRdpEpsilon=0.05,
    )) == 0.05


def test_coast_simplify_preserves_taubin_smoothing():
    from types import SimpleNamespace
    from unittest.mock import patch

    from shapely.geometry import box

    from TrailPrint3D.utils import geometry2d, terrain

    ocean = box(10.0, 10.0, 90.0, 90.0)
    bbox = (0.0, 0.0, 100.0, 100.0)
    for smoothing, explicit, tolerance, steps in (
        (0.0, 0.0, 0.1, 0),
        (1.0, 0.0, 0.2, 20),
        (0.5, 0.05, 0.05, 10),
    ):
        tp3d = SimpleNamespace(col_osmSmoothing=smoothing, el_oRdpEpsilon=explicit)
        with (
            patch.object(terrain, "bpy", SimpleNamespace(
                context=SimpleNamespace(scene=SimpleNamespace(tp3d=tp3d)),
            )),
            patch.object(terrain, "_polygonize_ocean_faces", return_value=[ocean]) as polygonize,
            patch.object(geometry2d, "smooth_polygon_taubin_bbox_pinned", return_value=ocean) as smooth,
        ):
            result = terrain._smoothed_ocean_polys([], [], bbox, terrain._ocean_rdp_epsilon(tp3d))
            assert result and result[0].equals(ocean)
            polygonize.assert_called_once_with([], [], bbox, rdp_eps=tolerance)
            if steps:
                smooth.assert_called_once_with(
                    ocean,
                    bbox,
                    steps=steps,
                    spacing=geometry2d.taubin_spacing(smoothing),
                    debug_name="ocean_000",
                )
            else:
                smooth.assert_not_called()


def test_ocean_simplification_does_not_move_mainland_across_islands():
    """Simplifying a shallow bay must not strand its offshore rock on land."""
    from shapely.geometry import Point

    from TrailPrint3D.utils.terrain import _polygonize_ocean_faces

    coast = [
        (50.0, -1.0), (50.0, 40.0), (49.95, 50.0),
        (50.0, 60.0), (50.0, 101.0),
    ]
    island = [
        (49.97, 49.99), (49.98, 49.99), (49.98, 50.01),
        (49.97, 50.01), (49.97, 49.99),
    ]
    polygons = _polygonize_ocean_faces(
        [coast], [island], (0.0, 0.0, 100.0, 100.0), rdp_eps=0.1,
    )
    assert polygons, "Expected ocean beside the mainland"
    assert not any(p.covers(Point(25.0, 50.0)) for p in polygons), \
        "Independent simplification swallowed the island and tagged mainland as water"
    assert any(p.covers(Point(75.0, 50.0)) for p in polygons)
    area = sum(p.area for p in polygons)
    assert abs(area - 5000.5) <= 10.0, f"Ocean area exceeds simplification tolerance: {area}"


def test_build_ocean_mesh_no_chains_returns_bbox_rect():
    """No open chains → tile is fully ocean → returns the full bbox rectangle."""
    from TrailPrint3D.utils.terrain import _build_ocean_mesh

    # Build a tiny dummy tile object for location reference
    mesh = bpy.data.meshes.new("_test_ocean_tile")
    tile = bpy.data.objects.new("_test_ocean_tile", mesh)
    bpy.context.scene.collection.objects.link(tile)
    tile.location = (0, 0, 0)

    bbox_bl = (-5.0, -5.0, 5.0, 5.0)
    ocean = _build_ocean_mesh([], [], bbox_bl, tile)

    bpy.data.objects.remove(tile, do_unlink=True)

    assert ocean is not None, "_build_ocean_mesh should return a rect when no chains given"
    assert len(ocean.data.vertices) == 4, \
        f"Full-bbox rect should have 4 verts, got {len(ocean.data.vertices)}"
    assert len(ocean.data.polygons) == 1, \
        f"Full-bbox rect should have 1 face, got {len(ocean.data.polygons)}"
    bpy.data.objects.remove(ocean, do_unlink=True)


def test_build_ocean_mesh_open_chain_produces_polygon():
    """One open chain → polygon built and linked as a mesh object."""
    from TrailPrint3D.utils.terrain import _build_ocean_mesh

    mesh = bpy.data.meshes.new("_test_ocean_tile2")
    tile = bpy.data.objects.new("_test_ocean_tile2", mesh)
    bpy.context.scene.collection.objects.link(tile)
    tile.location = (0, 0, 0)

    bbox_bl = (-5.0, -5.0, 5.0, 5.0)
    # Chain runs along bottom edge W→E (land-is-left means ocean is below/south)
    chain = [(-5.0, -5.0), (0.0, -5.0), (5.0, -5.0)]
    ocean = _build_ocean_mesh([chain], [], bbox_bl, tile)

    bpy.data.objects.remove(tile, do_unlink=True)

    assert ocean is not None, "_build_ocean_mesh with one chain should return an object"
    assert len(ocean.data.vertices) >= 3, \
        f"Ocean polygon needs ≥3 verts, got {len(ocean.data.vertices)}"
    bpy.data.objects.remove(ocean, do_unlink=True)


def test_fetch_coastline_ways_empty_prefetch():
    """Empty prefetch dict returns empty chain list without error."""
    from TrailPrint3D.utils.osm.gen import fetch_coastline_ways
    result = fetch_coastline_ways({}, scaleHor=1.0)
    assert result == [], f"Expected [], got {result!r}"


def test_fetch_coastline_ways_extracts_chains():
    """fetch_coastline_ways returns one chain per way with correct point count."""
    from TrailPrint3D.utils.osm.gen import fetch_coastline_ways

    # Minimal synthetic Overpass response: 1 coastline way with 3 nodes
    data = {
        "elements": [
            {"type": "node", "id": 1, "lat": 60.64, "lon": 17.20},
            {"type": "node", "id": 2, "lat": 60.65, "lon": 17.22},
            {"type": "node", "id": 3, "lat": 60.66, "lon": 17.24},
            {
                "type": "way",
                "id": 101,
                "nodes": [1, 2, 3],
                "tags": {"natural": "coastline"},
            },
        ]
    }
    prefetched = {(60.64, 17.20, 60.66, 17.24): (data, False)}
    chains = fetch_coastline_ways(prefetched, scaleHor=1.0)

    assert len(chains) == 1, f"Expected 1 chain, got {len(chains)}"
    assert len(chains[0]) == 3, f"Expected 3 pts, got {len(chains[0])}"


def test_fetch_coastline_ways_ignores_non_coastline_tags():
    """Ways with tags other than natural=coastline are silently ignored."""
    from TrailPrint3D.utils.osm.gen import fetch_coastline_ways

    data = {
        "elements": [
            {"type": "node", "id": 1, "lat": 60.64, "lon": 17.20},
            {"type": "node", "id": 2, "lat": 60.65, "lon": 17.22},
            {
                "type": "way",
                "id": 200,
                "nodes": [1, 2],
                "tags": {"natural": "water"},   # NOT coastline
            },
        ]
    }
    prefetched = {(60.64, 17.20, 60.65, 17.22): (data, False)}
    chains = fetch_coastline_ways(prefetched, scaleHor=1.0)
    assert chains == [], f"Non-coastline way should be ignored, got {chains!r}"


def test_fetch_coastline_ways_deduplicates_across_tiles():
    """The same way_id appearing in two overlapping tiles is only returned once."""
    from TrailPrint3D.utils.osm.gen import fetch_coastline_ways

    nodes = [
        {"type": "node", "id": 1, "lat": 60.64, "lon": 17.20},
        {"type": "node", "id": 2, "lat": 60.65, "lon": 17.22},
    ]
    way = {
        "type": "way",
        "id": 999,
        "nodes": [1, 2],
        "tags": {"natural": "coastline"},
    }
    tile_a = {(60.64, 17.20, 60.65, 17.22): ({"elements": nodes + [way]}, False)}
    tile_b = {(60.64, 17.22, 60.65, 17.24): ({"elements": nodes + [way]}, True)}
    prefetched = {**tile_a, **tile_b}

    chains = fetch_coastline_ways(prefetched, scaleHor=1.0)
    assert len(chains) == 1, \
        f"Duplicate way_id should only produce 1 chain, got {len(chains)}"


# ---------------------------------------------------------------------------
# Live coastline integration — real network, Gävle coast (Sweden)
# ---------------------------------------------------------------------------

def test_real_coastline_fetch_returns_ways():
    """Overpass must return at least one natural=coastline way for the Gävle bbox."""
    import threading

    from TrailPrint3D.utils.osm.fetch_group import fetch_osm_combined
    from TrailPrint3D.utils.osm.fetch_utils import OsmFetchSettings

    settings = OsmFetchSettings(
        disable_cache=True, api_retries=2, mapsize=10.0,
        road_tiers={},
        water_ponds=False, water_small_rivers=False, water_big_rivers=False,
    )
    result = fetch_osm_combined(
        _COASTLINE_BBOX, ["COASTLINE"],
        settings=settings,
        semaphore=threading.Semaphore(1),
    )

    assert "COASTLINE" in result, "COASTLINE kind missing from result"
    data, _ = result["COASTLINE"]
    ways = [e for e in data.get("elements", []) if e.get("type") == "way"]
    print(f"\n    coastline ways returned: {len(ways)}")
    assert ways, "No coastline ways returned — check Overpass query or bbox"


def test_real_coastline_stitch_and_polygon():
    """End-to-end: fetch → stitch → close with bbox → polygon has ≥3 vertices."""
    import math
    import threading

    from TrailPrint3D import constants as const
    from TrailPrint3D.utils.osm.fetch_group import fetch_osm_combined
    from TrailPrint3D.utils.osm.fetch_utils import OsmFetchSettings
    from TrailPrint3D.utils.osm.gen import fetch_coastline_ways
    from TrailPrint3D.utils.terrain import (
        _close_chain_with_bbox,
        _stitch_coastline_chains,
    )

    settings = OsmFetchSettings(
        disable_cache=False, api_retries=2, mapsize=10.0,
        road_tiers={},
        water_ponds=False, water_small_rivers=False, water_big_rivers=False,
    )
    result = fetch_osm_combined(
        _COASTLINE_BBOX, ["COASTLINE"],
        settings=settings,
        semaphore=threading.Semaphore(1),
    )

    scaleHor = 1.0

    def _ll_to_bl(lat, lon):
        x = const.R * math.radians(lon) * scaleHor
        y = const.R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * scaleHor
        return (x, y)

    prefetched = {_COASTLINE_BBOX: result.get("COASTLINE", ({}, False))}
    raw_chains = fetch_coastline_ways(prefetched, scaleHor=scaleHor)
    print(f"\n    raw ways: {len(raw_chains)}")
    assert raw_chains, "No raw chains from fetch_coastline_ways"

    open_chains, closed_loops = _stitch_coastline_chains(raw_chains)
    print(f"    open chains: {len(open_chains)}  closed loops: {len(closed_loops)}")

    # Compute the tile bbox using the same inline Mercator formula as createOcean
    s, w, n, e = _COASTLINE_BBOX
    sw = _ll_to_bl(s, w)
    ne = _ll_to_bl(n, e)
    bbox_bl = (min(sw[0], ne[0]), min(sw[1], ne[1]), max(sw[0], ne[0]), max(sw[1], ne[1]))
    print(f"    bbox_bl: x=[{bbox_bl[0]:.3f}, {bbox_bl[2]:.3f}]  y=[{bbox_bl[1]:.3f}, {bbox_bl[3]:.3f}]")

    # Every open chain must produce a valid closed polygon when combined with bbox
    polys_built = 0
    for i, chain in enumerate(open_chains):
        poly = _close_chain_with_bbox(chain, bbox_bl)
        assert poly is not None, f"open_chain[{i}] produced None polygon"
        assert len(poly) >= 3, \
            f"open_chain[{i}] polygon has only {len(poly)} pts (need ≥3)"
        polys_built += 1
        print(f"    open_chain[{i}]: {len(chain)} pts → polygon {len(poly)} pts")

    # At minimum the stitch must have produced something processable
    total = len(open_chains) + len(closed_loops)
    assert total > 0, "Stitch produced no chains at all"
    print(f"    polygons built: {polys_built}")


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("  TrailPrint3D OSM pipeline tests")
    print("=" * 60 + "\n")

    # Overpass HTTP request
    _run("overpass request: success on first try",        test_overpass_request_success_first_try)
    _run("overpass request: retry on 4xx then succeed",   test_overpass_request_retries_then_succeeds)
    _run("overpass request: exhausted retries → None",    test_overpass_request_exhausted_returns_none)
    _run("overpass request: Timeout triggers retry",      test_overpass_request_timeout_triggers_retry)
    _run("overpass request: log_callback fired on error", test_overpass_request_log_callback_called_on_error)
    _run("overpass request: progress_callback streams body", test_overpass_request_progress_callback_streams_body)
    _run("overpass request: runtime-error remark retried", test_overpass_request_runtime_error_remark_is_retried)
    _run("overpass request: overload exponential backoff", test_overpass_request_overload_backs_off_exponentially)
    _run("overpass request: busy main server falls back", test_overpass_request_busy_main_server_falls_back)
    _run("overpass request: HTML error page reported", test_overpass_request_html_error_page_is_reported)
    _run("overpass request: failure reason", test_overpass_request_failure_reason)
    _run("overpass request: GET method uses requests.get",test_overpass_request_get_method)

    # Per-tile parallel fetcher
    _run("tile fetcher: all tiles fetched",               test_fetch_tiles_parallel_all_tiles_fetched)
    _run("tile fetcher: failed tile excluded from result",test_fetch_tiles_parallel_failed_tile_excluded)
    _run("tile fetcher: result carries from_cache flag",  test_fetch_tiles_parallel_result_carries_cache_flag)
    _run("tile fetcher: Semaphore(1) no deadlock",        test_fetch_tiles_parallel_respects_semaphore)
    _run("tile fetcher: threads genuinely concurrent",    test_fetch_tiles_parallel_actually_concurrent)
    _run("tile fetcher: semaphore caps peak concurrency", test_fetch_tiles_parallel_semaphore_caps_concurrency)

    # Multi-kind parallel fetcher
    _run("combined fetch: snapshot on main thread, overlaps elevation",
         test_combined_osm_fetch_snapshots_before_background_work)
    _run("combined fetch: no active kinds performs no fetch",
         test_combined_osm_fetch_with_no_active_kinds)
    _run("kind fetcher: all kinds fetched",               test_fetch_all_kinds_fetches_every_kind)
    _run("kind fetcher: failed kind → empty dict",        test_fetch_all_kinds_failed_kind_excluded)
    _run("kind fetcher: kinds genuinely concurrent",      test_fetch_all_kinds_actually_concurrent)
    _run("kind fetcher: semaphore caps concurrency",      test_fetch_all_kinds_semaphore_caps_concurrency)

    # coloring_main API
    _run("coloring_main: prefetched_tiles param exists",  test_coloring_main_has_prefetched_tiles_param)

    # bmesh flood-fill
    _run("split loose: two disconnected triangles → 2",   test_split_loose_two_disconnected_triangles)
    _run("split loose: single connected mesh → 1",        test_split_loose_single_connected_mesh)
    _run("split loose: three islands → 3",                test_split_loose_three_islands)
    _run("split loose: end-to-end object creation",       test_split_loose_produces_correct_objects_in_scene)

    # bmesh ribbon merge
    _run("ribbon merge: two ribbons merged → 8 verts",    test_ribbon_merge_vertex_count)
    _run("ribbon merge: single ribbon fast path",         test_ribbon_merge_single_ribbon_is_unchanged)

    # Live Overpass integration (network required) — skipped unless this
    # file is run directly, or run_all_tests.py was invoked with --overpass.
    if _RUN_LIVE_OVERPASS:
        _run("live overpass: union query accepted by server", test_real_overpass_union_query)
        _run("live overpass: classifier bins Munich elements",test_real_overpass_classifier)
    else:
        print("  SKIP  live overpass tests (pass -- --overpass to run_all_tests.py to enable)")

    # Coastline pipeline — unit tests (no network, no bpy objects)
    _run("coastline stitch: empty input",                         test_stitch_empty_input)
    _run("coastline stitch: already-closed single way",           test_stitch_already_closed_single_way)
    _run("coastline stitch: two abutting fragments merge",        test_stitch_two_fragments_join)
    _run("coastline stitch: reversed fragment merges",            test_stitch_reversed_fragment_joins)
    _run("coastline stitch: three sequential fragments → one",    test_stitch_three_fragments_chain)
    _run("coastline stitch: disjoint chains stay separate",       test_stitch_disjoint_chains_stay_separate)
    _run("coastline stitch: two halves form closed ring",         test_stitch_fragments_form_closed_ring)
    _run("building relation: outer split over ways stitches", test_building_relation_outer_split_across_ways)
    _run("building relation: closed rings kept, open dropped", test_building_relation_closed_and_open_rings)
    _run("building parts: partial coverage keeps the rest",   test_building_parts_partial_coverage_keeps_rest)
    _run("building parts: full coverage leaves no sliver",    test_building_parts_full_coverage_leaves_nothing)
    _run("multi extruder water surface: sinks only water",   test_water_lowered_surface_sinks_only_water)
    _run("multi extruder water surface: flatten + no-op",    test_water_lowered_surface_flattens_and_noop)
    _run("coastline bbox close: returns valid polygon",           test_close_chain_with_bbox_returns_polygon)
    _run("coastline faces: island probes cannot jump onto land", test_ocean_probes_do_not_jump_from_island_across_mainland)
    _run("coastline faces: narrow ocean channels stay water",    test_ocean_probes_preserve_narrow_channels)
    _run("coastline faces: simplification preserves offshore islands",
         test_ocean_simplification_does_not_move_mainland_across_islands)
    _run("coast simplify: automatic default", test_coast_simplify_auto_default)
    _run("coast simplify: midpoint and monotonicity", test_coast_simplify_auto_midpoint_and_monotonicity)
    _run("coast simplify: ceiling and clamping", test_coast_simplify_auto_ceiling_and_clamping)
    _run("coast simplify: explicit ignores smoothing", test_coast_simplify_explicit_ignores_smoothing)
    _run("coast simplify: explicit uncapped and tiny", test_coast_simplify_explicit_uncapped_and_tiny)
    _run("coast simplify: scene settings and defaults", test_ocean_rdp_epsilon_uses_scene_settings)
    _run("coast simplify: preserves independent Taubin smoothing", test_coast_simplify_preserves_taubin_smoothing)
    _run("coastline mesh: no chains → full bbox rect",            test_build_ocean_mesh_no_chains_returns_bbox_rect)
    _run("coastline mesh: open chain → polygon object",           test_build_ocean_mesh_open_chain_produces_polygon)
    _run("fetch_coastline_ways: empty prefetch → []",             test_fetch_coastline_ways_empty_prefetch)
    _run("fetch_coastline_ways: extracts chains correctly",       test_fetch_coastline_ways_extracts_chains)
    _run("fetch_coastline_ways: ignores non-coastline tags",      test_fetch_coastline_ways_ignores_non_coastline_tags)
    _run("fetch_coastline_ways: deduplicates across tiles",       test_fetch_coastline_ways_deduplicates_across_tiles)

    # Live coastline integration (network required, Gävle coast) — same
    # skip rule as the live Overpass tests above.
    if _RUN_LIVE_OVERPASS:
        _run("live coastline: overpass returns ways",                 test_real_coastline_fetch_returns_ways)
        _run("live coastline: stitch + polygon end-to-end",           test_real_coastline_stitch_and_polygon)
    else:
        print("  SKIP  live coastline tests (pass -- --overpass to run_all_tests.py to enable)")

    _assert_all_passed()
