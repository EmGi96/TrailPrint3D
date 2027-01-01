import math
import threading
from typing import Any, cast

import bpy  # type: ignore
from bpy.app.translations import pgettext_iface as _
from bpy.app.translations import pgettext_rpt as _rpt

from ... import constants as const
from ... import progress as _progress
from ... import temp
from .. import drawn, own_modes, paint_picture
from ..dataclasses import GenerationContext, GenerationError
from ..keep_edge import outer_edge, strip_thin, warn_left_out
from ..min_area import min_area
from ..osm import extras as _extras
from ..osm import trees as _trees
from ..terrain import _ColoringTextureResult
from .own_pieces import (
    build_own_mode_pieces,
    building_objects,
    join_ski_parts,
    separate_regions,
    share_buildings,
)
from .part_plan import fetch_threshold, is_planned, plan_areas, ski_piece

# Set after each road-enabled generation; read by the puzzle flow to clip road
# geometry per piece without re-running the road pipeline.
_puzzle_roads_data: tuple | None = None

# Elements' overlap priority, highest first, the same in every element mode:
# in Single/Multi Extruder mode each element has every element before it
# subtracted (and roads are cut out of all of them), and Paint mode's
# COLORING_ELEMENTS run in the opposite order. It is constants._RASTER_ORDER,
# the texture's painting order, read from its end. The line Extras (lifts,
# slopes, railways, ...) outrank even water so a bridge or lift stays visible
# over a river, water and ocean outrank all land; Ski Area lies under
# everything it contains.
# The classic land covers run from specific to broad: a wood inside a park,
# a glacier inside bare rock, a park or lawn inside a residential area all
# stay visible, and City -- the broadest landuse -- lies under the rest.
def _terrain_priority_order():
    return [
        kind.lower()
        for kind in reversed(const._RASTER_ORDER)
        if kind not in ("ROADS", "TRAIL")
    ]


def _chip_key(key):
    """Fetch-progress chip an element reports to -- the extra kinds share
    the one "extras" chip, railways report to "roads"
    (ui_state.build_fetch_items)."""
    if key in _extras.EXTRA_KEYS:
        return _extras.chip_key(key.upper())
    return key


def _merge_outcomes(outcomes):
    """One chip status for several elements: any built one wins; then a
    failed fetch, then "found but all filtered out", then plain empty."""
    for status in ("done", "failed", "filtered"):
        if status in outcomes:
            return status
    return "empty"


def _landcover_polygons(gen: GenerationContext, tp3d) -> dict:
    """ESA WorldCover land cover as {kind: polygon} for this map/tile, in the
    absolute coordinates coloring_main() builds in, clipped to the map shape.
    Empty if no land-cover image was loaded this run.

    Paint mode keeps pieces of any width: the minimum-width cut only exists
    because each piece is a separate printed insert in the extruder modes."""
    from shapely.affinity import translate as _shp_translate

    from ..satellite import (
        LANDCOVER_MIN_LAYER_WIDTH,
        LANDCOVER_MIN_PIECE_WIDTH,
        landcover_polygons,
    )

    outline = None
    if gen.runtime.mapOutline is not None and gen.runtime.mapObject is not None:
        outline = _shp_translate(
            gen.runtime.mapOutline,
            xoff=gen.runtime.mapObject.location.x,
            yoff=gen.runtime.mapObject.location.y,
        )
    return landcover_polygons(
        gen.runtime.tbMinLat,
        gen.runtime.tbMaxLat,
        gen.runtime.tbMinLon,
        gen.runtime.tbMaxLon,
        tp3d,
        outline=outline,
        min_piece_width=lambda kind: {
            own_modes.PAINT: 0.0,
            own_modes.MULTI: LANDCOVER_MIN_LAYER_WIDTH,
        }.get(own_modes.element_mode(tp3d, kind), LANDCOVER_MIN_PIECE_WIDTH),
    )


def _set_chip(ov, key, outcome):
    if outcome == "empty":
        ov.set_fetch_empty(key)
    elif outcome == "filtered":
        ov.set_fetch_filtered(key)
    else:
        ov.set_fetch_done(key, success=outcome == "done")


def _raise_overlays_with_plate(gen, lift):
    """Lift the map and every object that sits on top of it by *lift*, so
    trails, roads, and elements stay aligned with the map surface."""
    objs = []
    if gen.runtime.mapObject is not None:
        objs.append(gen.runtime.mapObject)
    if gen.runtime.curveObjs:
        objs.extend(gen.runtime.curveObjs)
    if gen.runtime.roadObj is not None:
        objs.append(gen.runtime.roadObj)
    if gen.runtime.elements:
        for el in gen.runtime.elements:
            if hasattr(el, "location"):
                objs.append(el)
    for obj in objs:
        obj.location.z += lift


def _rg_create_text_and_overlays(gen: GenerationContext):
    from ..outline import shift_outline_keys  # deferred
    from ..accessories.backplate import RIBBON_SLOT_SHAPES  # deferred
    from ..plate import create_generic_plate, cut_ribbon_slots  # deferred
    from ..scene import (
        set_origin_to_3d_cursor,
        transform_MapObject,
    )
    from ..terrain import plateInsert  # deferred
    from ..text_layouts import (  # deferred
        RIBBON_SLOT_LAYOUTS,
        apply_text_layout,
        fields_for_layout,
        ribbon_slot_fields,
    )

    try:
        from ...premium.utils_pe import (
            build_map_shell,  # Premium-only, unchanged
        )
    except ImportError:

        def build_map_shell(*_args, **_kwargs):
            return None

    textobj = None
    plateobj = None
    shellobj = None
    bpy.ops.object.select_all(action="DESELECT")

    if "append_collection" in gen.settings.flags or not gen.settings.shapeExtrasActive:
        gen.runtime.textObj = None
        gen.runtime.plateObj = None
        gen.runtime.shellObj = None
        return

    map_obj = gen.runtime.mapObject
    plate_mode = getattr(gen.settings, "plateMode", "NONE")
    text_layout = getattr(gen.settings, "textLayout", "NONE")
    shape = gen.settings.shape
    # Ribbon Slots (Post-processing page's Backplate tool): a single map's
    # Solid Plate only, never a tile of a tiled one. Premium.
    ribbon_slots = (
        temp.PREMIUMVERSION
        and plate_mode == "SOLID_PLATE"
        and bool(getattr(gen.settings, "ribbonSlots", False))
        and getattr(gen.settings, "plateClip", None) is None
        and shape in RIBBON_SLOT_SHAPES
    )

    # --- 1. Plate --------------------------------------------------------
    if plate_mode == "SOLID_PLATE":
        plateobj = create_generic_plate(
            map_obj,
            "SOLID_PLATE",
            shape=shape,
            outer_border=gen.settings.plateBorder,
            thickness=gen.settings.plateThickness,
            bevel=gen.settings.plateBevel,
            shape_rotation=gen.settings.shapeRotation,
            # One tile of a tiled backplate (post_process's Backplate tool).
            clip=getattr(gen.settings, "plateClip", None),
        )
        if plateobj is not None and ribbon_slots:
            # Before it's moved: cut_ribbon_slots works at the origin.
            cut_ribbon_slots(
                plateobj,
                shape,
                gen.settings.plateThickness,
                gen.settings.ribbonCutoutWidth,
                gen.settings.ribbonSlotHeight,
                shape_rotation=gen.settings.shapeRotation,
            )
        if plateobj is not None:
            tp3d = bpy.context.scene.tp3d
            transform_MapObject(
                plateobj,
                tp3d.o_centerx + gen.settings.xTerrainOffset,
                tp3d.o_centery + gen.settings.yTerrainOffset,
            )
            # Sit the plate on the ground: local [0, -thickness] → world
            # [plateThickness, 0].
            plateobj.location.z += gen.settings.plateThickness

    elif plate_mode == "SHELL" and temp.PREMIUMVERSION:
        shellobj = build_map_shell(
            map_obj,
            gen.settings.tolerance,
            wall=gen.settings.shellWallThickness,
            bottom_wall=gen.settings.shellExtraHeight,
            # The surface to follow when the map's element recesses are
            # already cut (post_process.shell_surface_bvh); None: the map.
            height_bvh=getattr(gen.runtime, "shellHeightBVH", None),
        )
        if shellobj is not None:
            shellobj.data.materials.clear()
            shellobj.data.materials.append(bpy.data.materials.get("BLACK"))
            bpy.ops.object.select_all(action="DESELECT")
            shellobj.select_set(True)
            bpy.context.view_layer.objects.active = shellobj
            old_origin = shellobj.location.copy()
            bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="MEDIAN")
            # build_map_shell stamps its outlines in the pre-origin_set frame.
            shift_outline_keys(
                shellobj,
                old_origin.x - shellobj.location.x,
                old_origin.y - shellobj.location.y,
            )
            # build_map_shell puts the pocket floor `tolerance` below the map's
            # lowest point; the extra tolerance lands the shell bottom on the
            # ground and the floor exactly under the map (lifted by
            # shellExtraHeight below).
            shellobj.location.z += gen.settings.shellExtraHeight + gen.settings.tolerance
            # build_map_shell passes shellExtraHeight as its bottom_wall.
            shellobj["floorThickness"] = gen.settings.shellExtraHeight
            shellobj["shapeRotation"] = gen.settings.shapeRotation

    # --- 2. Raise map/trail/elements with the plate ---------------------
    # The plate insert only sinks the map into a Solid Plate (plateInsert cuts
    # that pocket); on a Shell the map rests on the pocket floor instead.
    if plateobj is not None:
        _raise_overlays_with_plate(
            gen, gen.settings.plateThickness - gen.settings.plateInsertValue
        )
    elif shellobj is not None:
        _raise_overlays_with_plate(gen, gen.settings.shellExtraHeight)

    # --- 3. Text layout --------------------------------------------------
    only_fields = getattr(gen.settings, "textFields", None)
    if ribbon_slots and text_layout in RIBBON_SLOT_LAYOUTS:
        # The slots take the top and bottom of the border: no text there.
        only_fields = set(only_fields if only_fields is not None
                          else fields_for_layout(text_layout, shape))
        only_fields -= set(ribbon_slot_fields(text_layout, shape))
    if text_layout != "NONE":
        inset = gen.settings.textPlacement
        textobj = apply_text_layout(
            map_obj,
            plateobj or shellobj,
            text_layout,
            shape,
            inset=inset,
            inset_depth=gen.settings.plateInsertValue or 0.8,
            # Only these fields (one tile of a tiled backplate, whose
            # border is cut away where it faces another tile).
            only_fields=only_fields,
        )
        if (
            textobj is not None
            and not inset
            and text_layout in {"OUTER_EDGE", "CURVED"}
            and plate_mode == "SOLID_PLATE"
        ):
            textobj.location.z += gen.settings.plateThickness + 0.002

    # --- 4. Plate insert -------------------------------------------------
    if plateobj is not None:
        plateInsert(plateobj, map_obj)

    gen.runtime.textObj = textobj
    gen.runtime.plateObj = plateobj
    gen.runtime.shellObj = shellobj


def _strips_cross_sunk_water(gen, tp3d):
    """Whether roads or the extras' lines may cross water that Water Insert
    sinks: they keep their height there (roads.BridgedTerrain)."""
    from ...props import any_road_active  # deferred to avoid circular import
    from ..terrain import effective_water_insert

    mapped = gen.settings.elementSource == "OSM"
    return (
        # Land cover has water, but no strips: only a drawn road crosses it.
        (not mapped or tp3d.show_water or "WATER" in gen.runtime.drawnRegions)
        and tp3d.col_wInsert > 0
        and (
            drawn.has("road")
            or (
                mapped
                and (
                    any_road_active(tp3d)
                    or any(_extras.kind_active(tp3d, k) for k in _extras.EXTRA_KIND_NAMES)
                )
            )
        )
        and effective_water_insert(tp3d) > 0
    )


def _strip_terrain(gen, terrain, obj, surface):
    """The terrain roads and lines are built on (_terrain_tris_cache), taken
    while it is still uncut. *surface*: the map, or a copy with its water
    lowered."""
    from ..mesh_ops import recalculateNormals
    from ..osm.roads import BridgedTerrain, GroundSampler, _triangulated_terrain_faces

    tris = terrain.get("_terrain_tris_cache")
    if tris is not None:
        return tris
    recalculateNormals(surface)
    tris = _triangulated_terrain_faces(surface)
    unsunk = terrain.pop("_unsunk_tris", None)
    if unsunk is None and surface is not obj and bpy.context.scene.tp3d.col_wInsert > 0:
        unsunk = _triangulated_terrain_faces(obj)
    if unsunk and tris:
        tris = BridgedTerrain(unsunk, GroundSampler(tris))
    terrain["_terrain_tris_cache"] = tris
    return tris


