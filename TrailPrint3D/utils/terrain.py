import collections as _collections
import math
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import bmesh  # type: ignore
import bpy  # type: ignore
from bpy.app.translations import pgettext_iface as _
from bpy.app.translations import pgettext_rpt as _rpt
from mathutils import Matrix, Vector  # type: ignore
from shapely import clip_by_rect
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box

from .. import progress as _progress
from . import drawn as _drawn
from . import min_area as _min_area
from . import own_modes
from .dataclasses import GenerationContext
from .geometry2d import polygonize, union_all
from .osm import extras as _extras

# Squares closer together than this (mm) are joined.
_SQUARE_GAP = 0.6

_COLORING_EMPTY = object()
_COLORING_PAINTED = object()
_COLORING_FILTERED = object()
# Returned by coloring_main() when elementMode == CREATE_TEXTURE.
# Carries the Shapely polygon so callers can rasterize it without building Blender geometry.
_ColoringTextureResult = _collections.namedtuple(
    "_ColoringTextureResult", ["kind", "polygon"]
)


def _edt_1d_with_index(f, np):
    """Exact squared Euclidean distance transform of a 1-D cost array
    (0 at source positions, a large sentinel elsewhere). Returns
    (squared_distance, source_index), both length len(f).

    Felzenszwalt & Huttenlocher lower-envelope-of-parabolas algorithm --
    the standard exact O(n) 1-D EDT, applied twice (once per axis) by
    _nearest_fill to build a full 2-D exact transform.
    """
    n = len(f)
    d = np.empty(n)
    src = np.empty(n, dtype=np.intp)
    v = np.empty(n, dtype=np.intp)
    z = np.empty(n + 1)
    k = 0
    v[0] = 0
    z[0] = -np.inf
    z[1] = np.inf
    for q in range(1, n):
        while True:
            vk = v[k]
            s = ((f[q] + q * q) - (f[vk] + vk * vk)) / (2 * q - 2 * vk)
            if s <= z[k]:
                k -= 1
            else:
                break
        k += 1
        v[k] = q
        z[k] = s
        z[k + 1] = np.inf
    k = 0
    for q in range(n):
        while z[k + 1] < q:
            k += 1
        vk = v[k]
        d[q] = (q - vk) ** 2 + f[vk]
        src[q] = vk
    return d, src


def _nearest_fill(grid, filled):
    """Fill grid cells where filled==False with the value of the nearest
    filled cell, via an exact separable 2-D Euclidean distance transform.

    Pass 1 runs _edt_1d_with_index down every column (nearest filled row
    within that column); pass 2 runs it across every row using pass 1's
    squared distances as the new cost function (nearest column, combining
    the vertical distance already found). The source row from pass 1 is
    then looked up at the source column pass 2 landed on to reconstruct
    the true nearest (row, col) for every cell.
    """
    import numpy as np  # type: ignore

    res = grid.shape[0]
    BIG = 1e18
    cost = np.where(filled, 0.0, BIG)

    d_col = np.empty((res, res))
    src_row = np.empty((res, res), dtype=np.intp)
    for c in range(res):
        d, src = _edt_1d_with_index(cost[:, c], np)
        d_col[:, c] = d
        src_row[:, c] = src

    src_col = np.empty((res, res), dtype=np.intp)
    for r in range(res):
        _, src = _edt_1d_with_index(d_col[r, :], np)
        src_col[r, :] = src

    rows_idx = np.arange(res)[:, None]
    final_src_row = src_row[rows_idx, src_col]
    return grid[final_src_row, src_col]


def smooth_terrain_top_z(x, y, z, iterations=2):
    """Smooth per-vertex terrain heights: rasterize -> nearest-fill ->
    box-blur -> resample, pure numpy (no external dependencies).

    The map mesh's top surface isn't a regular grid for every shape (hexagon,
    circle, etc. are fan/remesh topology, not rows/columns), so the scattered
    (x, y, z) vertex data is rasterized onto a small regular grid first, gaps
    outside the shape's footprint (but inside its bounding box) are filled
    from the nearest real value (_nearest_fill), the grid is box-blurred
    (each pass averages the 8 edge-clamped neighbours of every cell), and
    the smoothed grid is resampled back to each vertex's exact fractional
    grid position via bilinear interpolation.

    x, y, z    : 1-D numpy arrays of equal length, one entry per mesh vertex.
    iterations : number of box-blur passes -- higher smooths more aggressively.
    Returns a new Z array, same shape/order as z.
    """
    import numpy as np  # type: ignore

    n = len(z)
    # 0 passes = unchanged -- the rasterize/resample round trip alone would
    # still nudge every vertex.
    if n < 4 or iterations <= 0:
        return z

    x_min, x_max = x.min(), x.max()
    y_min, y_max = y.min(), y.max()
    if x_max <= x_min or y_max <= y_min:
        return z

    res = int(np.clip(round(math.sqrt(n)), 16, 256))

    col = (x - x_min) / (x_max - x_min) * (res - 1)
    row = (y - y_min) / (y_max - y_min) * (res - 1)
    col_i = np.clip(col.round().astype(np.intp), 0, res - 1)
    row_i = np.clip(row.round().astype(np.intp), 0, res - 1)

    # Rasterize: average every vertex Z that lands in each grid cell.
    sums = np.zeros((res, res), dtype=np.float64)
    counts = np.zeros((res, res), dtype=np.float64)
    np.add.at(sums, (row_i, col_i), z)
    np.add.at(counts, (row_i, col_i), 1.0)
    filled = counts > 0
    grid = np.zeros((res, res), dtype=np.float64)
    grid[filled] = sums[filled] / counts[filled]

    if not filled.all():
        grid = _nearest_fill(grid, filled)

    # Box-blur via edge-padded shifts: pad the grid by 1 cell (replicating
    # the border) so every cell's 8 neighbours are defined, then average
    # the 9 shifted copies of the grid.
    for _each in range(iterations):
        padded = np.pad(grid, 1, mode="edge")
        acc = np.zeros_like(grid)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                acc += padded[1 + dy : 1 + dy + res, 1 + dx : 1 + dx + res]
        grid = acc / 9.0

    # Resample back to each vertex's fractional grid position via bilinear
    # interpolation.
    row_c = np.clip(row, 0, res - 1)
    col_c = np.clip(col, 0, res - 1)
    r0 = np.floor(row_c).astype(np.intp)
    c0 = np.floor(col_c).astype(np.intp)
    r1 = np.clip(r0 + 1, 0, res - 1)
    c1 = np.clip(c0 + 1, 0, res - 1)
    fr = row_c - r0
    fc = col_c - c0
    top = grid[r0, c0] * (1 - fc) + grid[r0, c1] * fc
    bot = grid[r1, c0] * (1 - fc) + grid[r1, c1] * fc
    return top * (1 - fr) + bot * fr


# Material name override for kinds whose material name differs from the kind string.
KIND_MATERIAL_OVERRIDE = {
    "SCREE": "MOUNTAIN",
}


def _fetch_tiles_parallel(tasks, kind, semaphore, settings=None, max_workers=4):
    """Fetch a list of OSM tiles concurrently, honouring Overpass rate limits.

    Parameters
    ----------
    tasks      : list of (south, west, north, east) bbox tuples
    kind       : OSM feature kind string ('WATER', 'FOREST', …)
    semaphore  : threading.Semaphore — limits concurrent live requests to the
                 Overpass API (callers typically use Semaphore(1))
    settings   : OsmFetchSettings snapshot read on the main thread before this
                 function is called.  Passed through to fetch_osm_data so that
                 worker threads never touch bpy.context.
    max_workers: thread-pool size (default 4)

    Returns
    -------
    dict mapping bbox tuple -> (data_dict, from_cache_bool)
    Only tiles that fetched successfully are present in the result.

    NOTE: bpy.* calls are forbidden inside this function — it runs on worker
    threads.  All mesh-building still happens on the main thread in
    coloring_main().
    """
    from .osm.fetch_solo import fetch_osm_data  # deferred to avoid circular import

    results = {}
    lock = threading.Lock()

    def _fetch_one(bbox):
        with semaphore:
            try:
                result = fetch_osm_data(
                    bbox, kind, return_cache_status=True, settings=settings
                )
            except (OSError, ValueError, KeyError) as e:
                print(f"[_fetch_tiles_parallel] tile {bbox} failed: {e}")
                return
        if result:
            resp, from_cache = result
            if resp:
                with lock:
                    results[bbox] = (resp, from_cache)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_one, bbox): bbox for bbox in tasks}
        for fut in as_completed(futures):
            exc = fut.exception()
            if exc:
                print(f"[_fetch_tiles_parallel] worker exception: {exc}")

    return results


def _fetch_all_kinds_parallel(
    kind_task_pairs, semaphore, settings=None, max_workers=4, progress_callback=None
):
    """Fetch all active OSM kinds — all tiles in one parallel batch.

    Each unique tile bbox is fetched with a **single** Overpass union request
    that covers every active kind for that tile.  This replaces the previous
    N-kinds × T-tiles individual request strategy and drastically reduces the
    number of concurrent Overpass connections, avoiding rate-limit errors.

    The shared *semaphore* still caps the number of live Overpass requests
    (callers use Semaphore(1)); because each tile now maps to exactly one
    request, the semaphore is acquired only during the actual network call.

    Parameters
    ----------
    kind_task_pairs : list of (kind_str, tasks_list) — one entry per active kind
    semaphore       : threading.Semaphore shared across all tile workers
    settings        : OsmFetchSettings snapshot read on the main thread.  Passed
                      through so worker threads never touch bpy.context.
    max_workers     : thread-pool size (default 4; one request per tile now)
    progress_callback : optional callable(str), forwarded to fetch_osm_combined
                      for user-facing status messages (called from workers).

    Returns
    -------
    dict[kind_str -> dict[bbox -> (data_dict, from_cache_bool)]]
    Kinds with no successful tiles are present as empty dicts.
    """
    from .osm.exclusions import filter_excluded
    from .osm.fetch_group import fetch_osm_combined  # deferred to avoid circular import

    # Regroup: (kind, [bboxes]) → {bbox: [kinds]} → {bbox: [kinds]}
    tile_kinds: dict = {}
    for kind, bboxes in kind_task_pairs:
        for bbox in bboxes:
            tile_kinds.setdefault(bbox, []).append(kind)

    results = {kind: {} for kind, _ in kind_task_pairs}
    lock = threading.Lock()

    total_tiles = len(tile_kinds)
    tile_counter = [0]  # mutable cell shared across worker threads, guarded by `lock`
    # Only passed when set, so mocks of fetch_osm_combined without it still work.
    extra_kwargs = (
        {"progress_callback": progress_callback} if progress_callback is not None else {}
    )

    def _fetch_tile(bbox, kinds):
        with lock:
            tile_counter[0] += 1
            tile_progress = (tile_counter[0], total_tiles)
        # Acquire the shared semaphore before the network call (mirrors the
        # original _fetch_one pattern so the semaphore correctly caps the
        # number of concurrent live Overpass requests).
        if semaphore is not None:
            semaphore.acquire()
        try:
            tile_result = fetch_osm_combined(
                bbox, kinds, settings=settings, tile_progress=tile_progress,
                **extra_kwargs,
            )
        except (OSError, ValueError, KeyError) as e:
            print(f"[_fetch_all_kinds_parallel] tile {bbox} failed: {e}")
            return
        finally:
            if semaphore is not None:
                semaphore.release()
        with lock:
            for kind, (data, from_cache) in tile_result.items():
                if data:
                    # Drops any elements the user switched off in the map
                    # generator's prefetch preview (no-op otherwise).
                    results[kind][bbox] = (filter_excluded(data), from_cache)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(_fetch_tile, bbox, kinds): bbox
            for bbox, kinds in tile_kinds.items()
        }
        for fut in as_completed(futures):
            exc = fut.exception()
            if exc:
                print(f"[_fetch_all_kinds_parallel] worker exception: {exc}")

    return results


_OLD_AREA_ATTRS = {
    "WATER": "col_wArea",
    "FOREST": "col_fArea",
    "SCREE": "col_scrArea",
    "CITY": "col_cArea",
    "GREENSPACE": "col_grArea",
    "FARMLAND": "col_faArea",
    "GLACIER": "col_glArea",
}


def _is_river_area(tags):
    """A river, stream or canal mapped as an area."""
    tags = tags or {}
    return tags.get("waterway") == "riverbank" or tags.get("water") in (
        "river", "stream", "canal", "rapids", "oxbow", "ditch", "drain",
    )


