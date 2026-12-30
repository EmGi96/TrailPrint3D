"""Tests for Keep outer edge (utils/keep_edge.py) and for trails crossing
separate road pieces (utils/trail_strips.py).

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_keep_edge.py
"""

import math
import os
import sys
import tempfile
import traceback

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from shapely.geometry import LineString, box  # noqa: E402

from TrailPrint3D.utils import geometry2d as g2d  # noqa: E402
from TrailPrint3D.utils import keep_edge, mesh_ops, trail_strips  # noqa: E402

_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception as e:  # noqa: BLE001 - keep the runner going
        print(f"  FAIL  {name} - {e}")
        traceback.print_exc()
        _failed += 1


def _edge(outline=None):
    return keep_edge.OuterEdge(outline or box(-20, -20, 20, 20))


def _clear_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)


def test_piece_and_slot_end_before_the_edge():
    edge = _edge()
    water = box(-25, -5, 25, 5)
    piece = edge.piece(water, 0.12, 0.4, "Water")
    assert math.isclose(piece.bounds[0], -20 + 1 + 0.12 + 0.002, abs_tol=1e-6), piece.bounds
    slot = edge.slot(piece.buffer(0.12))
    assert box(-19, -19, 19, 19).buffer(1e-9).contains(slot)
    assert not edge.lost
    inner = box(-5, -5, 5, 5)
    assert edge.piece(inner, 0.12, 0.4, "Forest") is inner  # untouched
    # An imported shape's hole has an edge, too.
    holed = _edge(box(-20, -20, 20, 20).difference(box(-3, -3, 3, 3)))
    piece = holed.piece(box(-10, -2, 10, 2), 0.1, 0.4, "Water")
    assert len(list(g2d.iter_polygons(piece))) == 2
    assert piece.distance(box(-3, -3, 3, 3)) > 1.1


def test_bits_at_the_edge_go():
    edge = _edge()
    # Only in the edge: nothing left, and it is named.
    assert edge.piece(box(-20, -5, -19.2, 5), 0.1, 0.4, "Beach / Sand") is None
    assert edge.lost == {"Beach / Sand"}
    # 0.2 mm left of an area along the edge: too thin.
    assert edge.piece(box(-20, -5, -18.7, 5), 0.1, 0.4, "Forest") is None
    # A bit under 2 mm² stays if the edge took next to nothing from it.
    small = box(-18.89, 0, -17.8, 1)
    assert edge.piece(small, 0.1, 0.4, "Forest").area > 0.95 * small.area
    assert edge.piece(box(-20, 0, -17.8, 1), 0.1, 0.4, "Forest") is None
    # A river that is narrow further in stays connected.
    river = LineString([(-20, 0), (0, 0)]).buffer(0.1).union(box(0, -3, 6, 3))
    kept = edge.piece(river, 0.1, keep_edge.strip_thin(0.2), "Water")
    assert kept.geom_type == "Polygon" and kept.bounds[0] < -18.5, kept.bounds


def _solid(name, polygon, low, high, **props):
    obj = mesh_ops.prism_object(name, polygon, low, high, (0.0, 0.0, 0.0))
    for key, value in props.items():
        obj[key] = value
    return obj


def test_clip_element():
    _clear_scene()
    obj = _solid("Water", box(-20, -5, 20, 5), 1.0, 5.0)
    edge = _edge()
    assert keep_edge.clip_element(obj, edge, 0.12, "Water")
    xs = [v.co.x for v in obj.data.vertices]
    assert math.isclose(max(xs), 20 - 1.122, abs_tol=1e-3), max(xs)
    assert math.isclose(min(xs), -20 + 1.122, abs_tol=1e-3), min(xs)
    assert mesh_ops.is_mesh_manifold(obj)
    gone = _solid("Beach", box(-20, -5, -19.5, 5), 1.0, 5.0)
    assert not keep_edge.clip_element(gone, edge, 0.12, "Beach")


def _strip(polygon, name="Map_SKILIFT_LINES", kind="SKILIFT", mode="SINGLECOLORMODE_REMESH"):
    return _solid(name, polygon, 0.0, 4.0, **{
        "Object type": "ROADS", "elementMode": mode, "LineKind": kind, "ExportGroup": 0})


