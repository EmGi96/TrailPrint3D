"""Prefetch of the elevation tiles and enabled OSM elements for the picker pages (map, puzzle, multi-tile).

Split in two halves so the picker's HTTP server thread never touches bpy:

* plan_prefetch()  -- MAIN THREAD ONLY. Reads scene settings and works out the
  tile bboxes / kinds / OsmFetchSettings snapshot the real generation would
  use, so the fetches below land in the very same disk-cache files.
* run_prefetch()   -- worker thread. Fetches (and disk-caches) the tiles via
  the same _fetch_all_kinds_parallel the generator itself uses, then turns
  them into lightweight, clickable features for the 2D map. The elevation
  tiles download alongside on their own thread (plan_elevation_prefetch).

With ESA WorldCover as the element source, the same two halves fetch the
land-cover crops instead (plan_landcover_prefetch / landcover_features) and
show each land-cover area as one clickable feature.
"""

import math
import threading

from ... import constants as const
from ..min_area import min_area
from . import bbox_snap
from . import extras as _extras

# Feature/point budgets for the picker page -- a dense city can hold tens of
# thousands of buildings/roads; the page draws them on a canvas, but the JSON
# still has to be sane. Features beyond the cap are still generated as usual,
# they just can't be individually toggled.
MAX_FEATURES = 25000
MAX_RING_POINTS = 400
# A land-cover area is one connected region of a kind, so a single ring can
# wind across the whole map -- it gets a bigger budget than an OSM way.
MAX_LANDCOVER_RING_POINTS = 2000

_LINE_KINDS = frozenset({"STREETS", "COASTLINE"})


# --------------------------------------------------------------------------
# Main-thread planning
# --------------------------------------------------------------------------


def tile_bbox(bounds, shape, rotation_deg=0):
    """Return geographic bounds for the shape's full projected data area."""
    south, west = bounds["south"], bounds["west"]
    north, east = bounds["north"], bounds["east"]
    if shape in {"exact", "geojson"}:
        return south, west, north, east

    radius = const.R

    def project(lat, lon):
        lat_radians = math.radians(lat)
        return (
            radius * math.radians(lon),
            radius * math.log(math.tan(math.pi / 4 + lat_radians / 2)),
        )

    x1, y1 = project(south, west)
    x2, y2 = project(north, east)
    center_x, center_y = (x1 + x2) / 2, (y1 + y2) / 2
    width, height = abs(x2 - x1), abs(y2 - y1)
    if shape != "rectangle":
        width = height = max(width, height)

    degrees = 0 if shape == "circle" else float(rotation_deg or 0) % 360
    angle = math.radians(degrees)
    rotated_width = width * abs(math.cos(angle)) + height * abs(math.sin(angle))
    rotated_height = width * abs(math.sin(angle)) + height * abs(math.cos(angle))
    if degrees:
        rotated_width *= 1.002
        rotated_height *= 1.002

    def unproject(x, y):
        return (
            math.degrees(2 * math.atan(math.exp(y / radius)) - math.pi / 2),
            math.degrees(x / radius),
        )

    min_lat, min_lon = unproject(
        center_x - rotated_width / 2, center_y - rotated_height / 2
    )
    max_lat, max_lon = unproject(
        center_x + rotated_width / 2, center_y + rotated_height / 2
    )
    return min_lat, min_lon, max_lat, max_lon