def coloring_main(
    gen: GenerationContext,
    kind="WATER",
    prefetched_tiles=None,
    cutter_out=None,
    prebuilt_geom=None,
    min_area=None,
    lines_out=None,
    region_out=None,
    planned=False,
):
    """Build one coloring element (*kind*) from OSM data and paint it onto,
    or build it as solids against, the map.

    prebuilt_geom: a ready polygon in convert_to_blender_coordinates space
    from another source (ESA WorldCover, satellite.landcover_polygons) --
    skips the OSM fetch and feeds the same union/clip/smooth/extrude steps.
    min_area: overrides the kind's own OSM area threshold.
    region_out: a dict for what the element covers, which is planned further
    before it is built (generation/part_plan.py). Gets "region", and "rivers":
    the middle lines of water mapped as lines. Nothing is built then.
    planned: *prebuilt_geom* is such a planned region, built exactly as it is.
    """
    from . import geometry2d as _g2d  # Shapely-based 2D geometry helpers
    from .geo import (
        convert_to_blender_coordinates,  # deferred to avoid circular import at load time
    )
    from .mesh_ops import (
        merge_objects,  # deferred to avoid circular import at load time
        world_top_z,
    )
    from .metadata import (
        writeMetadata,  # deferred to avoid circular import at load time
    )
    from .osm.fetch_solo import fetch_osm_data
    from .osm.gen import (  # deferred to avoid circular import at load time
        build_osm_nodes,
        extract_multipolygon_bodies,
    )

    _t_color = time.time()  # master timer: whole coloring_main
    _t_tiles_total = 0.0  # accumulated OSM fetch + Shapely ring building

    minLat = gen.runtime.tbMinLat
    minLon = gen.runtime.tbMinLon
    maxLat = gen.runtime.tbMaxLat
    maxLon = gen.runtime.tbMaxLon

    # Overpass returns a relation's FULL membership once any one of its ways
    # matches the bbox filter -- for a relation tagged along an entire river's
    # length (a real, documented OSM convention: "tagged as one relation with
    # no break in the middle"), that means ways tens/hundreds of km outside
    # the requested area come back too, and extract_multipolygon_bodies has no
    # way to know they're irrelevant. Clip every body/negative/ribbon polygon
    # to this query bbox right after it's built, before it can pollute the
    # union with a giant, mostly-irrelevant shape.
    _qbx1, _qby1, _ = convert_to_blender_coordinates(minLat, minLon, 0, 0)
    _qbx2, _qby2, _ = convert_to_blender_coordinates(maxLat, maxLon, 0, 0)
    # minLat/minLon/maxLat/maxLon come from the terrain mesh's own bounding
    # box (compute_and_store_tile_bounds), so this rectangle would otherwise
    # touch the terrain's true edge exactly -- a 1mm outward margin on every
    # side keeps this coarse pre-clip from ever being the binding boundary,
    # leaving the real map-shape INTERSECT (against the actual terrain mesh,
    # later) as the sole determinant of the final edge everywhere, including
    # right at a non-rectangular shape's tangent points against its own bbox.
    _qb_margin = 1.0
    _qbx_lo, _qbx_hi = min(_qbx1, _qbx2) - _qb_margin, max(_qbx1, _qbx2) + _qb_margin
    _qby_lo, _qby_hi = min(_qby1, _qby2) - _qb_margin, max(_qby1, _qby2) + _qb_margin
    _query_bbox_poly = _g2d.xy_ring_to_polygon(
        [
            (_qbx_lo, _qby_lo),
            (_qbx_hi, _qby_lo),
            (_qbx_hi, _qby_hi),
            (_qbx_lo, _qby_hi),
        ]
    )

    def _clip_to_query_bbox(poly):
        """Intersect poly with the query bbox; returns None if fully outside."""
        if poly is None or poly.is_empty or _query_bbox_poly is None:
            return poly
        clipped = poly.intersection(_query_bbox_poly)
        return clipped if not clipped.is_empty else None

    if kind in _OLD_AREA_ATTRS:
        col_Area = _min_area.min_area(bpy.context.scene.tp3d, _OLD_AREA_ATTRS[kind])
    elif kind in _extras.EXTRA_KIND_NAMES:
        # 0 for lines -- a thin line's own ribbon area is no measure of its worth.
        col_Area = _extras.area_threshold(bpy.context.scene.tp3d, kind)
    else:
        col_Area = 0.0
    if min_area is not None:
        col_Area = min_area
    # A bit of a river isn't small, and an island in water isn't a patch of it.
    _river_area = min(col_Area, _min_area.RIVER_AREA) if kind == "WATER" else col_Area
    _river_bodies = []

    elementMode = own_modes.element_mode(bpy.context.scene.tp3d, kind)
    flatten_water_top = bpy.context.scene.tp3d.col_wFlattenTop
    # Paint on Map: Insert recesses the water even with flattening off
    paint_water_pocket = flatten_water_top or bpy.context.scene.tp3d.col_wInsert > 0
    exportformat = "STL"
    if own_modes.anything_painted(bpy.context.scene.tp3d):
        exportformat = "OBJ"

    bpy.context.scene.tp3d.exportformat = exportformat
    gen.settings.exportFormat = exportformat
    map = gen.runtime.mapObject
    name = map.name

    lat_step = 2
    lon_step = 2

    waterDeleted = 0
    waterCreated = 0
    total_fetched = 0
    _api_empty = False  # set True when OSM responded with 0 usable features
    _fetch_failed = False  # a tile request failed (vs. answered with nothing)

    lat_step = min(lat_step, maxLat - minLat)
    lon_step = min(lon_step, maxLon - minLon)

    lats = math.ceil((maxLat - minLat) / lat_step)
    lons = math.ceil((maxLon - minLon) / lon_step)

    pos_geoms = []
    neg_geoms = []
    # For Compare's painted picture (paint_picture.py), which has everything
    # as it is mapped: also the holes that are too small for this map.
    _picture = gen.runtime.paintPicture if not planned else None
    _small_holes = []
    river_lines = []  # their middle lines
    river_geoms = []  # WATER ribbons built from open ways (rivers/streams), tracked separately so smoothing can skip only these
    _dbg_filtered_small = []  # polygons dropped for being below col_Area (debug only)

    scaleHor = gen.runtime.sScaleHor
    if scaleHor is None:
        raise ValueError(_rpt("scaleHor is not set"))
    streamWidthMultiplier = bpy.context.scene.tp3d.col_wStreamWidth
    half_width = 1.0 * scaleHor * 0.02 * streamWidthMultiplier
    # Extras' open ways are fixed-width (printed mm) ribbons instead -- see
    # extras.ribbon_half_width -- and kept out of Taubin smoothing like rivers.
    _is_extra = kind in _extras.EXTRA_KIND_NAMES
    _extra_line_width = (
        _extras.line_width(bpy.context.scene.tp3d, kind, scaleHor) if _is_extra else 0.0
    )
    _wall_multiplier = bpy.context.scene.tp3d.el_xWallMultiplier

    cntr = 0
    _t_tiles_start = time.time()
    _ov = _progress.ProgressOverlay.get()

    if prebuilt_geom is not None:
        _tile_sources = []
        if not prebuilt_geom.is_empty:
            pos_geoms.append(prebuilt_geom)
            total_fetched = waterCreated = 1
    elif prefetched_tiles is not None:
        # A prefetch dataset may be tiled differently than this tile's own
        # lat_step/lon_step grid -- e.g. one combined fetch shared across
        # every physical tile of a multi-tile batch (see
        # generation/terrain_gen.py's fetch_combined_osm_data), whose bbox
        # keys don't match any single tile's own small grid cells. Iterate
        # whatever was actually fetched instead of recomputing our own grid
        # and doing an exact-bbox-tuple lookup, which would silently miss
        # everything whenever the tiling doesn't line up -- exactly how an
        # OSM element bigger than one tile (a lake, a forest, ...) could
        # vanish even though a wider fetch did see it. Each polygon is still
        # clipped to THIS tile's own query bbox below via
        # _clip_to_query_bbox, so processing extra/irrelevant cells from a
        # wider prefetch is safe -- they just clip away to nothing.
        _tile_sources = list(prefetched_tiles.items())
    elif lats * lons < 20:
        _tile_sources = [
            (
                (
                    minLat + k * lat_step,
                    minLon + l * lon_step,
                    minLat + k * lat_step + lat_step,
                    minLon + l * lon_step + lon_step,
                ),
                None,
            )
            for k in range(lats)
            for l in range(lons)
        ]
    else:
        print(f"Region too big. Cant Fetch All {kind} Sources")
        return None

    maxcntr = len(_tile_sources)
    for idx, (bbox, tile_result) in enumerate(_tile_sources, start=1):
        cntr = idx
        print(f"{kind} loop: {cntr}/{maxcntr}")
        _ov = _progress.ProgressOverlay.get()
        if _ov.active:
            if prefetched_tiles is not None:
                _ov.update(
                    message=f"{kind.capitalize()}: tile {cntr}/{maxcntr} — processing…"
                )
            else:
                _ov.update(
                    message=f"{kind.capitalize()}: tile {cntr}/{maxcntr} — fetching…"
                )
                _ov.set_fetch_progress(kind.lower(), cntr / maxcntr)

        data = []
        try:
            if prefetched_tiles is not None:
                if (
                    tile_result is None
                    or not isinstance(tile_result, tuple)
                    or len(tile_result) != 2
                ):
                    _fetch_failed = True
                    continue
                resp = tile_result[0]
                from_cache = tile_result[1]
                if not resp:
                    _fetch_failed = True
                    continue
                src = "cache" if from_cache else "Overpass"
                print(f"OSM tile ({kind}): loaded from {src} (prefetched)")
            else:
                result = fetch_osm_data(bbox, kind, return_cache_status=True)
                if not result:
                    _fetch_failed = True
                    continue
                resp, from_cache = result
                if not resp:
                    _fetch_failed = True
                    continue
                src = "cache" if from_cache else "Overpass"
                print(f"OSM tile ({kind}): loaded from {src} (on-demand)")

        except (OSError, ValueError, KeyError) as e:
            print(f"Error fetching OSM data: {e}")
            _progress.WarningsOverlay.add_warning(
                _rpt("There was an error, see console for details."), "error"
            )
            _fetch_failed = True
            continue

        data = resp
        n_features = len([e for e in data["elements"] if e["type"] == "way"])
        if _ov.active:
            src = "cached" if from_cache else "live"
            _ov.update(
                message=f"{kind.capitalize()}: tile {cntr}/{maxcntr} — calculating mesh ({n_features} features, {src})…"
            )
        nodes = build_osm_nodes(data)
        bodies, negatives = extract_multipolygon_bodies(data["elements"], nodes)
        total_fetched += n_features + len(bodies) + len(negatives)
        if kind == "WATER":
            _rivers = [
                el for el in data["elements"]
                if el["type"] == "relation" and _is_river_area(el.get("tags"))
            ]
            if _rivers:
                _ways = [el for el in data["elements"] if el["type"] == "way"]
                for coords in extract_multipolygon_bodies(_ways + _rivers, nodes)[0]:
                    poly = _g2d.xy_ring_to_polygon(
                        [
                            convert_to_blender_coordinates(lat, lon, ele, 0)[:2]
                            for lat, lon, ele in coords
                        ]
                    )
                    poly = _clip_to_query_bbox(poly)
                    if poly is not None and not poly.is_empty:
                        _river_bodies.append(poly)

        # Track ways already consumed by relations to avoid duplicate geometry
        relation_way_ids = set()
        for el in data["elements"]:
            if el["type"] == "relation":
                for member in el.get("members", []):
                    if member["type"] == "way":
                        relation_way_ids.add(member["ref"])

        if _ov.active:
            _ov.update(
                message=f"{kind.capitalize()}: tile {cntr}/{maxcntr} — building geometry"
            )

        # Build Shapely polygons from relation outer rings
        for coords in bodies:
            xy = [
                (x, y)
                for x, y, _ in (
                    convert_to_blender_coordinates(lat, lon, ele, 0)
                    for lat, lon, ele in coords
                )
            ]
            poly = _g2d.xy_ring_to_polygon(xy)
            poly = _clip_to_query_bbox(poly)
            if poly is not None and not poly.is_empty:
                pos_geoms.append(poly)
                waterCreated += 1
            else:
                waterDeleted += 1

        # Build Shapely polygons from relation inner rings (negatives / holes)
        for coords in negatives:
            xy = [
                (x, y)
                for x, y, _ in (
                    convert_to_blender_coordinates(lat, lon, ele, 0)
                    for lat, lon, ele in coords
                )
            ]
            poly = _g2d.xy_ring_to_polygon(xy)
            poly = _clip_to_query_bbox(poly)
            if poly is not None and not poly.is_empty and poly.area >= _river_area:
                neg_geoms.append(poly)
                waterCreated += 1
            else:
                if poly is not None and not poly.is_empty:
                    if _picture is not None:
                        _small_holes.append(poly)
                    if bpy.app.debug:
                        _dbg_filtered_small.append(poly)
                waterDeleted += 1

        # Process standalone ways: closed → polygon, open → buffered ribbon
        for element in data["elements"]:
            if element["type"] != "way":
                waterDeleted += 1
                continue
            if element["id"] in relation_way_ids:
                continue  # already consumed by a relation

            coords = []
            for node_id in element.get("nodes", []):
                if node_id in nodes:
                    node = nodes[node_id]
                    coords.append(
                        convert_to_blender_coordinates(
                            node["lat"], node["lon"], 0, 0
                        )
                    )
            if len(coords) < 2:
                waterDeleted += 1
                continue

            _tags = element.get("tags") or {}
            if coords[0] == coords[-1] and _extras.closed_way_is_area(kind, _tags):
                xy = [(x, y) for x, y, _ in coords]
                poly = _g2d.xy_ring_to_polygon(xy)
                poly = _clip_to_query_bbox(poly)
                if poly is not None and not poly.is_empty:
                    pos_geoms.append(poly)
                    if kind == "WATER" and _is_river_area(_tags):
                        _river_bodies.append(poly)
                    waterCreated += 1
                else:
                    waterDeleted += 1
            else:
                # Open way -> ribbon. For a custom Area slot too: tags that
                # match thin features (lifts, fences) become lines. An
                # extra's ribbons are built as road-like strips via
                # lines_out, see below.
                xy = [(x, y) for x, y, _ in coords]
                _hw = (
                    _extras.ribbon_half_width(
                        kind, _tags, scaleHor, _extra_line_width, _wall_multiplier
                    )
                    if _is_extra
                    else half_width
                )
                ribbon = _g2d.line_to_ribbon(xy, _hw)
                ribbon = _clip_to_query_bbox(ribbon)
                if ribbon is not None and not ribbon.is_empty:
                    pos_geoms.append(ribbon)
                    if kind == "WATER" or _is_extra:
                        river_geoms.append(ribbon)
                    if kind == "WATER":
                        river_lines.append(xy)
                    waterCreated += 1
                else:
                    waterDeleted += 1

        if not from_cache and prefetched_tiles is None:
            time.sleep(
                5
            )  # Pause to prevent request throttling (skipped when worker pre-fetched)

    _t_tiles_total = time.time() - _t_tiles_start
    print(
        f"  [coloring_main] tile fetch + ring build ({kind}): {_t_tiles_total:.3f}s  "
        f"(includes Overpass throttle sleeps)  pos={len(pos_geoms)}  neg={len(neg_geoms)}"
    )

    if cntr < maxcntr:
        print("Not All data fetched")
        pos_geoms.clear()
        neg_geoms.clear()
        print("Timed out. Cached already Fetched Data. Try Regenerating Again")
    else:
        if total_fetched == 0:
            if _fetch_failed:
                _progress.WarningsOverlay.add_warning(
                    _rpt("Failed to fetch any elements from the API."), "warn"
                )
                if kind not in gen.runtime.drawnRegions:
                    return None
            # The API answered, there's just nothing of this kind here.
            _api_empty = True
        elif waterCreated == 0:
            _progress.WarningsOverlay.add_warning(
                _rpt("All selected elements are below the area threshold."), "warn",
            )
            _api_empty = True

    def _split_loose(obj):
        """Split obj into per-connected-component objects using Blender's native C
        mesh-separate operator (orders-of-magnitude faster than a Python DFS on
        large post-boolean meshes).  Returns a list that includes obj itself (which
        retains one component) plus any newly created objects for additional
        components.  Empty objects are excluded."""
        before = set(bpy.data.objects)
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.separate(type="LOOSE")
        bpy.ops.object.mode_set(mode="OBJECT")
        after = set(bpy.data.objects)
        parts = list(after - before) + [obj]
        return [o for o in parts if o.data and len(o.data.vertices) > 0]

    # ── Shapely: union all → subtract negatives → area-filter → ONE mesh ────────────
    _t_shapely = time.time()
    _smooth_r = 0 if planned else int(gen.elevation.el_Smoothing * 20)
    merged_pos = _g2d.union(pos_geoms)
    merged_neg = _g2d.union(neg_geoms)
    final_geom = _g2d.subtract(merged_pos, merged_neg)
    # Clip to the map outline so boundary vertices land exactly on mapOutline.boundary
    # before smoothing — the Taubin pin check only works when vertices are precisely on
    # that boundary, which the query-bbox clip above doesn't guarantee for non-rect maps.
    # mapOutline is in local space (origin-centered); translate to absolute Mercator so
    # it matches the coordinate space of final_geom (same space as convert_to_blender_coordinates).
    if (
        gen.runtime.mapOutline is not None
        and gen.runtime.mapObject is not None
        and final_geom is not None
        and not final_geom.is_empty
    ):
        from shapely.affinity import translate as _shp_translate

        _map_outline_abs = _shp_translate(
            gen.runtime.mapOutline,
            xoff=gen.runtime.mapObject.location.x,
            yoff=gen.runtime.mapObject.location.y,
        )
        _clipped = final_geom.intersection(_map_outline_abs)
        if _clipped is not None and not _clipped.is_empty:
            final_geom = _g2d.validate(_clipped)
    _pre_smooth_geom = final_geom if bpy.app.debug else None
    # Rivers (ribbons from open ways) keep their Taubin-unsmoothed shape; lakes/ponds
    # and every other kind still get smoothed as before.
    _river_union = _g2d.union(river_geoms) if river_geoms else None
    if _smooth_r > 0:
        if _river_union is not None and not _river_union.is_empty:
            _to_smooth = _g2d.validate(final_geom.difference(_river_union))
            _river_part = _g2d.validate(final_geom.intersection(_river_union))
        else:
            _to_smooth = final_geom
            _river_part = None

        _smoothed_result = None
        if _to_smooth is not None and not _to_smooth.is_empty:
            smoothed_geom = _g2d.smooth_polygon_taubin(
                gen,
                _to_smooth,
                steps=_smooth_r,
                spacing=_g2d.taubin_spacing(gen.elevation.el_Smoothing),
                debug_name=kind.lower(),
            )
            print(f"  [smoothing steps] Taubin smoothing steps={_smooth_r}  ")
            # force=True per-polygon before union: splits self-touching rings (figure-8
            # pinch points from Taubin) without touching already-valid unrelated polygons.
            _smooth_parts = [
                _g2d.validate(p, force=True) for p in _g2d.iter_polygons(smoothed_geom)
            ]
            union_smoothed = _g2d.union(
                [p for p in _smooth_parts if p is not None and not p.is_empty]
            )
            _smoothed_result = _g2d.validate(union_smoothed)

        _rejoin_parts = [
            p
            for p in (_smoothed_result, _river_part)
            if p is not None and not p.is_empty
        ]
        if _rejoin_parts:
            final_geom = _g2d.validate(_g2d.union(_rejoin_parts))
    print(
        f"  [coloring_main] Shapely union+subtract ({kind}): {time.time() - _t_shapely:.3f}s  pos={len(pos_geoms)}  neg={len(neg_geoms)}"
    )

    if kind == "PLAZA" and final_geom is not None and not final_geom.is_empty:
        # A square is often mapped in pieces: close the slits between them,
        # too thin to print.
        final_geom = _g2d.validate(
            final_geom.buffer(_SQUARE_GAP / 2, quad_segs=3).buffer(-_SQUARE_GAP / 2, quad_segs=3)
        )

    # An extra's lines -- its ribbons: ski lifts, pistes, railways,
    # runways, a custom Line slot, an Area slot's open ways -- are built
    # like roads: a strip standing on the map in the element's color
    # (elements._rg_build_line_roads), not painted or flush. They go to
    # *lines_out*; only the areas (closed ways, area=yes) carry on from
    # here. Unlike roads they have their own height (extras.line_height)
    # and never go into the texture: Paint Roads leaves them standing on the map.
    if (
        lines_out is not None
        and _is_extra
        and final_geom is not None
        and not final_geom.is_empty
        and _river_union is not None
        and not _river_union.is_empty
    ):
        _line_geom = _g2d.validate(final_geom.intersection(_river_union))
        final_geom = _g2d.validate(final_geom.difference(_river_union))
        if _line_geom is not None and not _line_geom.is_empty:
            lines_out["polygon"] = _line_geom
            if final_geom is None or final_geom.is_empty:
                return _COLORING_EMPTY  # nothing left to color

    _drawn_region = None
    if not planned:
        # What is drawn by hand (drawn.py), as it is drawn: not smoothed.
        final_geom = _drawn.over_mapped(gen, kind, final_geom)
        _drawn_region = gen.runtime.drawnRegions.get(kind)

    if _picture is not None and not _picture.has_landcover:
        _mapped_geom = final_geom
        if _small_holes:
            _mapped_geom = _g2d.union([_g2d.subtract(final_geom, _g2d.union(_small_holes)), _drawn_region])
        _picture.draw(kind, _mapped_geom, separate=elementMode == own_modes.SINGLE)

    # DEBUG: dump the exact Shapely geometry at each stage as stacked wireframes so
    # the raw rings (incl. self-intersections / slivers) can be inspected directly.
    if bpy.app.debug:
        _dbg = f"TP3D_Debug_{kind}"
        _g2d.debug_dump(f"DBG_{kind}_1_raw_pos", pos_geoms, _dbg, z=0.0)
        _g2d.debug_dump(f"DBG_{kind}_2_raw_neg", neg_geoms, _dbg, z=20.0)
        _g2d.debug_dump(f"DBG_{kind}_3_merged_pos", merged_pos, _dbg, z=40.0)
        _g2d.debug_dump(f"DBG_{kind}_4_merged_neg", merged_neg, _dbg, z=60.0)
        _g2d.debug_dump(f"DBG_{kind}_5_final", final_geom, _dbg, z=80.0)
        print(f"  [coloring_main] DEBUG wireframes dumped to collection '{_dbg}'")

    if final_geom is None or final_geom.is_empty:
        if _api_empty:
            return _COLORING_EMPTY
        _progress.WarningsOverlay.add_warning(
            _rpt("All selected objects were filtered out due to their size"), "warn",
        )
        return _COLORING_FILTERED

    _river_marks = None
    if kind == "WATER" and _river_area < col_Area:
        _river_marks = _g2d.union([*river_geoms, *_river_bodies])
        if _river_marks is not None:
            from shapely import prepare

            prepare(_river_marks)

    def _keep_patch(poly):
        """Big enough, a bit of a river (Smallest area), or drawn by hand."""
        if planned or poly.area >= col_Area:
            return True
        if _drawn_region is not None and _drawn_region.intersects(poly):
            return True
        return (
            poly.area >= _river_area
            and _river_marks is not None
            and _river_marks.intersects(poly)
        )

    if region_out is not None:
        kept = [p for p in _g2d.iter_polygons(final_geom) if _keep_patch(p)]
        if not kept:
            return _COLORING_FILTERED
        region_out["region"] = _g2d.union(kept)
        region_out["rivers"] = [*river_lines, *(gen.runtime.drawnRivers if kind == "WATER" else ())]
        return _COLORING_PAINTED

    if gen.texture.useTexture and elementMode == "PAINT":
        if col_Area > 0:
            filtered_parts = [p for p in _g2d.iter_polygons(final_geom) if _keep_patch(p)]
            final_geom = _g2d.union(filtered_parts) if filtered_parts else final_geom
        if kind == "WATER" and paint_water_pocket:
            _flatten_painted_water(gen, map, polygon=final_geom)
        gen.runtime.paintedRegions[kind] = final_geom
        return _ColoringTextureResult(kind=kind, polygon=final_geom)

    # Smooth raw OSM GPS-traced nodes so extruded solids have clean edges.
    _simplified = final_geom.simplify(0.004 if planned else 0.075, preserve_topology=True)
    _simplified = _g2d.validate(_simplified)
    if _simplified is not None and not _simplified.is_empty:
        final_geom = _simplified

    _t_mesh = time.time()
    result_meshes = []
    _dbg_kept = []  # area-filtered polygons that actually become meshes (debug)
    for i, poly in enumerate(p for p in _g2d.iter_polygons(final_geom) if _keep_patch(p)):
        if bpy.app.debug:
            _dbg_kept.append(poly)
        m = _g2d.polygon_to_mesh(f"{kind}_{i}", poly)
        if m is not None:
            result_meshes.append(m)
    if bpy.app.debug:
        for poly in _g2d.iter_polygons(final_geom):
            if not _keep_patch(poly):
                _dbg_filtered_small.append(poly)
    print(
        f"  [coloring_main] polygon_to_mesh ({kind}, {len(result_meshes)} parts): {time.time() - _t_mesh:.3f}s"
    )

    if bpy.app.debug and _dbg_kept:
        _g2d.debug_dump(
            f"DBG_{kind}_6_kept_polys", _dbg_kept, f"TP3D_Debug_{kind}", z=100.0
        )
    if bpy.app.debug and _dbg_filtered_small:
        _g2d.debug_dump(
            f"DBG_{kind}_7_filtered_small",
            _dbg_filtered_small,
            f"TP3D_Debug_{kind}",
            z=120.0,
        )

    if not result_meshes:
        if _api_empty:
            return _COLORING_EMPTY
        return _COLORING_FILTERED

    merged_object = (
        merge_objects(result_meshes) if len(result_meshes) > 1 else result_meshes[0]
    )
    if merged_object is None:
        return None

    # Shift vertex coords so the object origin sits at the 3D cursor.
    # Keeps vertex coordinates close to zero and avoids float32 precision
    # artifacts when the map is far from the world origin.
    import numpy as _np  # type: ignore

    _cursor = bpy.context.scene.cursor.location.copy()
    _me = merged_object.data
    _co = _np.empty(len(_me.vertices) * 3, dtype=_np.float32)
    _me.vertices.foreach_get("co", _co)
    _co = _co.reshape(-1, 3)
    _co -= (_cursor.x, _cursor.y, _cursor.z)
    _me.vertices.foreach_set("co", _co.ravel())
    _me.update()
    merged_object.location = _cursor

    # DEBUG: dump the flat (pre-extrusion) polygon mesh so the normal direction
    # and winding of each island can be inspected before any further processing.
    if bpy.app.debug:
        _dbg_flat_coll = f"TP3D_Debug_{kind}"
        _dbg_flat_copy = merged_object.copy()
        _dbg_flat_copy.data = merged_object.data.copy()
        _dbg_flat_copy.name = f"DBG_{kind}_8_flat_mesh"
        _dbg_flat_copy.location = merged_object.location.copy()
        _dbg_flat_copy.location.z += 140.0
        _coll = bpy.data.collections.get(_dbg_flat_coll)
        if _coll is None:
            _coll = bpy.data.collections.new(_dbg_flat_coll)
            bpy.context.scene.collection.children.link(_coll)
        _coll.objects.link(_dbg_flat_copy)
        print(
            f"  [coloring_main] DEBUG flat mesh dumped as '{_dbg_flat_copy.name}' (z+140)"
        )

    # Tessellate_polygon produces upward-facing normals (CCW Shapely exterior → Z-up).
    # Flip them downward so the extruded prism intersects the terrain correctly.
    # NOTE: do NOT run remove_doubles here — merging near-coincident vertices from
    # different polygon parts creates pinch-point non-manifold verts, which is worse
    # than leaving them as separate topological components. Each polygon mesh is
    # already cleaned internally inside polygon_to_mesh.

    # Remove sliver faces before extrusion: Taubin smoothing + clipping-to-original
    # can produce a thin triangle at a rounded corner where two adjacent boundary
    # vertices each gain a spurious third boundary edge. Every such vertex must have
    # exactly 2 boundary edges in a clean polygon; if it has ≥3, the minimum-area
    # face at that vertex is the sliver and should be dissolved.
    _bm_sv = bmesh.new()
    _bm_sv.from_mesh(merged_object.data)
    _bm_sv.edges.ensure_lookup_table()
    _sliver_pass = True
    _slivers_dissolved = 0
    while _sliver_pass:
        _sliver_pass = False
        for _sv in _bm_sv.verts:
            _bnd = [_e for _e in _sv.link_edges if len(_e.link_faces) == 1]
            if len(_bnd) >= 3 and _sv.link_faces:
                _worst = min(_sv.link_faces, key=lambda f: f.calc_area())
                bmesh.ops.delete(_bm_sv, geom=[_worst], context="FACES")
                _bm_sv.edges.ensure_lookup_table()
                _slivers_dissolved += 1
                _sliver_pass = True
                break
    if _slivers_dissolved:
        print(
            f"  [sliver-fix] ({kind}) dissolved {_slivers_dissolved} sliver face(s) at boundary-branching vertices"
        )
    _bm_sv.to_mesh(merged_object.data)
    _bm_sv.free()

    bm = bmesh.new()
    bm.from_mesh(merged_object.data)
    bm.normal_update()
    UP = Vector((0, 0, 1))
    faces_to_flip = [f for f in bm.faces if f.normal.dot(UP) > 0]
    if faces_to_flip:
        bmesh.ops.reverse_faces(bm, faces=faces_to_flip)
    bm.to_mesh(merged_object.data)
    bm.free()

    if _ov.active:
        _ov.update(message=f"{kind.capitalize()}: extrude and boolean with map")

    if elementMode == "PAINT":
        # ── PAINT fast path ──────────────────────────────────────────────────────────
        map_world_verts = [map.matrix_world @ Vector(v) for v in map.bound_box]
        terrain_max_z = max(v.z for v in map_world_verts)
        extrude_z = terrain_max_z + 50.0
        print(
            f"  [PAINT fast path] terrain_max_z={terrain_max_z:.2f}  extrude_z={extrude_z:.2f}"
        )

        mesh = merged_object.data
        bm = bmesh.new()
        bm.from_mesh(mesh)
        if not bm.faces:
            bm.free()
            bpy.data.objects.remove(merged_object, do_unlink=True)
            if _api_empty:
                return _COLORING_EMPTY
            return None
        geom = bm.faces[:]
        ret = bmesh.ops.extrude_face_region(bm, geom=geom)
        extruded_verts = [v for v in ret["geom"] if isinstance(v, bmesh.types.BMVert)]
        bmesh.ops.translate(bm, verts=extruded_verts, vec=Vector((0, 0, extrude_z)))
        bm.to_mesh(mesh)
        bm.free()

        merged_object.name = name + "_" + kind
        writeMetadata(merged_object, kind)
        mat = bpy.data.materials.get(KIND_MATERIAL_OVERRIDE.get(kind, kind))
        merged_object.data.materials.clear()
        merged_object.data.materials.append(mat)

        if _ov.active:
            _ov.update(message=f"{kind.capitalize()}: painting terrain faces")

        _bm_mbd = bmesh.new()
        _bm_mbd.from_mesh(merged_object.data)
        bmesh.ops.remove_doubles(_bm_mbd, verts=_bm_mbd.verts[:], dist=1e-6)
        _bm_mbd.to_mesh(merged_object.data)
        _bm_mbd.free()

        _t_paint = time.time()

        color_map_faces_by_terrain(
            map, merged_object, touch=_extras.is_line_kind(kind)
        )

        _painted_geom = _g2d.union([p for p in _g2d.iter_polygons(final_geom) if _keep_patch(p)])
        gen.runtime.paintedRegions[kind] = _painted_geom
        if kind == "WATER" and paint_water_pocket and merged_object.active_material:
            _water_idx = map.data.materials.find(merged_object.active_material.name)
            if _water_idx >= 0:
                _flatten_painted_water(gen, map, _painted_geom, mat_index=_water_idx)

        print(f"PAINTING ({kind})")
        if bpy.app.debug:
            merged_object.location.x += 500.0
            coll = bpy.data.collections.get("TP3D_Debug")
            if coll is None:
                coll = bpy.data.collections.new("TP3D_Debug")
                bpy.context.scene.collection.children.link(coll)
            for c in list(merged_object.users_collection):
                c.objects.unlink(merged_object)
            coll.objects.link(merged_object)
        else:
            mesh_data = merged_object.data
            bpy.data.objects.remove(merged_object, do_unlink=True)
            bpy.data.meshes.remove(mesh_data)
        print(f"  [coloring_main] PAINT total ({kind}): {time.time() - _t_paint:.3f}s")
        print(f"  [coloring_main] TOTAL ({kind}, PAINT): {time.time() - _t_color:.3f}s")
        return _COLORING_PAINTED
        # ── end PAINT fast path ───────────────────────────────────────────────────────

    # ── SINGLECOLORMODE path ──────────────────────────────────────────────
    # Extrude the unified flat mesh, run ONE MANIFOLD boolean-intersect with terrain,
    # then split loose parts (terrain edges can disconnect components) and re-merge.
    tol = 0.1
    DOWN = Vector((0, 0, -1))
    _t_proc = time.time()

    bm = bmesh.new()
    bm.from_mesh(merged_object.data)
    if not bm.faces:
        bm.free()
        bpy.data.objects.remove(merged_object, do_unlink=True)
        return None
    # The prism has to end above the map's highest point: whatever is taller is
    # cut off flat, and Multi Extruder Mode then cuts the map down to it too.
    base_z = min(v.co.z for v in bm.verts)
    prism_height = max(
        200.0, world_top_z(map) - (merged_object.location.z + base_z) + 10.0
    )
    lid_z = base_z + prism_height  # local; the terrain never reaches it
    geom = bm.faces[:]
    ret = bmesh.ops.extrude_face_region(bm, geom=geom)
    extruded_verts = [v for v in ret["geom"] if isinstance(v, bmesh.types.BMVert)]
    bmesh.ops.translate(bm, verts=extruded_verts, vec=Vector((0, 0, prism_height)))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(merged_object.data)
    bm.free()
    merged_object.location.z -= 1

    # SEPARATE mode wants to later cut this same footprint out of the
    # terrain too (see separate_mode_recess_cutter_from_prism in
    # mesh_ops.py). Hand the caller a copy of this tall prism BEFORE the
    # upcoming INTERSECT mutates merged_object -- INTERSECT(map, prism) and
    # DIFFERENCE(map, prism) are complementary halves of the same boolean
    # computation against the same two meshes, so reusing this exact prism
    # (instead of re-deriving a boundary from the already-intersected result)
    # keeps the element's shape and the terrain recess bit-consistent at the
    # map's outer edge, with no coincident-face precision drift.
    if elementMode == "SEPARATE" and cutter_out is not None:
        _prism = merged_object.copy()
        _prism.data = merged_object.data.copy()
        _prism.name = f"{name}_{kind}_prism"
        bpy.context.collection.objects.link(_prism)
        cutter_out["prism"] = _prism

    _t_bool = time.time()

    # ── Pre-boolean manifold diagnostics ────────────────────────────────────

    cutter_nm_v, cutter_nm_e = _count_non_manifold(merged_object)
    map_nm_v, map_nm_e = _count_non_manifold(map)
    print(
        f"  [manifold-check] ({kind}) cutter: {len(merged_object.data.vertices)}v "
        f"non-manifold={cutter_nm_v}v/{cutter_nm_e}e  |  "
        f"map: {len(map.data.vertices)}v non-manifold={map_nm_v}v/{map_nm_e}e"
    )
    if cutter_nm_v > 0 or cutter_nm_e > 0:
        print(
            "  [manifold-check] WARNING: cutter has non-manifold geometry — "
            "boolean may be a no-op or produce garbage"
        )
    # ────────────────────────────────────────────────────────────────────────

    def _apply_boolean(obj, solver):
        mod = obj.modifiers.new(name=("Boolean"), type="BOOLEAN")
        mod.object = map
        mod.operation = "INTERSECT"
        mod.solver = solver
        dg = bpy.context.evaluated_depsgraph_get()
        result = bpy.data.meshes.new_from_object(obj.evaluated_get(dg))
        obj.modifiers.clear()
        return result

    new_mesh = _apply_boolean(merged_object, "MANIFOLD")
    solver_used = "MANIFOLD"
    result_zs: list = []

    if new_mesh.vertices:
        result_zs = [v.co.z for v in new_mesh.vertices]
        z_max = max(result_zs)
    else:
        z_max = lid_z  # treat empty as no-op

    if z_max > lid_z - 1.0:
        # MANIFOLD refused / no-op'd (residual non-manifold cutter) — fall back to
        # the EXACT solver, which tolerates non-manifold inputs. Never FLOAT: it
        # produces self-intersecting garbage with hundreds of spurious loose parts.
        bpy.data.meshes.remove(new_mesh)
        new_mesh = _apply_boolean(merged_object, "EXACT")
        solver_used = "EXACT (fallback)"
        if new_mesh.vertices:
            result_zs = [v.co.z for v in new_mesh.vertices]
            z_max = max(result_zs)
        else:
            z_max = lid_z

    old_mesh = merged_object.data
    merged_object.data = new_mesh
    bpy.data.meshes.remove(old_mesh)

    if new_mesh.vertices:
        print(
            f"  [coloring_main] boolean INTERSECT {solver_used} ({kind}): {time.time() - _t_bool:.3f}s"
            f"  verts={len(new_mesh.vertices)}  z=[{min(result_zs):.2f}, {z_max:.2f}]"
        )
        if z_max > lid_z - 1.0:
            print(
                f"  [manifold-check] WARNING: EXACT fallback also failed — z_max={z_max:.1f}"
            )
    else:
        print(
            f"  [coloring_main] boolean ({kind}): {time.time() - _t_bool:.3f}s  verts=0"
        )

    if not new_mesh.vertices:
        bpy.data.objects.remove(merged_object, do_unlink=True)
        return None

    # Split loose parts and fix normals on each component.
    _t_split = time.time()
    surviving = []
    for zobj in _split_loose(merged_object):
        zmesh = zobj.data
        bm = bmesh.new()
        bm.from_mesh(zmesh)
        bm.normal_update()

        # Drop fragments that the boolean-intersection clipped below the
        # per-element area threshold. These appear when a large polygon is
        # sliced at the map boundary, leaving slivers that individually
        # fall below col_Area. Without this filter they become tiny cutters
        # that punch unwanted holes in lower-priority elements.
        fp = _g2d.footprint_with_holes(zobj)
        if fp is None or not _keep_patch(fp):
            if bpy.app.debug and fp is not None:
                _dbg_filtered_small.append(fp)
            bm.free()
            bpy.data.objects.remove(zobj, do_unlink=True)
            continue

        lowest_face = None
        lowest_z = float("inf")
        for face in bm.faces:
            z = face.calc_center_median().z
            if z < lowest_z and face.calc_area() > 0:
                lowest_z = z
                lowest_face = face
        if lowest_face and lowest_face.normal.dot(DOWN) <= 0:
            bmesh.ops.reverse_faces(bm, faces=bm.faces[:])

        if kind == "WATER" and elementMode != "PAINT" and flatten_water_top:
            # Flatten this water body's top (terrain-conforming) surface to its
            # own median height, giving it a flat bottom instead of following
            # every terrain bump. Applies in both SEPARATE (flows straight into
            # the top-face extrusion below) and SINGLECOLORMODE* (flattens the
            # visible top surface ahead of that branch's separate bottom-leveling).
            bm.normal_update()
            top_verts = {v for f in bm.faces if f.normal.z > 0.087 for v in f.verts}
            if top_verts:
                median_z = statistics.median(v.co.z for v in top_verts)
                _warn_water_flatten_raise(
                    median_z - min(v.co.z for v in top_verts)
                )
                for v in top_verts:
                    v.co.z = median_z

        bm.to_mesh(zmesh)
        bm.free()
        surviving.append(zobj)
    print(
        f"  [coloring_main] split_loose ({kind}): {time.time() - _t_split:.3f}s  parts={len(surviving)}"
    )
    print(
        f"  [coloring_main] solid build total ({kind}, {elementMode}): {time.time() - _t_proc:.3f}s"
    )

    if not surviving:
        return None

    _t_merge = time.time()
    merged_object = merge_objects(surviving) if len(surviving) > 1 else surviving[0]
    print(f"  [coloring_main] merge_objects ({kind}): {time.time() - _t_merge:.3f}s")

    if merged_object is None:
        return None

    bpy.ops.object.origin_set(type="ORIGIN_CURSOR", center="MEDIAN")

    bm = bmesh.new()
    bm.from_mesh(merged_object.data)
    bm.normal_update()

    # SINGLECOLORMODE: flatten the bottom to a consistent level so the cutter
    # prism extends cleanly below the lowest terrain point in the element area.
    min_z = min(v.co.z for v in bm.verts)
    lowestVert = 100
    for v in bm.verts:
        if abs(v.co.z - min_z) > tol and v.co.z >= bpy.context.scene.tp3d.minThickness:
            lowestVert = min(lowestVert, v.co.z)
    for v in bm.verts:
        if abs(v.co.z - min_z) < tol:
            v.co.z = lowestVert - 1

    bm.to_mesh(merged_object.data)
    bm.free()

    # Set the active object before switching modes -- mode_set requires one,
    # and whatever was active from the split_loose/merge_objects steps above
    # can be a dangling reference (e.g. the last col_Area-filtered-out object
    # that got deleted), which makes this poll() fail with "Context missing
    # active object" whenever exactly one water/element body survives.
    bpy.context.view_layer.objects.active = merged_object
    bpy.ops.object.mode_set(mode="OBJECT")

    if elementMode == "SINGLECOLORMODE":
        merged_object.location.z += 0.2
    merged_object.name = name + "_" + kind

    merged_object.select_set(True)

    writeMetadata(merged_object, kind)
    mat = bpy.data.materials.get(KIND_MATERIAL_OVERRIDE.get(kind, kind))
    merged_object.data.materials.clear()
    merged_object.data.materials.append(mat)

    bpy.context.preferences.edit.use_global_undo = True
    print(
        f"  [coloring_main] TOTAL ({kind}, {elementMode}): {time.time() - _t_color:.3f}s"
    )
    return merged_object


