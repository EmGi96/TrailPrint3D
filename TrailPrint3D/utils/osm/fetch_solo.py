import hashlib
import json
import math
import os
import time

import bpy  # type: ignore
from bpy.app.translations import pgettext_iface as _
from bpy.app.translations import pgettext_rpt as _rpt

from ... import constants as const
from ... import progress as _progress
from ..geo import convert_to_blender_coordinates_batch
from .bbox_snap import snap as snap_bbox
from .date_line import near_date_line, request_elements
from .exclusions import filter_excluded
from . import extras as _extras
from .fetch_utils import (
    OVERPASS_URL,
    _overpass_request,
    cache_kind_version,
    failure_reason,
    requested_highway_tags,
    resolve_road_tiers,
)


def fetch_osm_data(
    bbox,
    kind="WATER",
    max_cache_age_hours=720,
    return_cache_status=False,
    settings=None,
):
    """Fetch (or return cached) OSM data for a bbox + kind.

    Parameters
    ----------
    settings : OsmFetchSettings or None
        When supplied (worker-thread path), all bpy.context reads are skipped
        and the pre-read values are used instead.  Must be None only when
        called from the main thread, where bpy.context is valid.
    """
    # print("FETCH OSM:", kind)

    if settings is not None:
        disableCache = settings.disable_cache
        apiRetries = settings.api_retries
        mapsize = settings.mapsize
        water_ponds = settings.water_ponds
        water_small_rivers = settings.water_small_rivers
        water_big_rivers = settings.water_big_rivers
        exclude_alleys = settings.exclude_alleys
    else:
        disableCache = bpy.context.scene.tp3d.disableCache
        apiRetries = bpy.context.scene.tp3d.apiRetries
        mapsize = bpy.context.scene.tp3d.sMapInKm
        _tp3d = bpy.context.scene.tp3d
        water_ponds = bool(_tp3d.show_water and _tp3d.col_wBodiesActive)
        water_small_rivers = bool(_tp3d.show_water and _tp3d.col_wMinorActive)
        water_big_rivers = bool(_tp3d.show_water and _tp3d.col_wMajorActive)
        exclude_alleys = True
    road_tiers = resolve_road_tiers(settings)

    # Small/minor waterways are expensive on large maps -- drop them above
    # SMALL_RIVERS_MAXSIZE. Big (wikidata-tagged) rivers and ponds keep
    # applying up to the regular WATER_MAXSIZE cap.
    water_small_rivers = water_small_rivers and mapsize <= const.SMALL_RIVERS_MAXSIZE

    def get_cache_dir():
        path = const.overpass_cache_dir
        os.makedirs(path, exist_ok=True)
        return path

    def make_cache_key(bbox, kind):
        south, west, north, east = snap_bbox(bbox)
        payload = {
            "bbox": [round(south, 7), round(west, 7), round(north, 7), round(east, 7)],
            "kind": kind,
        }
        if near_date_line(bbox):
            payload["dateLine"] = 1  # tiles cached before date_line.py lack a side
        data = json.dumps(payload, sort_keys=True).encode("utf-8")
        return hashlib.sha256(data).hexdigest()

    cache_dir = get_cache_dir()
    cache_key = make_cache_key(bbox, cache_kind_version(kind))
    if kind == "STREETS":
        cache_key = make_cache_key(
            bbox,
            kind + str(sorted(road_tiers.items())) + str(exclude_alleys),
        )
    if kind == "WATER":
        cache_key = make_cache_key(
            bbox,
            kind + str(water_ponds) + str(water_small_rivers) + str(water_big_rivers),
        )
    cache_path = os.path.join(cache_dir, f"{cache_key}.json")

    # --------------------------------------------------
    # Use cache if fresh
    # --------------------------------------------------
    if os.path.exists(cache_path) and disableCache == 0:
        age_hours = (time.time() - os.path.getmtime(cache_path)) / 3600
        if age_hours < max_cache_age_hours:
            print("Cached Data found")
            with open(cache_path, "r", encoding="utf-8") as f:
                data = filter_excluded(json.load(f))
                return (data, True) if return_cache_status else data

    overpass_url = OVERPASS_URL

    # --------------------------------------------------
    # Build query
    # Each entry is a callable (south, west, north, east, **ctx) -> query string.
    # ctx carries extra context (e.g. mapsize) for kinds that need dynamic filters.
    # To add a new OSM kind, add one entry to this dict.
    # --------------------------------------------------
    def _bbox_header(s, w, n, e):
        return f"[out:json][timeout:60][bbox:{s},{w},{n},{e}]"

    def _simple_query(s, w, n, e, filters):
        """Build a standard area query from a list of tag-filter strings."""
        lines = "\n".join(f"        {f};" for f in filters)
        return f"""
        {_bbox_header(s, w, n, e)};
        (
{lines}
        );
        out body;
        >;
        out skel qt;
        """

    OSM_QUERY_BUILDERS = {
        "WATER": lambda s, w, n, e, ponds=True, small_rivers=True, big_rivers=True, **ctx: (
        _build_water_query(s, w, n, e, ponds, small_rivers, big_rivers)
        ),
        "FOREST": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'way["natural"="wood"]',
                'relation["natural"="wood"]',
                'way["landuse"="forest"]',
                'relation["landuse"="forest"]',
            ],
        ),
        "SCREE": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'nwr["natural"="scree"]',
                'nwr["natural"="stone"]',
                'nwr["natural"="boulder"]',
                'nwr["natural"="rock"]',
                'nwr["natural"="bare_rock"]',
            ],
        ),
        "CITY": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'way["landuse"~"residential|urban|commercial|industrial"]',
                'relation["landuse"~"residential|urban|commercial|industrial"]',
            ],
        ),
        "GREENSPACE": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'way["leisure"="park"]',
                'relation["leisure"="park"]',
                'way["leisure"="garden"]',
                'relation["leisure"="garden"]',
                'way["leisure"="recreation_ground"]',
                'relation["leisure"="recreation_ground"]',
                'way["landuse"="grass"]',
                'relation["landuse"="grass"]',
                'way["natural"="grass"]',
                'relation["natural"="grass"]',
                'way["landuse"="village_green"]',
                'relation["landuse"="village_green"]',
                'way["landuse"~"^(vineyard|orchard)$"]',
                'relation["landuse"~"^(vineyard|orchard)$"]',
            ],
        ),
        "FARMLAND": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'way["landuse"="farmland"]',
                'way["landuse"="farmyard"]',
                'relation["landuse"="farmland"]',
                'relation["landuse"="farmyard"]',
            ],
        ),
        "GLACIER": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'way["natural"="glacier"]',
                'relation["natural"="glacier"]',
            ],
        ),
        "COASTLINE": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'way["natural"="coastline"]',
            ],
        ),
        "BUILDINGS": lambda s, w, n, e, **ctx: _simple_query(
            s,
            w,
            n,
            e,
            [
                'nwr["building"]',
                'nwr["building:part"]',
            ],
        ),
        "STREETS": lambda s, w, n, e, mapsize=0, tier_active=None, exclude_alleys=True, **ctx: (
            _build_streets_query(s, w, n, e, mapsize, tier_active, exclude_alleys)
        ),
    }

    def _build_water_query(s, w, n, e, ponds, small_rivers, big_rivers):
        filters = []
        if ponds:
            filters += [
                'way["natural"="water"]',
                'relation["natural"="water"]',
                'way["water"~"river|lake|stream|canal"]',
                'relation["water"~"river|lake|stream|canal"]',
            ]

        if big_rivers or small_rivers:
            # One combined waterway request for either river toggle.
            filters.append('way["waterway"~"river|canal|stream|ditch|drain"]')

        if not filters:
            # Fallback: return an empty result query
            return f"{_bbox_header(s, w, n, e)};\n(  );\nout body;\n>;\nout skel qt;"

        return _simple_query(s, w, n, e, filters)

    def _build_streets_query(s, w, n, e, mapsize, tier_active, exclude_alleys=True):
        # tier_active is a {tier_id: bool} dict keyed by utils.osm.roads.TIER_TAGS
        # (e.g. "highways", "major", "minor", "residential", "service",
        # "footway", "pedestrian", "cycle_bridle", "track", "path", "raceway"). requested_highway_tags
        # already applies the mapsize-based performance gate (see
        # fetch_utils.allowed_road_tiers) -- dense short-segment tiers are
        # dropped above STREETS_PRIMARY_THRESHOLD, sparse long-segment tiers
        # (including Tracks) survive up to ROADS_MAXSIZE.
        highway_types = sorted(requested_highway_tags(tier_active or {}, mapsize))
        if not highway_types:
            highway_types = ["motorway", "primary"]

        # OSM's own tagging already distinguishes real back-alley/driveway
        # clutter from legitimate roads via the service=* sub-tag -- a single
        # named street is routinely split into many short `way`s at every
        # intersection, so filtering by geometric length would wrongly drop
        # real streets too (see repo memory / the 2026-07 roads rewrite).
        # Pull 'service' out of the combined regex and, when requested, add
        # it back with the noisy sub-types excluded.
        regex_types = [h for h in highway_types if h != "service"]
        filters = []
        if regex_types:
            pattern = "|".join(regex_types)
            filters.append(f'way["highway"~"^({pattern})$"]')
        if "service" in highway_types:
            if exclude_alleys:
                filters.append(
                    'way["highway"="service"]["service"!~"alley|driveway|drive-through"]'
                )
            else:
                filters.append('way["highway"="service"]')
        if not filters:
            filters = ['way["highway"~"^(motorway|primary)$"]']
        print(f"Filter(s): {filters}")
        return _simple_query(s, w, n, e, filters)

    # The "Extras" kinds are plain tag-filter queries (utils/osm/extras.py).
    for _extra_kind in _extras.EXTRA_KIND_NAMES:
        OSM_QUERY_BUILDERS[_extra_kind] = (
            lambda s, w, n, e, _k=_extra_kind, **ctx: _simple_query(
                s, w, n, e, _extras.overpass_filters([_k])
            )
        )

    builder = OSM_QUERY_BUILDERS.get(kind)
    if builder is None:
        raise ValueError(_("Unknown OSM kind: {kind}").format(kind=kind))

    def _build_query(south, west, north, east):
        return builder(
            south,
            west,
            north,
            east,
            mapsize=mapsize,
            tier_active=road_tiers,
            exclude_alleys=exclude_alleys,
            ponds=water_ponds,
            small_rivers=water_small_rivers,
            big_rivers=water_big_rivers,
        )

    # --------------------------------------------------
    # Request with retries
    # --------------------------------------------------
    # Progress callback — only safe on the main thread (ProgressOverlay touches
    # bpy.context.region).  Worker threads pass settings!=None so _log is None.
    if settings is None:

        def _log(msg):
            _ov = _progress.ProgressOverlay.get()
            if _ov.active:
                _ov.update(message=msg)
    else:
        _log = None

    def _request(*part):
        query = _build_query(*part)
        print(
            f"[fetch_osm_data] {kind}: {query.splitlines()[1].strip() if len(query.splitlines()) > 1 else query[:80]}"
        )
        return _overpass_request(
            query,
            overpass_url,
            method="POST",
            # Above the query's own [timeout:60], which doesn't include the wait
            # for a free slot on a busy server.
            timeout=90,
            max_retries=apiRetries,
            log_callback=_log,
        )

    data = request_elements(bbox, _request)
    if data is None:
        reason = failure_reason(_rpt)
        _progress.WarningsOverlay.add_warning(
            _rpt("Failed to fetch {kind} elements from Overpass API: {reason}").format(kind=kind, reason=reason)
            if reason else _rpt("Failed to fetch {kind} elements from Overpass API").format(kind=kind),
            "error",
        )
        return None

    data["elements"] = _extras.split_response(kind, data.get("elements", []))
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f)

    data = filter_excluded(data)
    return (data, False) if return_cache_status else data