def plan_prefetch(tp3d, payload):
    """MAIN THREAD ONLY. Turn a picker payload ({bounds, type}) into a plan
    dict for run_prefetch(), or {"error": str} if nothing can be prefetched.
    """
    from ...props import any_road_active, get_road_active
    from ..geo import limit_size_km
    from ..ui_state import coloring_elements
    from . import overture as _overture
    from .fetch_utils import OsmFetchSettings
    from .roads import TIER_TAGS

    if tp3d.elementSource == "WORLDCOVER":
        return plan_landcover_prefetch(tp3d, payload)
    if tp3d.elementSource != "OSM":
        return {"error": "Prefetch is not available for this element source."}
    bounds = payload.get("bounds")
    if not bounds:
        return {"error": "Draw an area first."}

    shape = payload.get("type") or "rectangle"
    min_lat, min_lon, max_lat, max_lon = tile_bbox(bounds, shape, tp3d.shapeRotation)
    lat_span, lon_span = max_lat - min_lat, max_lon - min_lon
    if lat_span <= 0 or lon_span <= 0:
        return {"error": "The drawn area is empty."}

    # Same tiling as terrain_gen._rg_start_osm_prefetch / elements.py.
    lat_step = min(2.0, lat_span)
    lon_step = min(2.0, lon_span)
    tile_tasks = [
        (
            min_lat + k * lat_step,
            min_lon + l * lon_step,
            min_lat + k * lat_step + lat_step,
            min_lon + l * lon_step + lon_step,
        )
        for k in range(math.ceil(lat_span / lat_step))
        for l in range(math.ceil(lon_span / lon_step))
    ]

    # See bbox_snap: lets the generator's own (float32-jittered) tile bboxes
    # resolve to these same cache files later.
    bbox_snap.register(tile_tasks)

    map_km = limit_size_km(min_lat, min_lon, max_lat, max_lon)
    # The page's Object Size only reaches the scene at Send time. Several tiles
    # at once (multi-tile) are fetched in full detail, see prepare_combined_osm_fetch.
    try:
        obj_size = 0.0 if payload.get("elevationBoxes") else float(payload["objSize"])
    except (KeyError, TypeError, ValueError):
        obj_size = float(tp3d.objSize)
    fetch_settings = OsmFetchSettings(
        disable_cache=tp3d.disableCache,
        api_retries=tp3d.apiRetries,
        mapsize=map_km,
        road_tiers={tier: get_road_active(tp3d, tier) for tier in TIER_TAGS},
        water_ponds=bool(tp3d.show_water and tp3d.col_wBodiesActive),
        water_small_rivers=bool(tp3d.show_water and tp3d.col_wMinorActive),
        water_big_rivers=bool(tp3d.show_water and tp3d.col_wMajorActive),
        exclude_alleys=True,
        **_overture.options(tp3d, map_km, obj_size),
    )

    kinds = []
    skipped = {}

    def consider(kind, enabled, max_size):
        if not enabled:
            return
        if map_km > max_size:
            skipped[kind] = "area too large"
        else:
            kinds.append(kind)

    for key, flag_attr, max_size, _, _ in coloring_elements():
        enabled = flag_attr(tp3d) if callable(flag_attr) else getattr(tp3d, flag_attr) == 1
        if key == "water":
            enabled = enabled and tp3d.show_water
        consider(key.upper(), enabled, max_size)
    consider("BUILDINGS", tp3d.el_bActive == 1, const.BUILDINGS_MAXSIZE)
    consider("STREETS", any_road_active(tp3d), const.ROADS_MAXSIZE)
    consider(
        "COASTLINE",
        tp3d.show_water and tp3d.el_oActive == 1,
        const.COASTLINE_MAXSIZE,
    )

    if not kinds:
        return {
            "error": "The area is too big to generate these elements"
            if skipped else "No elements are enabled.",
            "skipped": skipped,
        }

    return {
        "kind_tasks": [(kind, tile_tasks) for kind in kinds],
        "settings": fetch_settings,
        "skipped": skipped,
        "bbox": [min_lat, min_lon, max_lat, max_lon],
        "tiles": len(tile_tasks),
    }


def _mercator_size_km(min_lat, min_lon, max_lat, max_lon):
    """(width, height) of a bbox in the unscaled Mercator km the generator's
    convert_to_blender_coordinates works in before scaleHor."""

    def y(lat):
        return const.R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))

    return const.R * math.radians(max_lon - min_lon), y(max_lat) - y(min_lat)


