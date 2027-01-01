"""Elements with their own print mode on one map (utils/own_modes.py,
utils/piece_plan.py), offline: which mode applies, what each piece covers,
the finished map, its houses, and settings from before it.

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_own_modes.py
"""

import math
import os
import re
import sys
import tempfile
import traceback
from unittest.mock import patch

import bmesh  # type: ignore
import bpy  # type: ignore
from shapely.geometry import LineString, box
from shapely.ops import unary_union

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import constants as const
from TrailPrint3D import props
from TrailPrint3D.progress import WarningsOverlay
from TrailPrint3D.utils import elevation as _elevation_module
from TrailPrint3D.utils import own_modes, ui_state
from TrailPrint3D.utils.dataclasses import GenerationContext
from TrailPrint3D.utils.generation.orchestrator import runGeneration
from TrailPrint3D.utils.geometry2d import footprint_with_holes
from TrailPrint3D.utils.osm import extras, fetch_group
from TrailPrint3D.utils.osm.roads import TIER_TAGS
from TrailPrint3D.utils.own_modes import MULTI, PAINT, RAISED, SHARED, SINGLE
from TrailPrint3D.utils.piece_plan import Element, plan_pieces
from TrailPrint3D.utils.trail_strips import PART_OF_KEY

_TEMP_DIR = tempfile.TemporaryDirectory()
const.overpass_cache_dir = os.path.join(_TEMP_DIR.name, "overpass")

_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:  # noqa: BLE001 - keep the suite running
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _tp3d():
    return bpy.context.scene.tp3d


def _near(a, b, what, by=0.01):
    assert abs(a - b) < by, (what, a, b)


def _reset_modes(tp3d):
    for attr, default in own_modes.DEFAULTS.items():
        setattr(tp3d, attr, default)
    tp3d.toleranceElements, tp3d.elementShellThickness = 0.12, 1.0
    ui_state.apply_custom_osm_update(tp3d, {"count": 0, "slots": [dict(ui_state._CUSTOM_OSM_DEFAULTS)] * 5})


_LAT, _LON = 51.05, 13.74
# (tags, points, closed) with points in mm from the center of a 100 mm map.
_FEATURES = []


def _rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


_RIVER = ({"natural": "water", "water": "river"}, _rect(-6, -49, 6, 49), True)
_FOREST = ({"natural": "wood"}, _rect(-40, -40, 40, -10), True)
_CITY = ({"landuse": "residential"}, _rect(-45, -45, 45, 45), True)
_ROAD = ({"highway": "primary"}, [(-49, 20), (49, 20)], False)
_LIFT = ({"aerialway": "gondola"}, [(-30, -30), (-30, 35)], False)


def _house(x0, y0, x1, y1):
    return ({"building": "yes", "height": "60"}, _rect(x0, y0, x1, y1), True)


def _fake_overpass(query, *_args, **_kwargs):
    s, w, n, e = (float(v) for v in re.search(r"\[bbox:([^\]]+)\]", query).group(1).split(","))
    elements = []
    for tags, points, closed in _FEATURES:
        ids = []
        for x, y in points:
            elements.append({"type": "node", "id": len(elements) + 1,
                             "lat": (s + n) / 2 + y * (n - s) / 100,
                             "lon": (w + e) / 2 + x * (e - w) / 100})
            ids.append(len(elements))
        elements.append({"type": "way", "id": len(elements) + 1, "tags": tags,
                         "nodes": ids + ids[:1] if closed else ids})
    return {"elements": elements}


def _fake_get_tile_elevation(gen_or_obj, progress_cb=None):
    gen = gen_or_obj if isinstance(gen_or_obj, GenerationContext) else None
    obj = gen.runtime.mapObject if gen is not None else gen_or_obj
    world_verts, *_ = _elevation_module.compute_and_store_tile_bounds(obj)
    elevations = [100.0 + 4.0 * math.sin(v.x / 9.0) for v in world_verts]
    tp3d = _tp3d()
    tp3d["o_verticesMap"] = str(len(obj.data.vertices))
    tp3d.lowestElevation = min(elevations)
    tp3d.highestElevation = max(elevations)
    tp3d.sAdditionalExtrusion = min(elevations)
    diff = max(elevations) - min(elevations)
    if gen is not None:
        gen.runtime.tileVerts = elevations
        gen.runtime.elDiff = diff
    return elevations, diff