def _beside_buildings(gen, terrain, polygon, width, label):
    """A separate strip's footprint cut so that no building stands over its
    slot (the piece goes in from above), with a warning if much is lost."""
    from .. import geometry2d as _g2d
    from ..osm import buildings as _bld_mod
    from ..osm.roads import building_keepout, strip_beside_buildings

    if terrain.get("buildings") is None or not _bld_mod._puzzle_buildings_data:
        return polygon
    if "_building_keepout" not in terrain:
        terrain["_building_keepout"] = building_keepout(
            [entry["poly"] for entry in _bld_mod._puzzle_buildings_data[0]],
            gen.elevation.el_sCutTolerance,
        )
    polygon, too_close = strip_beside_buildings(
        polygon, terrain["_building_keepout"], width
    )
    if too_close:
        _progress.WarningsOverlay.add_warning(
            _rpt(
                "{name}: many run too close to buildings to fit as separate pieces, so parts of them were left out. Choose a smaller area, or turn off buildings, to get more of them."
            ).format(name=_rpt(label)),
            "warn",
        )
    return _g2d.validate(polygon) if polygon is not None else None


def _rg_build_terrain_elements(
    gen: GenerationContext,
    phase_start=0.83,
    phase_end=0.95,
    prefetched_osm=None,
    tile_label=None,
) -> dict[str, Any]:
    """Create water, forest, city, glacier, building and road overlay meshes.

    Reads all flags directly from bpy.context.scene.tp3d.
    Returns a dict keyed by element name; values may be None if disabled.
    phase_start/phase_end control the overlay progress range for multi-tile callers.
    prefetched_osm: result dict from _rg_start_osm_prefetch, or from
    terrain_gen.fetch_combined_osm_data for a multi-tile batch fetched once
    over the combined bbox of every physical tile; if provided the per-kind
    OSM fetch below is skipped and this dict is handed straight to
    coloring_main/createOcean/create_buildings/create_roads as their own
    prefetched_tiles argument -- each of those iterates whatever bboxes are
    actually present rather than requiring an exact match against this
    tile's own grid, so a combined batch dataset (tiled over a larger area
    than this one tile) works the same as a per-tile one.
    tile_label: optional prefix for progress messages (e.g. "Tile 2/6") used by
    multi-tile callers so element messages keep their tile context visible.
    """
    from ...props import (  # deferred to avoid circular import
        any_road_active,
        get_road_active,
    )
    from ..metadata import (
        writeMetadata,  # deferred to avoid circular import at load time
    )
    from ..osm import buildings as _bld_mod
    from ..osm.buildings import create_buildings
    from ..osm.fetch_utils import OsmFetchSettings
    from ..osm.roads import TIER_TAGS, create_roads
    from ..scene import set_origin_to_3d_cursor

    # Cleared unconditionally (not just when disabled) so the puzzle flow's
    # getattr(module, '_puzzle_roads_data'/'_puzzle_buildings_data') lookup
    # never reuses stale data from an earlier generation that had roads/
    # buildings enabled -- these module globals are only ever (re)written
    # below when that element is actually built for THIS generation.
    global _puzzle_roads_data
    _puzzle_roads_data = None
    gen.runtime.paintedRegions = {}
    gen.runtime.plannedAreas = {}
    gen.runtime.ski = ski_piece(bpy.context.scene.tp3d)
    gen.runtime.built = None
    drawn.plan(gen, bpy.context.scene.tp3d)
    gen.runtime.paintPicture = paint_picture.begin(gen, bpy.context.scene.tp3d)
    _bld_mod._puzzle_buildings_data = None
    from ..terrain import (  # deferred to avoid circular import at load time
        _COLORING_EMPTY,
        _COLORING_FILTERED,
        _COLORING_PAINTED,
        _fetch_all_kinds_parallel,
        coloring_main,
        createOcean,
        createOceanFromWaterPolygons,
    )

    tp3d = bpy.context.scene.tp3d
    map_km: float | None = gen.runtime.mapKm
    _ov = _progress.ProgressOverlay.get()

    # --------------------------------------------------
    # Standard coloring elements (all share the same pattern).
    # To add a new layer: append one tuple here and nothing else.
    #   (result_key, active_flag_attr, max_size_const, phase_label, fetch_message)
    # --------------------------------------------------
    COLORING_ELEMENTS = [
        (
            "forest",
            "col_fActive",
            const.FOREST_MAXSIZE,
            "Forest",
            "Fetching forest data…",
        ),
        (
            "water",
            lambda t: (
                t.show_water
                and (t.col_wBodiesActive or t.col_wMinorActive or t.col_wMajorActive)
            ),
            const.WATER_MAXSIZE,
            "Water",
            "Fetching water data…",
        ),
        (
            "scree",
            "col_scrActive",
            const.SCREE_MAXSIZE,
            "Scree",
            "Fetching scree data…",
        ),
        ("city", "col_cActive", const.CITY_MAXSIZE, "City", "Fetching city data…"),
        (
            "greenspace",
            "col_grActive",
            const.GREENSPACE_MAXSIZE,
            "Greenspace",
            "Fetching greenspace data…",
        ),
        (
            "farmland",
            "col_faActive",
            const.FARMLAND_MAXSIZE,
            "Farmland",
            "Fetching farmland data…",
        ),
        (
            "glacier",
            "col_glActive",
            const.GLACIER_MAXSIZE,
            "Glacier",
            "Fetching glacier data…",
        ),
    ]
    # Extras ride along as ordinary coloring kinds. In Paint mode later
    # elements paint over earlier ones, so run them lowest overlap priority
    # first -- the inverse of _terrain_priority_order(): Ski Area, City, ...,
    # Forest, the small area Extras, Water, and the line Extras last.
    COLORING_ELEMENTS += _extras.coloring_entries(const.EXTRAS_MAXSIZE)
    _priority = _terrain_priority_order()
    COLORING_ELEMENTS.sort(key=lambda row: -_priority.index(row[0]))

    # ESA WorldCover: its land cover is vectorized into one polygon per kind
    # and built by the same coloring_main() steps as OSM in every element
    # mode -- smoothing, area filter, Paint/texture/extruder output alike.
    _landcover_polys = (
        _landcover_polygons(gen, tp3d)
        if gen.settings.elementSource == "WORLDCOVER"
        else {}
    )

    # Count total active elements (coloring + optional ocean/buildings/roads) for progress spread
    _ELEM_PHASE_START = phase_start
    _ELEM_PHASE_END = phase_end
    if map_km is None:
        raise GenerationError(_rpt("map_km value not set properly."))
    _active_elem_flags = (
        [
            flag
            for _, flag, size, _, _ in COLORING_ELEMENTS
            if (flag(tp3d) if callable(flag) else getattr(tp3d, flag) == 1)
            and map_km <= size
        ]
        + (
            ["_ocean"]
            if tp3d.show_water
            and tp3d.el_oActive == 1
            and map_km <= const.COASTLINE_WATERPOLY_MAXSIZE
            else []
        )
        + (
            ["_buildings"]
            if tp3d.el_bActive == 1 and map_km <= const.BUILDINGS_MAXSIZE
            else []
        )
        + (
            ["_roads"]
            if any_road_active(tp3d) and map_km <= const.ROADS_MAXSIZE
            else []
        )
        if gen.settings.elementSource == "OSM"
        else list(_landcover_polys)
    )
    obj: bpy.types.Mesh = cast(bpy.types.Mesh, gen.runtime.mapObject)
    scaleHor = gen.runtime.sScaleHor
    _total_active = max(len(_active_elem_flags), 1)
    _elem_step = (_ELEM_PHASE_END - _ELEM_PHASE_START) / _total_active
    _elem_idx = [0]  # mutable counter

    def _advance_elem_progress(phase_label, msg):
        if _ov.active:
            pct = _ELEM_PHASE_START + _elem_idx[0] * _elem_step
            full_msg = f"{tile_label} — {msg}" if tile_label else msg
            _ov.update(percent=pct, phase=phase_label, message=full_msg)
        _elem_idx[0] += 1

    _water_feat_active = (
        gen.settings.elementSource == "OSM"
        and tp3d.show_water
        and (tp3d.col_wBodiesActive or tp3d.col_wMinorActive or tp3d.col_wMajorActive)
        and map_km <= const.WATER_MAXSIZE
    )
    _ocean_active = (
        tp3d.show_water
        and tp3d.el_oActive == 1
        and map_km <= const.COASTLINE_WATERPOLY_MAXSIZE
    )
    _water_ocean_combined = _water_feat_active and _ocean_active

    # --------------------------------------------------
    # Fetch all active OSM kinds unless already done by the background thread
    # started before elevation (prefetched_osm != None means data is ready).
    # --------------------------------------------------
    if prefetched_osm is None:
        _lat_step = min(2.0, gen.runtime.tbMaxLat - gen.runtime.tbMinLat)
        _lon_step = min(2.0, gen.runtime.tbMaxLon - gen.runtime.tbMinLon)
        _tile_lats = math.ceil(
            (gen.runtime.tbMaxLat - gen.runtime.tbMinLat) / _lat_step
        )
        _tile_lons = math.ceil(
            (gen.runtime.tbMaxLon - gen.runtime.tbMinLon) / _lon_step
        )
        _tile_tasks = [
            (
                gen.runtime.tbMinLat + k * _lat_step,
                gen.runtime.tbMinLon + l * _lon_step,
                gen.runtime.tbMinLat + k * _lat_step + _lat_step,
                gen.runtime.tbMinLon + l * _lon_step + _lon_step,
            )
            for k in range(_tile_lats)
            for l in range(_tile_lons)
        ]
        _overpass_semaphore = threading.Semaphore(
            1
        )  # max 1 concurrent live Overpass request (avoid 429s on the public instance)
        _fetch_settings = OsmFetchSettings(
            disable_cache=tp3d.disableCache,
            api_retries=tp3d.apiRetries,
            mapsize=map_km,
            road_tiers={tier: get_road_active(tp3d, tier) for tier in TIER_TAGS},
            water_ponds=bool(tp3d.show_water and tp3d.col_wBodiesActive),
            water_small_rivers=bool(tp3d.show_water and tp3d.col_wMinorActive),
            water_big_rivers=bool(tp3d.show_water and tp3d.col_wMajorActive),
            exclude_alleys=True,
        )
        _active_kind_tasks = (
            [
                (key.upper(), _tile_tasks)
                for key, flag_attr, max_size, _, _ in COLORING_ELEMENTS
                if (
                    flag_attr(tp3d)
                    if callable(flag_attr)
                    else getattr(tp3d, flag_attr) == 1
                )
                and map_km <= max_size
            ]
            if gen.settings.elementSource == "OSM"
            else []
        )
        # Buildings/roads/coastline aren't in COLORING_ELEMENTS but are fetched
        # in this same combined batch (mirrors _rg_start_osm_prefetch) so
        # create_buildings/create_roads/createOcean below can reuse the
        # already-fetched + disk-cached tiles instead of re-querying Overpass.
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
        _all_prefetched = _fetch_all_kinds_parallel(
            _active_kind_tasks, _overpass_semaphore, settings=_fetch_settings
        )
    else:
        _all_prefetched = prefetched_osm
    _trees.store(obj, tp3d, map_km, _all_prefetched, gen.runtime.mapOutline)

    # After batch download completes, show 100% for all fetched kinds so the
    # strip indicates the download is done while mesh building is still pending.
    # The final set_fetch_done/empty/filtered below flips each badge to ✓ once
    # the mesh operations for that kind are complete.
    if _ov.active:
        for key, flag_attr, max_size, _unused, _unused2 in COLORING_ELEMENTS:
            if (
                (
                    flag_attr(tp3d)
                    if callable(flag_attr)
                    else getattr(tp3d, flag_attr) == 1
                )
                and map_km <= max_size
                and _all_prefetched.get(key.upper())
            ):
                _ov.set_fetch_ready(_chip_key(key))
        # Buildings, roads, and ocean are pre-fetched in the same batch but aren't
        # in COLORING_ELEMENTS, so mark them ready here too.
        if (
            tp3d.el_bActive == 1
            and map_km <= const.BUILDINGS_MAXSIZE
            and _all_prefetched.get("BUILDINGS")
        ):
            _ov.set_fetch_ready("buildings")
        if (
            any_road_active(tp3d)
            and map_km <= const.ROADS_MAXSIZE
            and _all_prefetched.get("STREETS")
        ):
            _ov.set_fetch_ready("roads")
        if (
            tp3d.show_water
            and tp3d.el_oActive == 1
            and map_km <= const.COASTLINE_MAXSIZE
            and _all_prefetched.get("COASTLINE")
        ):
            _ov.set_fetch_ready("water")

    terrain: dict[str, Any] = {}
    terrain["_osm_polygons"] = {}  # populated only when creating a texture
    _sources: dict[str, dict] = {}  # elements planned together before they are built
    _water_mode = own_modes.element_mode(tp3d, "WATER")
    if _water_mode == own_modes.PAINT and _strips_cross_sunk_water(gen, tp3d):
        # Paint recesses the map itself while the water is colored below.
        from ..osm.roads import _triangulated_terrain_faces

        terrain["_unsunk_tris"] = _triangulated_terrain_faces(obj)
    _water_result = None  # raw coloring_main() result for 'water' -- replayed below if ocean finds nothing
    # The extra kinds share a chip ("extras", or "roads" for railways):
    # collect their outcomes ("done"/"failed"/"empty"/"filtered") per chip
    # and set each once below (the roads chip after the roads themselves).
    _chip_outcomes: dict[str, list] = {}
    _too_big_chips: set = set()

    def _report(key, outcome):
        if gen.settings.elementSource != "OSM":
            return  # WorldCover has one "landcover" chip, set by its fetch
        if key in _extras.EXTRA_KEYS:
            _chip_outcomes.setdefault(_chip_key(key), []).append(outcome)
        else:
            _set_chip(_ov, key, outcome)

    def _warn_too_big(phase):
        _progress.WarningsOverlay.add_warning(
            _rpt("Map too big for {}.").format(_rpt(phase)), "warn"
        )

    for key, flag_attr, max_size, phase, msg in COLORING_ELEMENTS:
        terrain[key] = None
        _from_landcover = key in _landcover_polys
        # Turned on, and from OpenStreetMap.
        _mapped = gen.settings.elementSource == "OSM" and (
            flag_attr(tp3d) if callable(flag_attr) else getattr(tp3d, flag_attr) == 1
        )
        _fits = map_km <= max_size
        # What is drawn by hand is built without the mapped ones, too.
        _by_hand = key.upper() in gen.runtime.drawnRegions
        if _from_landcover or _mapped or _by_hand:
            if _by_hand and _mapped and not _fits:
                _warn_too_big(phase)
            if _from_landcover or _fits or _by_hand:
                _advance_elem_progress(
                    phase, f"{phase}: building from land cover…" if _from_landcover else msg
                )
                _cutter_out = {} if gen.settings.elementMode == "SEPARATE" else None
                # Extras hand their lines back, to be built like roads
                # (_rg_build_line_roads) instead of colored.
                _lines_out = {} if key.upper() in _extras.EXTRA_KIND_NAMES else None
                _region_out = {} if is_planned(gen, key) else None
                _least = fetch_threshold(gen, key) if _region_out is not None else None
                if _least is None and _from_landcover:
                    _least = min_area(tp3d, "el_wcMinFeatureArea")
                _result = coloring_main(
                    gen,
                    key.upper(),
                    prefetched_tiles=_all_prefetched.get(key.upper(), {}) if _mapped and _fits else {},
                    cutter_out=_cutter_out,
                    prebuilt_geom=_landcover_polys.get(key),
                    min_area=_least,
                    lines_out=_lines_out,
                    region_out=_region_out,
                )
                if _region_out:
                    _sources[key] = _region_out
                if _lines_out and _lines_out.get("polygon") is not None:
                    terrain.setdefault("_line_polys", {})[key.upper()] = _lines_out["polygon"]
                    if gen.runtime.paintPicture is not None and own_modes.strip_apart(tp3d, key):
                        gen.runtime.paintPicture.draw(
                            f"{key.upper()}_LINES", _lines_out["polygon"], separate=True
                        )
                    if _result is _COLORING_EMPTY:
                        _result = _COLORING_PAINTED  # lines only: still "done"
                if key == "water":
                    _water_result = _result
                if _result is _COLORING_EMPTY:
                    terrain[key] = None
                    _report(key, "empty")
                elif _result is _COLORING_FILTERED:
                    terrain[key] = None
                    _report(key, "filtered")
                elif _result is _COLORING_PAINTED:
                    terrain[key] = None  # object was deleted after painting
                    _report(key, "done")
                elif isinstance(_result, _ColoringTextureResult):
                    terrain["_osm_polygons"][_result.kind] = _result.polygon
                    terrain[key] = None
                    _report(key, "done")
                elif _result is None:
                    terrain[key] = None
                    _report(key, "failed")
                else:
                    terrain[key] = _result
                    _report(key, "done")
                    if gen.settings.elementMode == "SEPARATE":
                        from ..mesh_ops import (
                            separate_mode_recess_cutter,
                            separate_mode_recess_cutter_from_prism,
                        )

                        _prism = (_cutter_out or {}).get("prism")
                        if _prism is not None:
                            separate_mode_recess_cutter_from_prism(_prism, _result, obj)
                            bpy.data.objects.remove(_prism, do_unlink=True)
                        else:
                            separate_mode_recess_cutter(_result, obj)
                if key == "water" and _water_ocean_combined:
                    # Ocean will complete this chip; hold at 50%
                    _ov.set_fetch_progress("water", 0.5)
            else:
                print(
                    f"INFO: MAP IS TOO BIG FOR {key.upper()} (< {max_size} km required)"
                )
                if key == "plaza" and map_km <= const.EXTRAS_MAXSIZE:
                    _progress.WarningsOverlay.add_warning(
                        _rpt("Map too big for the squares (< {max_size} km required).").format(
                            max_size=int(max_size)
                        ),
                        "warn",
                    )
                    continue
                if key in _extras.EXTRA_KEYS:
                    # One warning for the whole group, below.
                    _too_big_chips.add(_chip_key(key))
                    continue
                _warn_too_big(phase)

    for _chip in sorted(_too_big_chips):
        _label = "Extras" if _chip == _extras.CHIP_KEY else "Railways"
        _progress.WarningsOverlay.add_warning(
            _rpt("Map too big for {}.").format(_rpt(_label)), "warn"
        )
    if _chip_outcomes.get(_extras.CHIP_KEY):
        _set_chip(_ov, _extras.CHIP_KEY, _merge_outcomes(_chip_outcomes[_extras.CHIP_KEY]))
    # Railways alone (no road tier ticked): nothing else will set the chip.
    if _chip_outcomes.get("roads") and not (
        any_road_active(tp3d) and map_km <= const.ROADS_MAXSIZE
    ):
        _set_chip(_ov, "roads", _merge_outcomes(_chip_outcomes["roads"]))

    # --------------------------------------------------
    # Ocean — unique creation logic.
    # --------------------------------------------------
    terrain["ocean"] = None
    if gen.settings.elementSource == "OSM" and tp3d.show_water and tp3d.el_oActive == 1:
        if map_km <= const.COASTLINE_MAXSIZE:
            _advance_elem_progress("Ocean", "Creating ocean…")
            _ov.set_fetch_progress("water", 0.5 if _water_feat_active else 0.0)
            print("Create Ocean")
            _coastline_tiles = _all_prefetched.get("COASTLINE", {})
            terrain["ocean"] = createOcean(gen, _coastline_tiles, scaleHor, obj)
        elif map_km <= const.COASTLINE_WATERPOLY_MAXSIZE:
            # Too big for the Overpass coastline-way pipeline, but still within
            # range of the prebuilt global water-polygon dataset -- use that
            # instead of skipping ocean generation outright. See
            # TP3D_water_polygon_integration_plan.md for why this is a
            # separate, much larger size band than COASTLINE_MAXSIZE.
            _advance_elem_progress("Ocean", "Creating ocean (water polygon dataset)…")
            _ov.set_fetch_progress("water", 0.5 if _water_feat_active else 0.0)
            print("Create Ocean (water polygon dataset fallback)")
            terrain["ocean"] = createOceanFromWaterPolygons(gen, scaleHor, obj)
        else:
            terrain["ocean"] = "_TOO_BIG"

        if terrain["ocean"] == "_TOO_BIG":
            terrain["ocean"] = None
            print(
                f"INFO: MAP IS TOO BIG FOR COASTLINE "
                f"(< {const.COASTLINE_WATERPOLY_MAXSIZE}km required)"
            )
            water_phase = _rpt("Ocean")
            _progress.WarningsOverlay.add_warning(
                _rpt("Map too big for {}.").format(water_phase), "warn"
            )
        elif isinstance(terrain["ocean"], _ColoringTextureResult):
            terrain["_osm_polygons"][terrain["ocean"].kind] = terrain["ocean"].polygon
            terrain["ocean"] = None
            _ov.set_fetch_done("water", success=True)
        elif terrain["ocean"] is not None:
            _ov.set_fetch_done("water", success=True)
        elif _water_ocean_combined:
            # No coastline/water nearby (or it failed to build) -- that's normal
            # for an inland map, not a failure. Fall back to the water-features
            # chip's own result instead of marking the combined chip red just
            # because there's no ocean in this area.
            if _water_result is _COLORING_EMPTY:
                _ov.set_fetch_empty("water")
            elif _water_result is _COLORING_FILTERED:
                _ov.set_fetch_filtered("water")
            else:
                _ov.set_fetch_done("water", success=_water_result is not None)
        else:
            # No coastline in this area -- see the combined branch above.
            _ov.set_fetch_empty("water")

    if gen.runtime.paintPicture is not None:
        from .. import geometry2d as _g2d

        _region = gen.runtime.paintedRegions.get("OCEAN")
        if _region is None and terrain["ocean"] is not None:
            _region = _g2d.footprint_with_holes(terrain["ocean"], down_only=True)
        gen.runtime.paintPicture.draw("OCEAN", _region, separate=_water_mode == own_modes.SINGLE)

    if terrain["ocean"] is not None and is_planned(gen, "ocean"):
        from .. import geometry2d as _g2d

        _region = _g2d.footprint_with_holes(terrain["ocean"], down_only=True)
        if _region is not None and not _region.is_empty:
            _sources["ocean"] = {"region": _region}
            bpy.data.objects.remove(terrain["ocean"], do_unlink=True)
            terrain["ocean"] = None

    _build_planned_areas(gen, terrain, _sources, _all_prefetched)

    print("Base elements Created")

    # Multi and Single Extruder: the water/ocean pieces are flattened/sunk on
    # their own and only recessed into the map later (_apply_*_booleans), so
    # buildings and roads sample a map copy whose water is already where
    # those pieces will sit -- Paint on Map gets this for free, its map is
    # recessed in place. Removed again once both are built.
    _water_surface = None
    if _water_mode != own_modes.PAINT and (
        terrain.get("water") is not None or terrain.get("ocean") is not None
    ):
        from ..terrain import water_lowered_surface

        _water_surface = water_lowered_surface(
            obj, terrain.get("water"), terrain.get("ocean")
        )
    try:
        _rg_build_buildings_and_roads(
            gen, terrain, obj, tp3d, map_km, _all_prefetched,
            _advance_elem_progress, _chip_outcomes, _water_surface,
        )
    finally:
        if _water_surface is not None:
            bpy.data.objects.remove(_water_surface, do_unlink=True)

    gen.runtime.elements = terrain
    paint_picture.finish(gen, tp3d)

    return terrain