def plan_landcover_prefetch(tp3d, payload):
    """MAIN THREAD ONLY. plan_prefetch() for the ESA WorldCover element
    source: the box(es) whose land-cover crops a generation will fetch -- one
    per separately built tile ("elevationBoxes", multi-tile), else the drawn
    area -- plus what the preview needs to despeckle like the generation."""
    from ..satellite import active_landcover_kinds
    from ..ui_state import any_landcover_active

    bounds = payload.get("bounds")
    if not bounds:
        return {"error": "Draw an area first."}
    if not any_landcover_active(tp3d):
        return {"error": "No elements are enabled.", "skipped": {}}

    shape = payload.get("type") or "rectangle"
    try:
        obj_size = float(payload["objSize"])
    except (KeyError, TypeError, ValueError):
        obj_size = float(tp3d.objSize)

    boxes = []
    for box in payload.get("elevationBoxes") or [bounds]:
        min_lat, min_lon, max_lat, max_lon = tile_bbox(box, shape, tp3d.shapeRotation)
        if max_lat <= min_lat or max_lon <= min_lon:
            continue
        # Map units the despeckle threshold is in: the tile's long side is
        # objSize mm -- the same fit calculate_scale makes for an area map.
        drawn_w, drawn_h = _mercator_size_km(
            box["south"], box["west"], box["north"], box["east"]
        )
        scale = obj_size / max(drawn_w, drawn_h, 1e-9)
        tile_w, tile_h = _mercator_size_km(min_lat, min_lon, max_lat, max_lon)
        boxes.append(
            {
                "bbox": (min_lat, min_lon, max_lat, max_lon),
                "map_units": (tile_w * scale, tile_h * scale),
            }
        )
    if not boxes:
        return {"error": "The drawn area is empty."}

    # See bbox_snap: the land-cover crop cache is keyed on the exact bbox too.
    bbox_snap.register([b["bbox"] for b in boxes])

    return {
        "landcover": {
            "boxes": boxes,
            "kinds": active_landcover_kinds(tp3d),
            "min_feature_area": min_area(tp3d, "el_wcMinFeatureArea"),
            "min_island_area": float(tp3d.el_oMinIslandArea),
            "disable_cache": bool(tp3d.disableCache),
        },
        "skipped": {},
        "bbox": [
            min(b["bbox"][0] for b in boxes),
            min(b["bbox"][1] for b in boxes),
            max(b["bbox"][2] for b in boxes),
            max(b["bbox"][3] for b in boxes),
        ],
        "tiles": len(boxes),
    }


def plan_elevation_prefetch(tp3d, payload):
    """MAIN THREAD ONLY. The {"api", "tiles"} a generation of this area will
    need, or None if there's nothing to download ahead of time: the API
    isn't tile-based, or Disable Cache makes the generation download them
    again anyway.

    The page sends its Resolution slider, which only reaches the scene at
    Send time, and -- when one Send builds several separately fetched tiles
    (multi-tile) -- each tile's box as "elevationBoxes", since the zoom
    depends on the width of the tile, not of the whole area.
    """
    from ..elevation import PREFETCHABLE_ELEVATION_APIS, terrain_tiles_for_bounds

    bounds = payload.get("bounds")
    if tp3d.api not in PREFETCHABLE_ELEVATION_APIS or tp3d.disableCache or not bounds:
        return None
    try:
        resolution = max(1, min(10, int(payload["resolution"])))
    except (KeyError, TypeError, ValueError):
        resolution = tp3d.num_subdivisions

    shape = payload.get("type") or "rectangle"
    tiles = []
    for box in payload.get("elevationBoxes") or [bounds]:
        min_lat, min_lon, max_lat, max_lon = tile_bbox(box, shape, tp3d.shapeRotation)
        if max_lat > min_lat and max_lon > min_lon:
            tiles += terrain_tiles_for_bounds((min_lat, max_lat, min_lon, max_lon), resolution)
    tiles = list(dict.fromkeys(tiles))
    return {"api": tp3d.api, "tiles": tiles} if tiles else None


# --------------------------------------------------------------------------
# Worker thread
# --------------------------------------------------------------------------


