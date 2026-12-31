"""Minimum part width and the ski pieces on whole maps, offline, with the maps
of test_own_modes.py. The shapes by themselves: test_part_width.py.

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_part_width_maps.py
"""

import os
import sys

import bmesh  # type: ignore
import bpy  # type: ignore
from mathutils import Vector  # type: ignore
from mathutils.bvhtree import BVHTree  # type: ignore
from shapely.geometry import box

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_own_modes as own
from test_own_modes import _area, _generate, _open_edges, _rect, _tp3d, _volume

from TrailPrint3D.progress import WarningsOverlay
from TrailPrint3D.utils import part_width, ui_state
from TrailPrint3D.utils.own_modes import MULTI, PAINT, SINGLE
from TrailPrint3D.utils.trail_strips import PART_OF_KEY


def _slope(y, difficulty="easy", x0=-40, x1=40):
    return ({"piste:type": "downhill", "piste:difficulty": difficulty}, [(x0, y), (x1, y)], False)


def _slope_area(x0, y0, x1, y1):
    return ({"piste:type": "downhill", "area": "yes"}, _rect(x0, y0, x1, y1), True)


def _wood(*rect):
    return ({"natural": "wood"}, _rect(*rect), True)


def _thin(region, width):
    """What of *region* a circle of *width* does not reach."""
    half = width / 2 - 0.03
    return region.difference(region.buffer(-half).buffer(half + 0.02))


def _solid(parts, kind):
    assert not _open_edges(parts[kind]), (kind, _open_edges(parts[kind]))
    assert _volume(parts[kind]) > 0, kind


def _floor(obj):
    return min((obj.matrix_world @ v.co).z for v in obj.data.vertices)


def _hits(parts, kind, x, y):
    """Heights where a line straight down at (x, y) mm goes in and out."""
    center = parts["MAP"].matrix_world.translation
    bm = bmesh.new()
    bm.from_mesh(parts[kind].data)
    bm.transform(parts[kind].matrix_world)
    tree = BVHTree.FromBMesh(bm)
    bm.free()
    at, found = Vector((center.x + x, center.y + y, 1000.0)), []
    while True:
        hit, _normal, _index, _distance = tree.ray_cast(at, Vector((0, 0, -1)))
        if hit is None:
            return found
        found.append(hit.z)
        at = hit - Vector((0, 0, 1e-4))


# ---------------------------------------------------------------------------
# Minimum part width
# ---------------------------------------------------------------------------


def test_thin_arms_become_part_of_the_map():
    features = [_wood(-40, 5, -10, 40), _wood(-10.5, 20, 30, 20.6)]
    off = _generate(SINGLE, features, el_minPartWidth=0)
    assert _thin(_area(off, "FOREST"), 1.2).area > 10
    on = _generate(SINGLE, features, el_minPartWidth=1.2)
    for kind in ("FOREST", "MAP"):
        _solid(on, kind)
    forest = _area(on, "FOREST")
    assert _thin(forest, 1.2).area < 0.3, _thin(forest, 1.2).area
    own._near(forest.area, 30 * 35, "the wood itself", 12)


def test_narrow_gaps_are_filled():
    features = [_wood(-40, 5, -10, 40), _wood(-9.5, 5, 20, 40)]
    assert len(_area(_generate(SINGLE, features, el_minPartWidth=0), "FOREST").geoms) == 2
    on = _generate(SINGLE, features, el_minPartWidth=1.2)
    assert _area(on, "FOREST").geom_type == "Polygon"
    _solid(on, "FOREST")


def test_elements_keep_their_gap_and_priority():
    parts = _generate(SINGLE, [own._RIVER, own._FOREST, own._ROAD, own._CITY], el_minPartWidth=1.2)
    kinds = ["WATER", "FOREST", "CITY"]  # the road sits in a slot of them
    for i, a in enumerate(kinds):
        _solid(parts, a)
        for b in kinds[i + 1:]:
            distance = _area(parts, a).distance(_area(parts, b))
            assert distance > 0.09, (a, b, distance)
    assert _thin(_area(parts, "CITY"), 1.2).area < 0.5
    assert not parts["MAP"]["mixedModes"]