def _build_planned_areas(gen, terrain, sources, prefetched):
    """Plan the separate elements together (part_plan.py), and build them as
    planned."""
    from ...props import any_road_active  # deferred to avoid circular import
    from ..osm.roads import road_footprint
    from ..terrain import _stamp_ocean_metadata, coloring_main

    tp3d = bpy.context.scene.tp3d
    if not sources and "_line_polys" not in terrain:
        return
    roads = None
    mapped = (
        gen.settings.elementSource == "OSM"
        and any_road_active(tp3d)
        and gen.runtime.mapKm <= const.ROADS_MAXSIZE
    )
    if sources and (mapped or drawn.has("road")) and not own_modes.strip_apart(tp3d, "ROADS"):
        # Separate elements leave room for roads that stay on the map.
        terrain["_road_footprint"] = road_footprint(
            gen, gen.runtime.sScaleHor or 1, prefetched.get("STREETS"), mapped=mapped
        )
        roads = terrain["_road_footprint"].polygon
    order = _terrain_priority_order()
    plan_areas(gen, terrain, order, sources, roads)
    for key, area in gen.runtime.plannedAreas.items():
        built = coloring_main(gen, key.upper(), prebuilt_geom=area.whole, planned=True)
        if not isinstance(built, bpy.types.Object):
            print(f"[TP3D plan] could not build {key}")
            continue
        terrain[key] = built
        if key == "ocean":
            built.data.materials.clear()
            built.data.materials.append(bpy.data.materials.get("WATER"))
            _stamp_ocean_metadata(built)


