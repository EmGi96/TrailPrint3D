"""Tests for the Backplate Generator's Ribbon Slots: the Medal Holder's
ribbon slot cut through the border above and below the map (hexagon and
octagon), with the text fields there locked.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_backplate_ribbon_slots.py
  or as part of tests/run_all_tests.py.
"""

import os
import sys
import traceback

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import temp  # noqa: E402
from TrailPrint3D.utils.accessories import backplate  # noqa: E402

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


def _remove(objs):
    for obj in objs:
        if obj is not None:
            backplate.remove_object(obj)


def test_only_hexagon_and_octagon_get_ribbon_slots():
    for shape in ("CIRCLE", "SQUARE"):
        p = _params(shape=shape, ribbonSlots=True)
        assert p["ribbonSlots"] is False and backplate.ribbon_slots(p) == [], shape
    for shape in ("HEXAGON", "OCTAGON"):
        p = _params(shape=shape, ribbonSlots=True)
        assert p["ribbonSlots"] is True, shape
        assert backplate.ribbon_slots(_params(shape=shape)) == [], "off by default"


def test_slots_sit_in_the_border_at_the_asked_size():
    """A 100 mm map with a 30 % border (15 mm each side): the default 35 x 3 mm
    slot fits as asked, one above and one below, mid-border."""
    for shape in ("HEXAGON", "OCTAGON"):
        p = _params(shape=shape, objSize=100, outerBorderSize=30, ribbonSlots=True)
        slots = backplate.ribbon_slots(p)
        assert len(slots) == 2, (shape, slots)
        top, bottom = sorted(slots, key=lambda s: -s["y"])
        assert top["y"] > 0 > bottom["y"] and abs(top["y"] + bottom["y"]) < 1e-6, (top, bottom)
        inner, outer = backplate._ring_radii(p)
        assert inner < top["y"] < outer, (inner, top["y"], outer)
        for s in slots:
            assert abs(s["width"] - 35.0) < 1e-6 and abs(s["height"] - 3.0) < 1e-6 and not s["shrunk"], s


def test_slots_shrink_to_fit_a_narrow_border():
    """Thin border and a long slot: shrunk (not past the plate or into the
    map pocket), and reported as such; too thin for any slot: none."""
    p = _params(shape="HEXAGON", objSize=100, outerBorderSize=8, ribbonSlots=True,
                cutoutWidth=200, slotHeight=6)
    slots = backplate.ribbon_slots(p)
    assert len(slots) == 2 and all(s["shrunk"] for s in slots), slots
    assert all(s["width"] < 200 and s["height"] <= 6 for s in slots), slots
    outline = backplate.shifted_outline(p)
    pocket = backplate.map_outline(p).buffer(p["tolerance"], join_style=2)
    for s in slots:
        cut = backplate._stadium((s["width"] - s["height"]) / 2, s["height"], s["y"])
        assert outline.contains(cut.buffer(0.99)) and not cut.buffer(0.99).intersects(pocket), s
    assert backplate.ribbon_slots(_params(shape="HEXAGON", objSize=100, outerBorderSize=1, ribbonSlots=True)) == []


def test_top_and_bottom_text_fields_are_locked():
    """Hexagon: Title (top) and Text 3 (bottom); octagon: Title and Text 2.
    Locked only while the slots are on."""
    texts = {f: {"text": "T"} for f in backplate.TEXT_FIELDS}
    expected = {"HEXAGON": {"titlefield", "textfield3"}, "OCTAGON": {"titlefield", "textfield2"}}
    for shape, fields in expected.items():
        for layout in ("OUTER_EDGE", "FRONT_FACE"):
            p = _params(shape=shape, textLayout=layout, texts=texts, ribbonSlots=True)
            locked = {s["field"] for s in backplate.text_spots(p) if s["locked"]}
            assert locked == fields, (shape, layout, locked)
            assert set(backplate.preview_info(p)["ribbonSlotFields"]) == fields
            p_off = _params(shape=shape, textLayout=layout, texts=texts)
            assert not any(s["locked"] for s in backplate.text_spots(p_off)), (shape, layout)


def test_free_version_gets_no_ribbon_slots():
    """Ribbon Slots are Premium, like the medal handle."""
    saved = temp.PREMIUMVERSION
    try:
        temp.PREMIUMVERSION = False
        p = _params(shape="HEXAGON", objSize=100, outerBorderSize=30, ribbonSlots=True)
        assert p["ribbonSlots"] is False and backplate.ribbon_slots(p) == []
    finally:
        temp.PREMIUMVERSION = saved


def test_build_cuts_the_slots_and_leaves_out_the_locked_text():
    """The built plate has holes through it where the slots are, and the
    text there isn't built (the other fields still are)."""
    from mathutils import Vector

    texts = {"titlefield": {"text": "TOP"}, "textfield3": {"text": "BOTTOM"}, "textfield1": {"text": "SIDE"}}
    p = _params(shape="HEXAGON", objSize=100, outerBorderSize=30, textLayout="OUTER_EDGE",
                texts=texts, ribbonSlots=True, plateThickness=5)
    plate, text = backplate.build_objects(p, name="RibbonTest")
    try:
        slots = backplate.ribbon_slots(p)
        assert len(slots) == 2
        depsgraph = bpy.context.evaluated_depsgraph_get()
        evaluated = plate.evaluated_get(depsgraph)
        inv = plate.matrix_world.inverted()
        for s in slots:
            # A ray down through the slot's middle hits nothing; one beside
            # the slot (still in the border) hits the plate.
            hit, *_ = evaluated.ray_cast(inv @ Vector((0.0, s["y"], 20.0)), Vector((0, 0, -1)))
            assert not hit, ("slot not cut", s)
            beside = s["y"] + (s["height"] / 2 + 0.6) * (1 if s["y"] > 0 else -1)
            hit, *_ = evaluated.ray_cast(inv @ Vector((0.0, beside, 20.0)), Vector((0, 0, -1)))
            assert hit, ("border missing beside the slot", s)
        assert text is not None
        # Only the side field's text: nothing in the top or bottom border.
        ys = [(text.matrix_world @ v.co).y for v in text.data.vertices]
        inner, _outer = backplate._ring_radii(p)
        assert max(ys) < inner and min(ys) > -inner, (min(ys), max(ys), inner)
    finally:
        _remove([plate, text])


print(f"Backplate ribbon slot tests (premium={bool(temp.PREMIUMVERSION)})")
for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        # The slots are Premium: a free build only checks they stay off.
        if not temp.PREMIUMVERSION and _name != "test_free_version_gets_no_ribbon_slots":
            continue
        _run(_name, _fn)

_assert_all_passed()