def test_narrow_river_is_widened():
    river = ({"natural": "water", "water": "river"}, _rect(-30, 25, 30, 25.7), True)
    parts = _generate(SINGLE, [river, own._FOREST], el_minPartWidth=1.2)
    _solid(parts, "WATER")
    water = _area(parts, "WATER")
    assert water.geom_type == "Polygon" and _thin(water, 1.0).area < 0.5, _thin(water, 1.0).area


def test_painted_and_layered_elements_stay():
    features = [own._RIVER, own._FOREST, own._CITY]
    parts = _generate(SINGLE, features, el_minPartWidth=1.2, ownForestMode=MULTI, ownCityMode=PAINT)
    own._check_pieces(parts, ["WATER"], ["FOREST"])
    assert own._painted(parts, "CITY").area > 3000
    # It is for separate pieces only.
    painted = _generate(PAINT, [_wood(-10, 20, 30, 20.6)], el_minPartWidth=1.2)
    assert own._painted(painted, "FOREST").area > 15


def test_an_element_that_is_only_thin_is_named():
    parts = _generate(SINGLE, [_wood(-30, 20, 30, 20.4), own._CITY], el_minPartWidth=2.0)
    assert "FOREST" not in parts and "CITY" in parts
    texts = [m for m, _icon in WarningsOverlay._messages]
    assert any("Minimum part width left out: Forest." in m for m in texts), texts


def test_kept_edge_stays_wide():
    parts = _generate(SINGLE, [own._RIVER, own._CITY], el_minPartWidth=1.2, el_keepEdge=True)
    inner = box(-49, -49, 49, 49).buffer(0.02)
    for kind in ("WATER", "CITY"):
        _solid(parts, kind)
        assert inner.covers(_area(parts, kind)), kind
    _solid(parts, "MAP")


# ---------------------------------------------------------------------------
# Where a separate trail crosses
# ---------------------------------------------------------------------------


def test_separate_trail_goes_through_or_leaves_a_solid_floor():
    """No paper-thin film stays below the trail's slot."""
    for thickness, through in ((5.0, True), (2.0, True), (1.0, False)):
        parts = _generate(SINGLE, [own._FOREST, own._CITY], singleColorMode=True, el_minPartWidth=0,
                          minThickness=thickness)
        for kind in ("CITY", "FOREST", "TRAIL"):
            _solid(parts, kind)
        hits = _hits(parts, "CITY", 2, 0)
        assert not hits if through else hits[0] - hits[-1] > 0.19, (thickness, hits)
        assert _hits(parts, "CITY", 2, 5), thickness


# ---------------------------------------------------------------------------
# Ski
# ---------------------------------------------------------------------------

_SKI = {"el_minPartWidth": 1.2}


def _ski_lines(parts):
    from shapely.ops import unary_union

    return unary_union([_area(parts, k) for k in parts if k.startswith("SKI") and ":" not in k])


def test_tiny_gaps_between_slopes():
    slopes = [_slope(20), _slope(21.4)]
    middle = box(-30, 20.35, 30, 21.05)
    filled = _generate(SINGLE, slopes, **_SKI)
    assert _ski_lines(filled).buffer(0.01).covers(middle)
    kept = _generate(SINGLE, slopes, el_xSkiGaps=False, **_SKI)
    assert _ski_lines(kept).intersection(middle).area < middle.area / 2


def _ski_union(**settings):
    return _generate(
        SINGLE,
        [_slope(20), _slope(20.5, "advanced", 0, 40), own._LIFT, _slope_area(-20, 20.5, 0, 35), own._FOREST,
         ({"landuse": "winter_sports"}, _rect(-35, 10, 35, 40), True)],
        el_xSkiUnion=True, el_xSkiAreaActive=True, **_SKI, **settings,
    )


