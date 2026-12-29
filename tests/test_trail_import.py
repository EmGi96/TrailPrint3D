"""Tests for importing several trails: their colors and same-named files.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_trail_import.py
"""

import http.server
import json
import os
import pathlib
import sys
import threading
import traceback
import urllib.request
from types import SimpleNamespace

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import picker_server  # noqa: E402
from TrailPrint3D.utils.generation import output, tile_orchestrator  # noqa: E402
from TrailPrint3D.utils.io_gpx import TRAIL_INDEX_KEY  # noqa: E402
from TrailPrint3D.utils.primitives import setupColors  # noqa: E402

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


def _tile():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    bpy.ops.mesh.primitive_cube_add(size=20)
    tile = bpy.context.object
    tile.name = "Tile"
    return tile


def _trail(index, x):
    curve = bpy.data.curves.new(f"Test_{index}", "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = 0.5
    spline = curve.splines.new("POLY")
    spline.points.add(6)
    for i, point in enumerate(spline.points):
        point.co = (x, -30 + 10 * i, 10, 1)
    trail = bpy.data.objects.new(f"Test_{index}_Trail", curve)
    trail[TRAIL_INDEX_KEY] = index
    bpy.context.collection.objects.link(trail)
    return trail


def _colors(tile, single_extruder):
    bpy.context.view_layer.update()
    pieces = tile_orchestrator._rtg_handle_trail(tile, None, single_extruder)
    output._rg_assign_materials(
        SimpleNamespace(runtime=SimpleNamespace(
            mapObject=tile, curveObjs=pieces, elements={}, textObj=None, plateObj=None, shellObj=None,
        ), settings=SimpleNamespace(elementMode="PAINT", singleColorMode=single_extruder))
    )
    return sorted((round(sum((p.matrix_world @ b.to_3d()).x for b in map(_vec, p.bound_box)) / 8), p.data.materials[0].name)
                  for p in pieces)


def _vec(corner):
    from mathutils import Vector  # type: ignore

    return Vector(corner)


def test_color_follows_import_order_with_a_trail_outside():
    setupColors()
    for single_extruder in (False, True):
        tile = _tile()
        _trail(0, -5.0)
        _trail(1, 500.0)  # outside the map, still counts
        _trail(2, 5.0)
        colors = _colors(tile, single_extruder)
        assert colors == [(-5, "TRAIL"), (5, "TRAIL")], (single_extruder, colors)
        tile = _tile()
        _trail(0, 500.0)
        _trail(1, 5.0)
        colors = _colors(tile, single_extruder)
        assert colors == [(5, "YELLOW")], (single_extruder, colors)


def test_same_name_different_trails_get_their_own_files():
    server = http.server.HTTPServer(("127.0.0.1", 0), picker_server._Handler)
    server.request_lock = threading.Lock()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def upload(body, kind="gpx", name="activity.gpx"):
        request = urllib.request.Request(f"{base}/upload_{kind}", data=body, headers={"X-Filename": name})
        with opener.open(request, timeout=5) as r:
            return json.load(r)["path"]

    paths = set()
    try:
        first, second, again = upload(b"<gpx>one</gpx>"), upload(b"<gpx>two</gpx>"), upload(b"<gpx>one</gpx>")
        paths = {first, second}
        assert first == again and first != second, (first, second, again)
        assert first.endswith("_activity.gpx") and pathlib.Path(first).read_bytes() == b"<gpx>one</gpx>"
        with opener.open(f"{base}/get_gpx_content?path={urllib.request.quote(second)}", timeout=5) as r:
            assert r.read() == b"<gpx>two</gpx>"
        boundary = upload(b"{}", "geojson", "tp3d_test.geojson")
        paths.add(boundary)
        assert pathlib.Path(boundary).name == "trailprint_tp3d_test.geojson"
    finally:
        server.shutdown()
        server.server_close()
        for path in paths:
            pathlib.Path(path).unlink(missing_ok=True)


if __name__ == "__main__":
    print("\n=== TrailPrint3D trail import tests ===\n")
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _run(_name[5:], _fn)
    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)
