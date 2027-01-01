"""End-to-end tests (offline: synthetic elevation and OpenStreetMap data) for
strips, water and buildings on one map:

  - Water Insert never opens the map's bottom, and houses on sunk water
    stand on it
  - roads and lines cross sunk water at their own height and stand in it;
    a trail on such a road stays on top of it
  - no building stands over the slot of a separate (Single Extruder) road
  - touching buildings and every roof shape come out closed

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_strips_and_water.py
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
from mathutils import Vector  # type: ignore
from shapely.geometry import box

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import constants as const
from TrailPrint3D.progress import WarningsOverlay
from TrailPrint3D.props import ensure_road_types, set_road_active
from TrailPrint3D.utils import elevation as _elevation_module
from TrailPrint3D.utils.dataclasses import GenerationContext
from TrailPrint3D.utils.generation.orchestrator import runGeneration
from TrailPrint3D.utils.geometry2d import footprint_with_holes
from TrailPrint3D.utils.osm import extras, fetch_group
from TrailPrint3D.utils.osm.roads import TIER_TAGS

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


_LAT, _LON = 51.05, 13.74
# (tags, points, closed) with points in mm from the center of a 100 mm map.
_FEATURES = []


def _rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


_RIVER = ({"natural": "water", "water": "river"}, _rect(-6, -49, 6, 49), True)
_ROAD = ({"highway": "primary"}, [(-45, 0), (45, 0)], False)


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
    """A straight west-east trail through the center of the map."""
    path = os.path.join(_TEMP_DIR.name, "line.gpx")
    points = "".join(
        f'<trkpt lat="{_LAT}" lon="{_LON + (i - 100) * 0.0001}"><ele>100</ele></trkpt>'
        for i in range(201)
    )
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f'<gpx version="1.1"><trk><trkseg>{points}</trkseg></trk></gpx>')
    return path


def _generate(mode, features, insert=0.0, thickness=5.0, lines=(), **settings):
    """{Object type (a line's LineKind): object} of a new map."""
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    _FEATURES[:] = features
    tp3d = _tp3d()
    tp3d.plateModeCache = tp3d.textLayoutCache = "NONE"
    tp3d.shape, tp3d.shapeExtrasActive = "SQUARE", False
    tp3d.objSize, tp3d.num_subdivisions = 100, 6
    tp3d.scaleElevation, tp3d.elevationMode = 1.0, "PROPORTIONAL"
    tp3d.elementChoice, tp3d.elementSource, tp3d.elementMode = True, "OSM", mode
    tp3d.singleColorMode, tp3d.trailStyle = False, "ROUND"
    tp3d.disableCache = True
    tp3d.disable_auto_export = tp3d.disable_3mf_export = True
    tp3d.tex_use_texture_choice = False
    tp3d.api = "MAPTERHORN"
    for attr in ("col_fActive", "col_wMinorActive", "col_cActive", "col_scrActive", "col_grActive",
                 "col_faActive", "col_glActive", "el_oActive", "el_sRailwayActive",
                 *extras.SUB_FLAGS):
        setattr(tp3d, attr, False)
    tp3d.show_water = tp3d.col_wBodiesActive = tp3d.col_wMajorActive = True
    tp3d.el_minArea, tp3d.col_wFlattenTop = 0, False
    tp3d.el_bActive = tp3d.show_roads = tp3d.show_extras = True
    ensure_road_types(tp3d)
    for tier in TIER_TAGS:
        set_road_active(tp3d, tier, True)
    for flag in lines:
        setattr(tp3d, flag, True)
    tp3d.minThickness, tp3d.col_wInsert = thickness, insert
    tp3d.pathThickness, tp3d.el_sHeight, tp3d.el_sMultiplier = 1.0, 0.4, 15.0
    tp3d.overwritePathElevation = True
    for name, value in settings.items():
        setattr(tp3d, name, value)
    tp3d.file_path, tp3d.trailName = _trail_file(), "strips"
    tp3d.export_path = _TEMP_DIR.name + os.sep

    original = _elevation_module.get_tile_elevation
    _elevation_module.get_tile_elevation = _fake_get_tile_elevation
    try:
        with patch.object(fetch_group, "_overpass_request", side_effect=_fake_overpass):
            runGeneration(0)
    finally:
        _elevation_module.get_tile_elevation = original
    bpy.context.view_layer.update()
    errors = [m for m, icon in WarningsOverlay._messages if icon == "error"]
    assert not errors, errors
    parts = {}
    for obj in bpy.data.objects:
        kind = obj.get("LineKind") or obj.get("Object type")
        if kind and obj.type in {"MESH", "CURVE"}:
            parts[kind] = obj
    return parts


def _spans(parts, kind, x, y):
    """[(bottom, top), ...] of part *kind* at (x, y) mm from the center."""
    center = parts["MAP"].matrix_world.translation
    obj = parts[kind]
    depsgraph = bpy.context.evaluated_depsgraph_get()
    if obj.type == "CURVE":
        mesh = bpy.data.meshes.new_from_object(obj.evaluated_get(depsgraph))
        obj = bpy.data.objects.new("probe", mesh)
        obj.matrix_world = parts[kind].matrix_world.copy()
        bpy.context.collection.objects.link(obj)
        parts[kind] = obj
        bpy.context.view_layer.update()
    inverse = obj.matrix_world.inverted()
    origin = inverse @ Vector((center.x + x + 0.013, center.y + y + 0.007, -20.0))
    zs = []
    while True:
        hit, loc, _normal, _index = obj.ray_cast(origin, Vector((0.0, 0.0, 1.0)))
        if not hit:
            break
        zs.append((obj.matrix_world @ loc).z)
        origin = loc + Vector((0.0, 0.0, 1e-3))
    return list(zip(zs[::2], zs[1::2]))


def _top(parts, kind, x, y):
    spans = _spans(parts, kind, x, y)
    assert spans, (kind, x, y)
    return spans[-1][1]


def _open_edges(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    try:
        return sum(1 for e in bm.edges if not e.is_manifold)
    finally:
        bm.free()


def _near(a, b, what, by=0.08):
    assert abs(a - b) < by, (what, a, b)


# ---------------------------------------------------------------------------


def test_roads_flush_with_the_terrain():
    """The road's top is the ground, it fills its cutout without a gap, and
    0.2 mm of map stay under it. A trail lies on top of it."""
    pond = ({"natural": "water"}, _rect(-30, -8, -20, 8), True)
    rail = ({"railway": "rail"}, [(20, -50), (20, 50)], False)
    plain = _top(_generate("PAINT", []), "MAP", 20, 30)
    for mode, insert in (("PAINT", 0.0), ("PAINT", 0.5), ("MULTI_EXTRUDER", 0.5), ("SINGLECOLORMODE_REMESH", 0.0)):
        parts = _generate(mode, [_ROAD, pond, rail], insert=insert, el_sFlush=True, el_sHeight=0.6,
                          el_sRailwayActive=True)
        notes = [m for m, _icon in WarningsOverlay._messages]
        assert not any("could not be cut" in m for m in notes), notes
        assert parts["MAP"].get("roadsFlush") or mode == "SINGLECOLORMODE_REMESH"
        for kind, obj in parts.items():
            if obj.type == "MESH":
                assert not _open_edges(obj), (mode, kind)
        for x in (-40.0, -10.0, 3.0, 33.0):
            ground = _top(parts, "MAP", x, 10)
            low, high = _spans(parts, "ROADS", x, 2)[-1]
            _near(high, ground, (mode, x))
            if mode == "SINGLECOLORMODE_REMESH":
                continue
            _near(high - low, 0.6, (mode, x))
            _near(_top(parts, "MAP", x, 2), low, (mode, x), by=0.002)
        low, high = _spans(parts, "RAILWAY", 20, 30)[-1]
        _near(high, plain, (mode, "rail"))
        if mode != "SINGLECOLORMODE_REMESH":
            # Up to the map's very edge.
            assert _spans(parts, "ROADS", -44.9, 0)
            _near(_top(parts, "RAILWAY", 20, 49.95), high, "edge")
            # Over the pond it keeps its height and stands in the sunk water.
            low, high = _spans(parts, "ROADS", -25, 0)[-1]
            assert high - low > 0.55 + insert, (mode, high - low)


def test_roads_stay_raised_where_they_cannot_be_cut_in():
    from TrailPrint3D.utils.osm import roads

    with patch.object(roads, "flush_road_cutter", return_value=(None, None)):
        parts = _generate("PAINT", [_ROAD], el_sFlush=True)
    ground = [((-9, -9, 0.7), (9, -9, 0.7), (0, 9, 1.0))]
    road = box(-1, -1, 1, 1)
    assert roads.flush_road_height(ground, road, 5.0, 0.0) > -0.8
    assert roads.flush_road_height(ground, road, 5.0, 0.5) is None
    assert any("could not be cut" in m for m, _icon in WarningsOverlay._messages)
    assert not parts["MAP"].get("roadsFlush")
    assert _top(parts, "ROADS", -10, 2) > _top(parts, "MAP", -10, 10) + 0.2


def test_smallest_area_counts_for_ponds_not_for_rivers():
    pond = lambda x, size: ({"natural": "water"}, _rect(x, 20, x + size, 20 + size), True)  # noqa: E731
    river = ({"natural": "water", "water": "river"}, _rect(-20, -30, -18, -28), True)
    stream = ({"waterway": "river"}, [(10, -30), (14, -30)], False)
    for mode in ("PAINT", "MULTI_EXTRUDER"):
        parts = _generate(mode, [pond(-20, 3), pond(0, 4), river, stream], el_minArea=10, col_wMinorActive=True)
        if mode == "PAINT":
            mesh = parts["MAP"].data
            slot = mesh.materials.find("WATER")
            spots = [f.center for f in mesh.polygons if f.material_index == slot]
        else:
            spots = [v.co for v in parts["WATER"].data.vertices]

        def there(x, y):
            return any(abs(c.x - x) < 2 and abs(c.y - y) < 2 for c in spots)

        assert there(2, 22) and there(-19, -29) and there(12, -30), mode
        assert not there(-18.5, 21.5), mode


def test_water_insert_never_opens_the_bottom():
    house = ({"building": "yes"}, _rect(-2, 18, 2, 22), True)
    for mode, separate_trail in (("SINGLECOLORMODE_REMESH", True), ("PAINT", True),
                                 ("PAINT", False), ("MULTI_EXTRUDER", False)):
        parts = _generate(mode, [_RIVER, house], insert=1.9, thickness=2.0,
                          singleColorMode=separate_trail)
        for kind, obj in parts.items():
            if obj.type == "MESH":
                low = min((obj.matrix_world @ v.co).z for v in obj.data.vertices)
                assert low > -1e-3, (mode, kind, low)
                assert not _open_edges(obj), (mode, kind)
        for x in range(-44, 45, 4):
            for y in (-30, 0, 20, 30):
                spans = _spans(parts, "MAP", x, y)
                floor = 0.4 if separate_trail else 0.15
                assert spans and spans[0][1] > floor - 0.01, (mode, separate_trail, x, y, spans)
        # The house stands on the water, not above it.
        water = _top(parts, "MAP" if mode == "PAINT" else "WATER", 0, 30)
        _near(_spans(parts, "BUILDINGS", 0, 20)[0][0], water, (mode, "house"), 0.15)


def test_strips_cross_sunk_water_at_their_own_height():
    wall = ({"barrier": "city_wall"}, [(-45, 20), (45, 20)], False)
    rail = ({"railway": "rail"}, [(-45, -20), (45, -20)], False)
    strips = {"ROADS": 0, "CITYWALL": 20, "RAILWAY": -20}
    options = {"lines": ("el_xCityWallActive", "el_sRailwayActive"), "el_xWallMultiplier": 60.0}
    for mode in ("PAINT", "MULTI_EXTRUDER"):
        for flatten in (False, True):
            flat = _generate(mode, [_RIVER, _ROAD, wall, rail], col_wFlattenTop=flatten, **options)
            # Beside the trail, which cuts the road's middle out.
            tops = {(k, x): _top(flat, k, x, y + (1.0 if k == "ROADS" else 0.0))
                    for k, y in strips.items() for x in (-30, -8, -5, 0, 5, 8, 30)}
            sunk = _generate(mode, [_RIVER, _ROAD, wall, rail], insert=2.0,
                             col_wFlattenTop=flatten, **options)
            bed = "MAP" if mode == "PAINT" else "WATER"
            for (kind, x), top in tops.items():
                y = strips[kind] + (1.0 if kind == "ROADS" else 0.0)
                _near(_top(sunk, kind, x, y), top, (mode, flatten, kind, x), 0.25 if flatten else 0.08)
            for kind, y in strips.items():
                assert not _open_edges(sunk[kind]), (mode, kind)
                y += 1.0 if kind == "ROADS" else 0.0
                for x in (-5.8, -3, 0, 3, 5.8):
                    # Solid down into the sunk water: no gap along the shore.
                    spans = _spans(sunk, kind, x, y)
                    assert len(spans) == 1, (mode, kind, x, spans)
                    assert spans[0][0] <= _top(sunk, bed, x, y - 4) + 0.02, (mode, kind, x, spans)


def test_trail_stays_on_top_of_the_bridge():
    for mode in ("PAINT", "MULTI_EXTRUDER"):
        for name, options in (("round", {}), ("extruded", {"trailStyle": "EXTRUDED"}),
                              ("separate", {"singleColorMode": True})):
            flat = _generate(mode, [_RIVER, _ROAD], **options)
            tops = {x: _top(flat, "TRAIL", x, 0) for x in (-20, -4, 0, 4, 20)}
            sunk = _generate(mode, [_RIVER, _ROAD], insert=2.0, **options)
            for x, top in tops.items():
                _near(_top(sunk, "TRAIL", x, 0), top, (mode, name, x), 0.12)
            if name != "separate":
                # The road is solid below it.
                spans = _spans(sunk, "ROADS", 0, 0)
                assert spans and spans[-1][1] >= _spans(sunk, "TRAIL", 0, 0)[0][0] - 0.02, (mode, name, spans)
                assert not _open_edges(sunk["ROADS"]), (mode, name)


def test_trail_without_a_road_sinks_with_the_water():
    flat = _generate("PAINT", [_RIVER])
    before = _top(flat, "TRAIL", 0, 0)
    sunk = _generate("PAINT", [_RIVER], insert=2.0)
    _near(_top(sunk, "TRAIL", 0, 0), before - 2.0, "trail", 0.12)


def test_separate_lines_on_a_painted_map_keep_their_height():
    wall = ({"barrier": "city_wall"}, [(-45, 20), (45, 20)], False)
    options = {"lines": ("el_xCityWallActive",), "el_xWallMultiplier": 60.0, "ownWallMode": "SINGLECOLORMODE_REMESH"}
    flat = _generate("PAINT", [_RIVER, wall], **options)
    tops = [_top(flat, "CITYWALL", x, 20) for x in (-20, 0, 20)]
    sunk = _generate("PAINT", [_RIVER, wall], insert=2.0, **options)
    for x, top in zip((-20, 0, 20), tops):
        _near(_top(sunk, "CITYWALL", x, 20), top, ("wall", x))


def test_no_building_over_a_separate_roads_slot():
    road = ({"highway": "primary"}, [(-45, 20), (45, 20)], False)
    beside = ({"building": "yes"}, _rect(-20, 20.1, -15, 25), True)
    clear = ({"building": "yes"}, _rect(10, 30, 15, 35), True)
    whole = footprint_with_holes(_generate("SINGLECOLORMODE_REMESH", [road, clear])["ROADS"]).area
    parts = _generate("SINGLECOLORMODE_REMESH", [road, clear, beside])
    roads = footprint_with_holes(parts["ROADS"])
    houses = footprint_with_holes(parts["BUILDINGS"])
    tolerance = _tp3d().el_sCutTolerance
    assert 0.8 * whole < roads.area < whole - 0.5, (roads.area, whole)
    assert roads.distance(houses) > tolerance, (roads.distance(houses), tolerance)
    # The houses themselves stay whole; painted roads stay as they are.
    _near(houses.area, 5 * 4.9 + 25, "houses", 1.5)
    painted = _generate("PAINT", [road, clear, beside])
    _near(footprint_with_holes(painted["ROADS"]).area, whole, "painted road", 0.5)


def test_roads_lost_to_buildings_are_reported():
    road = ({"highway": "primary"}, [(-45, 20), (45, 20)], False)
    row = [({"building": "yes"}, _rect(x, 18, x + 5, 22), True) for x in range(-40, 40, 8)]
    WarningsOverlay._messages.clear()
    _generate("SINGLECOLORMODE_REMESH", [road, *row])
    assert any("too close to buildings" in m for m, _icon in WarningsOverlay._messages), WarningsOverlay._messages


def test_touching_buildings_and_roofs_are_closed():
    houses = []
    shapes = ("flat", "gabled", "hipped", "half-hipped", "gambrel", "pyramidal", "skillion", "dome", "onion",
              "mansard", "round")
    for i, shape in enumerate(shapes):
        x = -44 + i * 8
        tags = {"building": "yes", "roof:shape": shape, "height": "300"}
        # A row sharing walls, one touching at a corner, an L and a courtyard-like U.
        houses += [(tags, _rect(x, 20, x + 3, 24), True), (tags, _rect(x + 3, 20, x + 6, 24), True),
                   (tags, _rect(x + 6, 24, x + 8, 27), True),
                   (tags, [(x, 30), (x + 6, 30), (x + 6, 33), (x + 3, 33), (x + 3, 37), (x, 37)], True),
                   (tags, [(x, 40), (x + 6, 40), (x + 6, 45), (x + 4, 45), (x + 4, 42), (x + 2, 42),
                           (x + 2, 45), (x, 45)], True)]
    for mode in ("PAINT", "SINGLECOLORMODE_REMESH"):
        parts = _generate(mode, houses)
        assert not _open_edges(parts["BUILDINGS"]), (mode, _open_edges(parts["BUILDINGS"]))


for _name, _test in list(globals().items()):
    if _name.startswith("test_") and callable(_test):
        _run(_name, _test)

_TEMP_DIR.cleanup()
print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    raise SystemExit(1)