def _rg_build_buildings_and_roads(
    gen, terrain, obj, tp3d, map_km, _all_prefetched,
    _advance_elem_progress, _chip_outcomes, surface_obj,
):
    """Buildings and roads, draped onto *surface_obj* (the map, or a
    water-lowered copy of it). Separate water sinks beside the roads, not
    under them, so they stay on the map itself then."""
    global _puzzle_roads_data
    from ...props import any_road_active  # deferred to avoid circular import
    from ..metadata import writeMetadata  # deferred to avoid circular import at load time
    from ..osm import buildings as _bld_mod
    from ..osm.buildings import create_buildings
    from ..osm.roads import create_roads
    from ..scene import set_origin_to_3d_cursor

    _ov = _progress.ProgressOverlay.get()
    _surface = (
        surface_obj
        if surface_obj is not None and own_modes.element_mode(tp3d, "WATER") == own_modes.MULTI
        else obj
    )

    # --------------------------------------------------
    # Buildings — own creation function + intersection post-processing.
    # --------------------------------------------------
    terrain["buildings"] = None
    _mapped = gen.settings.elementSource == "OSM" and tp3d.el_bActive == 1
    _fits = map_km <= const.BUILDINGS_MAXSIZE
    _by_hand = drawn.has("building")
    if _mapped or _by_hand:
        if _by_hand and _mapped and not _fits:
            _progress.WarningsOverlay.add_warning(
                _rpt("Map too big for {}.").format(_rpt("Buildings")), "warn"
            )
        if _fits or _by_hand:
            _advance_elem_progress("Buildings", "Fetching building data…")
            _ov.set_fetch_progress("buildings", 0.0)
            _ov.set_fetch_ready("buildings")
            buildings = create_buildings(
                gen,
                10,
                gen.runtime.sScaleHor or 1,
                prefetched_tiles=_all_prefetched.get("BUILDINGS"),
                surface_obj=surface_obj,
                mapped=_mapped and _fits,
            )

            if buildings is _bld_mod.BUILDINGS_EMPTY:
                _ov.set_fetch_empty("buildings")
            else:
                if buildings is not None:
                    # Buildings are already clipped to the map shape in 2D inside
                    # create_buildings, so no 3D boolean clip is needed here.
                    set_origin_to_3d_cursor(buildings)
                    buildings.name = obj.name + "_" + "BUILDINGS"
                    terrain["buildings"] = buildings
                    writeMetadata(buildings, type="BUILDINGS")
                _ov.set_fetch_done("buildings", success=buildings is not None)
        else:
            print("INFO: MAP IS TOO BIG FOR BUILDINGS (< 10Km Map size Required)")
            _progress.WarningsOverlay.add_warning(
                _rpt("Map too big for {}.").format(_rpt("Buildings")), "warn"
            )

    # --------------------------------------------------
    # Roads — own creation function + clipping + material post-processing.
    # --------------------------------------------------
    terrain["roads"] = None
    _mapped = gen.settings.elementSource == "OSM" and any_road_active(tp3d)
    _fits = map_km <= const.ROADS_MAXSIZE
    _by_hand = drawn.has("road")
    if _mapped or _by_hand:
        if _by_hand and _mapped and not _fits:
            _progress.WarningsOverlay.add_warning(
                _rpt("Map too big for {}.").format(_rpt("Roads")), "warn"
            )
        if _fits or _by_hand:
            _advance_elem_progress("Roads", "Fetching road data…")
            _ov.set_fetch_progress("roads", 0.0)
            _ov.set_fetch_ready("roads")
            if gen.runtime.sScaleHor is None:
                raise GenerationError(_rpt("ScaleHor not Set"))
            # Cache the terrain's own triangulated grid NOW, while terrain is
            # still pristine (no boolean cuts yet) -- both create_roads' own
            # cutter (so it stops exactly at the terrain surface instead of
            # the model's bounding box) and finalize_roads() (called later,
            # after roads is used as the cheap boolean cutter) need this
            # original height data under the road footprint, which a cut
            # would otherwise destroy.
            from ..osm.roads import (
                compute_full_depth_bottom_z,
                road_level_radius,
            )

            _terrain_tris_cache = _strip_terrain(gen, terrain, obj, _surface)
            # PAINT and MULTI_EXTRUDER: roads are a thin raised strip on the
            # terrain, printed in place with the map -- no cutout. Single
            # Extruder modes need roads to stand on its own as a base-to-top
            # piece, like the coloring elements and the SCM trail groove
            # insert, so it can be printed/assembled separately instead of
            # being a sliver with nothing to sit on.
            _roads_full_depth = own_modes.strip_apart(tp3d, "ROADS")
            terrain["_roads_full_depth"] = _roads_full_depth
            result = create_roads(
                gen,
                gen.elevation.el_sHeight,
                gen.runtime.sScaleHor,
                terrain_tris=_terrain_tris_cache,
                prefetched_tiles=_all_prefetched.get("STREETS"),
                footprint=terrain.pop("_road_footprint", None),
                mapped=_mapped and _fits,
            )
            if result is not None:
                roads, roads_polygon = result
                if gen.runtime.paintPicture is not None and (
                    _roads_full_depth or (gen.texture.useTexture and gen.texture.texRoads)
                ):
                    gen.runtime.paintPicture.draw("ROADS", roads_polygon, separate=_roads_full_depth)
                roads_polygon = _beside_railways(gen, terrain, roads_polygon, _roads_full_depth)
                if roads_polygon is None:
                    bpy.data.objects.remove(roads, do_unlink=True)
                    roads = gen.runtime.roadObj = gen.runtime.roadUnion = None
                elif _roads_full_depth:
                    roads_polygon = _beside_buildings(
                        gen, terrain, roads_polygon, road_level_radius(roads), "Roads"
                    )
                    roads_polygon = _inside_edge(gen, roads_polygon, road_level_radius(roads), "Roads")
                    if roads_polygon is None:
                        bpy.data.objects.remove(roads, do_unlink=True)
                        roads = gen.runtime.roadObj = gen.runtime.roadUnion = None
                terrain["roads_polygon"] = roads_polygon
                terrain["_terrain_tris_cache"] = _terrain_tris_cache
                terrain["_roads_height"] = _road_height(
                    gen, obj, _terrain_tris_cache, roads_polygon,
                    gen.elevation.el_sHeight, _roads_full_depth,
                )
                _puzzle_roads_data = None if roads_polygon is None else (
                    roads_polygon,
                    terrain["_terrain_tris_cache"],
                    terrain["_roads_height"],
                    road_level_radius(roads),
                )
                terrain["roads_bottom_z"] = None
                if _roads_full_depth and roads_polygon is not None:
                    terrain["roads_bottom_z"] = compute_full_depth_bottom_z(
                        terrain["_terrain_tris_cache"],
                        roads_polygon,
                        terrain["_roads_height"],
                    )
                if (
                    gen.texture.useTexture
                    and roads_polygon is not None
                    and gen.texture.texRoads
                ):
                    terrain["_osm_polygons"]["ROADS"] = roads_polygon
                if gen.texture.useTexture and gen.texture.texRoads:
                    # Paint Roads — polygon stored above; discard the mesh.
                    terrain["_painted_roads"] = roads_polygon
                    bpy.data.objects.remove(roads, do_unlink=True)
                    roads = None
                    gen.runtime.roadObj = None
                # Else fall through so roads is stored as a PAINT-style overlay
                if roads is not None:
                    set_origin_to_3d_cursor(roads)
                    roads.data.materials.clear()
                    roads.data.materials.append(bpy.data.materials.get("ROADS"))
                    terrain["roads"] = roads
                    roads.name = obj.name + "_" + "ROADS"
                    writeMetadata(roads, type="ROADS")
                    gen.runtime.roadObj = roads
                    gen.runtime.roadUnion = roads_polygon
                _ov.set_fetch_done("roads", success=True)
            else:
                # No road in this area -- normal, not a failure (create_roads
                # raises on a real fetch/build error). Gray "0" like the other
                # elements' empty result.
                print("INFO: No road data returned, skipping road processing.")
                # Railways built under this same chip still count.
                _set_chip(_ov, "roads", _merge_outcomes(_chip_outcomes.get("roads", [])))
        else:
            print("INFO: MAP IS TOO BIG FOR STREETS (< 100Km Map size Required)")
            _progress.WarningsOverlay.add_warning(
                _rpt("Map too big for {}.").format(_rpt("Roads")), "warn"
            )

    _rg_build_line_roads(gen, terrain, obj, _surface)


def _road_height(gen, obj, terrain_tris, polygon, height, full_depth):
    """*height*, or minus the depth of roads (and railways) that are level
    with the ground: Flush with Terrain."""
    from ..osm.roads import flush_road_height

    if (
        polygon is None
        or not bpy.context.scene.tp3d.el_sFlush
        or (gen.texture.useTexture and gen.texture.texRoads)
    ):
        return height
    base = min((obj.matrix_world @ v.co).z for v in obj.data.vertices)
    flush = flush_road_height(
        terrain_tris, polygon, height, base, gen.elevation.el_sCutDepth if full_depth else 0.0
    )
    if flush is None:
        _warn_roads_not_flush()
        return height
    return flush


def _warn_roads_not_flush():
    _progress.WarningsOverlay.add_warning(
        _rpt("The roads could not be cut into the map, so they stand on it."), "warn"
    )


def _cut_flush_strip(gen, obj, terrain, polygon, height):
    """Cut roads level with the ground (*height* below 0) out of the map and
    the element pieces on it, without a gap. False, with nothing changed, when
    that would break the map."""
    from shapely.affinity import translate

    from ..mesh_ops import boolean_operation, is_mesh_manifold, recalculateNormals
    from ..osm.roads import flush_road_cutter

    location = obj.matrix_world.translation
    outline = gen.runtime.mapOutline
    if outline is not None:
        outline = translate(outline, xoff=location.x, yoff=location.y)
    high = max((obj.matrix_world @ v.co).z for v in obj.data.vertices) + 20.0
    verts, faces = flush_road_cutter(
        terrain["_terrain_tris_cache"], polygon, -height, outline, high
    )
    if not verts:
        return False
    mesh = bpy.data.meshes.new("RoadCutter")
    mesh.from_pydata([(x - location.x, y - location.y, z) for x, y, z in verts], [], faces)
    cutter = bpy.data.objects.new("RoadCutter", mesh)
    cutter.location = (location.x, location.y, 0.0)
    bpy.context.collection.objects.link(cutter)
    bpy.context.view_layer.update()
    recalculateNormals(cutter)

    pieces = [obj]
    for key in _terrain_priority_order():
        piece = terrain.get(key)
        if piece is not None and piece.type == "MESH" and piece not in pieces:
            pieces.append(piece)
    before = [(piece, piece.data.copy(), is_mesh_manifold(piece)) for piece in pieces]
    try:
        whole = is_mesh_manifold(cutter)
        for piece, old, was_whole in before if whole else ():
            boolean_operation(
                piece, cutter, "DIFFERENCE", solver="MANIFOLD" if was_whole else "EXACT"
            )
            if was_whole and piece.data.vertices and not is_mesh_manifold(piece):
                whole = False
                break
        whole = whole and bool(obj.data.vertices)
        for piece, old, _was_whole in before:
            unused = old
            if not whole:
                unused, piece.data = piece.data, old
            if unused.users == 0:
                bpy.data.meshes.remove(unused)
    finally:
        bpy.data.objects.remove(cutter, do_unlink=True)
    if whole:
        obj[_extras.FLUSH_ROADS_PROP] = True
        for key, piece in list(terrain.items()):
            if piece is not obj and any(piece is p for p in pieces) and not piece.data.vertices:
                bpy.data.objects.remove(piece, do_unlink=True)  # it was all under the road
                terrain[key] = None
    return whole


def _inside_edge(gen, polygon, width, label):
    """A separate strip's footprint within the kept outer edge."""
    edge = outer_edge(gen)
    if edge is None or polygon is None or polygon.is_empty:
        return polygon
    return edge.piece(
        polygon, max(0.025, float(gen.elevation.el_sCutTolerance)), strip_thin(width), label
    )


def _beside_railways(gen, terrain, roads_polygon, full_depth):
    """The roads' footprint without the railways, which win where the two
    cross. As separate pieces they keep the cut tolerance to each other. None
    when no road is left."""
    from .. import geometry2d as _g2d

    line_polys = terrain.get("_line_polys") or {}
    railways = line_polys.get("RAILWAY")
    if railways is None or railways.is_empty or roads_polygon is None:
        return roads_polygon
    if full_depth:
        width = _extras.line_width(bpy.context.scene.tp3d, "RAILWAY", gen.runtime.sScaleHor)
        railways = _beside_buildings(gen, terrain, railways, width, "Railways")
        terrain["_railways_beside_buildings"] = True
        if railways is None or railways.is_empty:
            line_polys.pop("RAILWAY")
            return roads_polygon
        line_polys["RAILWAY"] = railways
        railways = railways.buffer(
            max(0.025, float(gen.elevation.el_sCutTolerance)), join_style="mitre"
        )
    left = _g2d.validate(roads_polygon.difference(railways))
    return None if left is None or left.is_empty else left


