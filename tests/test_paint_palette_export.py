"""3MF texture-export palette regression tests.

Each textured map stores its own colour -> extruder palette, built from the
colours present on it. Multi-tile tiles with different colour sets used to be
exported with differently ordered palettes, so the slicer painted some tiles in
the wrong filaments. export._unify_paint_palettes gives them one shared palette.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_paint_palette_export.py
"""

import ast
import os
import sys
import traceback

import bpy

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import export

BASE, FOREST, ROCK, WHITE = "#3A6B35", "#1E4D1A", "#8A8A99", "#FFFFFF"

_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _clear():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    for mesh in list(bpy.data.meshes):
        bpy.data.meshes.remove(mesh)


def _tile(name, palette, tile_index=None, default_extruder=1, obj_type="MAP"):
    mesh = bpy.data.meshes.new(name)
    mesh["3mf_is_paint_texture"] = True
    mesh["3mf_paint_default_extruder"] = default_extruder
    mesh["3mf_paint_extruder_colors"] = str(palette)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj["Object type"] = obj_type
    if tile_index is not None:
        obj["MultitileIndex"] = tile_index
    return obj


def _palette(obj):
    return ast.literal_eval(obj.data["3mf_paint_extruder_colors"])


def test_tiles_share_one_palette():
    _clear()
    a = _tile("TileA", {0: BASE, 1: FOREST, 2: ROCK, 3: WHITE}, 0)
    b = _tile("TileB", {0: BASE, 1: WHITE, 2: FOREST}, 1)  # no rock
    export._unify_paint_palettes([a, b])
    assert _palette(a) == _palette(b) == {0: BASE, 1: FOREST, 2: ROCK, 3: WHITE}, _palette(b)
    assert b.data["3mf_paint_default_extruder"] == 1


def test_single_tile_export_matches_batch():
    _clear()
    _tile("TileA", {0: BASE, 1: FOREST, 2: ROCK}, 0)
    b = _tile("TileB", {0: BASE, 1: WHITE, 2: FOREST}, 1)
    # Only tile B is exported -- it must still get tile A's slot order.
    export._unify_paint_palettes([b])
    assert _palette(b) == {0: BASE, 1: FOREST, 2: ROCK, 3: WHITE}, _palette(b)


def test_default_extruder_follows_its_colour():
    _clear()
    a = _tile("TileA", {0: BASE, 1: FOREST, 2: WHITE})
    # Solid-colour companion pointing at WHITE (key 1 -> extruder 2).
    c = _tile("Text", {0: BASE, 1: WHITE}, default_extruder=2, obj_type="TEXT")
    export._unify_paint_palettes([c, a])
    assert _palette(c) == {0: BASE, 1: FOREST, 2: WHITE}, _palette(c)
    assert c.data["3mf_paint_default_extruder"] == 3


def test_no_paint_meshes_is_noop():
    _clear()
    mesh = bpy.data.meshes.new("Plain")
    obj = bpy.data.objects.new("Plain", mesh)
    bpy.context.scene.collection.objects.link(obj)
    assert export._unify_paint_palettes([obj]) == {}
    assert "3mf_paint_extruder_colors" not in mesh


_run("tiles share one palette", test_tiles_share_one_palette)
_run("single tile export matches batch", test_single_tile_export_matches_batch)
_run("default extruder follows its colour", test_default_extruder_follows_its_colour)
_run("no paint meshes is a no-op", test_no_paint_meshes_is_noop)

print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    sys.exit(1)