def _count_non_manifold(obj):
    bm_d = bmesh.new()
    bm_d.from_mesh(obj.data)
    bm_d.verts.ensure_lookup_table()
    bm_d.edges.ensure_lookup_table()
    nm_verts = sum(1 for v in bm_d.verts if not v.is_manifold)
    nm_edges = sum(1 for e in bm_d.edges if not e.is_manifold)
    bm_d.free()
    return nm_verts, nm_edges


def _water_geom_to_local(map_obj, geom):
    """World-space Shapely geometry -> map_obj's local XY frame, in double precision.

    Map tiles sit at absolute (scaled Mercator) positions -- for a small drawn
    region hundreds of thousands of units from the origin, where mathutils'
    32-bit `matrix_world @ v.co` only resolves ~0.06 units. That's coarser
    than the shoreline/edge tolerances below (and the pocket cutter's push
    past the map's side wall), which made the insert silently do nothing on
    small maps with water touching the edge. Working on v.co (small local
    values) against a locally-transformed polygon keeps it exact.
    """
    import numpy as np  # type: ignore
    from shapely.affinity import affine_transform

    inv = np.linalg.inv(np.array(map_obj.matrix_world, dtype=np.float64))
    return affine_transform(
        geom, [inv[0, 0], inv[0, 1], inv[1, 0], inv[1, 1], inv[0, 3], inv[1, 3]]
    )