def _trail_file():
    path = os.path.join(_TEMP_DIR.name, "line.gpx")
    points = "".join(
        f'<trkpt lat="{_LAT}" lon="{_LON + (i - 100) * 0.0001}"><ele>100</ele></trkpt>' for i in range(201)
    )
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f'<gpx version="1.1"><trk><trkseg>{points}</trkseg></trk></gpx>')
    return path


def _generate(mode, features, export=False, textured=False, **settings):
    """{part name: object} of a new map. Parts: MAP, TRAIL, an element's kind,
    BUILDINGS (with the map) and BUILDINGS:<kind>, TRAIL:<kind> (with that piece)."""
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    _FEATURES[:] = features
    WarningsOverlay._messages.clear()
    tp3d = _tp3d()
    tp3d.plateModeCache = tp3d.textLayoutCache = "NONE"
    tp3d.shape, tp3d.shapeExtrasActive = "SQUARE", False
    tp3d.objSize, tp3d.num_subdivisions = 100, 6
    tp3d.scaleElevation, tp3d.elevationMode = 1.0, "PROPORTIONAL"
    tp3d.elementChoice, tp3d.elementSource, tp3d.elementMode = True, "OSM", mode
    tp3d.singleColorMode, tp3d.trailStyle = False, "ROUND"
    tp3d.disableCache = True
    tp3d.disable_auto_export, tp3d.disable_3mf_export = not export, not textured
    tp3d.tex_use_texture_choice, tp3d.tex_include_trail = textured, False
    tp3d.api = "MAPTERHORN"
    for attr in ("col_wMinorActive", "col_scrActive", "col_grActive", "col_faActive", "col_glActive",
                 "el_oActive", "el_sRailwayActive", "el_keepEdge", *extras.SUB_FLAGS):
        setattr(tp3d, attr, False)
    for attr in ("show_water", "col_wBodiesActive", "col_wMajorActive", "col_fActive", "col_cActive",
                 "el_bActive", "show_roads", "show_extras", "el_xSkiActive"):
        setattr(tp3d, attr, True)
    tp3d.el_minArea, tp3d.col_wFlattenTop, tp3d.col_wInsert = 0, False, 0.0
    props.ensure_road_types(tp3d)
    for tier in TIER_TAGS:
        props.set_road_active(tp3d, tier, True)
    tp3d.minThickness = 5.0
    tp3d.pathThickness, tp3d.el_sHeight, tp3d.el_sMultiplier = 1.0, 0.4, 15.0
    tp3d.overwritePathElevation = True
    _reset_modes(tp3d)
    for name, value in settings.items():
        setattr(tp3d, name, value)
    tp3d.file_path, tp3d.trailName = _trail_file(), "own"
    tp3d.export_path = _TEMP_DIR.name + os.sep

    original = _elevation_module.get_tile_elevation
    _elevation_module.get_tile_elevation = _fake_get_tile_elevation
    try:
        with patch.object(fetch_group, "_overpass_request", side_effect=_fake_overpass):
            runGeneration(0)
    finally:
        _elevation_module.get_tile_elevation = original
    bpy.context.view_layer.update()
    errors = [m for m, icon in WarningsOverlay._messages if icon == "error" or "see console" in m]
    assert not errors, errors
    parts = {}
    for obj in bpy.data.objects:
        kind = obj.get("LineKind") or obj.get("Object type")
        if not kind or obj.type not in {"MESH", "CURVE"}:
            continue
        if PART_OF_KEY in obj:
            owner = bpy.data.objects[obj[PART_OF_KEY]]
            kind += ":" + (owner.get("LineKind") or owner["Object type"])
        assert kind not in parts, kind
        parts[kind] = obj
    return parts


def _area(parts, kind):
    """A part's footprint in mm from the map's center."""
    from shapely.affinity import translate

    center = parts["MAP"].matrix_world.translation
    return translate(footprint_with_holes(parts[kind]), -center.x, -center.y)