def start_prefetch_job(tp3d, request, job):
    """MAIN THREAD ONLY. Plan a picker "Prefetch" click (it reads scene
    settings), then run the fetch on a worker thread so the viewport stays
    responsive. Shared by every picker operator that serves a page with the
    Prefetch button; *job* is picker_server.prefetch_job().
    """
    # The page reopening with a prefetch showing asks for "cacheOnly": show
    # what is still in the disk cache, download nothing (no elevation either).
    cache_only = bool(request.get('cacheOnly'))
    elevation = None if cache_only else plan_elevation_prefetch(tp3d, request)
    plan = plan_prefetch(tp3d, request)
    if 'error' in plan:
        # No elements to fetch doesn't stop the elevation from being useful.
        if elevation:
            _start_elevation_thread(elevation, [0])
        job.update(status='error', message=plan['error'], result=None)
        return
    plan['elevation'] = elevation
    plan['cache_only'] = cache_only
    if cache_only and 'landcover' in plan:
        plan['landcover']['cache_only'] = True
    job.update(
        status='running',
        message='Loading cached elements…' if cache_only else 'Fetching elements…',
        result=None,
    )
    threading.Thread(
        target=run_prefetch, args=(plan, job),
        daemon=True, name='tp3d-prefetch',
    ).start()


def _start_elevation_thread(elevation, progress):
    """Download a plan_elevation_prefetch plan; progress[0] counts the tiles."""
    from ..elevation import prefetch_elevation_tiles

    def report(done):
        progress[0] = done

    thread = threading.Thread(
        target=prefetch_elevation_tiles,
        args=(elevation["api"], elevation["tiles"], report),
        daemon=True,
        name="tp3d-prefetch-elevation",
    )
    thread.start()
    return thread


def run_prefetch(plan, job):
    """Fetch every planned kind (through the shared disk cache) and store the
    clickable features in *job* ({"status", "message", "result"}) -- see
    picker_server.set_prefetch_job for the reader side. Only reports "done"
    once plan["elevation"]'s tiles have finished too, so a done prefetch
    means a generation won't need the network for them."""
    from ..terrain import _fetch_all_kinds_parallel

    def report(message):
        job.update(message=message)

    try:
        job.update(status="running", message="Fetching elements…")
        elevation = plan.get("elevation")
        elevation_progress = [0]
        elevation_thread = (
            _start_elevation_thread(elevation, elevation_progress) if elevation else None
        )
        partial = False
        if "landcover" in plan:
            features, truncated = landcover_features(plan["landcover"], report)
            failed = []
            if features is None and plan.get("cache_only"):
                _cache_only_empty(job, plan)
                return
            if features is None:
                while elevation_thread and elevation_thread.is_alive():
                    elevation_thread.join(0.25)
                job.update(
                    status="error",
                    message="ESA WorldCover is unreachable or has no data for this "
                            "area — no land cover could be fetched.",
                )
                return
        else:
            kind_tasks = plan["kind_tasks"]
            if plan.get("cache_only"):
                # Only (kind, tile)s with a fresh cache file: the fetch below
                # then reads them all from disk and never asks Overpass.
                from .fetch_group import is_cached

                kind_tasks = [
                    (kind, cached)
                    for kind, tiles in kind_tasks
                    if (cached := [t for t in tiles if is_cached(t, kind, plan["settings"])])
                ]
                partial = sum(len(t) for _k, t in kind_tasks) < sum(
                    len(t) for _k, t in plan["kind_tasks"]
                )
                if not kind_tasks:
                    _cache_only_empty(job, plan)
                    return
            # Semaphore(1): one live Overpass request at a time, like the generator.
            fetched = _fetch_all_kinds_parallel(
                kind_tasks, threading.Semaphore(1), settings=plan["settings"],
                progress_callback=report,
            )
            # A kind with no tiles at all is one whose Overpass request failed
            # (a successful but empty answer still stores {"elements": []}).
            failed = [kind for kind, tiles in fetched.items() if not tiles]
            if failed and len(failed) == len(fetched):
                while elevation_thread and elevation_thread.is_alive():
                    elevation_thread.join(0.25)
                job.update(
                    status="error",
                    message="Overpass API is busy or unreachable — no elements could be "
                            "fetched. Try again in a minute.",
                )
                return
            job.update(message="Building preview…")
            features, truncated = features_from_tiles(fetched, progress_callback=report)
        while elevation_thread and elevation_thread.is_alive():
            job.update(
                message=f"Fetching elevation {elevation_progress[0]}/{len(elevation['tiles'])}…"
            )
            elevation_thread.join(0.25)
        counts = {}
        for feature in features:
            counts[feature["kind"]] = counts.get(feature["kind"], 0) + 1
        job.update(
            status="done",
            message=f"{len(features)} elements",
            result={
                "features": features,
                "counts": counts,
                "skipped": plan["skipped"],
                "failed": failed,
                "truncated": truncated,
                "bbox": plan["bbox"],
                # Restored from the cache only, and some of the area wasn't
                # cached -- the Prefetch button fetches the rest.
                "cacheOnly": bool(plan.get("cache_only")),
                "partial": partial,
            },
        )
    except Exception as exc:  # noqa: BLE001 - reported to the page, must not kill the thread silently
        import traceback

        traceback.print_exc()
        job.update(status="error", message=f"Prefetch failed: {exc}")