def _local_box_to_world(map_obj, box):
    """(minx, miny, maxx, maxy) in map_obj's local XY frame -> world, in double precision."""
    import numpy as np  # type: ignore

    m = np.array(map_obj.matrix_world, dtype=np.float64)
    x0, y0, x1, y1 = box
    pts = np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], dtype=np.float64)
    wx = pts[:, 0] * m[0, 0] + pts[:, 1] * m[0, 1] + m[0, 3]
    wy = pts[:, 0] * m[1, 0] + pts[:, 1] * m[1, 1] + m[1, 3]
    return (float(wx.min()), float(wy.min()), float(wx.max()), float(wy.max()))


def flatten_terrain_water(map_obj, polygon=None, mat_index=None, insert=0.0, up_threshold=0.05):
    """Flatten the map's own top surface under each water body to that body's
    median height, then sink it by `insert` mm -- the PAINT-mode counterpart of
    the per-element flattening coloring_main does for SINGLECOLORMODE.

    Pass exactly one selector:
      mat_index -- PAINT faces: the map material slot the water was painted
                   with. Each connected painted patch is one water body, and
                   every vertex of its faces is flattened, so all painted faces
                   end up fully flat and the slope lands on the land around it.
      polygon   -- texture mode: world-space Shapely water geometry. The
                   texture's shoreline cuts through faces, so the vertex
                   nearest each shoreline crossing is first slid onto the
                   shoreline (_snap_shoreline_verts); only water-side and
                   snapped vertices are flattened, no land is dragged along.

    Texture mode must run before the paint-texture UVs are generated (they
    are, in _rg_apply_texture), since snapped vertices move in XY.

    Works in map_obj's local frame (see _water_geom_to_local for why).
    Returns a list of world-space (minx, miny, maxx, maxy) boxes, one per
    flattened water body (empty if nothing moved).
    """
    bm = bmesh.new()
    bm.from_mesh(map_obj.data)
    bm.normal_update()
    if not bm.verts:
        bm.free()
        return []
    bottom_z = min(v.co.z for v in bm.verts)
    top_faces = [f for f in bm.faces if f.normal.normalized().z > up_threshold]

    # (verts to move, verts the median is taken from) per water body
    groups = []
    if mat_index is not None:
        painted = {f for f in top_faces if f.material_index == mat_index}
        seen = set()
        for start in painted:
            if start in seen:
                continue
            seen.add(start)
            stack = [start]
            verts = set()
            while stack:
                f = stack.pop()
                for v in f.verts:
                    if v in verts:
                        continue
                    verts.add(v)
                    for nf in v.link_faces:
                        if nf in painted and nf not in seen:
                            seen.add(nf)
                            stack.append(nf)
            groups.append((verts, verts))
    elif polygon is not None and not polygon.is_empty and top_faces:
        groups = _snap_shoreline_verts(top_faces, _water_geom_to_local(map_obj, polygon))

    boxes = []
    max_raise = 0.0
    # Never sink a water surface through the model: keep two 0.2mm layers above the base
    floor_z = bottom_z + 0.4
    for move, ref in groups:
        target_z = max(statistics.median(v.co.z for v in ref) - insert, floor_z)
        xs, ys = [], []
        for v in move:
            max_raise = max(max_raise, target_z - v.co.z)
            v.co.z = target_z
            xs.append(v.co.x)
            ys.append(v.co.y)
        boxes.append(_local_box_to_world(map_obj, (min(xs), min(ys), max(xs), max(ys))))

    if boxes:
        bm.to_mesh(map_obj.data)
        map_obj.data.update()
    bm.free()
    print(f"  [flatten_terrain_water] flattened {len(boxes)} water bodies")
    _warn_water_flatten_raise(max_raise)
    return boxes


def _snap_shoreline_verts(top_faces, polygon):
    """For every top edge with one end inside a water part and the other
    outside, slide the end nearer to the shoreline crossing onto it (XY only).
    No faces or vertices are added; each vertex moves at most half an edge
    along one of its own edges, which keeps its surrounding faces unfolded.

    Vertices on the map outline (shared with side-wall faces) never move in
    XY, so the map shape is untouched. Water narrower than a face (no vertex
    inside it) is left as-is.

    `polygon` must already be in the mesh's local frame
    (_water_geom_to_local) -- everything here works on v.co directly.
    Returns [(verts_to_move, verts_for_median)] per water part.
    """
    import numpy as np  # type: ignore
    import shapely

    from . import geometry2d as _g2d

    parts = list(_g2d.iter_polygons(polygon))
    if not parts:
        return []
    top_set = set(top_faces)
    top_verts = list({v for f in top_faces for v in f.verts})
    world = np.array([(v.co.x, v.co.y) for v in top_verts], dtype=np.float64)

    # "Inside" includes vertices lying on the water boundary: coloring_main
    # clips the water to the map outline, so water reaching the map edge has
    # its boundary exactly on the terrain's edge vertices -- a strict `within`
    # would leave that whole edge row at land height.
    part_of = {}
    v_idx, k_idx = shapely.STRtree(parts).query(
        shapely.points(world[:, 0], world[:, 1]), predicate="dwithin", distance=0.01
    )
    for p, k in zip(v_idx.tolist(), k_idx.tolist()):
        part_of.setdefault(top_verts[p], k)
    if not part_of:
        return []

    # Edges leaving the water: exactly one end inside a part
    mixed = []
    for v, k in part_of.items():
        for e in v.link_edges:
            o = e.other_vert(v)
            if o not in part_of and any(f in top_set for f in e.link_faces):
                mixed.append((v, o, e, k))

    def _on_outline(v):
        return any(f not in top_set for f in v.link_faces)

    def _outline_edges(v):
        # Top-surface boundary edges: one top face, one side-wall face
        return [
            ed
            for ed in v.link_edges
            if any(f in top_set for f in ed.link_faces)
            and any(f not in top_set for f in ed.link_faces)
        ]

    def _slides_along_outline(v, e):
        """An outline vertex may only move along a straight stretch of the
        outline, via one of those outline edges -- the map shape stays exact."""
        eds = _outline_edges(v)
        if e not in eds or len(eds) != 2:
            return False
        d1 = eds[0].other_vert(v).co.xy - v.co.xy
        d2 = eds[1].other_vert(v).co.xy - v.co.xy
        if d1.length == 0 or d2.length == 0:
            return False
        return abs(d1.normalized().cross(d2.normalized())) < 1e-3

    # Crossing nearest to the inside end, against that part's own boundary
    best = {}  # vert -> (distance moved, x, y, part)
    for a, b, e, k in mixed:
        wa, wb = a.co, b.co
        hit = shapely.LineString([wa.xy, wb.xy]).intersection(parts[k].boundary)
        pts = shapely.get_coordinates(hit)
        if not len(pts):
            continue
        d = np.hypot(pts[:, 0] - wa.x, pts[:, 1] - wa.y)
        # Along the map edge the water boundary overlaps the outline edge, so
        # the hit is a segment starting at `a` itself -- its far end is the
        # real crossing. Drop hits at `a`'s own position.
        keep = d > 1e-6
        if not keep.any():
            continue
        pts, d = pts[keep], d[keep]
        x, y = pts[int(np.argmin(d))]
        L = (wb.xy - wa.xy).length
        if L <= 0:
            continue
        da = float(d.min())
        # Only ever the nearer end (moves at most half the edge)
        v, dist = (a, da) if da <= L - da else (b, L - da)
        if _on_outline(v) and not _slides_along_outline(v, e):
            continue
        if v not in best or dist < best[v][0]:
            best[v] = (dist, float(x), float(y), k)

    def _xy_area(f):
        c = [fv.co.xy for fv in f.verts]
        return 0.5 * sum(
            c[i].x * c[i - 1].y - c[i - 1].x * c[i].y for i in range(len(c))
        ) * -1.0

    # Apply shortest snaps first; skip one that would fold or crush any of the
    # vertex's faces (neighbouring snaps can pinch the same triangle).
    orig_area = {
        f: _xy_area(f) for v in best for f in v.link_faces if f in top_set
    }
    snapped = {}
    for v, (_unused, x, y, k) in sorted(best.items(), key=lambda it: it[1][0]):
        faces = [f for f in v.link_faces if f in top_set]
        old = v.co.copy()
        v.co.x, v.co.y = x, y
        if any(_xy_area(f) < 0.1 * orig_area[f] for f in faces):
            v.co = old
            continue
        snapped[v] = k

    groups = []
    for k in range(len(parts)):
        ref = [v for v, kk in part_of.items() if kk == k]
        if not ref:
            continue
        move = set(ref) | {v for v, kk in snapped.items() if kk == k}
        groups.append((move, ref))
    print(f"  [flatten_terrain_water] snapped {len(snapped)} shoreline verts")
    return groups