def _rg_build_line_roads(gen, terrain, obj, surface):
    """The extras' lines (ski lifts, pistes, railways, runways, custom
    lines -- coloring_main's lines_out) become strips standing on the map
    like roads, each in its element's color: a placeholder object per
    element here, cut and rebuilt from the terrain grid by the same steps as
    the roads (_cut_roads_from_terrain_and_elements, _finalise_roads). Where
    they overlap, railways win over roads (which were cut for them already,
    _beside_railways), then roads, then the overlap priority's order."""
    from .. import geometry2d as _g2d
    from ..metadata import writeMetadata  # deferred to avoid circular import at load time
    from ..osm.roads import compute_full_depth_bottom_z
    from ..terrain import KIND_MATERIAL_OVERRIDE

    line_polys = terrain.pop("_line_polys", None) or {}
    terrain["_line_roads"] = []
    # Whether the map got roads or lines as separate pieces through their own
    # print mode (not the shared one) -- what Post-processing and Split go by,
    # not the setting: with no such strip built the map is plain Paint.
    shared_single = gen.settings.elementMode == own_modes.SINGLE
    obj[_extras.SEPARATE_LINES_PROP] = not shared_single and terrain.get("roads_bottom_z") is not None
    if not line_polys:
        return
    terrain_tris = _strip_terrain(gen, terrain, obj, surface)
    tp3d = bpy.context.scene.tp3d
    roads_polygon = terrain.get("roads_polygon")
    if "RAILWAY" in line_polys and _extras.railways_widened(tp3d, gen.runtime.sScaleHor):
        from ...props import any_road_active  # deferred to avoid circular import

        if not any_road_active(tp3d):  # else the roads said so
            _progress.WarningsOverlay.add_warning(
                _rpt("Some railways were too thin and made thicker"), "warn"
            )
    taken = None
    # Footprints of the separate pieces built so far (full-depth railways, then
    # roads, then line strips). Each piece's cutout is its footprint grown by
    # the cut tolerance, so two pieces sharing an edge would sit in one
    # cutout with no play between them: a later piece keeps that same
    # tolerance away from the earlier ones.
    separate = None
    roads_separate = terrain.get("roads_bottom_z") is not None

    def add(union, polygon):
        if polygon is None or polygon.is_empty:
            return union
        return polygon if union is None or union.is_empty else union.union(polygon)

    if "RAILWAY" not in line_polys:
        taken = roads_polygon
        separate = roads_polygon if roads_separate else None
    gap = max(0.025, float(gen.elevation.el_sCutTolerance))
    _order = _terrain_priority_order()
    # "Combine ski parts into one object": its lines are cut and judged as one
    # strip, in the place of the first, then shared out among the colors.
    ski = gen.runtime.ski
    ski_kinds = [k for k in ski.runs if k in line_polys] if ski is not None else []
    ski_shares = None
    for kind in sorted(line_polys, key=lambda k: (k != "RAILWAY", _order.index(k.lower()))):
        if kind in ski_kinds:
            if ski_shares is None:
                ski_shares = _ski_strip(gen, terrain, ski, ski_kinds, line_polys, taken, separate, gap)
                taken, separate = add(taken, ski.line), add(separate, ski.line)
            polygon = ski_shares.get(kind)
        else:
            polygon = line_polys[kind]
        width = float(_extras.line_width(tp3d, kind, gen.runtime.sScaleHor or 0.0))
        line_mode = own_modes.strip_mode(tp3d, kind)
        full_depth = line_mode == own_modes.SINGLE  # a separate piece, cut into the map
        joined = kind in ski_kinds
        if not joined and taken is not None and not taken.is_empty:
            polygon = _g2d.validate(polygon.difference(taken))
        if (
            full_depth
            and not joined
            and polygon is not None
            and not polygon.is_empty
            and separate is not None
            and not separate.is_empty
        ):
            polygon = _g2d.validate(
                polygon.difference(separate.buffer(gap, join_style="mitre"))
            )
        if full_depth and not joined and not (
            kind == "RAILWAY" and terrain.get("_railways_beside_buildings")
        ):
            polygon = _beside_buildings(
                gen, terrain, polygon, width, _extras.EXTRAS_BY_KIND[kind].label
            )
        if full_depth and not joined:
            polygon = _inside_edge(gen, polygon, width, _extras.EXTRAS_BY_KIND[kind].label)
        if not joined:
            taken = add(taken, polygon)
            if full_depth:
                separate = add(separate, polygon)
        if kind == "RAILWAY":
            taken = add(taken, roads_polygon)
            if roads_separate:
                separate = add(separate, roads_polygon)
        if polygon is None or polygon.is_empty:
            continue
        mesh = bpy.data.meshes.new(f"{kind}_lines")
        mat = bpy.data.materials.get(KIND_MATERIAL_OVERRIDE.get(kind, kind))
        if mat is not None:
            mesh.materials.append(mat)
        line_obj = bpy.data.objects.new(f"{obj.name}_{kind}_LINES", mesh)
        bpy.context.collection.objects.link(line_obj)
        line_obj.location = bpy.context.scene.cursor.location
        # Built, cut and exported as a road; LineKind names its element.
        writeMetadata(line_obj, type="ROADS")
        line_obj["LineKind"] = kind
        line_obj["elementMode"] = line_mode
        line_obj["ExportGroup"] = 0 if "SINGLECOLORMODE" in line_mode else 1
        if full_depth and not shared_single:
            obj[_extras.SEPARATE_LINES_PROP] = True
        terrain[f"{kind.lower()}_lines"] = line_obj
        # Its own height, not the roads' (railways: theirs).
        height = _extras.line_height(tp3d, kind)
        if kind == "RAILWAY":
            height = _road_height(gen, obj, terrain_tris, polygon, height, full_depth)
        road = {
            "obj": line_obj,
            "polygon": polygon,
            "height": height,
            "full_depth": full_depth,
            "bottom_z": (
                compute_full_depth_bottom_z(terrain_tris, ski.line if joined else polygon, height)
                if full_depth
                else None
            ),
            # level_road_tops reaches across the strip's width.
            "radius": width,
            # Part of the one ski piece: they have one slot and one floor.
            "joined": joined,
        }
        if joined:
            first = not any(r.get("joined") for r in terrain["_line_roads"])
            road["slot"] = ski.line if first else None
        terrain["_line_roads"].append(road)


def _ski_strip(gen, terrain, ski, kinds, line_polys, taken, separate, gap):
    """The slope lines and lifts of the one ski piece (part_plan.SkiPiece):
    sets ski.line, all of them as one strip, and returns {kind: its share}."""
    from .. import geometry2d as _g2d
    from ..flat_shapes import EMPTY, areas_only, minus, mitred, union
    from ..ski_shapes import fill_slivers, share_colors

    runs = [(kind, areas_only(line_polys[kind])) for kind in kinds]
    around = mitred(separate, gap) if separate is not None and not separate.is_empty else EMPTY
    own = minus(minus(union([region for _kind, region in runs]), taken), around)
    width = float(_extras.line_width(bpy.context.scene.tp3d, kinds[0], gen.runtime.sScaleHor or 0.0))
    own = areas_only(_beside_buildings(gen, terrain, own, width, "Ski"))
    areas = gen.runtime.plannedAreas.get(ski.areas)
    if areas is not None and not own.is_empty:
        own, runs = fill_slivers(own, minus(minus(areas.region, own), around), runs)
    own = areas_only(_inside_edge(gen, own, width, "Ski"))
    ski.line = own
    return {
        kind: _g2d.validate(region) for kind, region in share_colors(own, runs)
    } if not own.is_empty else {}