def _cache_only_empty(job, plan):
    """A cache-only prefetch found nothing cached: done, quietly empty."""
    job.update(
        status="done",
        message="Nothing cached",
        result={
            "features": [], "counts": {}, "skipped": plan["skipped"], "failed": [],
            "truncated": False, "bbox": plan["bbox"], "cacheOnly": True, "partial": True,
        },
    )


def landcover_features(lc_plan, progress_callback):
    """Fetch (through the satellite crop cache) and vectorize the ESA
    WorldCover land cover of every box of a plan_landcover_prefetch plan.

    Returns (features, truncated) in features_from_tiles()' format -- each
    feature one land-cover area, its id a satellite.landcover_area_id() --
    or (None, False) if no box could be fetched at all.
    """
    from ..satellite import (
        SatelliteFetchError,
        get_cached_landcover_image,
        landcover_preview_areas,
        min_feature_area_to_px,
        stitch_landcover_pixels,
    )

    boxes = lc_plan["boxes"]
    features = {}
    truncated = False
    fetched_any = False
    for index, box in enumerate(boxes):
        label = f" {index + 1}/{len(boxes)}" if len(boxes) > 1 else ""
        min_lat, min_lon, max_lat, max_lon = box["bbox"]

        def report(frac, label=label):
            progress_callback(f"Fetching land cover{label}… {round(frac * 100)}%")

        report(0.0)
        try:
            tiled = get_cached_landcover_image(
                min_lat, max_lat, min_lon, max_lon,
                disable_cache=lc_plan["disable_cache"],
                progress_cb=report,
                cache_only=lc_plan.get("cache_only", False),
            )
        except (SatelliteFetchError, OSError) as e:
            print(f"WorldCover preview: {e}")
            continue
        progress_callback(f"Building preview{label}…")
        pixels = stitch_landcover_pixels(tiled)
        if pixels is None:
            continue
        fetched_any = True
        img_h, img_w = pixels.shape[:2]
        min_area_px = min_feature_area_to_px(
            lc_plan["min_feature_area"], *box["map_units"], img_w, img_h
        )
        min_island_px = min_feature_area_to_px(
            lc_plan.get("min_island_area", 0.0), *box["map_units"], img_w, img_h
        )
        areas = landcover_preview_areas(
            pixels, min_lat, max_lat, min_lon, max_lon, lc_plan["kinds"], min_area_px,
            min_island_px,
        )
        tolerance = max(max_lat - min_lat, max_lon - min_lon) / 4000.0
        for area_id, kind, polygon in areas:
            feature = features.get(area_id)
            if feature is None:
                if len(features) >= MAX_FEATURES:
                    truncated = True
                    continue
                feature = features[area_id] = {
                    "id": area_id, "kind": kind.upper(), "line": False,
                    "name": "", "sub": "", "rings": [],
                }
            for ring in [polygon.exterior, *polygon.interiors]:
                cleaned = _clean_ring(
                    [(lat, lon) for lon, lat in ring.coords], tolerance, True,
                    max_points=MAX_LANDCOVER_RING_POINTS,
                )
                if cleaned:
                    feature["rings"].append(cleaned)
    if not fetched_any:
        return None, False
    return [f for f in features.values() if f["rings"]], truncated