def cut_water_pocket(
    gen: GenerationContext, map_obj, polygon, insert, water_mat_index=None, follow_terrain=False
):
    """Recess already-flattened water by `insert` mm: subtract one prism per
    water part (floor at that part's water level minus insert) from the map.
    Gives a flat floor with vertical walls exactly along the shoreline.

    Must run after flatten_terrain_water -- the terrain inside each part is
    then level, so the prism cuts an even depth everywhere.

    `follow_terrain` (Insert with Flatten Water Surface off): the terrain is
    not level, so instead of a flat floor the cutter's floor is the map's own
    top surface shifted down by `insert` -- built as the prisms minus a sunk
    copy of the map. Same vertical walls, but the floor keeps every terrain
    bump, `insert` mm below where the surface was.

    Returns True if the pocket was cut.

    Walls get the land colour: in texture mode vertical faces are already
    pinned to the BASE anchor pixel (setup_paint_texture); in PAINT mode
    (`water_mat_index` given) walls are set to slot 0 (BASE), the floor to
    the water slot, and painted water faces left outside the pocket (the
    painted patch follows face centres, not the shoreline) back to BASE.

    Works in map_obj's local frame, cutter included (see
    _water_geom_to_local): built in absolute world coordinates, a small
    map's cutter lost the precision its _EDGE_EPS push past the side wall
    relies on, and the boolean silently cut nothing.
    """
    import numpy as np  # type: ignore
    import shapely

    from . import geometry2d as _g2d
    from .mesh_ops import _clean_solid_mesh, _extrude_flat_polygon, applyModifier

    if insert <= 0:
        return False
    # matrix_world is only refreshed on a depsgraph update: a Plate/Shell
    # lifts the map via location.z right before the elements are built, and
    # a stale matrix put the cutter plateThickness too low -- its floor then
    # landed below the map bottom and the pocket cut straight through.
    bpy.context.view_layer.update()
    parts = list(_g2d.iter_polygons(_water_geom_to_local(map_obj, polygon)))
    if not parts:
        return False

    bm = bmesh.new()
    bm.from_mesh(map_obj.data)
    bm.normal_update()
    all_z = [v.co.z for v in bm.verts]
    top_verts = list({v for f in bm.faces if f.normal.z > 0.05 for v in f.verts})
    world = np.array([tuple(v.co) for v in top_verts], dtype=np.float64)
    top_faces = [f for f in bm.faces if f.normal.z > 0.05]
    sample = top_faces[:: max(1, len(top_faces) // 2000)]
    face_size = statistics.median(
        max((e.verts[0].co.xy - e.verts[1].co.xy).length for e in f.edges)
        for f in sample
    ) if sample else 1.0
    # Original top surface, to tell the terrain-following pocket floor from
    # its walls once the boolean is done (PAINT recolouring below).
    surface_bvh = None
    if follow_terrain and water_mat_index is not None:
        from mathutils.bvhtree import BVHTree  # type: ignore

        surface_bvh = BVHTree.FromBMesh(bm)
    bm.free()
    if not len(world):
        return False
    map_top_z, map_bottom_z = max(all_z), min(all_z)

    # Water level per part = median of its (already flattened) top vertices
    v_idx, k_idx = shapely.STRtree(parts).query(
        shapely.points(world[:, 0], world[:, 1]), predicate="dwithin", distance=0.01
    )
    zs = {}
    for p, k in zip(v_idx.tolist(), k_idx.tolist()):
        zs.setdefault(k, []).append(world[p, 2])

    # Water clipped to the map outline shares the map's side wall exactly;
    # push those stretches a hair past it so the boolean never sees
    # coplanar walls (same trick as single_color_mode_mesh_remesh).
    _EDGE_EPS = 0.02
    edge_zone = None
    if gen.runtime.mapOutline is not None:
        # mapOutline is stored in the map's local frame already
        edge_zone = gen.runtime.mapOutline.boundary.buffer(_EDGE_EPS)

    # Texture mode: the rasterizer paints every pixel whose centre is inside
    # the water, so blue pixels reach up to ~0.7px past the shoreline, plus up
    # to half a pixel more from texture filtering. Grow the pocket by 1.5px so
    # the land rim starts beyond them; the extra floor strip reads land-
    # coloured, continuing the (land-coloured) wall.
    margin = 0.0
    texture = getattr(gen, "texture", None)
    if water_mat_index is None and texture is not None and texture.texResolution:
        extent = max(float(np.ptp(world[:, 0])), float(np.ptp(world[:, 1])))
        margin = 1.0 * extent / texture.texResolution

    verts, faces = [], []
    pocket_parts = []
    pocket_floors = []  # floor z per entry of pocket_parts
    taken = None  # grown pockets must not overlap (one closed cutter shell each)
    for k, part in enumerate(parts):
        if follow_terrain:
            # The sunk map copy carves the real floor out of this prism below
            floor = map_bottom_z + 0.4
        elif k not in zs:
            continue  # narrower than a face: nothing was flattened there
        else:
            floor = max(statistics.median(zs[k]) - insert, map_bottom_z + 0.4)
        if margin > 0:
            grown = part.buffer(margin)
            if taken is not None:
                grown = grown.difference(taken)
            taken = grown if taken is None else taken.union(grown)
            part = _g2d.validate(grown) or part
        if edge_zone is not None:
            touch = part.intersection(edge_zone)
            if not touch.is_empty:
                part = _g2d.validate(_g2d.union([part, touch.buffer(_EDGE_EPS)])) or part
        for poly in _g2d.iter_polygons(part):
            _extrude_flat_polygon(_g2d, poly, floor, map_top_z + 2.0, verts, faces)
            pocket_parts.append(poly)
            pocket_floors.append(floor)
    if not faces:
        return False

    mesh = bpy.data.meshes.new(f"{map_obj.name}_water_pocket")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    _clean_solid_mesh(mesh)
    cutter = bpy.data.objects.new(mesh.name, mesh)
    bpy.context.collection.objects.link(cutter)
    # Same transform as the map -> the boolean's relative transform is an
    # exact identity, no large-offset round trip through 32-bit floats.
    cutter.matrix_world = map_obj.matrix_world.copy()

    if follow_terrain:
        # Cutter = prisms minus the map sunk by `insert`: what stays is the
        # band between the sunk surface and the prism tops, so the pocket's
        # floor follows the terrain (clamped to the prism floor above the
        # map bottom). Sunk copy shares the map transform, like the cutter.
        sunk_mesh = map_obj.data.copy()
        sunk_mesh.transform(Matrix.Translation((0.0, 0.0, -insert)))
        sunk = bpy.data.objects.new(f"{map_obj.name}_water_sunk", sunk_mesh)
        bpy.context.collection.objects.link(sunk)
        sunk.matrix_world = map_obj.matrix_world.copy()
        smod = cutter.modifiers.new(name="WaterSunk", type="BOOLEAN")
        smod.operation = "DIFFERENCE"
        smod.object = sunk
        smod.solver = "MANIFOLD"
        applyModifier(cutter, smod)  # replaces (and frees) cutter's mesh
        mesh = cutter.data
        bpy.data.objects.remove(sunk, do_unlink=True)
        bpy.data.meshes.remove(sunk_mesh)
        if len(mesh.polygons) == 0:
            print("  [cut_water_pocket] terrain-following cutter failed -- no recess")
            bpy.data.objects.remove(cutter, do_unlink=True)
            bpy.data.meshes.remove(mesh)
            return False

    n_before = len(map_obj.data.polygons)
    backup = map_obj.data.copy()
    mod = map_obj.modifiers.new(name="WaterPocket", type="BOOLEAN")
    mod.operation = "DIFFERENCE"
    mod.object = cutter
    mod.solver = "MANIFOLD"
    applyModifier(map_obj, mod)
    bpy.data.objects.remove(cutter, do_unlink=True)
    bpy.data.meshes.remove(mesh)

    if len(map_obj.data.polygons) == 0:
        # MANIFOLD fails by emptying the result -- keep the flattened map instead
        print("  [cut_water_pocket] boolean failed -- keeping flattened water without recess")
        failed = map_obj.data
        map_obj.data = backup
        bpy.data.meshes.remove(failed)
        return False
    bpy.data.meshes.remove(backup)

    if water_mat_index is not None:
        pocket = shapely.union_all(pocket_parts)
        rim_zone = pocket.buffer(2 * face_size)
        shapely.prepare(pocket)
        shapely.prepare(rim_zone)
        wall_zone = pocket.boundary.buffer(0.05)
        shapely.prepare(wall_zone)
        pocket_tree = shapely.STRtree(pocket_parts)
        me = map_obj.data
        min_floor_z = map_bottom_z + 0.4

        def _floor_at(x, y):
            # follow_terrain: the original surface below (x, y), sunk by insert
            hit = surface_bvh.ray_cast(Vector((x, y, map_top_z + 10.0)), Vector((0.0, 0.0, -1.0)))
            if hit[0] is None:
                return None
            return max(hit[0].z - insert, min_floor_z)
        for f in me.polygons:
            c = f.center
            nz = f.normal.z
            if nz > 0.05:
                if shapely.contains_xy(pocket, c.x, c.y):
                    # Floor only if the face actually sits at its pocket's floor
                    # level: where the wall runs through snapped shoreline
                    # vertices the boolean can leave leaning wall triangles
                    # that face partly upward -- those are wall, i.e. land.
                    if surface_bvh is not None:
                        # Every vertex at the sunk surface (a rim vertex at
                        # the original height makes it a leaning wall)
                        on_floor = True
                        for i in f.vertices:
                            co = me.vertices[i].co
                            fz = _floor_at(co.x, co.y)
                            if fz is not None and co.z > fz + 1e-3:
                                on_floor = False
                                break
                    else:
                        hit = pocket_tree.query(shapely.Point(c.x, c.y), predicate="intersects")
                        floor_z = min(pocket_floors[i] for i in hit) if len(hit) else None
                        top_z = max(me.vertices[i].co.z for i in f.vertices)
                        on_floor = floor_z is not None and top_z <= floor_z + 1e-3
                    if on_floor:
                        f.material_index = water_mat_index  # pocket floor
                    else:
                        f.material_index = 0  # leaning wall -> land
                elif f.material_index == water_mat_index and shapely.contains_xy(rim_zone, c.x, c.y):
                    f.material_index = 0  # painted water left outside the pocket
            elif abs(nz) < 0.1 and shapely.contains_xy(wall_zone, c.x, c.y):
                f.material_index = 0  # pocket wall -> land
        me.update()
    print(
        f"  [cut_water_pocket] recessed {len(pocket_parts)} water parts by {insert}mm "
        f"({n_before} -> {len(map_obj.data.polygons)} faces)"
        + (" following the terrain" if follow_terrain else "")
    )
    return True


def water_insert_margin(tp3d):
    """How much of Extra Map Height (mm) Water Insert must leave."""
    from .. import constants as _const  # deferred to avoid circular import at load time

    from ..props import single_extruder_active  # deferred to avoid circular import at load time

    if own_modes.element_mode(tp3d, "WATER") == own_modes.SINGLE or single_extruder_active(tp3d):
        return _const.WATER_INSERT_MARGIN_SINGLE
    return _const.WATER_INSERT_MARGIN


def effective_water_insert(tp3d):
    """col_wInsert capped to minThickness - water_insert_margin (never
    negative) -- deeper would sink the water through the bottom of the map.
    Independent of Flatten Water Surface: without flattening the water keeps
    following the terrain, just sunk by this amount."""
    margin = water_insert_margin(tp3d)
    cap = max(0.0, tp3d.minThickness - margin)
    if tp3d.col_wInsert > cap:
        print(f"  [water insert] {tp3d.col_wInsert}mm capped to {cap}mm (Extra Map Height {tp3d.minThickness}mm)")
        # add_warning collapses duplicates, so calling this per water body/tile is fine
        water_insert = tp3d.col_wInsert
        extra_map_height = margin
        _progress.WarningsOverlay.add_warning(
            _rpt("Water Insert {water_insert:g}mm is deeper than Extra Map Height allows -- capped to {cap:g}mm (Extra Map Height -{extra_map_height:g}mm)").format(
                water_insert=water_insert,
                cap=cap,
                extra_map_height=extra_map_height,
            ),
            "warn",
        )
    return min(tp3d.col_wInsert, cap)


def water_lowered_surface(map_obj, water_obj=None, ocean_obj=None):
    """Multi Extruder Mode: a temporary copy of `map_obj` whose top surface
    sits where the water/ocean pieces' tops will end up, or None if neither
    Flatten Water Surface nor Insert moves the water.

    Paint on Map recesses the map itself (cut_water_pocket) before buildings
    and roads are draped onto it, so they follow the water down. Multi
    Extruder only sinks the separate water pieces later, in
    _apply_multi_extruder_booleans, so buildings and roads sampled from the
    pristine map floated at the old water level. They sample this copy
    instead -- water flattened to each body's median (like coloring_main
    flattens the piece) and sunk by the Insert; ocean only sunk (it is never
    flattened). The caller removes the copy.
    """
    from . import geometry2d as _g2d

    tp3d = bpy.context.scene.tp3d
    flatten = bool(tp3d.col_wFlattenTop)
    insert = effective_water_insert(tp3d)
    if not flatten and insert <= 0:
        return None
    jobs = []  # (world footprint, flatten?)
    for obj, can_flatten in ((water_obj, flatten), (ocean_obj, False)):
        if obj is None or getattr(obj, "type", None) != "MESH":
            continue
        if not can_flatten and insert <= 0:
            continue
        fp = _g2d.footprint_with_holes(obj, down_only=True)
        if fp is not None and not fp.is_empty:
            jobs.append((fp, can_flatten))
    if not jobs:
        return None

    surface = map_obj.copy()
    surface.data = map_obj.data.copy()
    surface.name = map_obj.name + "_water_surface"
    bpy.context.collection.objects.link(surface)

    bm = bmesh.new()
    bm.from_mesh(surface.data)
    bm.normal_update()
    # Same floor as flatten_terrain_water: two 0.2mm layers above the base.
    floor_z = min(v.co.z for v in bm.verts) + 0.4 if bm.verts else 0.0
    moved = False
    for fp, do_flatten in jobs:
        top_faces = [f for f in bm.faces if f.normal.normalized().z > 0.05]
        if not top_faces:
            break
        for move, ref in _snap_shoreline_verts(top_faces, _water_geom_to_local(surface, fp)):
            if do_flatten:
                target = max(statistics.median(v.co.z for v in ref) - insert, floor_z)
                for v in move:
                    v.co.z = target
            else:
                for v in move:
                    v.co.z = max(v.co.z - insert, floor_z)
            moved = moved or bool(move)
        bm.normal_update()
    bm.to_mesh(surface.data)
    surface.data.update()
    bm.free()
    if not moved:
        bpy.data.objects.remove(surface, do_unlink=True)
        return None
    return surface


def _warn_water_flatten_raise(max_raise):
    """Warn (once per generation -- add_warning collapses duplicates) when
    Flatten Water Surface lifted any water vertex by more than
    WATER_FLATTEN_RAISE_WARN mm."""
    from .. import constants as _const  # deferred to avoid circular import at load time

    if max_raise <= _const.WATER_FLATTEN_RAISE_WARN:
        return
    print(f"  [flatten water] raised water by up to {max_raise:.2f}mm")
    # Fixed text (no per-body amount) so add_warning collapses it to one entry.
    _progress.WarningsOverlay.add_warning(
        _rpt("Flatten Water Surface is still enabled -- it raised some water by more than {threshold:g}mm").format(
            threshold=_const.WATER_FLATTEN_RAISE_WARN
        ),
        "warn",
    )


def _flatten_painted_water(gen: GenerationContext, map_obj, polygon, mat_index=None):
    """Flatten the water (painted faces via `mat_index`, else the texture
    `polygon`) if Flatten Water Surface is on, recess it by the scene's Insert
    with cut_water_pocket (terrain-following floor when not flattened), then
    re-snap any trail curve that crosses it -- the trail was raycast onto the
    terrain before the elements were built and would otherwise float above (or
    sink into) the new water level."""
    from .mesh_ops import (
        RaycastCurveToMesh,  # deferred to avoid circular import at load time
    )

    tp3d = bpy.context.scene.tp3d
    insert = effective_water_insert(tp3d)
    if tp3d.col_wFlattenTop:
        boxes = flatten_terrain_water(
            map_obj,
            polygon=None if mat_index is not None else polygon,
            mat_index=mat_index,
        )
        if boxes and insert > 0 and polygon is not None:
            cut_water_pocket(gen, map_obj, polygon, insert, water_mat_index=mat_index)
    else:
        # Insert without flattening: the pocket floor follows the terrain,
        # sunk by `insert`, instead of sitting at one level per water body.
        boxes = []
        if insert > 0 and polygon is not None and not polygon.is_empty:
            if cut_water_pocket(
                gen, map_obj, polygon, insert,
                water_mat_index=mat_index, follow_terrain=True,
            ):
                from . import geometry2d as _g2d

                boxes = [p.bounds for p in _g2d.iter_polygons(polygon)]
    if not boxes or not gen.settings.overwritePathElevation:
        return

    from .io_gpx import trail_snaps_to_terrain  # deferred to avoid circular import at load time

    curves = []
    for crv in [gen.runtime.curveObj, *(gen.runtime.curveObjs or [])]:
        # IGC trails keep their own elevation: no re-snap over the pocket.
        if (
            crv is not None
            and crv.type == "CURVE"
            and crv not in curves
            and trail_snaps_to_terrain(crv, True)
        ):
            curves.append(crv)
    for crv in curves:
        cmw = crv.matrix_world
        crosses = False
        for spline in crv.data.splines:
            pts = spline.bezier_points if spline.type == "BEZIER" else spline.points
            for p in pts:
                w = cmw @ p.co.xyz
                if any(x0 <= w.x <= x1 and y0 <= w.y <= y1 for x0, y0, x1, y1 in boxes):
                    crosses = True
                    break
            if crosses:
                break
        if crosses:
            RaycastCurveToMesh(crv, map_obj)


def _flatten_painted_ocean(gen: GenerationContext, map_obj, polygon):
    """Ocean counterpart of coloring_main's own WATER flatten + Insert call
    (Paint on Map / texture mode). The ocean is built by createOcean /
    createOceanFromWaterPolygons instead of coloring_main, so it needs its
    own hook for the Water group's Flatten/Insert settings to reach it.

    PAINT mode must call this after the ocean was painted onto map_obj (it
    finds the ocean faces by the WATER material slot); texture mode before
    the paint texture is generated, same as the WATER call.
    """
    tp3d = bpy.context.scene.tp3d
    if polygon is None or polygon.is_empty:
        return
    gen.runtime.paintedRegions["OCEAN"] = polygon
    if not (tp3d.col_wFlattenTop or tp3d.col_wInsert > 0):
        return
    if gen.texture.useTexture:
        _flatten_painted_water(gen, map_obj, polygon)
        return
    # Lakes/rivers share this slot -- re-flattening their already-flat
    # patches with no insert of their own is a no-op, and cut_water_pocket
    # only recesses the ocean polygon's own parts.
    water_idx = map_obj.data.materials.find("WATER")
    if water_idx >= 0:
        _flatten_painted_water(gen, map_obj, polygon, mat_index=water_idx)


def color_map_faces_by_terrain(map_obj, terrain_obj, up_threshold=0.05, touch=False):
    """
    Colors faces of map_obj that fall inside the 2D XY footprint of terrain_obj.

    Builds a Shapely polygon from the terrain object's XY projection and checks
    each upward-facing map face center against it — no BVH or ray casting involved.

    up_threshold = dot(normal, Z) must be greater than this value.

    touch: color every face the footprint touches instead of only those whose
    center lies inside it -- for thin lines (the line Extras), which are often
    narrower than one map face and would otherwise come out dashed or vanish.
    """
    from . import geometry2d as _g2d
    from .mesh_ops import (
        recalculateNormals,  # deferred to avoid circular import at load time
    )

    if map_obj.type != "MESH" or terrain_obj.type != "MESH":
        print("Both inputs must be mesh objects.")
        return

    recalculateNormals(map_obj)

    _t_footprint = time.time()
    footprint = _g2d.footprint_with_holes(terrain_obj)
    if footprint is None or footprint.is_empty:
        print("  [color_faces] terrain footprint is empty — nothing to paint")
        return
    print(f"  [color_faces] footprint build: {time.time() - _t_footprint:.3f}s")

    prepared = _g2d.prep(footprint)

    map_mesh = map_obj.data
    bm = bmesh.new()
    bm.from_mesh(map_mesh)
    bm.faces.ensure_lookup_table()
    mw_map = map_obj.matrix_world

    # Get or create a material for terrain color
    if terrain_obj.active_material:
        mat = terrain_obj.active_material
    else:
        mat = bpy.data.materials.new(name="TerrainColor")
        terrain_obj.data.materials.append(mat)

    if mat.name not in [m.name for m in map_mesh.materials if m is not None]:
        map_mesh.materials.append(mat)
    mat_index = map_mesh.materials.find(mat.name)

    up = Vector((0, 0, 1))
    colored_count = 0

    _t_loop = time.time()
    prepared_near = None
    if touch:
        # Cheap center test against the footprint grown by one face radius
        # first; only those candidates pay for the exact face intersection.
        _radius = 0.0
        for f in bm.faces[: min(len(bm.faces), 500)]:
            _c = f.calc_center_median()
            _radius = max(_radius, max((v.co - _c).length for v in f.verts))
        _scale = max(mw_map.to_scale()[:2])
        prepared_near = _g2d.prep(footprint.buffer(_radius * _scale * 1.5))
    i = 0
    for i, f in enumerate(bm.faces):
        if f.normal.normalized().dot(up) > up_threshold:
            center = mw_map @ f.calc_center_median()
            point = _g2d.Point(center.x, center.y)
            if prepared.contains(point):
                hit = True
            elif prepared_near is not None and prepared_near.contains(point):
                ring = [(mw_map @ v.co)[:2] for v in f.verts]
                hit = len(ring) >= 3 and prepared.intersects(Polygon(ring))
            else:
                hit = False
            if hit:
                f.material_index = mat_index
                colored_count += 1
    print(
        f"  [color_faces] loop: {time.time() - _t_loop:.3f}s  ({i + 1} faces checked, {colored_count} colored)"
    )

    bm.to_mesh(map_mesh)
    bm.free()
    print(
        f"Colored {colored_count} faces on {map_obj.name} based on {terrain_obj.name}"
    )


def plateInsert(plate, map):
    """Cut a footprint-shaped cavity into the top of the plate so the map
    sits down into it by `plateInsertValue` millimeters.

    Built from the map's stored canonical WKT outline (`map_polygon_wkt`),
    NOT from its mesh. The mesh is a solidified heightfield: its bottom
    follows the terrain rather than sitting on a flat plane, it's made of
    tens of thousands of tessellation slivers, and normal-direction
    selection can't reliably reduce it to "just the bottom faces" on any
    mesh with a non-manifold seam -- which every SVG import has. The WKT
    is a single clean 2D polygon that predates all of that, so the
    cutter comes out as a clean prism every time.

    The cavity is flat-bottomed rather than conforming to the map's
    underside. That's a deliberate trade: flat cavities have predictable
    depth, print without thin floors under terrain peaks, and -- most
    importantly -- work on every shape, whereas the terrain-conforming
    approach only worked when normal-based bottom selection happened to
    succeed.
    """
    from shapely import wkt
    from shapely.affinity import rotate as shp_rotate

    from . import geometry2d as g2d
    from .mesh_ops import recalculateNormals
    from .plate import _build_prism

    tp3d = bpy.context.scene.tp3d
    tol = tp3d.tolerance
    dist = tp3d.plateInsertValue
    shape_rotation = tp3d.shapeRotation

    if dist <= 0:
        return

    if "map_polygon_wkt" not in map:
        print("[plateInsert] map has no map_polygon_wkt -- aborting.")
        return

    poly = wkt.loads(map["map_polygon_wkt"])
    if poly is None or poly.is_empty:
        print("[plateInsert] map WKT is empty -- aborting.")
        return

    # The WKT is stored pre-rotation: build_mesh_from_polygon writes it
    # before _rg_create_map_object's transform_apply bakes shapeRotation
    # into the mesh data. Apply the same rotation here so the cutter's
    # XY footprint lines up with the visible map -- around (0, 0), the pivot
    # transform_apply uses (the centroid differs for off-center outlines).
    if shape_rotation:
        poly = shp_rotate(poly, shape_rotation, origin=(0, 0))

    # Buffer outward by tolerance for a uniform clearance ring around the
    # map footprint. Mitre join keeps polygon corners crisp; the same
    # mitre_limit that un-spiked the plate bevel.
    if tol > 0:
        poly = g2d.validate(poly.buffer(tol, join_style="mitre", mitre_limit=2.0))
        if poly is None or poly.is_empty:
            print("[plateInsert] WKT buffer produced empty geometry -- aborting.")
            return

    # --- Cutter's Z span, in world space ---
    # Cavity floor = plate's world top minus the requested insert depth.
    # Cutter extends from there up past the plate top by a 1-unit margin
    # so the boolean sees clean, non-coincident caps at both ends.
    bpy.context.view_layer.update()
    plate_top_z = max((plate.matrix_world @ v.co).z for v in plate.data.vertices)

    cavity_floor_z = plate_top_z - dist
    cutter_height = (plate_top_z + 1.0) - cavity_floor_z
    print(
        f"[plateInsert] top={plate_top_z:.2f} "
        f"floor={cavity_floor_z:.2f} "
        f"cutter_span=[{cavity_floor_z:.2f}, {cavity_floor_z + cutter_height:.2f}]"
    )

    cutter = _build_prism(poly, cutter_height, 0.0, "_PlateInsert_Cutter")
    if cutter is None:
        print("[plateInsert] failed to build cutter prism -- aborting.")
        return

    # Position the cutter's local z=0 at the cavity floor and align its
    # XY with the map's footprint. Map and plate were both placed by the
    # same transform_MapObject call so their origins coincide in XY.
    cutter.location = (
        map.location.x,
        map.location.y,
        cavity_floor_z,
    )

    recalculateNormals(cutter)

    # --- Boolean difference ---
    bpy.ops.object.select_all(action="DESELECT")
    plate.select_set(True)
    bpy.context.view_layer.objects.active = plate

    mod = plate.modifiers.new(name="Boolean", type="BOOLEAN")
    mod.operation = "DIFFERENCE"
    mod.solver = "MANIFOLD"
    mod.object = cutter

    try:
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except RuntimeError as exc:
        print(f"[plateInsert] MANIFOLD solver failed: {exc!r}")
        print("[plateInsert] retrying with EXACT solver...")
        mod.solver = "EXACT"
        bpy.ops.object.modifier_apply(modifier=mod.name)

    if not bpy.app.debug:
        bpy.data.objects.remove(cutter, do_unlink=True)
    else:
        cutter.name = "_PlateInsert_Cutter_DEBUG"

    recalculateNormals(plate)


# ---------------------------------------------------------------------------
# Coastline polygon construction helpers
# ---------------------------------------------------------------------------


def _rdp_simplify(points, epsilon):
    """Ramer-Douglas-Peucker polyline simplification.

    Reduces a dense list of (x, y) points to a subset that deviates by at
    most *epsilon* Blender units from the original path.  This is essential
    before feeding coastline chains into the Manifold boolean solver, which
    can crash on polygons with thousands of nearly-collinear vertices.
    """
    if len(points) < 3:
        return list(points)
    x1, y1 = points[0]
    x2, y2 = points[-1]
    dx, dy = x2 - x1, y2 - y1
    length = math.sqrt(dx * dx + dy * dy)
    if length == 0:
        dists = [math.sqrt((px - x1) ** 2 + (py - y1) ** 2) for px, py in points[1:-1]]
    else:
        dists = [
            abs(dy * (px - x1) - dx * (py - y1)) / length for px, py in points[1:-1]
        ]
    idx = max(range(len(dists)), key=lambda i: dists[i])
    if dists[idx] > epsilon:
        left = _rdp_simplify(points[: idx + 2], epsilon)
        right = _rdp_simplify(points[idx + 1 :], epsilon)
        return left[:-1] + right
    return [points[0], points[-1]]


def _close_chain_with_bbox(chain, bbox_bl):
    """Keep the legacy single-chain coastline helper for callers and tests."""
    polys = _polygonize_ocean_faces([chain], [], bbox_bl)
    if not polys:
        return None
    biggest = max(polys, key=lambda polygon: polygon.area)
    return list(biggest.exterior.coords)


def _polygonize_ocean_faces(open_chains, closed_loops, bbox_bl, rdp_eps=0.0):
    """Build the ocean region(s) for one tile directly from coastline chains.

    Returns a list of Shapely Polygons -- the ocean, already including
    interior rings (holes) wherever land sits inside water. No separate
    "subtract the islands" step is needed: polygonize() returns every
    enclosed face (ocean AND land) as its own simple polygon, and unioning
    together only the faces tagged "ocean" naturally leaves a hole wherever
    an untagged land face sits inside that union.

    Simplification preserves topology across all chains, and water-side
    probes stay within local edge clearance so narrow straits remain water.

    open_chains  -- chains crossing the tile boundary, in OSM land-is-left
                    direction (land on the left of travel, ocean on the right)
    closed_loops -- island/landmass loops fully or partially inside the tile
    bbox_bl      -- (min_x, min_y, max_x, max_y) in local Blender space
    rdp_eps      -- simplification tolerance; 0 to skip
    """
    min_x, min_y, max_x, max_y = bbox_bl
    if max_x <= min_x or max_y <= min_y:
        # Degenerate bbox — scaleHor is 0, or min/max lat or lon are identical.
        print(
            f"  [ocean] WARNING: degenerate bbox_bl {bbox_bl!r} — skipping ocean polygon"
        )
        return []
    tile_box = box(min_x, min_y, max_x, max_y)

    lines = []
    for c in list(open_chains) + list(closed_loops):
        if len(c) < 2:
            continue
        ln = LineString(c)
        if ln.is_empty or ln.length == 0:
            continue
        lines.append(ln)
    if not lines:
        return []

    # Clip first, then simplify — simplifying before clipping can collapse a
    # long chain to just its (outside-bbox) endpoints, making it miss the bbox.
    clipped = []
    for ln in lines:
        c = clip_by_rect(ln, min_x, min_y, max_x, max_y)
        if c.is_empty:
            continue
        if c.geom_type == "LineString":
            clipped.append(c)
        elif c.geom_type == "MultiLineString":
            clipped.extend(g for g in c.geoms if not g.is_empty)
    if not clipped:
        return []
    if rdp_eps > 0:
        # Simplify together so a mainland shortcut cannot swallow nearby islands.
        # GEOS may hand back a single LineString (or empty) instead of a Multi.
        simplified = MultiLineString(clipped).simplify(rdp_eps)
        if simplified.is_empty:
            return []
        if simplified.geom_type == "LineString":
            clipped = [simplified]
        else:
            clipped = [g for g in simplified.geoms if not g.is_empty]

    boundary = tile_box.boundary
    noded = union_all(clipped + [boundary])
    faces = list(polygonize(noded))
    if not faces:
        return []

    from shapely.strtree import STRtree

    tree = STRtree(faces)
    eps = max(max_x - min_x, max_y - min_y, 1.0) * 1e-4

    segments = []
    probe_indices = []
    for ln in clipped:
        coords = list(ln.coords)
        step = max(1, len(coords) // 6)
        for i, (p1, p2) in enumerate(zip(coords, coords[1:])):
            if p1 == p2:
                continue
            if i % step == 0:
                probe_indices.append(len(segments))
            segments.append(LineString([p1, p2]))
    corners = list(boundary.coords)
    segments.extend(LineString([p1, p2]) for p1, p2 in zip(corners, corners[1:]))
    segment_tree = STRtree(segments)

    def _right_probe(segment_idx):
        p1, p2 = segments[segment_idx].coords
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        length = math.hypot(dx, dy)
        mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
        midpoint = Point(mx, my)
        distance = eps
        # A tile-sized offset can jump across a narrow strait onto mainland.
        # Stay within half the clearance to every other coast/tile edge.
        for idx in segment_tree.query(box(mx - eps, my - eps, mx + eps, my + eps)):
            if int(idx) != segment_idx:
                distance = min(distance, midpoint.distance(segments[int(idx)]) / 2.0)
        if distance == 0:
            return None
        nx, ny = dy / length, -dx / length  # right-hand normal of travel dir
        return Point(mx + nx * distance, my + ny * distance)

    ocean_idx = set()
    for segment_idx in probe_indices:
        probe = _right_probe(segment_idx)
        if probe is None:
            continue
        # STRtree predicate kwarg is broken in Blender's Shapely build;
        # use bbox-only query then filter manually.
        for idx in tree.query(probe):
            if faces[int(idx)].contains(probe):
                ocean_idx.add(int(idx))

    if not ocean_idx:
        return []

    ocean_polys = [faces[i] for i in ocean_idx]

    # Small land pockets below the configured minimum area aren't worth
    # cutting as real holes -- fold them back into the ocean instead of
    # excluding them. Replaces the old min_area island-skip logic in
    # _contained_islands.
    tp3d_ctx = getattr(bpy.context.scene, "tp3d", None)
    min_area = getattr(tp3d_ctx, "el_oMinIslandArea", 4.0)
    for i, f in enumerate(faces):
        if i in ocean_idx:
            continue
        if f.area < min_area:
            ocean_polys.append(f)

    merged = union_all(ocean_polys)

    from . import geometry2d as _g2d  # deferred, matches your existing convention

    merged = _g2d.validate(merged)
    if merged is None or merged.is_empty:
        return []
    return list(_g2d.iter_polygons(merged, min_area=1.0))


def _stitch_coastline_chains(raw_chains, tol=0.0001):
    """Stitch open coastline way fragments into longer chains and closed loops.

    OSM delivers coastline as directed open-ended way segments whose endpoints
    abut where ways were split for editing.  This function joins them
    end-to-start whenever the gap is within *tol* Blender units.

    Returns
    -------
    open_chains  : list of [(x,y), …]  — chains that still start/end on the
                   map-tile boundary (neither endpoint meets the other)
    closed_loops : list of [(x,y), …]  — chains whose first ≈ last point
                   (islands, peninsulas fully inside the tile)
    """
    if not raw_chains:
        return [], []

    chains = [list(c) for c in raw_chains]

    # Greedy closest-match stitch: for each chain A, find the chain B whose
    # endpoint is closest to A's last point (within tol), then merge.  Using
    # closest rather than first-found prevents wrong joins when multiple short
    # segments are near each other in large fetch areas.
    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(chains):
            a = chains[i]
            ax, ay = a[-1]
            best_dist = tol
            best_j = -1
            best_reversed = False
            for j in range(len(chains)):
                if j == i:
                    continue
                b = chains[j]
                bx0, by0 = b[0]
                bxe, bye = b[-1]
                d_start = math.sqrt((ax - bx0) ** 2 + (ay - by0) ** 2)
                d_end = math.sqrt((ax - bxe) ** 2 + (ay - bye) ** 2)
                if d_start < best_dist:
                    best_dist = d_start
                    best_j = j
                    best_reversed = False
                if d_end < best_dist:
                    best_dist = d_end
                    best_j = j
                    best_reversed = True
            if best_j != -1:
                b = chains[best_j]
                if best_reversed:
                    chains[i] = a + list(reversed(b[:-1]))
                else:
                    chains[i] = a + b[1:]
                chains.pop(best_j)
                if best_j < i:
                    i -= 1
                changed = True
            else:
                i += 1

    closed_loops = []
    open_chains = []
    for c in chains:
        if len(c) < 3:
            continue
        dx = c[0][0] - c[-1][0]
        dy = c[0][1] - c[-1][1]
        if math.sqrt(dx * dx + dy * dy) < tol:
            closed_loops.append(c)
        else:
            open_chains.append(c)

    return open_chains, closed_loops

def _diagnose_polygon(geom, label=""):
    """DEBUG-ONLY: report whether *geom* is a valid simple polygon.

    Replaces the old O(n^2) hand-rolled edge-crossing counter (which gave up
    above 4000 points -- see the original comment). is_valid / explain_validity
    are GEOS-indexed, not brute-force pairwise, so there's no size ceiling:
    this scales to an un-simplified coastline of any length.
    """
    if not bpy.app.debug:
        return
    n = len(geom.exterior.coords) if isinstance(geom, Polygon) else "?"
    if geom.is_valid:
        print(f"    [poly-diag] {label}: {n} pts | SIMPLE (ok)")
    else:
        from shapely.validation import explain_validity

        print(f"    [poly-diag] {label}: {n} pts | INVALID -- {explain_validity(geom)}")

def _debug_add_polyline(name, pts2d, z=0.0, offset=(0.0, 0.0, 0.0)):
    """Add an edge-only polyline to the TP3D_Debug collection (only when bpy.app.debug)."""
    if not bpy.app.debug:
        return
    from .primitives import col_create_line_mesh  # deferred

    coll = bpy.data.collections.get("TP3D_Debug")
    if coll is None:
        coll = bpy.data.collections.new("TP3D_Debug")
        bpy.context.scene.collection.children.link(coll)
    pts3d = [(x, y, z) for x, y in pts2d]
    obj = col_create_line_mesh(f"_DEBUG_{name}", pts3d)
    if obj is None:
        return
    obj.location = offset
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    coll.objects.link(obj)


def _taubin_smooth_ocean_polys(ocean_polys, bbox_bl):
    """Taubin-smooth ocean-face polygons, pinning vertices on the tile bbox
    edge so adjacent tiles keep stitching together seamlessly -- only
    interior coastline/island edges actually move. Shared by every ocean
    source (Overpass coastline chains via _smoothed_ocean_polys, and the
    global water-polygon dataset via createOceanFromWaterPolygons) so the
    col_osmSmoothing setting behaves identically regardless of which path
    built the polygon.
    """
    from . import geometry2d as _g2d

    _strength = getattr(
        getattr(bpy.context.scene, "tp3d", None), "col_osmSmoothing", 0.0
    )
    _smooth_steps = int(_strength * 20)
    if not ocean_polys or _smooth_steps <= 0:
        return ocean_polys

    _smoothed_polys = []
    for _poly_idx, poly in enumerate(ocean_polys):
        smoothed = _g2d.smooth_polygon_taubin_bbox_pinned(
            poly,
            bbox_bl,
            steps=_smooth_steps,
            spacing=_g2d.taubin_spacing(_strength),
            debug_name=f"ocean_{_poly_idx:03d}",
        )
        # force=True: splits self-touching rings (figure-8 pinch points
        # from Taubin) without touching already-valid unrelated polygons.
        _smoothed_polys.extend(
            p
            for p in (
                _g2d.validate(part, force=True) for part in _g2d.iter_polygons(smoothed)
            )
            if p is not None and not p.is_empty
        )
    if not _smoothed_polys:
        return ocean_polys
    return list(_g2d.iter_polygons(_g2d.union(_smoothed_polys), min_area=1.0))


def resolve_coast_simplify(smoothing: float, explicit: float) -> float:
    """Use a positive explicit tolerance verbatim, otherwise derive it from smoothing."""
    from .. import constants as const

    if explicit > 0.0:
        return explicit
    s = min(max(smoothing, 0.0), 1.0)
    return const.COAST_SIMPLIFY_BASE + const.COAST_SIMPLIFY_SLOPE * s


def _ocean_rdp_epsilon(tp3d):
    return resolve_coast_simplify(
        getattr(tp3d, "col_osmSmoothing", 0.0),
        getattr(tp3d, "el_oRdpEpsilon", 0.0),
    )


def _smoothed_ocean_polys(open_chains, closed_loops, bbox_bl, rdp_eps):
    """Build closed ocean-face polygons from coastline chains and Taubin-smooth
    them, pinning vertices on the tile bbox edge so adjacent tiles keep
    stitching together seamlessly -- only interior coastline/island edges
    actually move. Shared by the mesh (_build_ocean_mesh) and texture-paint
    (createOcean's useTexture branch) code paths.

    Smoothing must happen AFTER polygonization since Taubin needs closed
    rings, and _polygonize_ocean_faces() is the first point where the
    coastline chains have become closed ocean-face rings.
    """
    ocean_polys = _polygonize_ocean_faces(
        open_chains, closed_loops, bbox_bl, rdp_eps=rdp_eps
    )
    return _taubin_smooth_ocean_polys(ocean_polys, bbox_bl)


def _build_ocean_mesh(open_chains, closed_loops, bbox_bl, tile, gen=None):
    """Build the flat ocean mesh object from stitched coastline chains.

    *open_chains*  : chains that cross the tile boundary
    *closed_loops* : island/peninsula loops fully or partially inside the tile
    *bbox_bl*      : (min_x, min_y, max_x, max_y) in Blender local space
    *tile*         : the map mesh object (kept for signature compatibility;
                      unused here, same as the original)
    *gen*          : leaves room for its drawn elements (drawn.py)

    Returns a Blender mesh object or None.
    """
    from . import geometry2d as _g2d
    from .mesh_ops import merge_objects  # deferred to avoid circular import

    min_x, min_y, max_x, max_y = bbox_bl

    rdp_eps = _ocean_rdp_epsilon(getattr(bpy.context.scene, "tp3d", None))
    if bpy.app.debug:
        print(f"    [ocean mesh] coastline RDP epsilon = {rdp_eps}")

    ocean_polys = _smoothed_ocean_polys(open_chains, closed_loops, bbox_bl, rdp_eps)
    if ocean_polys and gen is not None:
        ocean_polys = _drawn.beside_ocean(gen, ocean_polys)
        if not ocean_polys:
            return None

    if not ocean_polys:
        if not open_chains and not closed_loops:
            # No coastline data at all: the tile is 100% open ocean with no
            # holes to cut. Build a flat quad directly rather than routing a
            # plain rectangle through Shapely + earcut -- unnecessary
            # overhead, and earcut always splits even a convex quad into 2
            # triangles, which is avoidable here. Same fast path as before.
            outer = [(min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y)]
            mesh = bpy.data.meshes.new("_OceanFace")
            ocean_obj = bpy.data.objects.new("_OceanFace", mesh)
            bpy.context.collection.objects.link(ocean_obj)
            mesh.from_pydata([(x, y, 0.0) for x, y in outer], [], [[0, 1, 2, 3]])
            mesh.update()
        else:
            return None
    else:
        face_meshes = []
        for poly in ocean_polys:
            if bpy.app.debug:
                _diagnose_polygon(poly, "ocean face")
            for part in _g2d.iter_polygons(poly, min_area=1.0):
                m = _g2d.polygon_to_mesh("_OceanFace", part)
                if m is not None:
                    face_meshes.append(m)
        if not face_meshes:
            return None
        ocean_obj = (
            merge_objects(face_meshes) if len(face_meshes) > 1 else face_meshes[0]
        )

    if not ocean_obj or len(ocean_obj.data.vertices) == 0:
        return None

    ocean_obj.name = "Ocean"
    # Vertices are already in absolute Mercator coordinates -- keep origin at
    # world zero (same reasoning as the original: copying tile.location here
    # would double-count the offset).
    ocean_obj.location = (0.0, 0.0, 0.0)
    ocean_obj["_tp3d_is_ocean"] = True

    return ocean_obj


def _stamp_ocean_metadata(ocean_obj):
    """Give the ocean piece the same metadata coloring_main writes on every
    other area element. It is built outside coloring_main, and without
    "Object type"/"Addon" the Post-processing page, Multi Tile export and the
    color styles don't recognise it as part of the map. Ocean shares the
    WATER role (material, color, Insert)."""
    from .metadata import writeMetadata  # deferred to avoid circular import at load time

    writeMetadata(ocean_obj, "WATER")


def createOcean(gen: GenerationContext, prefetched_coastline, scaleHor, tile):
    """Build the ocean layer mesh from pre-fetched coastline data.

    Uses the land-is-left OSM convention to construct the ocean polygon
    directly — no boolean cutters, no EXACT solver.

    Parameters
    ----------
    prefetched_coastline : dict  {bbox -> (data, from_cache)}
                           The COASTLINE slice of the prefetch result dict.
                           Empty when the download failed; an inland tile
                           has entries without coastline ways.
    scaleHor             : float  horizontal scale factor
    tile                 : bpy.types.Object  the map mesh (used for location)

    Returns None when ocean in the geographic bbox misses the actual tile shape.
    """
    from .geo import (  # deferred to avoid circular import at load time
        project_xy,
        projection_origin,
    )
    from .mesh_ops import (  # deferred to avoid circular import at load time  # deferred to avoid circular import at load time
        merge_with_map,
        projection,
    )
    from .osm.gen import (
        fetch_coastline_ways,  # deferred to avoid circular import at load time
    )
    from .scene import (
        set_origin_to_3d_cursor,  # deferred to avoid circular import at load time
    )

    _t_ocean = time.time()
    origin = projection_origin()

    raw_chains = fetch_coastline_ways(prefetched_coastline, scaleHor, origin)
    print(
        f"  [ocean] fetch_coastline_ways: {len(raw_chains)} raw ways  ({time.time() - _t_ocean:.3f}s)"
    )

    if bpy.app.debug:
        for ri, rc in enumerate(raw_chains):
            _debug_add_polyline(f"raw_chain_{ri}", rc, z=0.2)

    if not raw_chains:
        # No coastline is normal for an inland map. Warn only when the download
        # failed (no tiles at all) or the whole map lies at sea, where the
        # ocean is missing because there is no coast to build it from.
        elevations = gen.runtime.tileVerts
        at_sea = elevations is not None and len(elevations) > 0 and max(elevations) <= 0
        if not prefetched_coastline or at_sea:
            _progress.WarningsOverlay.add_warning(
                _rpt("(No ocean data found for this area — ocean layer skipped)."), "warn"
            )
        return None

    open_chains, closed_loops = _stitch_coastline_chains(raw_chains)
    print(
        f"  [ocean] stitched: {len(open_chains)} open chains, {len(closed_loops)} closed loops"
    )
    for i, c in enumerate(open_chains):
        print(f"    open[{i}]: {len(c)} pts  start={c[0]}  end={c[-1]}")
    for i, c in enumerate(closed_loops):
        print(f"    closed[{i}]: {len(c)} pts  start={c[0]}")

    # Build bbox in the same LOCAL Blender coordinate frame used by
    # fetch_coastline_ways (same scaleHor and projection origin).
    # We cannot use tile.bound_box in world space because the tile object may
    # have been translated by xTerrainOffset/yTerrainOffset.
    def _ll_to_bl(lat, lon):
        return project_xy(lat, lon, scaleHor, origin)

    sw = _ll_to_bl(gen.runtime.tbMinLat, gen.runtime.tbMinLon)
    ne = _ll_to_bl(gen.runtime.tbMaxLat, gen.runtime.tbMaxLon)
    bbox_bl = (
        min(sw[0], ne[0]),
        min(sw[1], ne[1]),
        max(sw[0], ne[0]),
        max(sw[1], ne[1]),
    )
    print(
        f"  [ocean] bbox_bl: x=[{bbox_bl[0]:.3f}, {bbox_bl[2]:.3f}]  y=[{bbox_bl[1]:.3f}, {bbox_bl[3]:.3f}]"
    )

    elementMode = own_modes.element_mode(bpy.context.scene.tp3d, "OCEAN")

    if gen.texture.useTexture and elementMode == "PAINT":
        # Skip building any Blender mesh — return the Shapely polygon so the
        # texture rasterizer can paint it like every other OSM element.
        rdp_eps = _ocean_rdp_epsilon(bpy.context.scene.tp3d)
        _ct_polys = _drawn.beside_ocean(
            gen, _smoothed_ocean_polys(open_chains, closed_loops, bbox_bl, rdp_eps)
        )
        if not _ct_polys:
            _progress.WarningsOverlay.add_warning(
                _rpt("Could not build ocean polygon — ocean layer skipped."), "warn"
            )
            return None
        _ocean_geom = union_all(_ct_polys)
        _flatten_painted_ocean(gen, tile, _ocean_geom)
        return _ColoringTextureResult(kind="OCEAN", polygon=_ocean_geom)

    ocean_obj = _build_ocean_mesh(open_chains, closed_loops, bbox_bl, tile, gen)
    print(f"  [ocean] _build_ocean_mesh: {time.time() - _t_ocean:.3f}s")
    if ocean_obj is not None:
        print(
            f"  [ocean] mesh verts={len(ocean_obj.data.vertices)}  faces={len(ocean_obj.data.polygons)}"
        )
    else:
        print("  [ocean] mesh: None")

    if ocean_obj is None:
        _progress.WarningsOverlay.add_warning(
            _rpt("Could not build ocean polygon — ocean layer skipped."), "warn"
        )
        return None

    set_origin_to_3d_cursor(ocean_obj)

    mat = bpy.data.materials.get("WATER")
    ocean_obj.data.materials.clear()
    ocean_obj.data.materials.append(mat)

    if elementMode == "PAINT":
        from .geometry2d import footprint_with_holes  # deferred to avoid circular import at load time

        # Taken before projection(), which deletes ocean_obj.
        _ocean_geom = footprint_with_holes(ocean_obj)
        projection("paint", tile, ocean_obj)
        _flatten_painted_ocean(gen, tile, _ocean_geom)
        return None
    elif elementMode in ("SINGLECOLORMODE", "SINGLECOLORMODE_REMESH", "MULTI_EXTRUDER"):
        # Only clip ocean_obj to the plate's footprint here -- do NOT cut the
        # ocean recess into the plate yet. `tile` (the real plate object,
        # not a copy) must stay uncut until _rg_apply_single_color_mode has
        # taken its trail-intersection copy, otherwise the trail curves get
        # intersected against a plate that's already missing the ocean area.
        # The recess itself is cut later by _rg_apply_single_color_mode's
        # TERRAIN_PRIORITY_ORDER loop, which handles 'ocean' like every other
        # element.
        merge_with_map(tile, ocean_obj, True)
        if not ocean_obj.data.vertices or not ocean_obj.data.polygons:
            print("INFO: Ocean does not intersect the tile shape, skipping ocean layer.")
            bpy.data.objects.remove(ocean_obj, do_unlink=True)
            return None
        mat = bpy.data.materials.get("WATER")
        ocean_obj.data.materials.clear()
        ocean_obj.data.materials.append(mat)
        _stamp_ocean_metadata(ocean_obj)
        return ocean_obj

    return ocean_obj


def createOceanFromWaterPolygons(gen: GenerationContext, scaleHor, tile):
    """Build the ocean layer from the prebuilt global OSMData water-polygon
    dataset instead of Overpass coastline ways.

    Fallback path for maps above const.COASTLINE_MAXSIZE (see
    utils/generation/elements.py) -- previously that size band just skipped
    ocean generation entirely. The dataset gives the water area directly, so
    unlike createOcean() there's no coastline-direction ("land-is-left")
    convention to reconstruct and no stitching/polygonize step needed.

    Returns the same shapes createOcean() does: a _ColoringTextureResult for
    PAINT/texture mode, a merged-into-tile mesh object for single color mode,
    or None if no water overlaps the tile shape / the dataset couldn't be prepared.
    """
    from . import geometry2d as _g2d
    from .geo import (  # deferred to avoid circular import at load time
        project_xy,
        projection_origin,
    )
    from .mesh_ops import (
        merge_objects,
        merge_with_map,
    )  # deferred, same convention as createOcean
    from .osm.water_polygons import (
        is_dataset_ready,
        query_ocean_polygon,
    )  # deferred to avoid circular import at load time

    _t_ocean = time.time()
    origin = projection_origin()

    poly = query_ocean_polygon(
        gen.runtime.tbMinLat,
        gen.runtime.tbMinLon,
        gen.runtime.tbMaxLat,
        gen.runtime.tbMaxLon,
        scaleHor,
        origin,
    )
    print(
        f"  [ocean/waterpoly] query_ocean_polygon: {time.time() - _t_ocean:.3f}s "
        f"({'found water' if poly is not None else 'no water in range'})"
    )

    if poly is None or poly.is_empty:
        # Normal for an inland map; only a dataset that couldn't be downloaded
        # is worth a warning.
        if not is_dataset_ready():
            _progress.WarningsOverlay.add_warning(
                _rpt("(No ocean data found for this area — ocean layer skipped)."), "warn"
            )
        return None

    tp3d_ctx = bpy.context.scene.tp3d

    # Same local Blender-space bbox as createOcean() (see that function's
    # comment) -- needed so Taubin smoothing below pins the tile-edge
    # vertices correctly and adjacent tiles keep stitching together.
    def _ll_to_bl(lat, lon):
        return project_xy(lat, lon, scaleHor, origin)

    sw = _ll_to_bl(gen.runtime.tbMinLat, gen.runtime.tbMinLon)
    ne = _ll_to_bl(gen.runtime.tbMaxLat, gen.runtime.tbMaxLon)
    bbox_bl = (
        min(sw[0], ne[0]),
        min(sw[1], ne[1]),
        max(sw[0], ne[0]),
        max(sw[1], ne[1]),
    )

    # Respect the same three settings the Overpass path applies in
    # _smoothed_ocean_polys / _polygonize_ocean_faces, in the same order:
    # min island area -> RDP simplify -> Taubin smoothing. The water-polygon
    # dataset hands back a ready-made polygon (holes = islands) rather than
    # raw coastline chains, so "min island area" here means dropping small
    # interior holes instead of folding small land faces back in -- same
    # visible effect, different starting representation.
    min_island_area = getattr(tp3d_ctx, "el_oMinIslandArea", 4.0)
    poly = _g2d.drop_small_holes(poly, min_island_area)

    rdp_eps = _ocean_rdp_epsilon(tp3d_ctx)
    ocean_polys = list(_g2d.iter_polygons(poly, min_area=1.0))
    if rdp_eps > 0:
        simplified = [p.simplify(rdp_eps) for p in ocean_polys]
        simplified = [p for p in simplified if p is not None and not p.is_empty]
        if simplified:
            merged = _g2d.validate(_g2d.union(simplified))
            if merged is not None and not merged.is_empty:
                ocean_polys = list(_g2d.iter_polygons(merged, min_area=1.0))

    ocean_polys = _drawn.beside_ocean(gen, _taubin_smooth_ocean_polys(ocean_polys, bbox_bl))
    if not ocean_polys:
        _progress.WarningsOverlay.add_warning(
            _rpt("Could not build ocean polygon — ocean layer skipped."), "warn"
        )
        return None

    elementMode = own_modes.element_mode(bpy.context.scene.tp3d, "OCEAN")

    if gen.texture.useTexture and elementMode == "PAINT":
        # Same texture-paint short-circuit as createOcean(): hand back the
        # Shapely polygon for the rasterizer, no Blender mesh needed.
        _ocean_geom = union_all(ocean_polys)
        _flatten_painted_ocean(gen, tile, _ocean_geom)
        return _ColoringTextureResult(kind="OCEAN", polygon=_ocean_geom)

    face_meshes = []
    for part in ocean_polys:
        m = _g2d.polygon_to_mesh("_OceanFace", part)
        if m is not None:
            face_meshes.append(m)
    if not face_meshes:
        _progress.WarningsOverlay.add_warning(
            _rpt("Could not build ocean polygon — ocean layer skipped."), "warn"
        )
        return None

    ocean_obj = merge_objects(face_meshes) if len(face_meshes) > 1 else face_meshes[0]
    if not ocean_obj or len(ocean_obj.data.vertices) == 0:
        _progress.WarningsOverlay.add_warning(
            _rpt("Could not build ocean polygon — ocean layer skipped."), "warn"
        )
        return None

    ocean_obj.name = "Ocean"
    # Same reasoning as createOcean(): vertices are already in absolute
    # Mercator coordinates, keep origin at world zero.
    ocean_obj.location = (0.0, 0.0, 0.0)
    ocean_obj["_tp3d_is_ocean"] = True

    mat = bpy.data.materials.get("WATER")
    ocean_obj.data.materials.clear()
    ocean_obj.data.materials.append(mat)

    if elementMode == "PAINT":
        from .mesh_ops import projection  # deferred, same convention as createOcean

        projection("paint", tile, ocean_obj)
        _flatten_painted_ocean(gen, tile, union_all(ocean_polys))
        return None
    elif elementMode in ("SINGLECOLORMODE", "SINGLECOLORMODE_REMESH", "MULTI_EXTRUDER"):
        # Same ordering note as createOcean(): only clip to the plate's
        # footprint here, the actual recess cut happens later in
        # _rg_apply_single_color_mode's TERRAIN_PRIORITY_ORDER loop.
        merge_with_map(tile, ocean_obj, True)
        if not ocean_obj.data.vertices or not ocean_obj.data.polygons:
            print("INFO: Ocean does not intersect the tile shape, skipping ocean layer.")
            bpy.data.objects.remove(ocean_obj, do_unlink=True)
            return None
        mat = bpy.data.materials.get("WATER")
        ocean_obj.data.materials.clear()
        ocean_obj.data.materials.append(mat)
        _stamp_ocean_metadata(ocean_obj)
        return ocean_obj

    return ocean_obj


def _elevation_mm_per_meter(obj):
    """Model-space mm per real-world elevation meter for this specific map object.

    Derived from the elevation-scale metadata frozen onto the object at
    generation time (so it stays correct even if the scene's current
    scaleElevation/autoScale belong to a differently-scaled map generated
    afterward). Falls back to the scene's current elevation-scale settings
    if the object predates this metadata.
    """
    elev_range_m = obj.get("Elevation Range (m)")
    lowestZ = obj.get("lowestZ")
    highestZ = obj.get("highestZ")
    if elev_range_m and lowestZ is not None and highestZ is not None:
        z_range = highestZ - lowestZ
        if z_range:
            return z_range / elev_range_m

    scale_elevation = bpy.context.scene.tp3d.scaleElevation
    auto_scale = bpy.context.scene.tp3d.sAutoScale
    return scale_elevation * auto_scale / 1000


def get_effective_cl_values(obj, cl_distance, cl_offset, cl_thickness, use_real_meters):
    """Convert cl_distance/cl_offset into model-space mm for this map object.
    Returns (distance_eff, offset_eff, is_valid) where is_valid is False when
    distance_eff <= cl_thickness."""
    if use_real_meters:
        mm_per_meter = _elevation_mm_per_meter(obj)
        distance_eff = cl_distance * mm_per_meter
        offset_eff = cl_offset * mm_per_meter
    else:
        distance_eff = cl_distance
        offset_eff = cl_offset

    is_valid = distance_eff > cl_thickness
    return distance_eff, offset_eff, is_valid


def get_map_z_extent(obj):
    """World-space Z extent (max - min) of obj's bounding box."""
    world_corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    z_values = [c.z for c in world_corners]
    return max(z_values) - min(z_values)


def contourLines(objs):
    from .mesh_ops import boolean_operation
    from .metadata import writeMetadata
    from .scene import show_message_box

    selected_objects = objs
    cl_thickness = bpy.context.scene.tp3d.cl_thickness
    cl_distance = bpy.context.scene.tp3d.cl_distance
    cl_offset = bpy.context.scene.tp3d.cl_offset
    cl_useRealMeters = bpy.context.scene.tp3d.cl_useRealMeters
    # cl_max_slices = bpy.context.scene.tp3d.cl_max_slices

    CL_MAX_SLICES = 200

    size = bpy.context.scene.tp3d.objSize

    if not selected_objects:
        show_message_box("No Object Selected. Please select a Map first")
        return {"CANCELLED"}

    processed_any = False

    for obj in selected_objects:
        if "Object type" not in obj:
            continue
        if obj["Object type"] != "MAP":
            continue

        cl_distance_eff, cl_offset_eff, is_valid = get_effective_cl_values(
            obj, cl_distance, cl_offset, cl_thickness, cl_useRealMeters
        )

        if not is_valid:
            distance_label = (
                f"{cl_distance:g}m = {cl_distance_eff:.3f}mm"
                if cl_useRealMeters
                else f"{cl_distance_eff:.3f}mm"
            )
            show_message_box(
                f"Contour Line distance ({distance_label}) must be greater than the Contour Line "
                f"thickness ({cl_thickness:.3f}mm) for '{obj.name}'. Skipping."
            )
            continue

        scene_objs = list(bpy.context.scene.objects)
        for o in scene_objs:
            if (
                "Object type" in o
                and "PARENT" in o
                and o["PARENT"] == obj
                and o["Object type"] == "LINES"
            ):
                bpy.data.objects.remove(o, do_unlink=True)

        bpy.ops.object.select_all(action="DESELECT")

        bpy.ops.mesh.primitive_plane_add(
            size=size + 10, enter_editmode=False, align="WORLD", location=obj.location
        )
        plane = bpy.context.active_object
        if plane is None:
            continue
        plane.name = "CuttingPlane"
        plane.location.z += cl_offset_eff

        z_extent = get_map_z_extent(obj)
        computed_count = math.ceil(z_extent / cl_distance_eff) + 2
        slice_count = min(computed_count, CL_MAX_SLICES)
        if computed_count > CL_MAX_SLICES:
            _progress.WarningsOverlay.add_warning(
                _(
                    "Contour Line slice count exceeds the maximum limit, capped at {maxSlices}."
                ).format(maxSlices=CL_MAX_SLICES)
            )

        array_mod = plane.modifiers.new(name="ArrayZ", type="ARRAY")
        array_mod.relative_offset_displace = (0, 0, 0)
        array_mod.constant_offset_displace = (0, 0, cl_distance_eff)
        array_mod.use_relative_offset = False
        array_mod.use_constant_offset = True
        array_mod.count = slice_count

        solidify_mod = plane.modifiers.new(name="Solidify", type="SOLIDIFY")
        solidify_mod.thickness = cl_thickness

        bpy.context.view_layer.objects.active = plane
        bpy.ops.object.modifier_apply(modifier=array_mod.name)
        bpy.ops.object.modifier_apply(modifier=solidify_mod.name)

        bpy.ops.object.select_all(action="DESELECT")
        plane.select_set(True)
        bpy.context.view_layer.objects.active = plane
        bpy.ops.object.duplicate()
        cutter = bpy.context.active_object
        cutter.name = "CuttingPlaneCutter"

        bool_mod = plane.modifiers.new(name="Boolean", type="BOOLEAN")
        bool_mod.operation = "INTERSECT"
        bool_mod.solver = "MANIFOLD"
        bool_mod.use_self = False
        bool_mod.use_hole_tolerant = True
        bool_mod.object = obj

        plane.name = obj.name + "_LINES"

        mat = bpy.data.materials.get("WHITE")
        if mat is None:
            mat = bpy.data.materials.new(name="WHITE")
            from .color import set_material_srgb

            set_material_srgb(mat, (255, 255, 255))
        plane.data.materials.clear()
        plane.data.materials.append(mat)

        writeMetadata(plane, "LINES")
        plane["PARENT"] = obj

        bpy.context.view_layer.objects.active = plane
        bpy.ops.object.modifier_apply(modifier=bool_mod.name)

        boolean_operation(obj, cutter, operation="DIFFERENCE", solver="MANIFOLD")
        bpy.data.objects.remove(cutter, do_unlink=True)

        processed_any = True

    bpy.ops.object.select_all(action="DESELECT")
    for obj in selected_objects:
        obj.select_set(True)
    if selected_objects:
        bpy.context.view_layer.objects.active = selected_objects[0]

    return {"FINISHED"} if processed_any else {"CANCELLED"}
