import math
import threading
import time

import bpy  # type: ignore
import numpy as np  # type: ignore
from bpy.app.translations import pgettext_iface as _
from bpy.app.translations import pgettext_rpt as _rpt
from mathutils import Vector  # type: ignore

from ... import constants as const
from ..dataclasses import GenerationContext, GenerationError
from ..elevation import compute_and_store_tile_bounds
from ..osm import trees as _trees
from ..ui_state import any_landcover_active, coloring_elements


def _cleanup_build_area(gen: GenerationContext):
    """Remove any existing objects in the build area before generating new geometry."""
    xOff = gen.settings.xTerrainOffset
    yOff = gen.settings.yTerrainOffset
    target_2d = Vector((gen.runtime.centerX or 0.0, gen.runtime.centerY or 0.0))
    target_2d_offset = Vector(
        (gen.runtime.centerX or 0.0 + xOff, gen.runtime.centerY or 0.0 + yOff)
    )
    for obs in bpy.data.objects:
        obj_2d = Vector((obs.location.x, obs.location.y))
        obj_2d_offset = obj_2d
        if "xTerrainOffset" in obs or "yTerrainOffset" in obs:
            obj_2d_offset = Vector(
                (
                    obs.location.x - obs["xTerrainOffset"],
                    obs.location.y - obs["yTerrainOffset"],
                )
            )
        if (
            (obj_2d - target_2d).length <= 0.2
            or (obj_2d - target_2d_offset).length <= 0.2
            or (obj_2d_offset - target_2d).length <= 0.2
            or (obj_2d_offset - target_2d_offset).length <= 0.2
        ):
            bpy.data.objects.remove(obs, do_unlink=True)
    bpy.ops.object.select_all(action="DESELECT")