def _check_union(parts):
    ski = {k.split(":")[0]: o for k, o in parts.items() if k.startswith("SKI")}
    assert {"SKISLOPE", "SKILIFT"} <= set(ski) and len(ski) >= 4, list(parts)
    firsts = [o for o in ski.values() if PART_OF_KEY not in o]
    assert len(firsts) == 1
    assert {o[PART_OF_KEY] for o in ski.values() if o is not firsts[0]} == {firsts[0].name}
    for kind, obj in ski.items():
        assert not _open_edges(obj), (kind, _open_edges(obj))
        assert obj.data.materials, kind
    assert not _open_edges(parts["MAP"])
    floors = [_floor(o) for o in ski.values()]
    assert max(floors) - min(floors) < 0.02, floors
    areas = {k: _area({"MAP": parts["MAP"], k: o}, k) for k, o in ski.items()}
    for a in areas:
        for b in areas:
            if a < b:
                assert areas[a].intersection(areas[b], grid_size=1e-3).area < 0.2, (a, b)
    # They touch: only the map keeps a gap.
    slope = areas.pop("SKISLOPE")
    assert min(slope.distance(o) for o in areas.values()) < 0.01


def test_ski_parts_in_one_object():
    _check_union(_ski_union())


def test_ski_parts_in_one_object_without_part_width():
    parts = _generate(
        SINGLE,
        [_slope(20), own._LIFT, _slope_area(-20, 20.5, 0, 35),
         ({"landuse": "winter_sports"}, _rect(-35, 10, 35, 40), True)],
        el_xSkiUnion=True, el_xSkiAreaActive=True, el_minPartWidth=0,
    )
    _check_union(parts)


# ---------------------------------------------------------------------------
# Settings from before it
# ---------------------------------------------------------------------------


def test_old_settings_keep_it_off():
    tp3d = _tp3d()
    tp3d.el_minPartWidth, tp3d.el_xSkiUnion, tp3d.el_xSkiGaps = 0.8, True, False
    saved = ui_state.build_generator_settings_snapshot(tp3d)
    tp3d.el_minPartWidth, tp3d.el_xSkiUnion, tp3d.el_xSkiGaps = 1.2, False, True
    ui_state.apply_generator_settings_snapshot(tp3d, saved)
    own._near(tp3d.el_minPartWidth, 0.8, "saved")
    assert tp3d.el_xSkiUnion and not tp3d.el_xSkiGaps
    assert next(group for group in saved.values() if "elMinPartWidth" in group).pop("elMinPartWidth")
    ui_state.apply_generator_settings_snapshot(tp3d, saved)
    assert tp3d.el_minPartWidth == 0


def test_scene_from_before():
    old, new = bpy.data.scenes.new("old"), bpy.data.scenes.new("new")
    untouched = bpy.data.scenes.new("untouched")
    old.tp3d.objSize = 123
    part_width.upgrade_scene(old.tp3d, saved=True)
    assert old.tp3d.el_minPartWidth == 0
    part_width.upgrade_scene(new.tp3d, saved=False)
    own._near(new.tp3d.el_minPartWidth, 1.2, "new")
    part_width.keep_scene_value(new.tp3d)
    part_width.upgrade_scene(new.tp3d, saved=True)
    own._near(new.tp3d.el_minPartWidth, 1.2, "saved with it")
    part_width.upgrade_scene(untouched.tp3d, saved=True)
    own._near(untouched.tp3d.el_minPartWidth, 1.2, "saved without the add-on")
    for scene in (old, new, untouched):
        bpy.data.scenes.remove(scene)


_only = os.environ.get("TP3D_TESTS", "")
for _name, _test in list(globals().items()):
    if _name.startswith("test_") and callable(_test) and _only in _name:
        own._run(_name, _test)

own._TEMP_DIR.cleanup()
print(f"\n{own._passed} passed, {own._failed} failed")
if own._failed:
    raise SystemExit(1)
