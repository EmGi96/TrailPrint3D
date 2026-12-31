"""Text and SVG on top of a map (TrailPrint3D/utils/placement.py): paint on
whatever is on top, and Cut in / Single Extruder / Multi Extruder into the map
and the parts set into it.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_placement.py
"""

import math
import os
import sys
import traceback

import bmesh
import bpy
from mathutils import Vector

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from shapely.geometry import Point, box  # noqa: E402

from TrailPrint3D.utils import placement  # noqa: E402
from TrailPrint3D.utils.mesh_ops import boolean_operation, is_mesh_manifold, prism_object  # noqa: E402
from TrailPrint3D.utils.trail_strips import PART_OF_KEY  # noqa: E402

_passed = 0
_failed = 0
# Maps sit far from the world origin.
_AT = Vector((6000.0, -4000.0, 0.0))


def _run(name, fn):
    global _passed, _failed
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    tp3d = bpy.context.scene.tp3d
    tp3d.toleranceElements, tp3d.elementShellThickness = 0.2, 0.8
    tp3d.el_sCutTolerance = tp3d.tolerance = 0.2
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _material(name):
    return bpy.data.materials.get(name) or bpy.data.materials.new(name)


def _ground(x, y, hill=0.0):
    return 5.0 + hill * math.sin(x / 9.0) * math.cos(y / 7.0)


def _map(hill=0.0, size=60.0):
    """A closed block with a fine top at _ground, its bottom at z = 0."""
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=60, y_segments=60, size=size / 2)
    for v in bm.verts:
        v.co.z = _ground(v.co.x, v.co.y, hill)
    ret = bmesh.ops.extrude_face_region(bm, geom=list(bm.faces))
    for v in [e for e in ret["geom"] if isinstance(e, bmesh.types.BMVert)]:
        v.co.z = 0.0
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    mesh = bpy.data.meshes.new("Map")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(_material("BASE"))
    obj = bpy.data.objects.new("Map", mesh)
    bpy.context.collection.objects.link(obj)
    obj.location = _AT
    obj["Object type"], obj["Addon"], obj["ExportGroup"], obj["objSize"] = "MAP", "TrailPrint3D", 1, size
    bpy.context.view_layer.update()
    return obj


def _block(area, low, high):
    from shapely.affinity import translate

    return prism_object("Block", translate(area, _AT.x, _AT.y), low, high, _AT)


def _part(map_obj, area, bottom, kind, group, gap=0.0, name=None, material=None, top=20.0):
    """A part set into the map: its ground inside *area*, from *bottom* up."""
    part = map_obj.copy()
    part.data = map_obj.data.copy()
    bpy.context.collection.objects.link(part)
    block = _block(area, bottom, top)
    boolean_operation(part, block, "INTERSECT")
    hole = _block(area.buffer(gap, join_style="mitre") if gap else area, bottom, top + 10)
    boolean_operation(map_obj, hole, "DIFFERENCE")
    for obj in (block, hole):
        bpy.data.objects.remove(obj, do_unlink=True)
    part.name = name or kind.title()
    part["Object type"], part["ExportGroup"] = kind, group
    part.data.materials.clear()
    part.data.materials.append(_material(material or kind))
    return part


def _standing(area, low, high, kind="ROADS", group=1):
    obj = _block(area, low, high)
    obj.name = kind.title()
    obj["Object type"], obj["Addon"], obj["ExportGroup"] = kind, "TrailPrint3D", group
    obj.data.materials.append(_material(kind))
    return obj


def _shape(area):
    """A flat mesh at *area* above the map, like a converted text."""
    obj = _block(area, 29.0, 30.0)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.normal.z < 0.5], context="FACES")
    bm.to_mesh(obj.data)
    bm.free()
    obj.name = "Text"
    obj["type"] = "OTHER"
    return obj


def _place(map_obj, area, operation, color=None):
    return placement.place_on_top(bpy.context, map_obj, _shape(area), operation, "The text", color)