def _rg_apply_single_color_mode(
    gen: GenerationContext, phase_start=0.95, phase_end=0.97
):
    """Apply all final boolean cuts: single‑color mode, roads, trails, and road finalisation.

    phase_start/phase_end: overlay progress range the per-element remesh
    steps spread across (the tile-based flow passes its own per-tile slice).

    This orchestrates the following steps:
      1. Process curve objects for single‑color remesh (thicker curves and trail ribbons).
      2. In PAINT mode, extract trail footprints from original trail curves.
      3. Store trail union for texture rasterisation if needed.
      4. Apply single‑color mode booleans between terrain elements and curves.
      5. Cut roads out of terrain and terrain elements.
      6. Subtract trail grooves from buildings.
      7. Finalise roads (rebuild mesh, subtract trails in 2D, repair non‑manifold).
      8. Clean up temporary thicker curve objects.
    """

    global _puzzle_roads_data

    # ----------------------------------------------------------------------
    # Helper functions (each raises GenerationError on failure)
    # ----------------------------------------------------------------------

    def _bridge_region(gen: GenerationContext):
        """Where a trail crosses sunk water on a road: the roads that stand
        in it, grown by half the trail. None without any."""
        roads = gen.runtime.roadUnion if gen.runtime.roadObj is not None else None
        tris = terrain.get("_terrain_tris_cache")
        if (
            # else the map isn't sunk yet
            own_modes.element_mode(bpy.context.scene.tp3d, "WATER") != own_modes.PAINT
            or roads is None
            or roads.is_empty
            or getattr(tris, "lowered", None) is None
        ):
            return None
        return roads.buffer(gen.settings.pathThickness / 2)

    def _lift_trails_over_bridges(gen: GenerationContext):
        """Round trails were snapped onto the sunk water; on a road crossing
        it they'd run inside the road. Raise them back there."""
        from shapely import contains_xy

        from ..io_gpx import trail_snaps_to_terrain
        from ..osm.roads import GroundSampler

        region = _bridge_region(gen)
        if region is None or not gen.settings.overwritePathElevation:
            return
        tris = terrain["_terrain_tris_cache"]
        before = GroundSampler(tris)
        for crv in gen.runtime.curveObjs or []:
            if crv is None or crv.type != "CURVE" or not trail_snaps_to_terrain(crv, True):
                continue
            mw = crv.matrix_world
            up = mw.to_scale().z or 1.0
            for spline in crv.data.splines:
                points = spline.bezier_points if spline.type == "BEZIER" else spline.points
                for p in points:
                    w = mw @ p.co.xyz
                    if not contains_xy(region, w.x, w.y):
                        continue
                    was, now = before.z(w.x, w.y), tris.lowered.z(w.x, w.y)
                    if was is not None and now is not None and was > now:
                        p.co.z += (was - now) / up

    def _bridged_target(gen: GenerationContext, obj):
        """A copy of the map with its sunk water filled up under the roads
        crossing it, for trails that take their shape from the map; None
        when there is nothing to fill. The caller removes it."""
        from ..mesh_ops import boolean_operation, recalculateNormals
        from ..osm.roads import bridge_geometry
        from ..scene import remove_objects

        region = _bridge_region(gen)
        if region is None:
            return None
        verts, faces = bridge_geometry(terrain["_terrain_tris_cache"], region)
        if not verts:
            return None
        ox, oy, oz = (float(c) for c in obj.matrix_world.translation)
        mesh = bpy.data.meshes.new("Bridge")
        mesh.from_pydata([(x - ox, y - oy, z - oz) for x, y, z in verts], [], faces)
        mesh.update()
        bridge = bpy.data.objects.new("Bridge", mesh)
        target = obj.copy()
        target.data = obj.data.copy()
        for item in (bridge, target):
            bpy.context.collection.objects.link(item)
        bridge.location = (ox, oy, oz)
        bpy.context.view_layer.update()
        recalculateNormals(bridge)
        n_verts = len(target.data.vertices)
        boolean_operation(target, bridge, "UNION")
        remove_objects(bridge)
        if len(target.data.vertices) in (0, n_verts):
            print("[TP3D trail] could not fill the water under the roads")
            remove_objects(target)
            return None
        return target

    def _process_curve_projections(gen: GenerationContext, obj, thickerCurves):
        """Process curve objects for single-color remesh.

        Append cutters to the caller-owned list for cleanup even on failure.
        Return the Shapely trail ribbons for road subtraction and textures.
        """
        from ..mesh_ops import (
            boolean_operation,
            recalculateNormals,
            single_color_mode_curve,
        )
        from ..scene import remove_objects

        trail_thick_ribbons = []
        survivingCurveObjs = []

        try:
            dpt = 2  # as deep as the web app's groove
            dup = _bridged_target(gen, obj)
            if dup is None:
                dup = obj.copy()
                dup.data = obj.data.copy()
                for coll in obj.users_collection:
                    coll.objects.link(dup)
            dup.name = f"{obj.name}_dup_for_projection"

            try:
                for tcrv in gen.runtime.curveObjs:
                    result = single_color_mode_curve(
                        tcrv, obj, True, dpt, dup, edge=outer_edge(gen)
                    )
                    if result is not None:
                        if result[1] is not None:
                            survivingCurveObjs.append(result[0])
                            thickerCurves.append(result[1])
                        if result[2] is not None and not result[2].is_empty:
                            trail_thick_ribbons.append(result[2])
            finally:
                remove_objects(dup)

            # Select all thicker curves for subsequent operations
            for tcrv in thickerCurves:
                bpy.ops.object.select_all(action="DESELECT")
                tcrv.select_set(True)
                bpy.context.view_layer.objects.active = tcrv

            # Boolean subtract among curves
            for i in range(len(thickerCurves)):
                recalculateNormals(thickerCurves[i])
                thickerCurves[i].location.z -= 0.001
                for j in range(i + 1, len(survivingCurveObjs)):
                    recalculateNormals(survivingCurveObjs[j])
                    boolean_operation(survivingCurveObjs[j], thickerCurves[i])

            return trail_thick_ribbons

        except Exception as e:
            raise GenerationError(
                _("Failed to process curve projections: {e}").format(e=str(e))
            ) from e

    def _process_extruded_trails(gen: GenerationContext, obj):
        """trailStyle EXTRUDED: turn every trail curve into a strip standing on
        the map. Later trails leave out earlier ones' footprint, so crossing
        trails (alternating TRAIL/YELLOW) don't overlap. Returns the ribbons
        actually built."""
        from .. import geometry2d as _g2d
        from ..mesh_ops import extruded_trail_strip

        ribbons = []
        surviving = []
        bridged = None
        try:
            bridged = _bridged_target(gen, obj)
            for tcrv in gen.runtime.curveObjs or []:
                exclude = _g2d.union(ribbons) if ribbons else None
                result = extruded_trail_strip(
                    tcrv,
                    bridged if bridged is not None else obj,
                    gen.settings.trailHeight,
                    exclude=exclude,
                    follow_curve_z=not gen.settings.overwritePathElevation,
                )
                if result is None:
                    continue
                surviving.append(result[0])
                ribbons.append(result[1])
            gen.runtime.curveObjs = surviving
            return ribbons
        except Exception as e:
            raise GenerationError(
                _("Failed to build the extruded trail: {e}").format(e=str(e))
            ) from e
        finally:
            if bridged is not None:
                from ..scene import remove_objects

                remove_objects(bridged)

    def _subtract_extruded_trails_from_buildings(gen, terrain: dict, ribbons):
        """Buildings stand on the terrain, so they'd poke up through the strip:
        cut a tall prism of the trail footprint out of them."""
        from .. import geometry2d as _g2d
        from ..mesh_ops import _clean_solid_mesh, _extrude_flat_polygon

        if not building_objects(terrain) or not ribbons:
            return
        verts, faces = [], []
        for poly in _g2d.iter_polygons(_g2d.union(ribbons)):
            _extrude_flat_polygon(_g2d, poly, -1e4, 1e4, verts, faces)
        if not verts:
            return
        mesh = bpy.data.meshes.new("TrailBuildingCutter")
        mesh.from_pydata(verts, [], faces)
        mesh.update()
        _clean_solid_mesh(mesh)
        cutter = bpy.data.objects.new("TrailBuildingCutter", mesh)
        bpy.context.collection.objects.link(cutter)
        try:
            _subtract_trail_from_buildings(gen, [cutter], terrain)
        finally:
            bpy.data.objects.remove(cutter, do_unlink=True)
            bpy.data.meshes.remove(mesh)

    def _clip_paint_trail_curves_to_map(gen: GenerationContext, map_obj):
        """Trim each PAINT-mode trail curve's spline points to the map's true
        2D outline, so a path that runs outside the printed shape (common
        with a tight custom SVG/GeoJSON border, less so with a generous
        default shape sized to the GPX bounding box) doesn't poke out past
        the model's edge.

        Skipped when the trail is about to be baked into the texture (or
        dropped) by _rg_apply_texture instead -- clipping the curve here
        would be wasted work, since the texture only ever paints onto the
        terrain's own faces regardless of how far the trail's footprint
        extends past them.

        Uses a 2D Shapely clip (path ∩ outline) on the curve's centerline
        rather than a 3D boolean against the actual map solid: the trail is
        a bevelled tube resting ON TOP of the terrain surface, so
        intersecting its solid volume against the terrain's solid volume
        would remove almost all of it -- only the thin sliver embedded at
        trailCutDepth actually overlaps the map's own solid. Clipping the
        2D centerline instead and letting GEOS linearly interpolate Z at the
        new boundary-crossing points keeps the curve's real (raycasted)
        height intact everywhere it's still inside the map.

        That centerline clip alone still leaves the tube's bevelled radius
        poking out past the boundary at any point that landed exactly on
        it, since pathThickness/2 of width extends outward from a
        centerline point on either side. So for any curve whose centerline
        was actually cut (i.e. it used to run outside the outline), we
        additionally convert that one curve to a mesh and INTERSECT it
        against a tall vertical prism built straight from the outline
        polygon -- a plain XY "cookie cutter" spanning far above and below
        any possible trail height, so it trims the tube flush with the
        boundary without conforming/clipping it to the terrain's height at
        all. Curves that were never near the boundary are left as
        lightweight curve objects and skip this conversion entirely.
        """
        if (gen.texture.useTexture and gen.texture.texTrail) or map_obj is None:
            return
        outline = gen.runtime.mapOutline
        if outline is None or outline.is_empty:
            return

        from mathutils import Vector
        from shapely.affinity import translate as _shp_translate
        from shapely.geometry import LineString

        from .. import geometry2d as _g2d
        from ..mesh_ops import (
            _clean_solid_mesh,
            _extrude_flat_polygon,
            boolean_operation,
        )
        from ..scene import remove_objects

        def _iter_lines(geom):
            if geom is None or geom.is_empty:
                return
            if geom.geom_type == "LineString":
                if geom.length > 0:
                    yield geom
            elif geom.geom_type in ("MultiLineString", "GeometryCollection"):
                for g in geom.geoms:
                    yield from _iter_lines(g)

        def _build_outline_cutter(outline_poly):
            """A plain vertical prism of outline_poly, tall enough to clear
            any trail height without ever clipping it in Z -- only the XY
            side walls (the outline's true edge) can cut anything."""
            verts, faces = [], []
            for poly in _g2d.iter_polygons(outline_poly):
                _extrude_flat_polygon(_g2d, poly, -1e4, 1e4, verts, faces)
            if not verts:
                return None
            mesh = bpy.data.meshes.new("TrailClipCutter")
            mesh.from_pydata(verts, [], faces)
            mesh.update()
            _clean_solid_mesh(mesh)
            cutter = bpy.data.objects.new("TrailClipCutter", mesh)
            bpy.context.collection.objects.link(cutter)
            return cutter

        # mapOutline is stored in the map's LOCAL space (pre-transform); the
        # curve's spline points are read in WORLD space below, so translate
        # the outline to match (same convention used for roads/SCM elsewhere
        # in this file).
        outline_ws = _shp_translate(
            outline, xoff=map_obj.location.x, yoff=map_obj.location.y
        )

        cutter_obj = None
        try:
            clipped_objs = []
            for crv in gen.runtime.curveObjs or []:
                if crv is None or crv.type != "CURVE":
                    if crv is not None:
                        clipped_objs.append(crv)
                    continue

                mw = crv.matrix_world
                inv = mw.inverted()
                new_splines_coords = []
                was_cut = False
                for spline in crv.data.splines:
                    pts = (
                        spline.points
                        if len(spline.points) > 0
                        else spline.bezier_points
                    )
                    if len(pts) < 2:
                        continue
                    world_coords = [
                        (mw @ Vector((p.co.x, p.co.y, p.co.z)))[:] for p in pts
                    ]
                    line = LineString(world_coords)
                    clipped = line.intersection(outline_ws)
                    kept_parts = list(_iter_lines(clipped))
                    if sum(p.length for p in kept_parts) < line.length - 1e-4:
                        was_cut = True
                    for part in kept_parts:
                        coords = list(part.coords)
                        if len(coords) >= 2:
                            new_splines_coords.append([inv @ Vector(c) for c in coords])

                if not new_splines_coords:
                    # Whole curve fell outside the map -- drop it entirely.
                    remove_objects(crv)
                    continue

                for sp in list(crv.data.splines):
                    crv.data.splines.remove(sp)
                for coords in new_splines_coords:
                    sp = crv.data.splines.new("POLY")
                    sp.points.add(len(coords) - 1)
                    for i, co in enumerate(coords):
                        sp.points[i].co = (co.x, co.y, co.z, 1)

                if was_cut:
                    # The centerline landed exactly on the boundary at the
                    # cut point(s) -- only the tube's own bevelled surface
                    # can still poke past it, so bake it to a mesh and trim
                    # that with the cookie-cutter prism.
                    if cutter_obj is None:
                        cutter_obj = _build_outline_cutter(outline_ws)
                    if cutter_obj is not None:
                        bpy.ops.object.select_all(action="DESELECT")
                        crv.select_set(True)
                        bpy.context.view_layer.objects.active = crv
                        bpy.ops.object.convert(target="MESH")
                        boolean_operation(crv, cutter_obj, "INTERSECT")
                        if not crv.data.vertices:
                            remove_objects(crv)
                            continue

                clipped_objs.append(crv)

            if cutter_obj is not None:
                bpy.data.objects.remove(cutter_obj, do_unlink=True)

            gen.runtime.curveObjs = clipped_objs
        except Exception as e:
            raise GenerationError(
                _("Failed to clip trail to map shape: {e}").format(e=str(e))
            ) from e

    def _collect_paint_trail_ribbons(gen: GenerationContext):
        """2D ribbon footprints of the round trails on the map."""
        from mathutils import Vector

        from ..geometry2d import polylines_to_ribbon

        trail_thick_ribbons = []
        _tol = gen.settings.tolerance
        _pt = gen.settings.pathThickness

        try:
            # Use the pre-built trail objects from generation context
            trail_objects = gen.runtime.curveObjs or []
            for _ob in trail_objects:
                if _ob is None or _ob.type != "CURVE":
                    continue

                _mw = _ob.matrix_world
                _coords = []

                for _sp in _ob.data.splines:
                    _pts = _sp.points if len(_sp.points) > 0 else _sp.bezier_points
                    if len(_pts) >= 2:
                        _coords.append(
                            [
                                (_mw @ Vector((_p.co.x, _p.co.y, _p.co.z)))[:2]
                                for _p in _pts
                            ]
                        )
                if not _coords:
                    continue
                _r = polylines_to_ribbon(_coords, _pt / 2 + _tol, quad_segs=4)
                if _r and not _r.is_empty:
                    trail_thick_ribbons.append(_r)
            return trail_thick_ribbons

        except Exception as e:
            raise GenerationError(
                _("Failed to collect paint trail ribbons: {e}").format(e=str(e))
            ) from e

    def _store_trail_union_for_texture(
        gen: GenerationContext, terrain: dict, trail_thick_ribbons
    ):
        """Store the union of trail ribbons into the terrain's OSM polygon cache."""
        from .. import geometry2d as _g2d

        try:
            osm_polygons = gen.runtime.elements.get("_osm_polygons")
            if osm_polygons is None:
                osm_polygons = {}
                terrain["_osm_polygons"] = osm_polygons
            osm_polygons["TRAIL"] = _g2d.union(trail_thick_ribbons)
        except Exception as e:
            raise GenerationError(
                _("Failed to store trail union for texture: {e}").format(e=str(e))
            ) from e

    def _apply_single_color_mode_booleans(
        gen: GenerationContext, obj, terrain: dict, thickerCurves
    ):
        """Perform remesh/wireframe and boolean subtractions between terrain elements and curves."""
        from mathutils import Vector

        from ..mesh_ops import (
            boolean_operation,
            cut_slot,
            single_color_mode_mesh_remesh,
        )

        try:
            _ov = _progress.ProgressOverlay.get()
            thicker_by_key = {}

            TERRAIN_PRIORITY_ORDER = _terrain_priority_order()

            # An element clipped away entirely (e.g. a bbox-corner coastline on
            # a hexagon tile) has no vertices; drop it rather than let the
            # shared-bottom min() below abort the whole phase.
            for _k in TERRAIN_PRIORITY_ORDER:
                _e = terrain.get(_k)
                if _e and _e.type == "MESH" and not _e.data.vertices:
                    print(f"[single-color] dropping empty element '{_k}' ({_e.name})")
                    bpy.data.objects.remove(_e, do_unlink=True)
                    terrain[_k] = None

            edge = outer_edge(gen)
            if edge is not None:
                _keep_edge_of_elements(edge, obj, terrain, TERRAIN_PRIORITY_ORDER)

            _active_scm_keys = [k for k in TERRAIN_PRIORITY_ORDER if terrain.get(k)]
            if not _active_scm_keys:
                # No area elements (e.g. roads only) -- nothing to remesh or
                # subtract; road cutting runs separately afterwards.
                return
            _n_scm = len(_active_scm_keys)
            _scm_done = 0

            # Shared bottom so every element piece and its recess slot to the same depth.
            _scm_bottom_z = None
            for _k in _active_scm_keys:
                _e = terrain[_k]
                _mw = _e.matrix_world
                _z = min((_mw @ v.co).z for v in _e.data.vertices)
                if _scm_bottom_z is None or _z < _scm_bottom_z:
                    _scm_bottom_z = _z

            assert _scm_bottom_z is not None
            _scm_bottom_z = float(_scm_bottom_z)
            # Sunk water must not open the map's bottom.
            _insert_floor = (
                min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
                + const.INSERT_FLOOR
            )

            for i, key in enumerate(TERRAIN_PRIORITY_ORDER):
                elem_obj = terrain.get(key)
                if not elem_obj:
                    continue
                _ov = _progress.ProgressOverlay.get()
                if _ov.active:
                    _ov.update(
                        percent=phase_start + (phase_end - phase_start) * (_scm_done / _n_scm),
                        message=f"Single-color: remeshing {key.capitalize()} ({_scm_done + 1}/{_n_scm})…",
                    )

                # Water/ocean "Insert": sink the piece rigidly (thickness
                # unchanged) and lower its recess floor by the same amount.
                # Applied after _scm_bottom_z is computed so the other elements'
                # shared recess depth is not dragged down with it.
                _bottom_z = _scm_bottom_z
                if key in ("water", "ocean"):
                    from ..terrain import effective_water_insert  # deferred to avoid circular import at load time

                    _wInsert = effective_water_insert(bpy.context.scene.tp3d)
                    if _wInsert > 0:
                        elem_obj.location.z -= _wInsert
                        # matrix_world is read immediately by the cutter builder
                        bpy.context.view_layer.update()
                        _bottom_z = max(_scm_bottom_z - _wInsert, _insert_floor)

                thicker = single_color_mode_mesh_remesh(
                    elem_obj,
                    obj,
                    map_outline=gen.runtime.mapOutline,
                    shared_bottom_z=_bottom_z,
                    edge=edge,
                )
                thicker_by_key[key] = thicker

                if _ov.active:
                    _ov.update(
                        percent=phase_start + (phase_end - phase_start) * ((_scm_done + 0.5) / _n_scm),
                        message=f"Single-color: subtracting from {key.capitalize()}…",
                    )

                # Subtract all curve thicker-bodies
                for tcrv in thickerCurves:
                    cut_slot(elem_obj, tcrv)

                # Subtract every higher-priority element that was already processed
                for prev_key in TERRAIN_PRIORITY_ORDER[:i]:
                    if prev_key in thicker_by_key:
                        boolean_operation(elem_obj, thicker_by_key[prev_key])

                _scm_done += 1

            if bpy.app.debug:
                obj_size = gen.settings.size
                for thicker in thicker_by_key.values():
                    thicker.location.x += obj_size
            else:
                from ..scene import remove_objects

                for thicker in thicker_by_key.values():
                    remove_objects(thicker)

        except Exception as e:
            raise GenerationError(
                _("Failed to apply single extruder mode booleans: {e}").format(e=str(e))
            ) from e

    def _keep_edge_of_elements(edge, obj, terrain: dict, keys):
        """Keep outer edge: cut every area element's piece back from it."""
        from .. import geometry2d as _g2d
        from ..keep_edge import clip_element
        from ..terrain import flatten_terrain_water

        tp3d = bpy.context.scene.tp3d
        gap = max(0.025, tp3d.toleranceElements)
        for key in keys:
            elem_obj = terrain.get(key)
            if not elem_obj or elem_obj.type != "MESH":
                continue
            if key == "water" and tp3d.col_wFlattenTop:
                # The water in the edge is level, too, but in the base color.
                footprint = _g2d.footprint_with_holes(elem_obj, down_only=True)
                if footprint is not None and not edge.inset(1.0).contains(footprint):
                    flatten_terrain_water(obj, polygon=footprint)
            label = _extras.EXTRAS_BY_KIND.get(key.upper())
            if not clip_element(elem_obj, edge, gap, label.label if label else key.capitalize()):
                bpy.data.objects.remove(elem_obj, do_unlink=True)
                terrain[key] = None

    def _apply_multi_extruder_booleans(
        gen: GenerationContext, obj, terrain: dict, thickerCurves
    ):
        """Multi Extruder Mode: thin every area element to a terrain-following
        shell, recess the terrain to match, and resolve overlaps by priority."""
        from ..mesh_ops import (
            SURFACE_OFFSET_PROP,
            boolean_operation,
            multi_extruder_shell,
        )

        try:
            TERRAIN_PRIORITY_ORDER = _terrain_priority_order()
            _active_keys = [k for k in TERRAIN_PRIORITY_ORDER if terrain.get(k)]
            if not _active_keys:
                return
            _n = len(_active_keys)
            thickness = bpy.context.scene.tp3d.elementShellThickness
            cutters = []  # higher-priority cutters, in priority order

            for _done, key in enumerate(_active_keys):
                elem_obj = terrain[key]
                _ov = _progress.ProgressOverlay.get()
                if _ov.active:
                    _ov.update(
                        percent=phase_start + (phase_end - phase_start) * (_done / _n),
                        message=f"Multi extruder: shaping {key.capitalize()} ({_done + 1}/{_n})…",
                    )

                # Water/ocean "Insert": sink the piece; the recess follows it.
                _wInsert = 0.0
                if key in ("water", "ocean"):
                    from ..terrain import effective_water_insert  # deferred to avoid circular import at load time

                    _wInsert = effective_water_insert(bpy.context.scene.tp3d)
                    if _wInsert > 0:
                        elem_obj.location.z -= _wInsert
                        bpy.context.view_layer.update()
                    else:
                        _wInsert = 0.0
                # The shell's top is the map surface (minus the Insert), so
                # trails added later (RaycastCurveToAnyMesh) snap onto it
                # instead of falling through into the recess.
                elem_obj[SURFACE_OFFSET_PROP] = float(_wInsert)

                cutter, recess_ok = multi_extruder_shell(
                    elem_obj, obj, thickness, map_outline=gen.runtime.mapOutline
                )
                if not recess_ok:
                    _progress.WarningsOverlay.add_warning(
                        _rpt("Could not cut the {} recess into the map.").format(
                            _rpt(key.capitalize())
                        ),
                        "warn",
                    )

                for tcrv in thickerCurves:
                    boolean_operation(elem_obj, tcrv)
                for prev in cutters:
                    boolean_operation(elem_obj, prev)

                if cutter is not None:
                    cutters.append(cutter)

            if bpy.app.debug:
                for cutter in cutters:
                    cutter.location.x += gen.settings.size
            else:
                from ..scene import remove_objects

                for cutter in cutters:
                    remove_objects(cutter)

        except Exception as e:
            raise GenerationError(
                _("Failed to apply multi extruder mode booleans: {e}").format(e=str(e))
            ) from e

    def _cut_roads_from_terrain_and_elements(
        gen: GenerationContext, obj, terrain: dict, line_road=None
    ):
        """Cut roads -- or *line_road*, one custom element's line strip
        (_rg_build_line_roads) -- out of the main terrain and all terrain
        elements."""
        from ..mesh_ops import boolean_operation, cut_prism, cut_slot, is_mesh_manifold, lowest_z, strip_cutter
        from ..scene import remove_objects

        try:
            joined = line_road is not None and line_road.get("joined")
            if line_road is not None:
                roads_obj = line_road["obj"]
                _road_poly = line_road["slot"] if joined else line_road["polygon"]
                if _road_poly is None:
                    return  # cut together with the first ski part
                _roads_bz = line_road["bottom_z"]
                if _roads_bz is None:
                    return  # no terrain under it -- and no mesh to cut with
            else:
                roads_obj = gen.runtime.roadObj
                _road_poly = gen.runtime.roadUnion
                _roads_bz = terrain.get("roads_bottom_z")
            if roads_obj is None:
                return

            # Build a cutter from the Shapely road polygon, bounded properly.
            cut_tolerance = gen.elevation.el_sCutTolerance
            _cutter_tmp = None
            if (
                _road_poly is not None
                and not _road_poly.is_empty
                and _roads_bz is not None
            ):
                _buffered = _road_poly.buffer(
                    max(0.025, cut_tolerance), join_style="mitre"
                )
                edge = outer_edge(gen)
                if edge is not None:
                    _buffered = edge.slot(_buffered)
                _bz = _roads_bz - gen.elevation.el_sCutDepth
                _cutter_tmp = strip_cutter(obj, _buffered, _bz)

            def cut(target):
                """The road's own mesh only cuts where it has no outline."""
                if _cutter_tmp is not None:
                    cut_prism(target, _cutter_tmp)
                    return
                whole = is_mesh_manifold(roads_obj) and is_mesh_manifold(target)
                boolean_operation(target, roads_obj, solver="MANIFOLD" if whole else "EXACT")

            # Cut roads out of main terrain
            _ov = _progress.ProgressOverlay.get()
            if _ov.active:
                _ov.update(message="Cutting road from Terrain…")
            cut(obj)

            # Cut roads out of each terrain element
            TERRAIN_PRIORITY_ORDER = _terrain_priority_order()
            _ski_areas = gen.runtime.ski.areas if joined else None
            for key in TERRAIN_PRIORITY_ORDER:
                elem_obj = terrain.get(key)
                if not elem_obj:
                    continue
                _ov = _progress.ProgressOverlay.get()
                if _ov.active:
                    _ov.update(message=f"Cutting road from {key.capitalize()}…")
                if key == _ski_areas:
                    # One piece with these lines: no gap between them.
                    exact = strip_cutter(obj, _road_poly, lowest_z(elem_obj) - 1.0)
                    if exact is not None:
                        cut_prism(elem_obj, exact)
                        remove_objects(exact)
                    continue
                if _cutter_tmp is not None and own_modes.element_mode(tp3d, key) == own_modes.SINGLE:
                    cut_slot(elem_obj, _cutter_tmp)
                else:
                    cut(elem_obj)

            if _cutter_tmp is not None:
                remove_objects(_cutter_tmp)

        except Exception as e:
            raise GenerationError(
                _("Failed to cut roads from terrain and elements: {e}").format(e=str(e))
            ) from e

    def _subtract_trail_from_buildings(
        gen: GenerationContext, thickerCurves, terrain: dict
    ):
        """Subtract the trail groove from buildings so it isn't blocked by 3D geometry."""
        from ..mesh_ops import boolean_operation, is_mesh_manifold

        try:
            buildings = building_objects(terrain)
            if not buildings:
                return

            _ov = _progress.ProgressOverlay.get()
            if _ov.active:
                _ov.update(message="Subtracting trail from Buildings…")
            for elem_obj in buildings:
                for tcrv in thickerCurves:
                    solver = (
                        "MANIFOLD"
                        if (is_mesh_manifold(elem_obj) and is_mesh_manifold(tcrv))
                        else "EXACT"
                    )
                    boolean_operation(elem_obj, tcrv, solver=solver)

        except Exception as e:
            raise GenerationError(
                _("Failed to subtract trail from buildings: {e}").format(e=str(e))
            ) from e

    def _finalise_roads(
        gen: GenerationContext, terrain: dict, trail_thick_ribbons, line_road=None,
        lying_ribbons=(),
    ):
        """Rebuild the road top surface, subtract trails in 2D, and repair
        non‑manifold edges -- of the roads, or of *line_road* (one custom
        element's line strip, _rg_build_line_roads). *lying_ribbons*: those
        of the trails that lie on the map instead of in a groove."""
        from .. import geometry2d as _g2d
        from ..osm.roads import finalize_roads

        try:
            roads_obj = line_road["obj"] if line_road is not None else gen.runtime.roadObj
            if roads_obj is None:
                return

            _ov = _progress.ProgressOverlay.get()
            if _ov.active:
                _ov.update(message="Roads: adding terrain detail…")

            from ..osm.roads import road_level_radius

            el_sHeight = (
                line_road["height"] if line_road is not None else terrain["_roads_height"]
            )
            if line_road is not None:
                full_depth = bool(line_road.get("full_depth"))
            else:
                full_depth = roads_apart
            _roads_poly = (
                line_road["polygon"] if line_road is not None else gen.runtime.roadUnion
            )
            terrain_tris: list = cast(list, terrain.get("_terrain_tris_cache"))
            _under_trail = None
            if trail_thick_ribbons and _roads_poly is not None:
                _trail_union = _g2d.union(trail_thick_ribbons)
                if lying_ribbons:
                    _under_trail = _roads_poly.intersection(_g2d.union(lying_ribbons))
                _roads_poly = _roads_poly.difference(_trail_union)
                print(
                    f"[TP3D roads] subtracted {len(trail_thick_ribbons)} trail ribbon(s) from roads_polygon in 2D"
                )
            print(f"Full depth value before finallizing roads: {full_depth}")
            # mapOutline is in local object space; road polygon is in world space — translate to match.
            _map_outline_world = None
            if gen.runtime.mapOutline is not None and gen.runtime.mapObject is not None:
                from shapely.affinity import translate as _shp_translate

                _map_outline_world = _shp_translate(
                    gen.runtime.mapOutline,
                    xoff=gen.runtime.mapObject.location.x,
                    yoff=gen.runtime.mapObject.location.y,
                )
                # Inset slightly so a road cut along the edge isn't coplanar
                # with the map's side wall (z-fighting that makes it look like
                # it pokes outside). Only the final road mesh -- the groove
                # cutter keeps the full outline so no sliver wall is left.
                # A road in the ground is part of that wall.
                if el_sHeight > 0 or full_depth:
                    _map_outline_world = _map_outline_world.buffer(
                        -0.05, join_style="mitre"
                    )
            finalize_roads(
                roads_obj,
                terrain_tris,
                _roads_poly,
                el_sHeight,
                full_depth,
                map_polygon=_map_outline_world,
                cut_depth=gen.elevation.el_sCutDepth,
                level_radius=(
                    line_road["radius"] if line_road is not None
                    else road_level_radius(roads_obj)
                ),
                under_trail=_under_trail,
                bottom_z=(
                    line_road["bottom_z"] - gen.elevation.el_sCutDepth
                    if line_road is not None and line_road.get("joined") and line_road["bottom_z"] is not None
                    else None
                ),
            )
            if line_road is not None and not roads_obj.data.get("tp3d_roads_finalized"):
                # Nothing of it left on the map (clipped away, or only
                # where a trail runs): drop the empty placeholder.
                for _k, _v in list(terrain.items()):
                    if _v is roads_obj:
                        terrain[_k] = None
                bpy.data.objects.remove(roads_obj, do_unlink=True)
                return

            # Repair non‑manifold boundary edges
            bpy.ops.object.select_all(action="DESELECT")
            roads_obj.select_set(True)
            bpy.context.view_layer.objects.active = roads_obj
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.context.tool_settings.mesh_select_mode = (True, False, False)
            bpy.ops.mesh.select_all(action="DESELECT")
            bpy.ops.mesh.select_non_manifold(
                extend=False,
                use_wire=False,
                use_boundary=True,
                use_multi_face=False,
                use_non_contiguous=False,
                use_verts=False,
            )
            bpy.ops.mesh.dissolve_limited(angle_limit=0.0872665)  # 5°
            bpy.ops.mesh.remove_doubles(threshold=0.001)
            bpy.ops.mesh.select_non_manifold(
                extend=False,
                use_wire=False,
                use_boundary=True,
                use_multi_face=False,
                use_non_contiguous=False,
                use_verts=False,
            )
            bpy.ops.mesh.fill_holes(sides=0)
            bpy.ops.object.mode_set(mode="OBJECT")

        except Exception as e:
            raise GenerationError(
                _("Failed to finalise roads: {e}").format(e=str(e))
            ) from e

    def _cleanup_thicker_curves(thickerCurves, debug: bool, map_size: float):
        """Either move thicker curves aside (debug) or delete them."""
        try:
            if debug:
                for tcrv in thickerCurves:
                    tcrv.location.x += map_size
            else:
                from ..scene import remove_objects

                remove_objects(thickerCurves)
        except Exception as e:
            raise GenerationError(
                _("Failed to clean up thicker curves: {e}").format(e=str(e))
            ) from e

    def _through_slots():
        """[(footprint, floor)] of the slots that may go all the way through
        a separate element: the trail's groove, separate roads and lines."""
        from ..mesh_ops import lowest_z

        out = [
            (ribbon, min(lowest_z(c) for c in thickerCurves)) for ribbon in _groove_ribbons if thickerCurves
        ]
        by, depth = max(0.025, float(gen.elevation.el_sCutTolerance)), gen.elevation.el_sCutDepth
        strips = [(gen.runtime.roadUnion, terrain.get("roads_bottom_z"))] if roads_apart else []
        strips += [
            (r["slot"] if r.get("joined") else r["polygon"], r["bottom_z"]) for r in line_roads if r["full_depth"]
        ]
        for polygon, low in strips:
            if polygon is not None and not polygon.is_empty and low is not None:
                out.append((polygon.buffer(by, join_style="mitre"), low - depth))
        return out

    def _build_mixed_pieces(trail_on_map):
        """Step 4 on a map with elements in different print modes.
        *trail_on_map*: ribbons of a trail standing or painted on it."""
        from .. import geometry2d as _g2d

        def progress(done, total, name):
            _ov = _progress.ProgressOverlay.get()
            if _ov.active:
                _ov.update(
                    percent=phase_start + (phase_end - phase_start) * (done / total),
                    message=f"Elements: shaping {name} ({done + 1}/{total})…",
                )

        painted, standing = [], []
        roads = terrain.get("roads_polygon")
        if roads is not None and not roads_apart:
            (painted if built.painted_roads else standing).append(roads)
        standing += [r["polygon"] for r in line_roads if not r["full_depth"]]
        in_texture = gen.texture.useTexture and gen.texture.texTrail
        (painted if in_texture else standing).extend(trail_on_map)
        try:
            return build_own_mode_pieces(
                gen, obj, terrain, order, thickerCurves,
                _g2d.union(painted) if painted else None,
                _g2d.union([*painted, *standing]) if painted or standing else None,
                _through_slots(), progress,
            )
        except Exception as e:
            raise GenerationError(
                _("Failed to build the elements with their own print modes: {e}").format(e=str(e))
            ) from e

    obj = gen.runtime.mapObject
    terrain: dict[str, Any] = cast(dict[str, Any], gen.runtime.elements)
    assert terrain is not None
    terrain.setdefault("_roads_height", gen.elevation.el_sHeight)
    tp3d = bpy.context.scene.tp3d
    shared_mode = gen.settings.elementMode
    roads_apart = bool(terrain.get("_roads_full_depth"))
    order = _terrain_priority_order()
    line_roads = terrain.get("_line_roads") or ()
    built = own_modes.Built(
        areas={
            **dict.fromkeys(gen.runtime.paintedRegions, own_modes.PAINT),
            **{k.upper(): own_modes.element_mode(tp3d, k) for k in order if terrain.get(k)},
        },
        strips={
            **({"ROADS": roads_apart} if gen.runtime.roadObj is not None else {}),
            **{r["obj"]["LineKind"]: bool(r["full_depth"]) for r in line_roads},
        },
        painted_roads=terrain.get("_painted_roads") is not None,
    )
    gen.runtime.built = built
    # Not all of it is built alike: what each piece covers is planned first.
    mixed = built.differs(shared_mode)
    round_trail = not gen.settings.singleColorMode and not gen.settings.extrudedTrail

    # Initialize lists that will be filled by helpers
    thickerCurves = []
    trail_thick_ribbons = []

    try:
        # Step 1: Process curve projections (only for SINGLECOLORMODE_REMESH with curves)
        if (
            gen.runtime.curveObjs
            and not gen.settings.singleColorMode
            and not gen.settings.extrudedTrail
        ):
            _lift_trails_over_bridges(gen)
        if gen.settings.singleColorMode and gen.runtime.curveObjs:
            trail_thick_ribbons = _process_curve_projections(gen, obj, thickerCurves)
        # The trail groove alone -- what separate (full-depth) roads lose.
        _groove_ribbons = list(trail_thick_ribbons)

        # Step 1b: Extruded trail -- strips on the map instead of round tubes.
        # Runs here, after the terrain and its elements are final (water
        # flattening re-snaps only curves).
        extruded_ribbons = []
        if gen.settings.extrudedTrail and gen.runtime.curveObjs:
            extruded_ribbons = _process_extruded_trails(gen, obj)
            # Roads standing on the terrain would overlap the strip;
            # _finalise_roads leaves these out of them.
            trail_thick_ribbons.extend(extruded_ribbons)

        # Step 2: Clip round trail curves to the map shape and collect
        # trail ribbons from the (now-clipped) _Trail curves. The extruded
        # strips are already clipped to the map and collected above.
        if round_trail and (shared_mode != own_modes.MULTI or mixed):
            _clip_paint_trail_curves_to_map(gen, obj)
            paint_ribbons = _collect_paint_trail_ribbons(gen)
            trail_thick_ribbons.extend(paint_ribbons)

        # Step 3: Store trail union for texture rasterisation
        if gen.texture.useTexture and gen.texture.texTrail and trail_thick_ribbons:
            _store_trail_union_for_texture(gen, terrain, trail_thick_ribbons)

        # Step 4: Cut the elements' recesses, and shape their pieces.
        separate = []
        if mixed or gen.runtime.plannedAreas:
            separate = _build_mixed_pieces(trail_thick_ribbons[len(_groove_ribbons):])
        elif shared_mode == own_modes.SINGLE:
            _apply_single_color_mode_booleans(gen, obj, terrain, thickerCurves)
            separate = separate_regions(gen, terrain, order)
        elif shared_mode == own_modes.MULTI:
            _apply_multi_extruder_booleans(gen, obj, terrain, thickerCurves)

        # Step 5: Cut every road and line that is a separate piece out of
        # terrain and elements. The others stand on the map.
        if roads_apart:
            _cut_roads_from_terrain_and_elements(gen, obj, terrain)
        for _line_road in terrain.get("_line_roads") or ():
            if _line_road.get("full_depth"):
                _cut_roads_from_terrain_and_elements(gen, obj, terrain, _line_road)
            elif _line_road["height"] < 0 and not _cut_flush_strip(
                gen, obj, terrain, _line_road["polygon"], _line_road["height"]
            ):
                _warn_roads_not_flush()
                _line_road["height"] = gen.elevation.el_sHeight
        if (
            gen.runtime.roadObj is not None
            and not roads_apart
            and terrain["_roads_height"] < 0
            and not _cut_flush_strip(
                gen, obj, terrain, gen.runtime.roadUnion, terrain["_roads_height"]
            )
        ):
            _warn_roads_not_flush()
            terrain["_roads_height"] = gen.elevation.el_sHeight
            if _puzzle_roads_data is not None:
                _puzzle_roads_data = (
                    *_puzzle_roads_data[:2], gen.elevation.el_sHeight, _puzzle_roads_data[3]
                )

        # Step 5b: Each building goes with the piece it stands on.
        share_buildings(gen, obj, terrain, separate)

        # Step 6: Subtract trail grooves from buildings
        if thickerCurves:
            _subtract_trail_from_buildings(gen, thickerCurves, terrain)
        if extruded_ribbons:
            _subtract_extruded_trails_from_buildings(gen, terrain, extruded_ribbons)

        # Step 7: Finalise roads. A separate (full-depth) strip loses only
        # the trail groove, like Single Extruder roads -- not the extruded
        # or painted trail lying on the map.
        # A road level with the ground stays whole under a trail lying on it.
        if gen.runtime.roadObj is not None:
            _whole = roads_apart or terrain["_roads_height"] < 0
            _finalise_roads(
                gen, terrain, _groove_ribbons if _whole else trail_thick_ribbons,
                lying_ribbons=() if _whole else trail_thick_ribbons[len(_groove_ribbons):],
            )
        for _line_road in terrain.get("_line_roads") or ():
            _finalise_roads(
                gen,
                terrain,
                _groove_ribbons
                if _line_road.get("full_depth") or _line_road["height"] < 0
                else trail_thick_ribbons,
                _line_road,
            )

        join_ski_parts(gen, terrain)

        # Step 7b: A trail standing on the map must not hold down a separate
        # strip it crosses.
        if not gen.settings.singleColorMode and (
            roads_apart or any(r.get("full_depth") for r in terrain.get("_line_roads") or ())
        ):
            from ..trail_strips import cut_trail_at_strips  # deferred to avoid circular import at load time

            for tcrv in list(gen.runtime.curveObjs or []):
                gen.runtime.curveObjs.extend(cut_trail_at_strips(obj, tcrv))
    finally:
        warn_left_out(outer_edge(gen))
        # Step 8: Clean up temporary thicker curves even when a phase fails.
        _cleanup_thicker_curves(thickerCurves, bpy.app.debug, gen.settings.size)
