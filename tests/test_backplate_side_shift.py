"""Tests for the Backplate Generator's Shift Sides: single plate sides moved
in or out (backplate.sideShifts), with dovetails and text following.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_backplate_side_shift.py
  or as part of tests/run_all_tests.py.
"""

import math
import os
import sys
import traceback

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D.utils.accessories import backplate, medal_holder  # noqa: E402

_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception as e:  # noqa: BLE001 - keep the runner going
        print(f"  FAIL  {name} - exception occurred: {e}")
        traceback.print_exc()
        _failed += 1


def _assert_all_passed():
    print(f"\n{'='*60}")
    print(f"  {_passed} passed, {_failed} failed")
    print(f"{'='*60}\n")
    if _failed:
        raise SystemExit(1)


def _params(**raw):
    return backplate.sanitize_params(raw, bpy.context.scene.tp3d.textFont)


def _side_distance(outline, angle):
    """How far *outline* reaches from the centre in direction *angle*."""
    return max(x * math.cos(angle) + y * math.sin(angle) for x, y in outline.exterior.coords)


def _remove(objs):
    for obj in objs:
        if obj is not None:
            backplate.remove_object(obj)


def test_every_side_of_every_shape_can_be_shifted():
    # 100 mm map, 20 % border: 10 mm border.
    for shape in ("SQUARE", "HEXAGON", "OCTAGON"):
        n = len(medal_holder._dovetail_angles(shape))
        base = _params(shape=shape)
        angles = medal_holder._dovetail_angles(shape)
        plain = [_side_distance(backplate.plate_outline(base), a) for a in angles]
        for side in range(n):
            shifts = [0.0] * n
            shifts[side] = -4.0
            p = _params(shape=shape, sideShifts=shifts)
            outline = backplate.shifted_outline(p)
            for i, a in enumerate(angles):
                want = plain[i] + (-4.0 if i == side else 0.0)
                got = _side_distance(outline, a)
                assert abs(got - want) < 0.01, (shape, side, i, got, want)
            assert len(outline.exterior.coords) - 1 == n, (shape, list(outline.exterior.coords))


def test_outward_shift_and_plate_size():
    p = _params(shape="SQUARE", sideShifts=[5.0, 0, 0, 0])
    minx, miny, maxx, maxy = backplate.shifted_outline(p).bounds
    assert abs(maxx - 65.0) < 0.01 and abs(minx + 60.0) < 0.01 and abs(maxy - 60.0) < 0.01, (minx, maxx, maxy)
    assert abs(backplate.preview_info(p)["plateSize"] - 125.0) < 0.01


def test_shift_range_and_circle():
    lo, hi = backplate.shift_range(_params(shape="SQUARE"))
    # 10 mm border, 0.2 mm tolerance: 0.4 mm of pocket wall stays.
    assert abs(lo + 9.4) < 1e-6 and hi > 10, (lo, hi)
    # Whole millimetres, within the range: -9.4 mm allowed -> -9.
    p = _params(shape="SQUARE", sideShifts=[-50, 99999, "x", 2.6])
    assert p["sideShifts"][0] == math.ceil(lo) and p["sideShifts"][1] == math.floor(hi), p["sideShifts"]
    assert p["sideShifts"][2:] == [0.0, 3.0], p["sideShifts"]
    assert _params(shape="SQUARE", sideShifts=[0, 0, 0, 0])["sideShifts"] == []
    assert _params(shape="CIRCLE", sideShifts=[3] * 8)["sideShifts"] == []
    assert backplate.side_spots(_params(shape="CIRCLE")) == []


def test_dovetail_moves_with_its_side():
    plain = _params(shape="HEXAGON", dovetails=[1])
    shifted = _params(shape="HEXAGON", dovetails=[1], sideShifts=[0, -3, 0, 0, 0, 0])
    a = backplate.preview_info(plain)["dovetailSpots"][1]
    b = backplate.preview_info(shifted)["dovetailSpots"][1]
    assert abs(math.hypot(a["x"], a["y"]) - math.hypot(b["x"], b["y"]) - 3.0) < 0.01, (a, b)
    # The cutter too: its outer tip sits 3 mm further in.
    va, _ = medal_holder._dovetail_cutter_geometry(backplate._dovetail_params(plain))
    vb, _ = medal_holder._dovetail_cutter_geometry(backplate._dovetail_params(shifted))
    ang = medal_holder._dovetail_angles("HEXAGON")[1]
    reach = [max(x * math.cos(ang) + y * math.sin(ang) for x, y, _z in v) for v in (va, vb)]
    assert abs(reach[0] - reach[1] - 3.0) < 0.01, reach