def _rg_create_map_object(gen: GenerationContext):
    """Create, rotate, and position the base map shape object."""
    from ..mesh_ops import (
        recalculateNormals,  # deferred to avoid circular import at load time
    )
    from ..outline import map_outline_local
    from ..presets import (
        appendCollection,  # deferred to avoid circular import at load time
    )
    from ..primitives import (  # deferred to avoid circular import at load time
        create_circle,
        create_custom_geojson,
        create_custom_svg,
        create_ellipse,
        create_heart,
        create_hexagon,
        create_octagon,
        create_rectangle,
    )
    from ..scene import (
        transform_MapObject,  # deferred to avoid circular import at load time
        zoom_camera_to_objects,
    )

    MapObject = None

    if (
        "append_collection" not in gen.settings.flags
        and "use_active_object" not in gen.settings.flags
    ):
        print(
            f"[map_object] creating '{gen.settings.shape}' N={gen.settings.num_subdivisions} size={gen.settings.size:.1f}…"
        )
        _t_shape = time.time()
        if gen.settings.shape == "SQUARE":
            MapObject = create_rectangle(
                gen.settings.size,
                gen.settings.rectangleHeight,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        elif gen.settings.shape == "HEXAGON":
            MapObject = create_hexagon(
                gen.settings.size / 2,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        elif gen.settings.shape == "HEART":
            MapObject = create_heart(
                gen.settings.size / 2,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        elif gen.settings.shape == "OCTAGON":
            MapObject = create_octagon(
                gen.settings.size / 2,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        elif gen.settings.shape == "CIRCLE":
            MapObject = create_circle(
                gen.settings.size / 2,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        elif gen.settings.shape == "ELLIPSE":
            MapObject = create_ellipse(
                gen.settings.size / 2,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
                gen.settings.ellipseRatio,
            )
        elif gen.settings.shape == "GEOJSON":
            MapObject = create_custom_geojson(
                gen.settings.geojsonFilePath,
                gen.settings.size,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        elif gen.settings.shape == "SVG":
            MapObject = create_custom_svg(
                gen.settings.customFilePath,
                gen.settings.size,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        else:
            MapObject = create_hexagon(
                gen.settings.size / 2,
                gen.settings.num_subdivisions,
                gen.settings.modelname,
            )
        print(f"[map_object] shape created in {time.time() - _t_shape:.3f}s")
    if "append_collection" in gen.settings.flags:
        appendCollection()
        MapObject = bpy.context.view_layer.objects.active
        MapObject.location = Vector((0, 0, 0))
    if "use_active_object" in gen.settings.flags:
        MapObject = bpy.context.view_layer.objects.active
        return MapObject

    recalculateNormals(MapObject)

    MapObject.rotation_euler[2] += gen.settings.shapeRotation * (3.14159265 / 180)
    MapObject.select_set(True)
    bpy.context.view_layer.objects.active = MapObject
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
    # Shape extras (notably the Shell) are built before writeMetadata runs.
    # Store the rotation now so map_outline_local can match the baked mesh
    # against the rotated map_polygon_wkt when building the shell footprint.
    MapObject["shapeRotation"] = gen.settings.shapeRotation

    targetx = (gen.runtime.centerX or 0.0) + gen.settings.xTerrainOffset
    targety = (gen.runtime.centerY or 0.0) + gen.settings.yTerrainOffset

    transform_MapObject(MapObject, targetx, targety)
    if MapObject and "map_polygon_wkt" in MapObject:
        # map_polygon_wkt is pre-rotation; mapOutline must match the baked mesh
        # or every element clipped against it keeps the unrotated shape.
        gen.runtime.mapOutline = map_outline_local(MapObject)
        gen.runtime.mapObject = MapObject
        bpy.context.scene.tp3d.currentMap = MapObject

    zoom_camera_to_objects([MapObject])
    compute_and_store_tile_bounds(gen)
    return MapObject


def _rg_build_osm_kind_tasks(
    min_lat, max_lat, min_lon, max_lon, map_km, element_source, tp3d
):
    """Given explicit bounds + map size, build the (kind, tile_tasks) list
    _fetch_all_kinds_parallel expects: which OSM kinds are active (per tp3d
    flags, each gated on its own MAXSIZE constant) and the 2°-chunked grid
    of tile bboxes covering [min_lat, max_lat] x [min_lon, max_lon] each of
    them should be fetched over.

    Shared by _rg_start_osm_prefetch (single-tile background prefetch),
    elements.py's inline per-tile fetch, and fetch_combined_osm_data
    (multi-tile batch prefetch) so the "which kinds, which grid" decision
    lives in one place. Returns [] if the bounds are degenerate or no kind
    is active -- callers treat that as "nothing to fetch".
    """
    from ...props import any_road_active

    _lat_span = max_lat - min_lat
    _lon_span = max_lon - min_lon
    if _lat_span <= 0 or _lon_span <= 0:
        return []
    _lat_step = min(2.0, _lat_span)
    _lon_step = min(2.0, _lon_span)
    _tile_lats = math.ceil(_lat_span / _lat_step)
    _tile_lons = math.ceil(_lon_span / _lon_step)
    _tile_tasks = [
        (
            min_lat + k * _lat_step,
            min_lon + l * _lon_step,
            min_lat + k * _lat_step + _lat_step,
            min_lon + l * _lon_step + _lon_step,
        )
        for k in range(_tile_lats)
        for l in range(_tile_lons)
    ]

    _active_kind_tasks = (
        [
            (key.upper(), _tile_tasks)
            for key, flag_attr, max_size, _, _ in coloring_elements()
            if (
                flag_attr(tp3d)
                if callable(flag_attr)
                else getattr(tp3d, flag_attr) == 1
            )
            and map_km <= max_size
        ]
        if element_source == "OSM"
        else []
    )
    # Buildings/roads/coastline are OSM-only, same as COLORING_ELEMENTS above --
    # gated on element_source too so a WorldCover generation doesn't still kick
    # off an Overpass fetch for them just because their flag was left on from
    # an earlier OSM generation.
    if element_source == "OSM":
        if tp3d.el_bActive == 1 and map_km <= const.BUILDINGS_MAXSIZE:
            _active_kind_tasks.append(("BUILDINGS", _tile_tasks))
        if any_road_active(tp3d) and map_km <= const.ROADS_MAXSIZE:
            _active_kind_tasks.append(("STREETS", _tile_tasks))
        if (
            tp3d.show_water
            and tp3d.el_oActive == 1
            and map_km <= const.COASTLINE_MAXSIZE
        ):
            _active_kind_tasks.append(("COASTLINE", _tile_tasks))
        if _trees.fetch_status(tp3d, map_km) is None:
            _active_kind_tasks.append((_trees.KIND, _tile_tasks))
    return _active_kind_tasks


def _rg_osm_fetch_settings(tp3d, map_km, obj_size=0.0):
    """OsmFetchSettings snapshot shared by _rg_start_osm_prefetch and
    fetch_combined_osm_data (which has no one *obj_size*, see
    overture.options) -- must run on the main thread (reads
    bpy.context.scene.tp3d)."""
    from ...props import get_road_active  # deferred to avoid circular import
    from ..osm import overture as _overture
    from ..osm.fetch_utils import (
        OsmFetchSettings,  # deferred to avoid circular import at load time
    )
    from ..osm.roads import TIER_TAGS  # deferred to avoid circular import at load time

    return OsmFetchSettings(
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


def _rg_start_osm_prefetch(gen: GenerationContext):
    """Start a background fetch for the active OSM element kinds."""
    from ..terrain import _fetch_all_kinds_parallel

    tp3d = bpy.context.scene.tp3d
    map_km = gen.runtime.mapKm if gen.runtime.mapKm is not None else tp3d.sMapInKm
    active_kind_tasks = _rg_build_osm_kind_tasks(
        gen.runtime.tbMinLat,
        gen.runtime.tbMaxLat,
        gen.runtime.tbMinLon,
        gen.runtime.tbMaxLon,
        map_km,
        gen.settings.elementSource,
        tp3d,
    )
    if not active_kind_tasks:
        return None, {}

    fetch_settings = _rg_osm_fetch_settings(tp3d, map_km, tp3d.objSize)
    result = {}

    def _run():
        fetched = _fetch_all_kinds_parallel(
            active_kind_tasks,
            threading.Semaphore(1),
            settings=fetch_settings,
        )
        result.update(fetched)

    thread = threading.Thread(target=_run, daemon=True, name="osm-prefetch")
    thread.start()
    gen.fetch.fetchThread = thread
    gen.fetch.fetchResult = result


def prepare_combined_osm_fetch(min_lat, max_lat, min_lon, max_lon, map_km):
    """Snapshot Blender settings and return a worker-safe combined-area fetch.

    Call this on the main thread, then run the returned callable either inline
    or in a background executor to overlap OSM with elevation fetching.
    """
    from ..terrain import _fetch_all_kinds_parallel

    tp3d = bpy.context.scene.tp3d
    active_kind_tasks = _rg_build_osm_kind_tasks(
        min_lat,
        max_lat,
        min_lon,
        max_lon,
        map_km,
        tp3d.elementSource,
        tp3d,
    )
    fetch_settings = _rg_osm_fetch_settings(tp3d, map_km) if active_kind_tasks else None

    def _fetch():
        if not active_kind_tasks:
            return {}
        return _fetch_all_kinds_parallel(
            active_kind_tasks, threading.Semaphore(1), settings=fetch_settings
        )

    return _fetch


def fetch_combined_osm_data(min_lat, max_lat, min_lon, max_lon, map_km):
    """Fetch every active OSM kind once for a combined multi-tile bbox.

    For batch callers (e.g. premium/operators_pe.py's _apply_grid_segments)
    where several physical tiles together cover one larger area and no
    single tile's GenerationContext represents the combined extent -- each
    physical tile can then reuse this one dataset instead of separately
    querying Overpass with its own small bbox, which is how an OSM element
    bigger than one tile (a lake, a forest, the ocean's coastline, ...) used
    to vanish: Overpass only returns a way if one of its own nodes falls
    inside the query bbox, so an element that fully encloses one small tile
    had none.

    Mirrors _rg_start_osm_prefetch's tile-chunking + kind-selection via the
    shared _rg_build_osm_kind_tasks/_rg_osm_fetch_settings helpers, but runs
    synchronously on the calling thread and takes plain bounds instead of a
    GenerationContext.

    Returns {kind: {bbox: (data, from_cache)}}, the same shape
    _fetch_all_kinds_parallel produces -- pass straight into every physical
    tile's _rg_build_terrain_elements(gen, prefetched_osm=...).
    """
    return prepare_combined_osm_fetch(min_lat, max_lat, min_lon, max_lon, map_km)()


def _rg_start_satellite_prefetch(gen: GenerationContext):
    """Launch a daemon thread that pre-fetches the ESA WorldCover land-cover
    crop (and, in debug mode, a companion true-color photo) for the map's
    tile bounds, overlapping the request with the elevation/OSM fetches.

    No-op if elementSource isn't WORLDCOVER or no WorldCover element is
    ticked. The caller must join the thread before consuming
    gen.fetch.satelliteResult.
    """
    if gen.settings.elementSource != "WORLDCOVER":
        return
    tp3d = bpy.context.scene.tp3d
    if not any_landcover_active(tp3d):
        return

    from ...progress import ProgressOverlay
    from ..osm import bbox_snap
    from ..satellite import (
        SatelliteFetchError,
        get_cached_landcover_image,
        get_cached_photo_image,
    )

    # The crop cache is keyed on the exact bbox (and the chunk grid derives
    # from it), so snap to a picker-prefetched one like the Overpass cache
    # does -- see bbox_snap. Only the fetch uses it; placement keeps the
    # runtime bbox.
    min_lat, min_lon, max_lat, max_lon = bbox_snap.snap(
        (
            gen.runtime.tbMinLat,
            gen.runtime.tbMinLon,
            gen.runtime.tbMaxLat,
            gen.runtime.tbMaxLon,
        )
    )
    disable_cache = bool(tp3d.disableCache)
    debug = bool(bpy.app.debug)

    # set_fetch_progress() only mutates plain state + writes a JSON file (no
    # bpy.* calls) -- safe to call from the worker/pool threads below, unlike
    # set_fetch_items/set_fetch_done which force a viewport redraw.
    overlay = ProgressOverlay.get()
    overlay.set_fetch_progress("landcover", 0.0)

    result: dict = {}

    def _run():
        try:
            result["landcover"] = get_cached_landcover_image(
                min_lat,
                max_lat,
                min_lon,
                max_lon,
                disable_cache=disable_cache,
                progress_cb=lambda frac: overlay.set_fetch_progress("landcover", frac),
            )
        except (SatelliteFetchError, OSError) as e:
            print(f"WorldCover fetch failed: {e}")
            result["error"] = str(e)
            return
        if debug and result["landcover"] is not None:
            try:
                result["photo"] = get_cached_photo_image(
                    min_lat, max_lat, min_lon, max_lon, disable_cache=disable_cache
                )
            except (SatelliteFetchError, OSError) as e:
                print(f"Satellite debug photo fetch failed: {e}")

    t = threading.Thread(target=_run, daemon=True, name="satellite-prefetch")
    t.start()
    gen.fetch.satelliteThread = t
    gen.fetch.satelliteResult = result


def _rg_create_satellite_plane(gen: GenerationContext):
    """Join the satellite prefetch thread and load the land-cover image (and
    reference plane) that elements.py vectorizes into the WorldCover
    elements, in every element mode.

    No-op if elementSource isn't WORLDCOVER, nothing was fetched (no
    WorldCover element ticked), or the fetch produced nothing.
    """
    if gen.settings.elementSource != "WORLDCOVER" or gen.fetch.satelliteThread is None:
        # Also clears a land-cover image left over from an earlier run, so
        # it can't be vectorized as if it covered this map.
        from ..satellite import remove_stale_satellite_debug

        remove_stale_satellite_debug()
        return

    from ...progress import ProgressOverlay, WarningsOverlay
    from ..satellite import (
        create_satellite_plane,
        failed_chunks,
        remove_stale_satellite_debug,
    )

    gen.fetch.satelliteThread.join()
    result = gen.fetch.satelliteResult or {}
    landcover = result.get("landcover")
    ProgressOverlay.get().set_fetch_done("landcover", success=landcover is not None)
    if landcover is None:
        print("WorldCover: no land-cover data returned for this area, skipping.")
        # An earlier run's image would otherwise be vectorized/sampled as if
        # it covered this area.
        remove_stale_satellite_debug()
        if result.get("error"):
            WarningsOverlay.add_warning(
                _rpt("WorldCover could not be downloaded: {error}").format(
                    error=result["error"]
                ),
                "error",
            )
        return

    missing = failed_chunks(landcover)
    if missing:
        WarningsOverlay.add_warning(
            _rpt(
                "WorldCover: {missing} of {total} part(s) could not be downloaded and stay in the base color. Generate again to retry."
            ).format(missing=missing, total=len(landcover.tiles)),
            "warn",
        )

    min_lat, max_lat = gen.runtime.tbMinLat, gen.runtime.tbMaxLat
    min_lon, max_lon = gen.runtime.tbMinLon, gen.runtime.tbMaxLon
    tp3d = bpy.context.scene.tp3d
    z_height = float(tp3d.highestZ) + 1.0

    create_satellite_plane(
        landcover,
        min_lat,
        max_lat,
        min_lon,
        max_lon,
        z_height,
        debug_photo_tiled=result.get("photo"),
    )


def _rg_fetch_elevation(gen: GenerationContext):
    from ...progress import ProgressOverlay, WarningsOverlay
    from ..elevation import elevation_sub_label, get_tile_elevation

    overlay = ProgressOverlay.get()
    warning = WarningsOverlay.get()

    def _elevation_progress(pct, segments=None):
        t = pct / 100.0
        overlay.set_fetch_progress("elevation", t)
        overlay.update(
            0.38 + t * (0.65 - 0.38),
            "Fetching Elevation Data",
            "Querying elevation source…",
            sub_percent=t,
            sub_label=elevation_sub_label("Tiles processed", segments),
        )

    print(
        "------------------------------------------------",
        "FETCHING ELEVATION DATA FOR THE MAP",
        "------------------------------------------------",
    )

    get_tile_elevation(gen, progress_cb=_elevation_progress)

    if gen.runtime.elDiff is None:
        raise GenerationError(
            _(
                "Elevation fetch returned no data — check your API settings and connection"
            )
        )
    if gen.settings.elevationMode == "FIXED":
        autoScale = (
            gen.settings.fixedHeightMM / (gen.runtime.elDiff / 1000)
            if gen.runtime.elDiff > 0
            else gen.settings.fixedHeightMM
        )
    else:
        autoScale = gen.runtime.sScaleHor
    bpy.context.scene.tp3d.sAutoScale = autoScale
    gen.runtime.autoScale = autoScale

    if gen.runtime.tileVerts and len(gen.runtime.tileVerts) < 1000:
        warning.add_warning(
            _(
                "Mesh has only {num_points} Points. Increase Resolution for higher Quality"
            ).format(num_points=len(gen.runtime.tileVerts)),
            "warn",
        )
    if (
        gen.settings.elevationMode != "FIXED"
        and gen.settings.scaleElevation is not None
        and autoScale is not None
        and (
            gen.runtime.elDiff == 0
            or (gen.runtime.elDiff / 1000) * autoScale * gen.settings.scaleElevation < 2
        )
    ):
        warning.add_warning(
            _rpt(
                "Terrain seems to be really flat. If not intended, increase Elevation scale"
            ),
            icon="warn",
        )


def _rg_prepare_trail_coords(gen: GenerationContext):
    """Convert GPX coordinates to Blender space and prepare all trail geometry arrays.

    Selects the correct coordinate set for the generation type, converts to Blender
    coordinates, simplifies, removes duplicates, and subdivides long segments to
    prevent trail clipping through terrain.  Stores results back into gen:
      gen.runtime.blenderCoords         — processed main path
      gen.runtime.blenderPathSegs       — processed per-segment paths (replaces Phase-6 raw version)
      gen.runtime.blenderPathSegsByFile — processed per-file paths   (replaces Phase-6 raw version)
    Also writes the real-world map scale to the scene property store.
    """

    _MAX_SEGMENT_STEPS = 4000  # 1 m of print at _MAX_TRAIL_SEG_BU
    _MAX_TRAIL_POINTS = 250_000

    def _segment_steps(p, q, max_xy_dist, box):
        """How many pieces the segment p-q is split into: 1 for a short one,
        and for one that doesn't touch *box* (min x, min y, max x, max y)."""
        dist_xy = math.hypot(q[0] - p[0], q[1] - p[1])
        if dist_xy <= max_xy_dist or (box is not None and (
            max(p[0], q[0]) < box[0] or max(p[1], q[1]) < box[1]
            or min(p[0], q[0]) > box[2] or min(p[1], q[1]) > box[3]
        )):
            return 1
        # Capped: a real trail never gets near it, but a broken GPS point
        # thousands of km away would otherwise insert (and raycast) millions
        # of points.
        return min(_MAX_SEGMENT_STEPS, math.ceil(dist_xy / max_xy_dist))

    def _subdivide_long_segments(coords, max_xy_dist, depsgraph=None, box=None):
        """Split trail segments longer than max_xy_dist Blender units to prevent clipping through hills.

        Inserts linearly-spaced intermediate points and raycasts downward against the
        terrain mesh to get the correct Z for each one.  Falls back to linear Z if the
        ray misses (e.g. point outside map bounds).  With *box*, segments that
        don't touch it stay as they are.
        """
        if len(coords) < 2:
            return coords
        result = [coords[0]]
        for i in range(1, len(coords)):
            x1, y1, z1 = result[-1]
            x2, y2, z2 = coords[i]
            dx, dy = x2 - x1, y2 - y1
            n = _segment_steps(result[-1], coords[i], max_xy_dist, box)
            if n > 1:
                for j in range(1, n):
                    t = j / n
                    xi, yi = x1 + t * dx, y1 + t * dy
                    zi = z1 + t * (z2 - z1)
                    if depsgraph is not None:
                        hit, loc, _, _, _, _ = bpy.context.scene.ray_cast(
                            depsgraph, (xi, yi, zi + 500.0), (0.0, 0.0, -1.0)
                        )
                        if hit:
                            zi = loc.z
                    result.append((xi, yi, zi))
            result.append(coords[i])
        return result

    from ..geo import (
        convert_to_blender_coordinates_batch,
        haversine,
        separate_duplicate_xy,
    )
    from ..primitives import simplify_curve

    _MAX_TRAIL_SEG_BU = 0.25
    _depsgraph = bpy.context.evaluated_depsgraph_get()

    def _finite(coords):
        """Drops points that don't map to the plane (a broken GPS fix past a
        pole, a missing coordinate): they would turn into NaN/inf vertices."""
        return [c for c in coords if all(math.isfinite(v) for v in c)]

    # Select coordinate set: trail_map uses the flat/synthetic path, not the GPX trail
    coordinates = (
        gen.runtime.flatCoordinates
        if "trail_map" in gen.settings.flags
        else gen.runtime.pathCoordinates
    ) or []

    # --- Main path: convert → simplify → deduplicate → subdivide ---
    blender_coords = _finite(convert_to_blender_coordinates_batch(coordinates))

    if bpy.app.debug:
        # Log average slope using the pre-processed per-segment coords when available
        _pre_segs = gen.runtime.blenderPathSegs or [blender_coords]
        _g_slopes = []
        for _seg in _pre_segs:
            for _i in range(len(_seg) - 1):
                x1, y1, z1 = _seg[_i]
                x2, y2, z2 = _seg[_i + 1]
                _h = math.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2)
                if _h > 0:
                    _g_slopes.append(abs(z2 - z1) / _h)
        if _g_slopes:
            _avg_g = sum(_g_slopes) / len(_g_slopes)
            print(
                f"[DEBUG] GPX avg slope:     {_avg_g:.4f}  ({math.degrees(math.atan(_avg_g)):.2f}°)"
            )

    blender_coords = simplify_curve(blender_coords, 0.12)
    print("Removing duplicates")
    blender_coords = separate_duplicate_xy(blender_coords, 0.05)

    # --- Per-segment paths ---
    if (
        "separate_paths" in gen.settings.flags or len(gen.runtime.pathSegs or []) > 1
    ) and "trail_map" not in gen.settings.flags:
        path_segs = [
            separate_duplicate_xy(
                simplify_curve(_finite(convert_to_blender_coordinates_batch(path)), 0.12),
                0.05,
            )
            for path in (gen.runtime.pathSegs or [])
        ]
    else:
        path_segs = None

    # --- Per-file paths ---
    if gen.runtime.pathSegsByFile and "trail_map" not in gen.settings.flags:
        path_segs_by_file = [
            [
                separate_duplicate_xy(
                    simplify_curve(_finite(convert_to_blender_coordinates_batch(seg)), 0.12),
                    0.05,
                )
                for seg in file_segs
            ]
            for file_segs in gen.runtime.pathSegsByFile
        ]
    else:
        path_segs_by_file = None

    # --- Subdivide, unless that takes too many points ---
    def _count_points(box):
        def count(segs):
            return sum(
                1 + sum(_segment_steps(p, q, _MAX_TRAIL_SEG_BU, box) for p, q in zip(seg, seg[1:]))
                for seg in segs
            )

        return max(
            count([blender_coords]),
            count(path_segs or []),
            count([seg for file_segs in path_segs_by_file or [] for seg in file_segs]),
        )

    box = None
    if _count_points(None) > _MAX_TRAIL_POINTS:
        # A long trail on a very small map: only what is on or near the map
        # needs the short steps.
        map_obj = gen.runtime.mapObject
        corners = [map_obj.matrix_world @ Vector(c) for c in map_obj.bound_box]
        margin = 10.0 + 2.0 * gen.settings.pathThickness
        box = (
            min(c.x for c in corners) - margin,
            min(c.y for c in corners) - margin,
            max(c.x for c in corners) + margin,
            max(c.y for c in corners) + margin,
        )
        if _count_points(box) > _MAX_TRAIL_POINTS:
            raise GenerationError(
                _rpt("GPX trail has too many points. Simplify the track and try again.")
            )

    def _subdivide(coords):
        return _subdivide_long_segments(coords, _MAX_TRAIL_SEG_BU, _depsgraph, box)

    gen.runtime.blenderCoords = _subdivide(blender_coords)
    gen.runtime.blenderPathSegs = path_segs and [_subdivide(seg) for seg in path_segs]
    gen.runtime.blenderPathSegsByFile = path_segs_by_file and [
        [_subdivide(seg) for seg in file_segs] for file_segs in path_segs_by_file
    ]

    # --- Store real-world map scale ---
    if len(coordinates) >= 2:
        lat1, lon1 = coordinates[0][0], coordinates[0][1]
        lat2, lon2 = coordinates[-1][0], coordinates[-1][1]
        tdist = haversine(lat1, lon1, lat2, lon2)
        mscale = (tdist / gen.settings.size) * 1_000_000
        bpy.context.scene.tp3d["o_mapScale"] = f"{mscale:.0f}"


def _rg_build_trail_curves(gen: GenerationContext):
    """Create Blender curve objects from the processed trail coordinate arrays.

    Uses gen.runtime.blenderCoords, gen.runtime.blenderPathSegs, and gen.runtime.blenderPathSegsByFile
    (populated by _rg_prepare_trail_coords) and gen.settings.flags to pick the right
    curve-creation strategy.

    Raises Exception on Runtime error
    """
    from ..mesh_ops import splitCurves
    from ..primitives import create_curve_from_coordinates

    blender_coords = gen.runtime.blenderCoords or []
    blender_coords_separate = gen.runtime.blenderPathSegs or []
    blender_coords_by_file = gen.runtime.blenderPathSegsByFile or []
    flags = gen.settings.flags

    # Pure "jmap"/"jmap_bbox" generation (center+radius or two-corner-points) has
    # no GPX/trail data at all -- none of the branches below can ever match, so
    # bail out early instead of falling through to "No trail curves created".
    if not ({"gpx_file", "gpx_chain", "trail_map"} & flags):
        gen.runtime.curveObjs = []
        return

    curveObj = None
    curveObjs = None
    by_file = False  # curveObjs holds one curve per gpx_chain file
    print("Building trail curve(s)")
    try:
        if (
            "gpx_file" in flags
            and "trail_map" not in flags
            and len(blender_coords_separate) <= 1
        ) or "trail_map" in flags:
            # Single segment or trail_map: one curve directly
            curveObj = create_curve_from_coordinates(gen, blender_coords)
        elif (
            "gpx_chain" in flags
            and blender_coords_by_file
            and "trail_map" not in flags
            and "trail" in flags
        ):
            # Multi-file: one object per file, joining its segments as separate splines
            by_file = True
            curveObjs = []
            for file_segs in blender_coords_by_file:
                bpy.ops.object.select_all(action="DESELECT")
                for crds in file_segs:
                    create_curve_from_coordinates(gen, crds)
                if len(file_segs) > 1:
                    bpy.ops.object.join()
                curveObjs.append(bpy.context.view_layer.objects.active)
                gen.runtime.curveObjs = curveObjs
        elif (
            ("separate_paths" in flags or len(blender_coords_separate) > 1)
            and "trail_map" not in flags
            and "trail" in flags
        ):
            # Single file with multiple segments: join all into one object
            bpy.ops.object.select_all(action="DESELECT")
            for crds in blender_coords_separate:
                create_curve_from_coordinates(gen, crds)
            bpy.ops.object.join()
            curveObjs = [bpy.context.view_layer.objects.active]
    except RuntimeError:
        raise GenerationError(
            _(
                "Bad Response from API while creating the curve. If this happens every time contact dev"
            )
        )

    if curveObj is None and curveObjs is None:
        raise GenerationError(_rpt("No trail curves created"))

    if curveObj is not None and curveObjs is None:
        curveObjs = splitCurves(curveObj)

    if curveObjs is None:
        raise GenerationError(_rpt("Failed to split curveObj"))

    # Tag IGC trails so they keep their own elevation (never snapped).
    from ..io_gpx import TRAIL_INDEX_KEY, mark_trail_source  # deferred to avoid circular import at load time

    if by_file:
        for crv, src in zip(curveObjs, gen.runtime.pathSourcesByFile or []):
            mark_trail_source(crv, src)
    elif "gpx_file" in flags:
        for crv in curveObjs:
            mark_trail_source(crv, bpy.context.scene.tp3d.file_path)

    # One color per file, whatever becomes of the other trails later.
    for i, crv in enumerate(curveObjs):
        crv[TRAIL_INDEX_KEY] = i if by_file else 0

    gen.runtime.curveObjs = curveObjs
    print(f"Curve objects created: {len(curveObjs) or 'unknown'}")

    bpy.ops.object.select_all(action="DESELECT")


def _rg_displace_terrain_with_curve(gen: GenerationContext):
    """Displace terrain mesh vertices using Mercator‑corrected elevation data,
    then snap trail curves onto the displaced surface.

    Raises GenerationError if input data is missing or invalid.
    """
    import math

    from ...utils.mesh_ops import RaycastCurveToMesh

    # --- Validate input ---
    if gen.runtime.mapObject is None:
        raise GenerationError(_rpt("No map object assigned; cannot displace terrain."))
    if gen.runtime.mapObject.type != "MESH":
        raise GenerationError(
            _("Map object '{map_name}' is not a mesh.").format(
                map_name=gen.runtime.mapObject.name
            )
        )
    if (
        not hasattr(gen.runtime, "tileVerts")
        or gen.runtime.tileVerts is None
        or len(gen.runtime.tileVerts) == 0
    ):
        raise GenerationError(
            _("Missing or empty 'tileVerts' — elevation data not available.")
        )

    mesh = gen.runtime.mapObject.data
    _total_verts = len(mesh.vertices)
    if _total_verts == 0:
        raise GenerationError(_rpt("Map object has no vertices."))

    print(
        _("Displacing terrain: {mesh_name} ({num_verts} vertices)").format(
            mesh_name=mesh.name, num_verts=_total_verts
        )
    )

    # --- Bulk read vertex coordinates ---
    co_flat = np.empty(_total_verts * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", co_flat)
    co = co_flat.reshape((_total_verts, 3))

    # --- World‑space Y for Mercator correction ---
    try:
        m = np.array(gen.runtime.mapObject.matrix_world, dtype=np.float64)
        co_h = np.hstack([co, np.ones((_total_verts, 1), dtype=np.float64)])
        world_y = (m @ co_h.T).T[:, 1]
    except Exception as e:  # noqa: BLE001
        raise GenerationError(
            _("Failed to transform vertex coordinates: {error}").format(error=e)
        )

    # --- Mercator latitude correction ---
    try:
        if gen.runtime.sScaleHor is None:
            raise GenerationError(_rpt("Horizontal scale (sScaleHor) is not set."))
        from ..geo import (  # deferred to avoid circular import at load time
            latitude_radians_np,
            projection_origin,
        )

        lat_rad = latitude_radians_np(
            world_y, gen.runtime.sScaleHor, projection_origin()[1]
        )
        merc = 1.0 / np.cos(lat_rad)
    except Exception as e:  # noqa: BLE001
        raise GenerationError(
            _rpt("Mercator correction failed: {error}").format(error=e)
        )

    # --- Compute new Z for all vertices ---
    try:
        tile_verts = np.array(gen.runtime.tileVerts, dtype=np.float64)
        if tile_verts.shape != (_total_verts,):
            # if tileVerts is a list of lists? adapt as needed — here assume flat array
            raise ValueError(
                _(
                    "tileVerts length {tile_verts_len} doesn't match vertices {total_verts}"
                ).format(tile_verts_len=len(tile_verts), total_verts=_total_verts)
            )
        new_z = (
            (tile_verts / 1000.0)
            * gen.settings.scaleElevation
            * gen.runtime.autoScale
            * merc
        )
        if gen.settings.smoothTerrainTop:
            from ..terrain import smooth_terrain_top_z

            new_z = smooth_terrain_top_z(
                co[:, 0], co[:, 1], new_z, iterations=gen.settings.smoothTerrainStrength
            )
        co[:, 2] = new_z
        mesh.vertices.foreach_set("co", co.ravel())
        mesh.update()
    except Exception as e:  # noqa: BLE001
        raise GenerationError(
            _("Failed to apply elevation displacement: {error}").format(error=e)
        )

    # --- Store min/max and extrusion offset ---
    lowestZ = float(new_z.min())
    highestZ = float(new_z.max())
    additionalExtrusion = lowestZ
    gen.runtime.addExtrusion = additionalExtrusion

    # Update scene properties if they exist (with fallback)
    try:
        bpy.context.scene.tp3d.sAdditionalExtrusion = additionalExtrusion
        bpy.context.scene.tp3d.lowestZ = lowestZ
        bpy.context.scene.tp3d.highestZ = highestZ
    except AttributeError:
        # Property group may not be registered yet; warn but continue
        print(
            "Warning: tp3d property group not found; elevation stats not saved to scene."
        )

    print(f"additionalExtrusion: {additionalExtrusion}")
    print(f"Lowest Z: {lowestZ}")
    print(f"Highest Z: {highestZ}")

    # --- Optional debug: slope statistics ---
    if bpy.app.debug:
        try:
            _t_slopes = []
            for edge in mesh.edges:
                v1 = mesh.vertices[edge.vertices[0]].co  # type: ignore[index]
                v2 = mesh.vertices[edge.vertices[1]].co  # type: ignore[index]
                _h = math.sqrt((v2.x - v1.x) ** 2 + (v2.y - v1.y) ** 2)
                if _h > 0:
                    _t_slopes.append(abs(v2.z - v1.z) / _h)
            if _t_slopes:
                _avg_t = sum(_t_slopes) / len(_t_slopes)
                print(
                    f"[DEBUG] Terrain avg slope: {_avg_t:.4f}  ({math.degrees(math.atan(_avg_t)):.2f}°)"
                )
        except Exception as e:  # noqa: BLE001
            raise GenerationError(
                _("Slope computation failed: {error}").format(error=e)
            )

    # --- Snap trail curves to the displaced surface ---
    if gen.settings.overwritePathElevation:
        curves_to_snap = []
        if gen.runtime.curveObj is not None:
            curves_to_snap.append(gen.runtime.curveObj)
        if gen.runtime.curveObjs is not None:
            curves_to_snap.extend(gen.runtime.curveObjs)

        if not curves_to_snap:
            print(
                "No trail curves to snap (overwritePathElevation is True but no curves found)."
            )
        else:
            from ..io_gpx import trail_snaps_to_terrain  # deferred to avoid circular import at load time

            for curve in curves_to_snap:
                if curve is not None and curve.type == "CURVE":
                    if not trail_snaps_to_terrain(curve, True):
                        continue  # IGC trail: keeps its own elevation
                    try:
                        RaycastCurveToMesh(curve, gen.runtime.mapObject)
                    except Exception as e:  # noqa: BLE001
                        raise GenerationError(
                            _(
                                "Failed to snap curve '{curve_name}' to terrain: {error}"
                            ).format(curve_name=curve.name, error=e)
                        )
                else:
                    print(f"Skipping invalid curve object: {curve}")


def _rg_extrude_terrain(gen: GenerationContext):
    # Extrude ONLY outer boundary down to form walls + single bottom cap
    import bmesh
    import shapely.geometry as sg
    import shapely.ops as so
    from shapely.ops import polygonize

    from .. import geometry2d as g2d

    if gen.runtime.mapObject is None:
        raise GenerationError(_rpt("Map object is not set."))
    obj: bpy.types.Mesh = gen.runtime.mapObject
    if obj.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    bm = bmesh.new()
    bm.from_mesh(obj.data)

    if gen.runtime.addExtrusion is None:
        return
    target_bottom_z = gen.runtime.addExtrusion - gen.settings.minThickness
    shift_z = -gen.runtime.addExtrusion + gen.settings.minThickness

    # Extrude boundary edges downward
    top_boundary_edges = [e for e in bm.edges if e.is_boundary]
    extrude_res = bmesh.ops.extrude_edge_only(bm, edges=top_boundary_edges)

    extruded_verts = [
        elem for elem in extrude_res["geom"] if isinstance(elem, bmesh.types.BMVert)
    ]
    extruded_edges = [
        elem for elem in extrude_res["geom"] if isinstance(elem, bmesh.types.BMEdge)
    ]

    # 1. Flatten all bottom vertices
    for v in extruded_verts:
        v.co.z = target_bottom_z

    # 2. Build direct 2D coordinate lookup for extruded bottom vertices
    bottom_boundary_edges = [e for e in extruded_edges if e.is_boundary]
    loops = g2d.group_boundary_loops(bottom_boundary_edges)

    rings = []
    if loops:
        # 3. Convert mesh boundary loops into 2D Shapely LinearRings (contains ALL lattice verts)
        for loop in loops:
            if len(loop) >= 3:
                pts = [(v.co.x, v.co.y) for v in loop]
                if pts[0] != pts[-1]:
                    pts.append(pts[0])
                rings.append(sg.LinearRing(pts))

    # 4. Automatically reconstruct shell & hole hierarchy from the mesh boundary rings
    mesh_polygons = list(polygonize(rings))

    # Filter out empty space voids using original vector outline
    map_polygon = gen.runtime.mapOutline
    if map_polygon:
        mesh_polygons = [
            p for p in mesh_polygons if map_polygon.covers(p.representative_point())
        ]

    # Lookup mapping 2D coords back to the exact bottom BMVerts
    vert_lookup = {
        (round(v.co.x, 6), round(v.co.y, 6)): v for loop in loops for v in loop
    }
    bottom_faces = []

    for poly in mesh_polygons:
        if poly.is_empty:
            continue

        if not poly.is_valid:
            poly = poly.buffer(0)

        exterior_ring = list(poly.exterior.coords)[:-1]
        interior_rings = [list(h.coords)[:-1] for h in poly.interiors]

        # Triangulate using the mesh-derived boundary vertices
        cdt_res = g2d._cdt_triangulate(poly, exterior_ring, interior_rings)

        if cdt_res is None:
            # Fallback
            delaunay_tris = [t for t in so.triangulate(poly) if poly.covers(t.centroid)]
            for tri in delaunay_tris:
                tri_coords = list(tri.exterior.coords)[:3]
                bm_verts = [
                    vert_lookup.get((round(pt[0], 6), round(pt[1], 6)))
                    for pt in tri_coords
                ]

                if None not in bm_verts and len(set(bm_verts)) == 3:
                    v1, v2, v3 = bm_verts
                    assert v1 is not None and v2 is not None and v3 is not None
                    normal = (v2.co - v1.co).cross(v3.co - v1.co)
                    if normal.z > 0:
                        bottom_faces.append(bm.faces.new((v1, v3, v2)))
                    else:
                        bottom_faces.append(bm.faces.new((v1, v2, v3)))
        else:
            verts2d, tris, _unused = cdt_res
            bm_vert_list = []

            for x, y in verts2d:
                key = (round(x, 6), round(y, 6))
                if key in vert_lookup:
                    bm_vert_list.append(vert_lookup[key])
                else:
                    new_v = bm.verts.new((x, y, target_bottom_z))
                    bm_vert_list.append(new_v)
                    vert_lookup[key] = new_v

            for ia, ib, ic in tris:
                v1, v2, v3 = bm_vert_list[ia], bm_vert_list[ib], bm_vert_list[ic]
                if len({v1, v2, v3}) == 3:
                    normal = (v2.co - v1.co).cross(v3.co - v1.co)
                    if normal.z > 0:
                        bottom_faces.append(bm.faces.new((v1, v3, v2)))
                    else:
                        bottom_faces.append(bm.faces.new((v1, v2, v3)))

    if bottom_faces:
        bmesh.ops.dissolve_faces(bm, faces=bottom_faces, use_verts=False)

    for v in bm.verts:
        v.co.z += shift_z

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()

    # Apply BASE material to the map mesh
    mat = bpy.data.materials.get("BASE")
    obj.data.materials.clear()
    obj.data.materials.append(mat)

    # Shift curve objects in Python space
    if gen.runtime.curveObjs:
        for tcrv in gen.runtime.curveObjs:
            tcrv.location.z += shift_z

    # Set object origin to cursor position
    location = obj.location
    bpy.context.scene.cursor.location = location
    if gen.runtime.curveObjs:
        for tcrv in gen.runtime.curveObjs:
            tcrv.select_set(True)
            bpy.ops.object.origin_set(type="ORIGIN_CURSOR")