def fetch_tier_polylines(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    tier_tags: dict[str, set[str]],
    tier_active: dict[str, bool],
    exclude_alleys: bool,
    alley_service_types: frozenset[str],
    progress_overlay=None,
    prefetched_tiles=None,
) -> dict[str, list] | None:
    """
    Fetch OSM road data over a tiled grid and bucket ways by tier.

    Returns a ``{tier: [polyline, ...]}`` dict on success.
    Returns ``None`` if any tile fetch fails — the caller should treat this as
    a hard error and abort.

    If the requested area is too large (≥ 20 tiles) the function returns an
    empty dict rather than ``None`` so the caller can decide how to handle it
    (warn, sub-tile, etc.) without crashing.
    """
    tp3d = bpy.context.scene.tp3d
    # With Squares on, an area is painted; its outline isn't a street as well.
    squares_on = (
        _extras.kind_active(tp3d, "PLAZA") and tp3d.sMapInKm <= const.PLAZA_MAXSIZE
    )
    lat_step = 2.0
    lon_step = 2.0
    lat_step = min(lat_step, max_lat - min_lat)
    lon_step = min(lon_step, max_lon - min_lon)
    lats = math.ceil((max_lat - min_lat) / lat_step)
    lons = math.ceil((max_lon - min_lon) / lon_step)

    tier_polylines: dict[str, list] = {tier: [] for tier in tier_tags}

    if prefetched_tiles is not None:
        # A prefetch dataset may be tiled differently than this tile's own
        # lat_step/lon_step grid -- e.g. one combined fetch shared across
        # every physical tile of a multi-tile batch (see
        # generation/terrain_gen.py's fetch_combined_osm_data). Iterate
        # whatever was actually fetched instead of an exact-bbox-tuple
        # lookup against our own grid, which would silently miss a road
        # network bigger than one tile. Roads are Shapely-unioned by tier
        # before meshing (_buffer_tiers_to_polygons), so scanning extra
        # cells from a wider prefetch just adds harmless duplicate buffering
        # work, not duplicate geometry.
        _tile_sources = [
            (bbox, tile_result[0] if tile_result else None)
            for bbox, tile_result in prefetched_tiles.items()
        ]
    else:
        if lats * lons >= 20:
            # Area is too large to fetch safely; return empty so the caller can warn.
            print(
                f"[TP3D roads] fetch skipped — tile count {lats * lons} exceeds limit of 20"
            )
            return tier_polylines
        _tile_sources = [
            (
                (
                    min_lat + k * lat_step,
                    min_lon + l * lon_step,
                    min_lat + k * lat_step + lat_step,
                    min_lon + l * lon_step + lon_step,
                ),
                None,
            )
            for k in range(lats)
            for l in range(lons)
        ]

    _maxcntr = len(_tile_sources)
    _any_answered = False
    for _idx, (bbox, data) in enumerate(_tile_sources, start=1):
        _cntr = _idx
        print(f"Roads loop: {_cntr}/{_maxcntr}")
        if progress_overlay and progress_overlay.active:
            progress_overlay.update(
                message=f"Roads: tile {_cntr}/{_maxcntr} — fetching…"
            )

        if prefetched_tiles is None:
            data = fetch_osm_data(bbox, "STREETS")
        if not data or "elements" not in data:
            print("No Road data returned")
            if prefetched_tiles is None:
                return None  # Hard failure — propagate upward.
            # This prefetch cell had nothing -- other cells in a combined
            # multi-tile fetch may still carry roads, so keep going instead
            # of aborting the whole tile's road generation.
            continue

        assert isinstance(data, dict)
        _any_answered = True
        n_roads = len([e for e in data["elements"] if e["type"] == "way"])
        if progress_overlay and progress_overlay.active:
            progress_overlay.update(
                message=f"Roads: tile {_cntr}/{_maxcntr} — bucketing {n_roads} ways…"
            )

        nodes = {
            el["id"]: (el["lat"], el["lon"], 0.0, None)
            for el in data["elements"]
            if el["type"] == "node"
        }
        node_ids = list(nodes.keys())
        coord_cache: dict = {}
        if node_ids:
            xyz = convert_to_blender_coordinates_batch(
                [nodes[nid] for nid in node_ids]
            )
            coord_cache = {nid: (x, y) for nid, (x, y, _z) in zip(node_ids, xyz)}

        for el in data["elements"]:
            if el["type"] != "way":
                continue
            tags = el.get("tags", {}) or {}
            highway = tags.get("highway", "")
            if squares_on and _extras.is_pedestrian_area(tags):
                continue
            if (
                highway == "service"
                and exclude_alleys
                and tags.get("service") in alley_service_types
            ):
                continue
            tier = next(
                (t for t, tagset in tier_tags.items() if highway in tagset),
                None,
            )
            if tier is None or not tier_active[tier]:
                continue
            pts = [
                coord_cache[nid]
                for nid in el.get("nodes", [])
                if nid in coord_cache
            ]
            if len(pts) >= 2:
                tier_polylines[tier].append(pts)

    if _tile_sources and not _any_answered:
        # Every prefetch cell failed -- that's a fetch failure, not an area
        # without roads.
        return None
    return tier_polylines