def _simplify(points, tolerance):
    """Iterative Ramer-Douglas-Peucker on [lat, lon] points."""
    n = len(points)
    if n <= 2:
        return points
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        lo, hi = stack.pop()
        ax, ay = points[lo]
        bx, by = points[hi]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        far_i, far_d = -1, 0.0
        for i in range(lo + 1, hi):
            px, py = points[i]
            if length == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dy * (px - ax) - dx * (py - ay)) / length
            if d > far_d:
                far_i, far_d = i, d
        if far_i != -1 and far_d > tolerance:
            keep[far_i] = True
            stack.append((lo, far_i))
            stack.append((far_i, hi))
    return [p for p, k in zip(points, keep) if k]


def _clean_ring(coords, tolerance, closed, max_points=MAX_RING_POINTS):
    """(lat, lon, ele) triples -> simplified [[lat, lon], ...] at ~1 m precision.

    A ring still over *max_points* after the simplify is simplified again
    with a doubled tolerance until it fits -- never thinned by taking every
    n-th point, which drops corners and makes the ring cut across them.
    """
    pts = []
    for lat, lon, *_ in coords:
        p = [round(lat, 5), round(lon, 5)]
        if not pts or p != pts[-1]:
            pts.append(p)
    if closed and len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) > 8:
        pts = _simplify(pts, tolerance)
    while len(pts) > max_points:
        tolerance *= 2
        pts = _simplify(pts, tolerance)
    return pts if len(pts) >= (3 if closed else 2) else None