def _open_edges(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    try:
        return sum(1 for e in bm.edges if not e.is_manifold)
    finally:
        bm.free()


def _painted(parts, material):
    """Footprint of the map's top faces in *material*."""
    from shapely.geometry import Polygon

    obj = parts["MAP"]
    index = obj.data.materials.find(material)
    if index < 0:
        return Polygon()
    return unary_union([
        Polygon([obj.data.vertices[v].co[:2] for v in f.vertices])
        for f in obj.data.polygons if f.material_index == index and f.normal.z > 0.05
    ])


def _top(obj):
    return max((obj.matrix_world @ v.co).z for v in obj.data.vertices)


def _volume(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    try:
        return bm.calc_volume()
    finally:
        bm.free()


# ---------------------------------------------------------------------------
# Which mode applies
# ---------------------------------------------------------------------------


def test_modes_of_the_kinds():
    tp3d = _tp3d()
    _reset_modes(tp3d)
    tp3d.elementMode = PAINT
    tp3d.ownWaterMode, tp3d.ownWaterGap = SINGLE, 0.3
    assert own_modes.element_mode(tp3d, "ocean") == own_modes.element_mode(tp3d, "WATER") == SINGLE
    _near(own_modes.gap(tp3d, "OCEAN"), 0.3, "gap")
    assert own_modes.element_mode(tp3d, "FOREST") == PAINT
    # Its own gap counts for an own mode only.
    tp3d.elementMode = SINGLE
    _near(own_modes.gap(tp3d, "WATER"), 0.12, "shared gap")
    # Ski areas are separate with the slopes, else like the other areas.
    tp3d.elementMode, tp3d.ownSkiMode = MULTI, SINGLE
    assert own_modes.element_mode(tp3d, "SKISLOPEAREA") == SINGLE
    tp3d.elementMode, tp3d.ownSkiMode = SINGLE, RAISED
    assert own_modes.element_mode(tp3d, "SKIAREA") == SINGLE
    assert own_modes.strip_mode(tp3d, "SKILIFT") == PAINT  # it stands on the map
    # A custom element can only be what its type can be.
    tp3d.elementMode = PAINT
    slot = tp3d.custom_osm[0]
    slot.geometry, slot.mode, slot.thick = "AREA", MULTI, 0.6
    assert own_modes.element_mode(tp3d, "CUSTOM1") == MULTI
    _near(own_modes.thickness(tp3d, "CUSTOM1"), 0.6, "thickness")
    slot.geometry = "LINE"
    assert own_modes.own_choice(tp3d, "CUSTOM1") == SHARED
    _reset_modes(tp3d)


def test_when_the_trail_has_to_be_separate():
    tp3d = _tp3d()
    _reset_modes(tp3d)
    for attr in ("col_fActive", "col_cActive", "col_scrActive", "col_grActive", "col_faActive", "col_glActive",
                 "show_roads", "show_extras", "singleColorMode"):
        setattr(tp3d, attr, False)
    tp3d.elementSource, tp3d.elementMode, tp3d.show_water = "OSM", SINGLE, False
    assert props.single_extruder_active(tp3d)  # nothing is on
    tp3d.show_water, tp3d.ownWaterMode = True, PAINT
    assert not props.single_extruder_active(tp3d)
    tp3d.show_roads = True
    assert props.single_extruder_active(tp3d)
    tp3d.ownRoadsMode = RAISED
    assert not props.single_extruder_active(tp3d)
    tp3d.elementMode, tp3d.ownRoadsMode = PAINT, SINGLE
    assert not props.single_extruder_active(tp3d)
    assert own_modes.any_single_extruder(tp3d)
    assert own_modes.mixed_text(tp3d) == "Paint, except Roads (Single Extruder)", own_modes.mixed_text(tp3d)
    _reset_modes(tp3d)


# ---------------------------------------------------------------------------
# What each piece covers
# ---------------------------------------------------------------------------


def test_pieces_keep_their_gaps():
    river, wood, town = box(-2, -20, 2, 20), box(-20, -5, 20, 5), box(-20, -20, 20, 20)
    road = LineString([(-20, 12), (20, 12)]).buffer(0.5)
    planned = {p.key: p for p in plan_pieces([
        Element("water", "Water", SINGLE, river, 0.1),
        Element("forest", "Forest", MULTI, wood, 0.12),
        Element("city", "City", SINGLE, town, 0.3),
    ], on_land=road)}
    water, forest, city = (planned[k].region for k in ("water", "forest", "city"))
    _near(water.area, river.area - road.buffer(0.1).intersection(river).area, "water", 0.05)
    # The layer keeps the water's gap; the town its own from all three.
    _near(forest.distance(water), 0.1, "layer to water")
    _near(city.distance(water), 0.3, "the wider gap")
    _near(city.distance(forest), 0.3, "town to layer")
    _near(city.distance(road), 0.3, "town to road")
    assert planned["forest"].slot is None
    _near(planned["city"].slot.distance(city), 0.0, "slot")
    assert not planned["city"].slot.buffer(-0.005).intersects(forest)


def test_painted_elements_take_their_ground():
    planned = plan_pieces([
        Element("forest", "Forest", PAINT, box(0, 0, 10, 10), 0.1),
        Element("city", "City", SINGLE, box(-10, -10, 20, 20), 0.1),
    ])
    assert [p.key for p in planned] == ["city"]
    _near(planned[0].region.area, 900 - 100, "city without the forest")


def test_bits_too_small_for_a_piece_stay_map():
    # The river leaves a crumb of the wood on its far side.
    wood = box(0, 0, 20, 10)
    planned = {p.key: p for p in plan_pieces([
        Element("water", "Water", SINGLE, box(1, -5, 4, 15), 0.1),
        Element("forest", "Forest", SINGLE, wood.difference(box(0, 1.5, 1.5, 20)), 0.1),
    ])}
    _near(planned["forest"].region.area, (20 - 4.1) * 10, "forest", 0.1)
    # One that was small before stays, and so does the last bit there is.
    small = {p.key: p for p in plan_pieces([
        Element("water", "Water", SINGLE, box(5, 0, 6, 1), 0.1),
        Element("forest", "Forest", SINGLE, unary_union([box(0, 0, 1, 1), box(10, 0, 30, 5)]), 0.1),
    ])}
    _near(small["forest"].region.area, 101, "small wood")
    last = plan_pieces([
        Element("water", "Water", SINGLE, box(1, -1, 5, 5), 0.1),
        Element("forest", "Forest", SINGLE, box(0, 0, 4, 1.5), 0.1),
    ])
    assert "forest" in [p.key for p in last]


# ---------------------------------------------------------------------------
# On a map
# ---------------------------------------------------------------------------


def _check_pieces(parts, separate, layers=()):
    map_obj = parts["MAP"]
    assert not _open_edges(map_obj), _open_edges(map_obj)
    for kind in (*separate, *layers):
        assert not _open_edges(parts[kind]), (kind, _open_edges(parts[kind]))
        assert parts[kind]["elementMode"] == (SINGLE if kind in separate else MULTI), kind
        assert parts[kind]["ExportGroup"] == (0 if kind in separate else 1), kind
    kinds = [*separate, *layers]
    for i, a in enumerate(kinds):
        for b in kinds[i + 1:]:
            distance = _area(parts, a).distance(_area(parts, b))
            assert a in layers and b in layers or distance > 0.09, (a, b, distance)


def test_separate_water_on_a_painted_map():
    parts = _generate(PAINT, [_RIVER, _FOREST, _ROAD, _CITY], ownWaterMode=SINGLE, ownWaterGap=0.2)
    assert "FOREST" not in parts and "CITY" not in parts
    _check_pieces(parts, ["WATER"])
    river = _area(parts, "WATER")
    # The road and the trail stand on ground that stays the map's.
    assert river.distance(_area(parts, "ROADS")) > 0.19
    trail = LineString([(-6, 0), (6, 0)]).buffer(0.5)
    assert not river.intersects(trail.buffer(0.1)), river.intersection(trail).area
    assert parts["TRAIL"]["ExportGroup"] == 1 and parts["ROADS"]["ExportGroup"] == 1
    assert _painted(parts, "FOREST").area > 1500 and _painted(parts, "WATER").is_empty
    map_obj = parts["MAP"]
    assert map_obj["elementMode"] == SINGLE and map_obj["mixedModes"]
    _near(map_obj["toleranceElements"], 0.2, "widest gap")
    assert map_obj["mixedModesText"] == "Paint, except Water (Single Extruder)"


def test_three_modes_on_one_map():
    parts = _generate(SINGLE, [_RIVER, _FOREST, _ROAD, _CITY, _LIFT], ownForestMode=MULTI, ownForestThick=0.6,
                      ownCityMode=PAINT, ownRoadsMode=RAISED)
    _check_pieces(parts, ["WATER"], ["FOREST"])
    assert "CITY" not in parts and _painted(parts, "CITY").area > 3000
    # The lift is a separate piece like all, the trail too; the road stands.
    assert parts["SKILIFT"]["elementMode"] == SINGLE and parts["SKILIFT"]["ExportGroup"] == 0
    assert parts["ROADS"]["elementMode"] == PAINT and parts["ROADS"]["ExportGroup"] == 1
    assert parts["TRAIL"]["ExportGroup"] == 0
    wood = _area(parts, "FOREST")
    _near(_volume(parts["FOREST"]) / wood.area, 0.6, "thickness", 0.02)
    assert parts["MAP"]["elementMode"] == SINGLE and parts["MAP"]["mixedModes"]


def test_all_on_the_map_leaves_the_trail_there():
    parts = _generate(SINGLE, [_RIVER, _FOREST, _ROAD], ownWaterMode=PAINT, ownForestMode=MULTI, ownCityMode=PAINT,
                      ownRoadsMode=RAISED, ownSkiMode=RAISED)
    assert parts["TRAIL"].type == "CURVE" and parts["TRAIL"]["ExportGroup"] == 1
    _check_pieces(parts, [], ["FOREST"])
    assert parts["MAP"]["elementMode"] == MULTI and parts["MAP"]["mixedModes"]


def test_separate_roads_on_a_painted_map():
    parts = _generate(PAINT, [_RIVER, _FOREST, _ROAD, _LIFT], ownRoadsMode=SINGLE)
    roads = parts["ROADS"]
    assert roads["elementMode"] == SINGLE and roads["ExportGroup"] == 0 and not _open_edges(roads)
    assert "WATER" not in parts and parts["SKILIFT"]["ExportGroup"] == 1
    assert parts["MAP"].get(extras.SEPARATE_LINES_PROP) and parts["MAP"]["mixedModes"]
    assert parts["MAP"]["elementMode"] == SINGLE
    separate = _volume(roads)
    plain = _generate(PAINT, [_RIVER, _FOREST, _ROAD, _LIFT])
    assert not plain["MAP"]["mixedModes"] and plain["MAP"]["elementMode"] == PAINT
    # A piece in a slot (its own height above it), not a strip on the map.
    assert separate > 1.5 * _volume(plain["ROADS"]), (separate, _volume(plain["ROADS"]))


def test_sunk_separate_water_beside_a_standing_road():
    parts = _generate(PAINT, [_RIVER, _FOREST, _ROAD], ownWaterMode=SINGLE, col_wInsert=2.0)
    _check_pieces(parts, ["WATER"])
    top, road = _top(parts["WATER"]), _volume(parts["ROADS"])
    flat = _generate(PAINT, [_RIVER, _FOREST, _ROAD], ownWaterMode=SINGLE)
    _near(_top(flat["WATER"]) - top, 2.0, "sunk", 0.05)
    _near(road, _volume(flat["ROADS"]), "the road stays", 1.0)


def test_worldcover():
    """ESA WorldCover's areas mix the same way; its rock is "Mountain"."""
    from shapely.affinity import translate

    from TrailPrint3D.utils.generation import elements, orchestrator

    def areas(gen, _tp3d):
        at = gen.runtime.mapObject.matrix_world.translation
        return {
            kind: translate(shape, at.x, at.y)
            for kind, shape in (("water", box(-6, -49, 6, 49)), ("forest", box(6, -49, 49, 0)),
                                ("scree", box(-49, 0, -6, 49)))
        }

    with patch.object(elements, "_landcover_polygons", side_effect=areas), \
            patch.object(orchestrator, "_rg_start_satellite_prefetch"), \
            patch.object(orchestrator, "_rg_create_satellite_plane"):
        parts = _generate(PAINT, [], elementSource="WORLDCOVER", ownWaterMode=SINGLE, ownScreeMode=MULTI,
                          col_lcWaterActive=True, col_lcForestActive=True, col_lcMountainActive=True)
    _check_pieces(parts, ["WATER"], ["SCREE"])
    assert "FOREST" not in parts and _painted(parts, "FOREST").area > 1500
    text = parts["MAP"]["mixedModesText"]
    assert text == "Paint, except Water (Single Extruder), Mountain (Multi Extruder)", text


def test_kept_edge():
    tp3d = _tp3d()
    parts = _generate(PAINT, [_RIVER, _CITY], ownCityMode=SINGLE, el_keepEdge=True)
    assert tp3d.el_keepEdge
    _check_pieces(parts, ["CITY"])


# ---------------------------------------------------------------------------
# Houses
# ---------------------------------------------------------------------------


def test_houses_go_with_the_piece_below():
    houses = [
        _house(-20, -30, -14, -24),  # on the wood
        _house(20, 30, 26, 36),  # on the map
        _house(20, -14, 26, -4),  # across the wood's edge
        _house(39, -36, 47, -30),  # hardly on it: that part is left out
    ]
    for mode, settings in ((PAINT, {"ownForestMode": SINGLE}), (SINGLE, {"col_cActive": False})):
        parts = _generate(mode, [_FOREST, *houses], **settings)
        on_wood, on_map = parts["BUILDINGS:FOREST"], parts["BUILDINGS"]
        assert on_wood["ExportGroup"] == 0 and on_map["ExportGroup"] == 1
        assert not _open_edges(on_wood) and not _open_edges(on_map)
        gap = own_modes.gap(_tp3d(), "FOREST")
        _near(_area(parts, "BUILDINGS:FOREST").area, 36 + 24, (mode, "on the wood"), 1.5)
        _near(_area(parts, "BUILDINGS").area, 36 + 6 * (6 - gap) + 6 * (7 - gap), (mode, "on the map"), 2.0)
        assert _area(parts, "BUILDINGS").distance(_area(parts, "FOREST")) > gap - 0.02, mode


# ---------------------------------------------------------------------------
# After it: export, notes, what the tools say
# ---------------------------------------------------------------------------


def test_what_is_exported():
    from TrailPrint3D import export

    for mode, features, settings, painted in (
        (PAINT, [_RIVER, _FOREST, _ROAD], {"ownWaterMode": SINGLE}, True),
        (SINGLE, [_RIVER, _FOREST, _ROAD, _CITY], {"ownCityMode": PAINT, "ownForestMode": MULTI}, True),
        (SINGLE, [_RIVER, _FOREST, _ROAD], {"ownRoadsMode": RAISED}, False),
    ):
        written = {}

        def note(obj, exportformat):
            written[obj.get("LineKind") or obj["Object type"]] = exportformat  # noqa: B023

        with patch.object(export, "is_3mf_extension_installed", return_value=False), \
                patch.object(export, "export_to_STL", side_effect=note):
            parts = _generate(mode, features, export=True, **settings)
        expected = {k.split(":")[0] for k in parts}
        assert set(written) == expected, (set(written), expected)
        assert set(written.values()) == {"OBJ" if painted else "STL"}, written
        assert "CITY" not in written and "WATER" in written


def test_solid_colors_beside_a_texture():
    """In a 3MF of a textured map every piece says which color it has."""
    from TrailPrint3D import temp

    with patch.object(temp, "has3mf", True):
        _tp3d().disable_3mf_export = False
        parts = _generate(SINGLE, [_RIVER, _FOREST, _ROAD, _CITY], textured=True, ownCityMode=PAINT,
                          ownRoadsMode=PAINT)
    assert parts["MAP"].data.get("3mf_is_paint_texture"), "a texture for the painted town"
    assert "CITY" not in parts and "ROADS" not in parts  # both are in the texture
    _check_pieces(parts, ["WATER", "FOREST"])


def test_notes_and_tools():
    from TrailPrint3D import operators, post_process

    tp3d = _tp3d()

    def answers(map_obj):
        notes = " | ".join(n["text"] for n in post_process.generation_notes(map_obj))
        return (notes, post_process.recess_elements_reason(map_obj), post_process.snow_reason(map_obj),
                operators._mountain_split_ineligible_reason(map_obj, tp3d))

    note, lines, snow, split = answers(_generate(PAINT, [_RIVER, _FOREST], ownWaterMode=SINGLE)["MAP"])
    assert ("Elements had different print modes: Paint, except Water (Single Extruder). "
            "Print each Single Extruder piece separately and insert it") in note, note
    assert lines == snow == "Not for maps with elements in Single Extruder Mode", (lines, snow)
    assert "Single Extruder" in split
    note, lines, snow, split = answers(_generate(PAINT, [_RIVER, _FOREST], ownForestMode=MULTI)["MAP"])
    assert "Forest (Multi Extruder)" in note and "Print each" not in note, note
    assert lines == "Not for maps with elements in Multi Extruder Mode" and snow is None, (lines, snow)
    assert "Multi Extruder" in split


class _Layout:
    """Draws nothing, but knows which settings were asked for."""

    def __init__(self, shown):
        self.__dict__["shown"] = shown

    def __setattr__(self, name, value):
        pass

    def __getattr__(self, name):
        def call(*args, **_kwargs):
            if name == "prop":
                assert args[1] in args[0].bl_rna.properties, args[1]
                self.shown.append(args[1])
            return _Layout(self.shown)

        return call


def test_sidebar():
    from TrailPrint3D import panels

    tp3d = _tp3d()
    _reset_modes(tp3d)
    tp3d.elementChoice, tp3d.elementSource, tp3d.elementMode = True, "OSM", PAINT
    tp3d.show_extras = tp3d.el_xSkiActive = tp3d.el_xCustomActive = True
    tp3d.show_water = tp3d.col_fActive = tp3d.show_roads = tp3d.own_modes_expanded = True
    tp3d.col_glActive = tp3d.singleColorMode = False
    ui_state.apply_custom_osm_update(tp3d, {"action": "add"})
    tp3d.ownWaterMode, tp3d.ownForestMode, tp3d.custom_osm[0].mode = SINGLE, MULTI, MULTI
    shown = []
    for draw in (panels._draw_element_box, panels._draw_appearance_box, panels._draw_trail_box):
        draw(_Layout(shown), tp3d)
    for attr in ("ownWaterMode", "ownWaterGap", "ownForestThick", "ownRoadsMode", "ownSkiWidth", "mode", "thick"):
        assert attr in shown, (attr, shown)
    for attr in ("ownGlacierMode", "ownWaterThick", "ownForestGap", *own_modes.OLD_SETTINGS):
        assert attr not in shown, attr
    _reset_modes(tp3d)


# ---------------------------------------------------------------------------
# Settings from before
# ---------------------------------------------------------------------------


def test_old_settings_keep_their_map():
    tp3d = _tp3d()
    _reset_modes(tp3d)
    old = {
        "settings": {"elementMode": PAINT},
        "advanced": {"toleranceElements": 0.2, "elementShellThickness": 1.5, "elXLineWidth": 0.9, "elXLineHeight": 0.5,
                     "elXSingleExtruder": True, "texIncludeRoads": True},
        "customOsm": {"count": 2, "slots": [{"geometry": "LINE", "tags": "barrier=fence"}, {"geometry": "AREA"}]},
    }
    ui_state.apply_generator_settings_snapshot(tp3d, old)
    assert (tp3d.ownSkiMode, tp3d.ownRunwayMode, tp3d.ownWallMode) == (SINGLE,) * 3
    assert tp3d.ownRoadsMode == PAINT and tp3d.ownWaterMode == SHARED
    _near(tp3d.ownRunwayWidth, 0.9, "width")
    _near(tp3d.ownWallHeight, 0.5, "height")
    _near(tp3d.ownWaterGap, 0.2, "gap")
    _near(tp3d.ownWaterThick, 1.5, "thickness")
    line, area = tp3d.custom_osm[0], tp3d.custom_osm[1]
    assert line.mode == SINGLE and area.mode == SHARED
    _near(line.height, 0.5, "slot height")
    assert not tp3d.el_xSingleExtruder  # nothing upgrades it twice

    # What is saved now comes back as it is.
    tp3d.ownWaterMode, tp3d.ownSkiMode = MULTI, SHARED
    saved = ui_state.build_generator_settings_snapshot(tp3d)
    _reset_modes(tp3d)
    ui_state.apply_generator_settings_snapshot(tp3d, saved)
    assert tp3d.ownWaterMode == MULTI and tp3d.ownSkiMode == SHARED and tp3d.custom_osm[0].mode == SINGLE
    _reset_modes(tp3d)


def test_old_scene():
    scene = bpy.data.scenes.new("old")
    tp3d = scene.tp3d
    tp3d.el_xSingleExtruder, tp3d.el_xLineWidth = True, 1.1
    own_modes.upgrade_scene(tp3d)
    assert tp3d.ownWallMode == SINGLE
    _near(tp3d.ownSkiWidth, 1.1, "width")
    tp3d.ownWallMode = SHARED
    own_modes.upgrade_scene(tp3d)
    assert tp3d.ownWallMode == SHARED
    bpy.data.scenes.remove(scene)


def test_message_for_a_trail_outside_the_map():
    from TrailPrint3D.utils import file_lines, map_outline_world, warn_trail_outside

    def told():
        return any("outside the map" in m for m, _icon in WarningsOverlay._messages)

    parts = _generate(PAINT, [_FOREST])
    assert not told(), WarningsOverlay._messages
    outline = map_outline_world(parts["MAP"])
    center = parts["MAP"].matrix_world.translation
    _near(outline.centroid.x, center.x, "x")
    _near(outline.area, 100 * 100, "area", 1)
    lines = file_lines([_trail_file()])
    assert lines
    warn_trail_outside(lines, outline, 1.0)
    assert not told()
    away = [[(center.x + 60 + x, center.y, 0) for x in range(5)]]
    warn_trail_outside([*away, *lines], outline, 1.0)  # one of two is on it
    warn_trail_outside([], outline, 1.0)
    warn_trail_outside([[(float("nan"), 0.0), (float("inf"), 1.0)]], outline, 1.0)
    assert not told()
    warn_trail_outside(away, outline, 1.0)
    assert told()


def test_map_generator_tells_when_the_trail_is_outside():
    from types import SimpleNamespace

    from TrailPrint3D import operators

    class Stop(Exception):
        pass

    op = operators.TP3D_OT_map_generator
    proxy = SimpleNamespace(_TYPE_MAP=op._TYPE_MAP, report=lambda *_: None)
    told = {}
    for turn in (0, 30):
        for name, lat in (("on it", _LAT), ("next to it", _LAT + 0.1)):
            WarningsOverlay._messages.clear()
            data = {"type": "square", "objSize": 100, "resolution": 3, "shapeRotation": turn,
                    "gpx_paths": [_trail_file()],
                    "bounds": {"south": lat - 0.02, "north": lat + 0.02, "west": _LON - 0.03, "east": _LON + 0.03}}
            with patch.object(operators.utils, "runTileGeneration", side_effect=Stop):
                try:
                    op._apply_result_body(proxy, bpy.context, data)
                except Stop:
                    pass
            told[turn, name] = any("outside the map" in m for m, _icon in WarningsOverlay._messages)
    assert told == {(0, "on it"): False, (0, "next to it"): True, (30, "on it"): False, (30, "next to it"): True}, told
    _tp3d().shapeRotation = 0


# test_part_width_maps.py uses the maps of this file.
if __name__ == "__main__":
    # Only some: set TP3D_TESTS to a part of their names.
    _only = os.environ.get("TP3D_TESTS", "")
    for _name, _test in list(globals().items()):
        if _name.startswith("test_") and callable(_test) and _only in _name:
            _run(_name, _test)

    _TEMP_DIR.cleanup()
    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)
