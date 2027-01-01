"""What Draw mode (Premium) asks Blender for while drawing a trail: the paths it
snaps to and the heights along it (utils/draw_data.py), and the page's requests
for them (picker_server.py). No network: the downloads are made up.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_draw_data.py
"""

import json
import os
import sys
import tempfile
import threading
import traceback
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import bpy
import numpy as np
import requests

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import constants, picker_server  # noqa: E402
from TrailPrint3D.utils import draw_data  # noqa: E402
from TrailPrint3D.utils.osm import fetch_utils  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
_BOX = {"minLat": 47.0, "maxLat": 47.02, "minLon": 11.0, "maxLon": 11.03}
_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    saved = (constants.overpass_cache_dir, fetch_utils._overpass_request, draw_data._mapterhorn, draw_data._terrain_tiles,
             draw_data.paths, draw_data.heights)
    constants.overpass_cache_dir = tempfile.mkdtemp(dir=_TMP.name)
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1
    finally:
        (constants.overpass_cache_dir, fetch_utils._overpass_request, draw_data._mapterhorn, draw_data._terrain_tiles,
         draw_data.paths, draw_data.heights) = saved


def _raises(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return True
    return False


def test_paths_are_asked_for_once():
    asked = []

    def answer(query, *_args, **_kwargs):
        asked.append(query)
        return {"elements": [
            {"type": "way", "id": 1, "nodes": [1, 2, 9], "tags": {"highway": "path"}},
            {"type": "way", "id": 2, "nodes": [1, 9], "tags": {"highway": "track"}},
            {"type": "node", "id": 1, "lat": 47.0, "lon": 11.0}, {"type": "node", "id": 2, "lat": 47.01, "lon": 11.0}]}

    fetch_utils._overpass_request = answer
    expected = [{"highway": "path", "pts": [[47.0, 11.0], [47.01, 11.0]]}]
    assert draw_data.paths(_BOX) == expected and draw_data.paths(_BOX) == expected
    assert len(asked) == 1 and "steps" in asked[0] and "footway" in asked[0], asked
    draw_data.paths(_BOX, use_cache=False)
    assert len(asked) == 2


def test_paths_that_could_not_be_loaded():
    fetch_utils._overpass_request = lambda *_args, **_kwargs: None
    assert draw_data.paths(_BOX) is None
    assert os.listdir(constants.overpass_cache_dir) == []
    for box in ({}, {**_BOX, "maxLat": 60}, {**_BOX, "minLat": "x"}, {**_BOX, "minLon": float("nan")}):
        assert _raises(draw_data.paths, box), box


def _tile(height, size=8):
    rgb = np.zeros((size, size, 3))
    rgb[:, :, 0], rgb[:, :, 1] = divmod(height + 32768, 256)
    return rgb


def test_heights():
    def none_this_fine(zoom, _x, _y):
        if zoom > 12:
            response = requests.Response()
            response.status_code = 404
            raise requests.HTTPError(response=response)
        return _tile(1234)

    draw_data._mapterhorn = none_this_fine
    draw_data._terrain_tiles = lambda *_tile_address: _tile(50)
    assert draw_data.heights([[47.0, 11.0], [47.001, 11.001]]) == [1234, 1234]
    assert draw_data.heights([[47.0, 11.0]], "TERRAIN-TILES") == [50]
    for points in ([], [[47.0]], "x", [[47.0, float("inf")]]):
        assert _raises(draw_data.heights, points), points


def test_heights_from_the_other_source():
    def broken(*_tile_address):
        raise requests.ConnectionError("no network")

    draw_data._mapterhorn = broken
    draw_data._terrain_tiles = lambda *_tile_address: _tile(50)
    assert draw_data.heights([[47.0, 11.0]]) == [50]
    draw_data._terrain_tiles = broken
    assert draw_data.heights([[47.0, 11.0]]) == [None]


def test_requests_of_the_page():
    server = ThreadingHTTPServer(("127.0.0.1", 0), picker_server._Handler)
    server.request_lock = threading.Lock()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(path, body):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", body.encode(), method="POST")
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, None

    try:
        draw_data.paths = lambda box, use_cache=True: [{"highway": "path", "pts": [[box["minLat"], 1]]}]
        draw_data.heights = lambda points, api: [float(len(points)), None]
        # Other requests of the page are still answered meanwhile, and the other way round.
        with server.request_lock:
            assert post("/draw_paths", json.dumps(_BOX)) == (200, {"paths": [{"highway": "path", "pts": [[47.0, 1]]}]})
            assert post("/draw_heights", json.dumps({"points": [[1, 2]]})) == (200, {"heights": [1.0, None]})
        for body in ("", "[]", "{}", "{"):
            assert post("/draw_heights", body)[0] == 400, body
        draw_data.paths = lambda *_args, **_kwargs: None
        assert post("/draw_paths", json.dumps(_BOX))[0] == 502
    finally:
        server.shutdown()
        server.server_close()


for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("test_") and callable(f)]:
    _run(_name, _fn)

print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    raise SystemExit(1)