def _volume(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    volume = bm.calc_volume()
    bm.free()
    return volume


def _top(obj, x, y):
    """(height, material name) of *obj* seen from above, or None."""
    hit, at, _n, face = obj.ray_cast(Vector((x, y, 90.0)), Vector((0, 0, -1)))
    if not hit:
        return None
    slots = obj.data.materials
    name = slots[obj.data.polygons[face].material_index].name if len(slots) else ""
    return at.z, name


def _texts():
    return [o for o in bpy.context.scene.objects if o.get("type") == "OTHER"]


def _closed(*objs):
    for obj in objs:
        assert is_mesh_manifold(obj), f"{obj.name} is not closed"


def _no_leftovers(names):
    left = {o.name for o in bpy.data.objects} - set(names)
    assert not left, left
    assert not [m.name for m in bpy.data.materials if m.name.startswith("TP3D_")]


def test_paint_colors_the_topmost():
    m = _map(hill=1.0)
    ocean = _part(m, box(-20, -20, 0, 20), 2.0, "WATER", 0, gap=0.2)
    road = _standing(box(-25, -2, 25, 2), 3.0, 8.0)
    volumes = [_volume(o) for o in (m, ocean, road)]
    assert _place(m, box(-10, -10, 10, 10), "paint", (1.0, 0.0, 0.0)) is None
    red = "PAINT_FF0000"
    assert _top(ocean, -5, 6)[1] == red and _top(ocean, -15, 6)[1] == "WATER"
    assert _top(road, 5, 0)[1] == red and _top(road, 15, 0)[1] == "ROADS"
    assert _top(m, 5, 6)[1] == red and _top(m, 15, 6)[1] == "BASE"
    # Crisp edges, the map under the road and the gap's floor stay as they are.
    assert _top(m, 9.99, 6)[1] == red and _top(m, 10.01, 6)[1] == "BASE"
    assert _top(m, 5, 0)[1] == "BASE", _top(m, 5, 0)
    assert _top(m, 0.1, 6) [1] == "BASE", _top(m, 0.1, 6)
    _closed(m, ocean, road)
    for obj, before in zip((m, ocean, road), volumes):
        assert abs(_volume(obj) - before) < 0.05, (obj.name, before, _volume(obj))
        down = [p for p in obj.data.polygons if p.normal.z < 0.01]
        assert all(obj.data.materials[p.material_index].name != red for p in down), obj.name
    _no_leftovers([m.name, ocean.name, road.name])


def test_paint_where_surfaces_cross():
    """A part that dips under the ground is only colored where it is on top."""
    m = _map(hill=2.0)
    block = _standing(box(-20, -20, 20, 20), 1.0, 5.0, "TREES")
    assert _place(m, box(-15, -15, 15, 15), "paint", (0.0, 0.0, 1.0)) is None
    blue = "PAINT_0000FF"
    for x in range(-14, 15, 3):
        for y in range(-14, 15, 3):
            ground, tree = _top(m, x + 0.3, y + 0.4), _top(block, x + 0.3, y + 0.4)
            if abs(ground[0] - tree[0]) < 0.1:
                continue
            upper, under = (ground, tree) if ground[0] > tree[0] else (tree, ground)
            assert upper[1] == blue and under[1] != blue, (x, y, ground, tree)
    _closed(m, block)


def test_multi_extruder_is_a_layer_beside_what_stands():
    m = _map(hill=1.0)
    forest = _part(m, box(-20, -20, 0, 20), 3.0, "FOREST", 1)
    road = _standing(box(-25, -2, 25, 2), 3.0, 8.0)
    before = _volume(m) + _volume(forest)
    road_before = _volume(road)
    assert _place(m, box(-10, -10, 10, 10), "multiExtruder") is None
    (text,) = _texts()
    assert text["ExportGroup"] == 1 and PART_OF_KEY not in text and text["PARENT"] == m
    _closed(m, forest, text, road)
    assert abs(_volume(road) - road_before) < 1e-3
    # Nothing lost, nothing double.
    assert abs(_volume(m) + _volume(forest) + _volume(text) - before) < 0.5
    for x, y in ((-6, 6), (6, 6), (6, -7), (-7, -5)):
        z = _ground(x, y, 1.0)
        assert abs(_top(text, x, y)[0] - z) < 0.05, (x, y)
        under = forest if x < 0 else m
        assert abs(_top(under, x, y)[0] - (z - 0.8)) < 0.05, (x, y, _top(under, x, y), z)
    assert _top(text, 6, 0) is None and _top(text, 6, 2.01) is None and _top(text, 6, 2.05)
    _no_leftovers([m.name, forest.name, road.name, text.name])


def test_multi_extruder_on_a_separate_piece_belongs_to_it():
    m = _map(hill=1.0)
    forest = _part(m, box(-20, -20, 0, 20), 1.0, "FOREST", 0, gap=0.2)
    assert _place(m, box(-10, -6, 10, 6), "multiExtruder") is None
    texts = _texts()
    assert len(texts) == 2, texts
    on_piece = next(t for t in texts if t.get(PART_OF_KEY))
    on_map = next(t for t in texts if t is not on_piece)
    assert on_piece[PART_OF_KEY] == forest.name and on_piece["ExportGroup"] == 0
    assert on_map["ExportGroup"] == 1
    assert _top(on_piece, -5, 0) and _top(on_piece, 5, 0) is None
    assert _top(on_map, 5, 0) and _top(on_map, -5, 0) is None
    _closed(m, forest, *texts)
    # A text on that text goes with the piece as well.
    assert _place(m, box(-8, -3, -4, 3), "multiExtruder") is None
    third = next(t for t in _texts() if t not in texts)
    assert third[PART_OF_KEY] == forest.name and third["ExportGroup"] == 0
    # Lifted with it in the exploded view.
    from unittest.mock import patch

    from TrailPrint3D import post_process

    session = post_process.PostProcessSession([m.name])
    with patch.object(post_process, "write_scene_glb", side_effect=lambda _path, parts, _d: parts):
        extras = {obj.name: extra for obj, extra in session.write_glb(bpy.context, "x.glb")}
    assert extras[on_piece.name]["printsWith"] == extras[third.name]["printsWith"] == forest.name
    assert extras[forest.name]["printsWith"] is None and extras[on_map.name]["printsWith"] is None
    _closed(m, forest, *_texts())


def test_multi_extruder_reaches_the_edge():
    m = _map(hill=0.5)
    before = _volume(m)
    assert _place(m, box(20, -5, 40, 5), "multiExtruder") is None
    (text,) = _texts()
    _closed(m, text)
    assert abs(max(v.co.x for v in text.data.vertices) - 30.0) < 1e-3
    assert abs(_volume(m) + _volume(text) - before) < 0.1
    # No film of the map left at its side.
    hit, at, _n, _f = m.ray_cast(Vector((40, 0, 4.9)), Vector((-1, 0, 0)))
    assert hit and abs(at.x - 20.0) < 0.05, at


def test_single_extruder_goes_through_everything():
    m = _map(hill=1.0)
    forest = _part(m, box(-20, -20, 0, 20), 2.0, "FOREST", 0, gap=0.2)
    road = _standing(box(-25, -2, 25, 2), 3.0, 8.0)
    assert _place(m, box(-10, -10, 10, 10), "singleColorMode_remesh") is None
    (text,) = _texts()
    assert text["ExportGroup"] == 0 and text["PARENT"] == m
    _closed(m, forest, text, road)
    zs = [v.co.z for v in text.data.vertices]
    lowest = min(_ground(x / 4, y / 4, 1.0) for x in range(-40, 41) for y in range(-40, 41) if abs(y / 4) > 2)
    assert abs(min(zs) - (lowest - 1.0)) < 0.1, (min(zs), lowest)
    for x, y in ((-6, 6), (6, 6)):
        assert abs(_top(text, x, y)[0] - _ground(x, y, 1.0)) < 0.05
        assert abs(_top(m if x > 0 else forest, x, y)[0] - min(zs)) < 0.02
    # Over the gap around the forest it is as high as the forest beside it.
    assert abs(_top(text, 0.1, 6)[0] - _ground(0, 6, 1.0)) < 0.2, _top(text, 0.1, 6)
    # The gap around the part; the road keeps its distance.
    assert abs(_top(m, 10.1, 6)[0] - min(zs)) < 0.02 and _top(m, 10.3, 6)[0] > min(zs) + 0.5
    assert _top(text, 6, 2.2) is None and _top(text, 6, 2.25)
    _no_leftovers([m.name, forest.name, road.name, text.name])


def test_the_outer_mm_stays_whole():
    for operation, gap in (("singleColorMode_remesh", 0.2), ("negative", 0.0)):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        m = _map()
        assert _place(m, box(20, -5, 40, 5), operation) is None
        _closed(m)
        assert _top(m, 29.1, 0)[0] > 4.99 and _top(m, 28.9, 0)[0] < 4.1, operation
        if gap:
            (text,) = _texts()
            assert abs(max(v.co.x for v in text.data.vertices) - (29 - gap - 0.002)) < 2e-3
        error = _place(m, box(29.2, 10, 40, 15), operation)
        assert error == "The text is too close to the map's edge.", error
        error = _place(m, box(50, 10, 60, 15), operation)
        assert error == "The text is outside the map.", error


def test_magnet_holes_stay_closed():
    def with_hole(depth):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        m = _map()
        hole = _block(Point(0, 0).buffer(3), -1.0, depth)
        boolean_operation(m, hole, "DIFFERENCE")
        bpy.data.objects.remove(hole, do_unlink=True)
        return m

    m = with_hole(3.8)
    assert _place(m, box(-10, -10, 10, 10), "singleColorMode_remesh") is None
    (text,) = _texts()
    assert abs(min(v.co.z for v in text.data.vertices) - 4.2) < 0.01
    _closed(m, text)

    m = with_hole(4.4)
    before = len(m.data.vertices)
    error = _place(m, box(-10, -10, 10, 10), "singleColorMode_remesh")
    assert error and "magnet hole" in error, error
    assert len(m.data.vertices) == before and not _texts()

    m = with_hole(3.8)
    assert _place(m, box(-10, -10, 10, 10), "negative") is None
    _closed(m)
    # 1 mm deep, only above the hole less.
    assert abs(_top(m, 8, 8)[0] - 4.0) < 0.01 and abs(_top(m, 0, 0)[0] - 4.2) < 0.01
    # Away from the hole nothing changes.
    m = with_hole(3.8)
    assert _place(m, box(10, 10, 20, 20), "singleColorMode_remesh") is None
    assert abs(min(v.co.z for v in _texts()[0].data.vertices) - 4.0) < 0.01


def test_cut_in_goes_into_what_is_on_top():
    m = _map(hill=0.5)
    layer = _part(m, box(-20, -20, 0, 20), 4.0, "FOREST", 1)
    piece = _part(m, box(5, -20, 20, 20), 1.0, "WATER", 0, gap=0.2)
    road = _standing(box(-25, -2, 25, 2), 3.0, 8.0)
    assert _place(m, box(-10, -10, 15, 10), "negative") is None
    assert not _texts()
    _closed(m, layer, piece, road)
    for obj, x in ((m, 2.5), (piece, 10)):
        z = _ground(x, 6, 0.5)
        assert abs(_top(obj, x, 6)[0] - (z - 1.0)) < 0.05, (obj.name, _top(obj, x, 6), z)
    # The layer is about 1 mm thick: cut through where the text is.
    ground = max(t[0] for t in (_top(m, -6, 6), _top(layer, -6, 6)) if t)
    assert ground < _ground(-6, 6, 0.5) - 0.8, ground
    _no_leftovers([m.name, layer.name, piece.name, road.name])


def test_only_on_standing_parts():
    m = _map()
    road = _standing(box(-25, -5, 25, 5), 3.0, 8.0)
    for operation in ("negative", "multiExtruder", "singleColorMode_remesh"):
        error = _place(m, box(-3, -3, 3, 3), operation)
        assert error and "stay whole" in error, (operation, error)
    assert not _texts() and road.name in bpy.data.objects


def test_plates_are_left_to_the_old_way():
    m = _map()
    m["Object type"] = "PLATE"
    shape = _shape(box(-3, -3, 3, 3))
    assert placement.place_on_top(bpy.context, m, shape, "negative", "The text") is NotImplemented
    assert shape.name in bpy.data.objects


def main():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            _run(name, fn)
    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)


main()