def _round_trail(points):
    curve = bpy.data.curves.new("Trail", type="CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = 0.6
    curve.use_fill_caps = True
    spline = curve.splines.new("POLY")
    spline.points.add(len(points) - 1)
    for p, co in zip(spline.points, points):
        p.co = (*co, 1.0)
    obj = bpy.data.objects.new("Trail", curve)
    bpy.context.collection.objects.link(obj)
    obj["tp3d_trail_index"] = 1
    return obj


def _map():
    obj = _solid("Map", box(-20, -20, 20, 20), 0.0, 3.6)
    obj["Object type"] = "MAP"
    return obj


def test_trail_is_cut_at_a_separate_strip():
    tp3d = bpy.context.scene.tp3d
    tp3d.pathThickness = 1.2
    tp3d.el_sCutTolerance = 0.2
    for extruded in (False, True):
        _clear_scene()
        map_obj = _map()
        strip = _strip(box(-1, -20, 1, 20))
        standing = _strip(box(8, -20, 9, 20), "Map_RAILWAY_LINES", "RAILWAY", "PAINT")
        if extruded:
            trail = _solid("Trail", box(-15, -0.6, 15, 0.6), 3.5, 4.6)
        else:
            trail = _round_trail([(-15, 0, 3.6), (0, 0.1, 4.0), (15, 0, 3.6)])
        bits = trail_strips.cut_trail_at_strips(map_obj, trail)
        assert [b.get(trail_strips.PART_OF_KEY) for b in bits] == [strip.name], bits
        bit = bits[0]
        xs = [(bit.matrix_world @ v.co).x for v in bit.data.vertices]
        assert math.isclose(min(xs), -1, abs_tol=0.01) and math.isclose(max(xs), 1, abs_tol=0.01), (min(xs), max(xs))
        assert bit["Object type"] == "TRAIL" and bit["ExportGroup"] == 0
        left = g2d.footprint_with_holes(trail)
        parts = sorted(p.bounds for p in g2d.iter_polygons(left))
        assert len(parts) == 2, parts
        assert math.isclose(parts[0][2], -1.2, abs_tol=0.01) and math.isclose(parts[1][0], 1.2, abs_tol=0.01), parts
        assert not left.intersects(box(-1.19, -20, 1.19, 20))
        assert standing.name in bpy.data.objects


def test_trail_beside_strips_is_left_alone():
    _clear_scene()
    map_obj = _map()
    _strip(box(10, -20, 11, 20))
    trail = _round_trail([(-15, 0, 3.6), (0, 0, 3.6)])
    assert trail_strips.cut_trail_at_strips(map_obj, trail) == []
    assert trail.type == "CURVE"


def test_parts_of_a_piece_export_with_it():
    """The strip and the bit of trail on it are one 3MF object."""
    from unittest.mock import patch

    from TrailPrint3D import export

    _clear_scene()
    map_obj = _map()
    map_obj["ExportGroup"] = 1
    strip = _strip(box(-1, -20, 1, 20))
    other = _strip(box(5, -20, 6, 20), "Map_ROADS", "")
    bit = _solid("Bit", box(-1, -0.6, 1, 0.6), 3.5, 4.6, **{
        "Object type": "TRAIL", "ExportGroup": 0, trail_strips.PART_OF_KEY: strip.name})
    seen = {}

    class Api:
        @staticmethod
        def export_3mf(**kwargs):
            for root in kwargs["objects"]:
                seen[root.name.split(".")[0]] = sorted(c.name.split(".")[0] for c in root.children)
            raise RuntimeError("stop here")

    bpy.ops.object.select_all(action="DESELECT")
    for obj in (map_obj, strip, other, bit):
        obj.select_set(True)
    bpy.context.view_layer.objects.active = map_obj
    with tempfile.TemporaryDirectory() as folder:
        bpy.context.scene.tp3d.export_path = folder + os.sep
        bpy.context.scene.tp3d.keep_positions = False
        with patch.object(export, "get_threemf_api", return_value=Api), \
                patch.object(export, "has_threemf_capability", return_value=False):
            try:
                export.export_selected_to_3mf()
            except RuntimeError:
                pass
    assert seen.get(strip.name) == sorted(["Bit", strip.name]), seen
    assert seen.get("Map_ROADS") == [] and seen.get("Map") == [], seen


for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        _run(_name, _fn)
print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    raise SystemExit(1)