def features_from_tiles(fetched, progress_callback=None):
    """{kind: {bbox: (data, from_cache)}} -> ([feature, ...], truncated).

    *progress_callback*, if given, gets a short status message as each kind
    is processed.

    A feature is {"id": "way/1", "kind", "line": bool, "name", "sub", "rings":
    [[[lat, lon], ...], ...]}. Relations carry every outer AND inner ring in
    one feature (the page fills them even-odd, so holes show), which makes one
    click toggle the whole OSM relation -- the same unit the generator drops.

    Road ways also carry "links": [ids of the other same-tier roads touching
    the way's start node, ids touching its end node] -- what the page's
    Alt+click uses to follow a road along until the next junction -- and
    "headings": [compass bearing (0-360, 0=north) the way points at its start
    node, same at its end node], both facing OUTWARD from that node into the
    way. At a junction (more than one same-tier road on that end), the page
    uses these to keep following onto whichever of them continues roughly
    straight ahead instead of stopping outright.
    """
    from .gen import extract_multipolygon_bodies
    from .roads import TIER_TAGS

    # raw highway=* value -> road tier id ("primary" -> "major"), for the legend.
    highway_tier = {tag: tier for tier, tags in TIER_TAGS.items() for tag in tags}

    # Road connectivity for the picker's Alt+click "follow the road" -- built
    # from the full node lists (not the simplified geometry, which can drop a
    # junction node): which OSM ways touch each node, each way's tier, and
    # each node's own coordinate (for road_links' heading calculation below).
    node_ways: dict = {}
    node_coords: dict = {}
    way_tier: dict = {}
    for tile_data, _from_cache in fetched.get("STREETS", {}).values():
        for el in tile_data.get("elements", ()):
            if el.get("type") == "node":
                node_coords[el["id"]] = (el.get("lat"), el.get("lon"))
                continue
            if el.get("type") != "way":
                continue
            tier = highway_tier.get((el.get("tags") or {}).get("highway"))
            if not tier:
                continue
            key = f"way/{el['id']}"
            way_tier[key] = tier
            for node_id in el.get("nodes", ()):
                bucket = node_ways.setdefault(node_id, [])
                if key not in bucket:
                    bucket.append(key)

    def node_heading(from_id, to_id):
        """Compass bearing (0-360) from one node to another, or None if either's
        coordinate wasn't in the fetched data (e.g. right at a tile edge)."""
        a, b = node_coords.get(from_id), node_coords.get(to_id)
        if not a or not b or a[0] is None or b[0] is None:
            return None
        phi1, phi2 = math.radians(a[0]), math.radians(b[0])
        dlon = math.radians(b[1] - a[1])
        x = math.sin(dlon) * math.cos(phi2)
        y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
        return (math.degrees(math.atan2(x, y)) + 360) % 360

    def road_links(key, way):
        """([ids at the start node, ids at the end node] of OTHER ways of the
        same tier, [heading at the start node, heading at the end node])."""
        node_ids = way.get("nodes") or ()
        if len(node_ids) < 2:
            return [[], []], [None, None]
        tier = way_tier.get(key)
        links = [
            [k for k in node_ways.get(n, ()) if k != key and way_tier.get(k) == tier]
            for n in (node_ids[0], node_ids[-1])
        ]
        headings = [
            node_heading(node_ids[0], node_ids[1]),
            node_heading(node_ids[-1], node_ids[-2]),
        ]
        return links, headings

    features = []
    seen = set()
    truncated = False

    # Buildings last: a city easily has more of them than MAX_FEATURES, and
    # taking them first would leave no budget for roads, water, etc.
    for kind, tiles in sorted(fetched.items(), key=lambda item: item[0] == "BUILDINGS"):
        if progress_callback is not None:
            progress_callback(f"Building preview: {kind.title()}…")
        for bbox, (data, _from_cache) in tiles.items():
            elements = data.get("elements", ())
            nodes = {e["id"]: e for e in elements if e.get("type") == "node"}
            ways = {e["id"]: e for e in elements if e.get("type") == "way"}
            member_way_ids = {
                m["ref"]
                for e in elements
                if e.get("type") == "relation"
                for m in e.get("members", ())
                if m.get("type") == "way"
            }
            span = max(bbox[2] - bbox[0], bbox[3] - bbox[1])
            tolerance = span / 4000.0

            for el in elements:
                el_type = el.get("type")
                if el_type not in ("way", "relation"):
                    continue
                key = f"{el_type}/{el['id']}"
                if key in seen:
                    continue
                tags = el.get("tags") or {}
                if el_type == "way" and not tags and el["id"] in member_way_ids:
                    continue  # skeleton way, drawn as part of its relation
                if kind == "STREETS" and "PLAZA" in fetched and _extras.is_pedestrian_area(tags):
                    continue  # drawn as a square
                if len(features) >= MAX_FEATURES:
                    truncated = True
                    continue

                if el_type == "relation":
                    members = [
                        ways[m["ref"]]
                        for m in el.get("members", ())
                        if m.get("type") == "way" and m["ref"] in ways
                    ]
                    outer, inner = extract_multipolygon_bodies([el] + members, nodes)
                    rings = [
                        _clean_ring(r, tolerance, True) for r in list(outer) + list(inner)
                    ]
                    is_line = False
                else:
                    coords = [
                        (nodes[n]["lat"], nodes[n]["lon"])
                        for n in el.get("nodes", ())
                        if n in nodes
                    ]
                    closed = len(coords) > 3 and coords[0] == coords[-1]
                    is_line = (
                        kind in _LINE_KINDS
                        or ("waterway" in tags and tags.get("natural") != "water")
                        or _extras.is_line_way(kind, tags, closed)
                    )
                    if not is_line and not closed:
                        continue
                    rings = [_clean_ring(coords, tolerance, not is_line)]

                rings = [r for r in rings if r]
                if not rings:
                    continue
                seen.add(key)
                feature = {
                    "id": key,
                    # The preview always shows a slope's difficulty, whatever
                    # Color by Difficulty is set to.
                    "kind": _extras.slope_kind(tags) if kind == "SKISLOPE" else kind,
                    "line": is_line,
                    "name": tags.get("name", ""),
                    "sub": highway_tier.get(tags.get("highway"), "") if kind == "STREETS" else "",
                    "rings": rings,
                }
                if kind == "STREETS" and el_type == "way":
                    feature["links"], feature["headings"] = road_links(key, el)
                features.append(feature)
    return features, truncated