def test_text_left_out_where_a_side_moved_in():
    texts = {f: {"text": "T"} for f in backplate.TEXT_FIELDS}
    plain = backplate.text_spots(_params(shape="SQUARE", textLayout="OUTER_EDGE", texts=texts))
    # The side facing +X (angle 0) pulled in to the map almost.
    p = _params(shape="SQUARE", textLayout="OUTER_EDGE", texts=texts, sideShifts=[-9, 0, 0, 0])
    spots = backplate.text_spots(p)
    gone = {s["field"] for s in plain} - {s["field"] for s in spots}
    assert gone, "a text spot on the moved-in side should be gone"
    for s in plain:
        if s["field"] in gone:
            assert s["x"] > 0, s  # only ones on the +X side
    # Front Face text sits on the wall: any shift of its side drops it.
    ff_plain = backplate.text_spots(_params(shape="SQUARE", textLayout="FRONT_FACE", texts=texts))
    ff = backplate.text_spots(_params(shape="SQUARE", textLayout="FRONT_FACE", texts=texts,
                                      sideShifts=[2.0, 0, 0, 0]))
    assert len(ff) < len(ff_plain), (len(ff), len(ff_plain))


def test_build_with_shifted_sides():
    texts = {f: {"text": "T"} for f in backplate.TEXT_FIELDS}
    p = _params(shape="HEXAGON", textLayout="OUTER_EDGE", texts=texts, dovetails=[0],
                sideShifts=[-5.0, 3.0, 0, 0, 0, 0], plateBevel=0.5)
    plate, text = backplate.build_objects(p, name="ShiftTest")
    try:
        assert plate is not None and "plate_full_wkt" in plate
        xs = [v.co.x for v in plate.data.vertices]
        ys = [v.co.y for v in plate.data.vertices]
        outline = backplate.shifted_outline(p)
        minx, miny, maxx, maxy = outline.bounds
        assert abs(max(xs) - maxx) < 0.05 and abs(min(xs) - minx) < 0.05, (max(xs), maxx, min(xs), minx)
        assert abs(max(ys) - maxy) < 0.05 and abs(min(ys) - miny) < 0.05, (max(ys), maxy)
    finally:
        _remove([plate, text])


def test_selected_backplate_opens_and_is_replaced():
    """A generated backplate remembers its settings; selected, the
    generator opens on them (edit_target) and its Generate replaces it in
    place, keeping its name."""
    import json
    from types import SimpleNamespace

    from TrailPrint3D import operators

    op_cls = operators.TP3D_OT_backplate_generator
    ctx = bpy.context
    texts = {"titlefield": {"text": "Hello"}}
    first = SimpleNamespace(_edit=None, report=lambda *a: None)
    ctx.scene.cursor.location = (30.0, 40.0, 0.0)
    op_cls._apply_result(first, ctx, {"shape": "SQUARE", "sideShifts": [2, 0, -3, 0],
                                      "textLayout": "OUTER_EDGE", "texts": texts, "name": "MyPlate"})
    plate = bpy.data.objects["MyPlate"]
    assert backplate.PARAMS_PROP in plate
    # Selecting its text finds the plate too.
    text = bpy.data.objects.get("MyPlate_Text")
    assert text is not None
    for o in ctx.selected_objects:
        o.select_set(False)
    text.select_set(True)
    ctx.view_layer.objects.active = text
    target = backplate.edit_target(ctx)
    assert target is not None and target[0] == plate and target[1] == text and target[3] is True, target
    params = target[2]
    assert params["shape"] == "SQUARE" and params["sideShifts"] == [2.0, 0.0, -3.0, 0.0], params
    assert params["texts"]["titlefield"]["text"] == "Hello"

    # Generate from the page opened on it: replaces it where it was.
    ctx.scene.cursor.location = (0.0, 0.0, 0.0)
    edit = {"name": plate.name, "location": tuple(plate.location), "objects": [plate.name, text.name]}
    second = SimpleNamespace(_edit=edit, report=lambda *a: None)
    op_cls._apply_result(second, ctx, dict(params, sideShifts=[0, 0, 0, 0], textLayout="NONE"))
    plates = [o for o in bpy.data.objects if o.name.startswith("MyPlate")]
    assert [o.name for o in plates] == ["MyPlate"], [o.name for o in plates]
    new = plates[0]
    assert abs(new.location.x - 30.0) < 1e-6 and abs(new.location.y - 40.0) < 1e-6, tuple(new.location)
    assert json.loads(new[backplate.PARAMS_PROP])["sideShifts"] == []
    _remove([new])


for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        _run(_name, _fn)

_assert_all_passed()
