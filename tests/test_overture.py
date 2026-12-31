"""Tests for Overture as the element source (Premium, utils/osm/overture.py):
reading the server's formats, the caches, falling back to OpenStreetMap, and
the setting. The server is played by this file.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_overture.py
  or as part of tests/run_all_tests.py.
"""

import gzip
import itertools
import json
import os
import struct
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from urllib.parse import parse_qs

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import constants, patreon_login, picker_server, temp, utils
from TrailPrint3D.progress import WarningsOverlay
from TrailPrint3D.utils import terrain
from TrailPrint3D.utils.osm import fetch_group, overture
from TrailPrint3D.utils.osm.fetch_utils import OsmFetchSettings

_passed = 0
_failed = 0
_CACHE = tempfile.TemporaryDirectory()
constants.overpass_cache_dir = _CACHE.name
# Never the user's own login file.
patreon_login._token_path = lambda: os.path.join(_CACHE.name, "login.txt")


def _run(name, fn):
    global _passed, _failed
    try:
        for file in os.listdir(_CACHE.name):
            os.remove(os.path.join(_CACHE.name, file))
        _Server.reset()
        overture.fell_back = False
        WarningsOverlay._messages = []
        temp.PREMIUMVERSION = True
        patreon_login._cached = _pass()
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception as e:  # noqa: BLE001 - keep the runner going
        print(f"  FAIL  {name} - exception occurred: {e}")
        traceback.print_exc()
        _failed += 1


def _pass(version="a2", expiry=None):
    expiry = int(time.time()) + 600 if expiry is None else expiry
    return f"{version}.{expiry}." + ("m" * 22 + "." if version == "a2" else "") + "s" * 43


# --------------------------------------------------------------------------
# The server
# --------------------------------------------------------------------------


def _zip(value):
    return gzip.compress(json.dumps(value).encode())


def _map(*rows):
    """rows: (key, kind, tags, rings of (lon, lat))."""
    records = []
    for key, kind, tags, rings in rows:
        lons = [p[0] for ring in rings for p in ring]
        lats = [p[1] for ring in rings for p in ring]
        records.append([0, 1, min(lons), min(lats), max(lons), max(lats), key, kind,
                        json.dumps(tags), json.dumps(rings), None, len(lons)])
    block = _zip(records)
    return b"TPB1" + struct.pack("<BI", 0, len(block)) + block


def _flat(ring):
    out, x, y = [], 0, 0
    for lon, lat in ring:
        nx, ny = round(lon * 1e6), round(lat * 1e6)
        out += [nx - x, ny - y]
        x, y = nx, ny
    return out


def _square(west, south, size, clockwise=False):
    ring = [(west, south), (west + size, south), (west + size, south + size), (west, south + size), (west, south)]
    return ring[::-1] if clockwise else ring


class _Server(BaseHTTPRequestHandler):
    @classmethod
    def reset(cls):
        cls.asked = []
        cls.answers = {"ticket": b"tick", "map": _map(), "trees": b"TPT1", "ocean": b"TPO1", "ski": b"TPS1"}
        cls.status = lambda what, query: 200

    def do_POST(self):
        what = self.path.rsplit("/", 1)[1]
        query = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        type(self).asked.append((what, query, dict(self.headers)))
        status = type(self).status(what, query)
        body = type(self).answers[what] if status == 200 else b"no"
        self.send_response(status)
        if what == "map":
            self.send_header("X-Overture-Stats", json.dumps({"bytes": len(body)}))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


_Server.reset()
_httpd = HTTPServer(("127.0.0.1", 0), _Server)
threading.Thread(target=_httpd.serve_forever, daemon=True).start()
overture.SERVER = f"http://127.0.0.1:{_httpd.server_address[1]}/overture/"
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1"

_BOX = (51.0, 13.0, 51.1, 13.1)


def _settings(**changes):
    return OsmFetchSettings(
        disable_cache=False, api_retries=1, mapsize=8.0,
        road_tiers={"major": True, "minor": True}, water_ponds=True, water_small_rivers=False,
        water_big_rivers=True, overture=True,
    )._replace(**changes)


def _asked(what):
    return [query for path, query, _headers in _Server.asked if path == what]


# --------------------------------------------------------------------------


def test_map_data_reads_like_overpass():
    house = _square(13.05, 51.05, 0.001)
    lake = [_square(13.02, 51.02, 0.02), _square(13.03, 51.03, 0.005)]
    _Server.answers["map"] = _map(
        (7, "buildings", {"building": "yes"}, [house]),
        (8, "water", {"natural": "water"}, lake),
        (9, "roads", {"highway": "primary"}, [[(13.0, 51.0), (13.05, 51.05)]]),
        (10, "roads", {"highway": "footway"}, [[(13.0, 51.0), (13.05, 51.05)]]),
        (11, "water", {"waterway": "stream"}, [[(13.0, 51.0), (13.05, 51.05)]]),
        (12, "water", {"waterway": "river", "wikidata": "Q1"}, [[(13.0, 51.0), (13.05, 51.05)]]),
        (13, "buildings", {"building": "yes"}, [_square(13.5, 51.05, 0.001)]),  # off the map
    )
    got = overture.fetch(_BOX, ["BUILDINGS", "WATER", "STREETS"], _settings())
    tagged = {k: {(e["type"], e["id"]) for e in v["elements"] if e.get("tags")} for k, v in got.items()}
    assert tagged == {"BUILDINGS": {("way", 7)}, "WATER": {("relation", 8), ("way", 12)}, "STREETS": {("way", 9)}}, tagged
    ways = {e["id"]: e for e in got["WATER"]["elements"] if e["type"] == "way"}
    relation = next(e for e in got["WATER"]["elements"] if e["type"] == "relation")
    assert [m["role"] for m in relation["members"]] == ["outer", "inner"]
    assert all(ways[m["ref"]]["nodes"][0] == ways[m["ref"]]["nodes"][-1] for m in relation["members"])
    nodes = {e["id"]: e for e in got["BUILDINGS"]["elements"] if e["type"] == "node"}
    way = next(e for e in got["BUILDINGS"]["elements"] if e["type"] == "way")
    assert [(nodes[n]["lon"], nodes[n]["lat"]) for n in way["nodes"]] == [tuple(p) for p in house]
    # What was asked for, and with which pass.
    query = _asked("map")[0]
    assert query["bbox"] == ["13,51,13.1,51.1"] and query["rivers"] == ["big"] and query["ponds"] == ["1"], query
    assert set(query["kind"]) == {"buildings", "water", "roads"} and "primary" in query["highway"]
    headers = _Server.asked[1][2]
    assert headers["Authorization"] == f"Bearer {patreon_login._cached}"
    assert headers["X-Map-Ticket"] == "tick"


def test_one_map_reaches_the_generator_and_the_cache():
    _Server.answers["map"] = _map((7, "buildings", {"building": "yes"}, [_square(13.05, 51.05, 0.001)]))
    tasks = [("BUILDINGS", [_BOX]), ("PLAZA", [_BOX])]
    with mock.patch.object(fetch_group, "_overpass_request", return_value={"elements": []}) as overpass:
        for _ in range(2):
            got = terrain._fetch_all_kinds_parallel(tasks, threading.Semaphore(1), settings=_settings())
            assert len(got["BUILDINGS"][_BOX][0]["elements"]) == 5
    # Squares are not in the Overture data; all of it is cached now.
    assert overpass.call_count == 1 and "building" not in overpass.call_args.args[0]
    assert len(_asked("map")) == 1
    assert not overture.fell_back and not WarningsOverlay._messages
    # Overpass's cache is another one, and so is another detail's.
    assert fetch_group.is_cached(_BOX, "BUILDINGS", _settings())
    assert not fetch_group.is_cached(_BOX, "BUILDINGS", _settings(overture=False))
    assert not fetch_group.is_cached(_BOX, "BUILDINGS", _settings(overture_level=10))


def test_openstreetmap_instead_for_the_whole_map():
    second = (51.1, 13.0, 51.2, 13.1)
    for status, reason in ((400, overture.REASON_OUTSIDE), (401, overture.REASON_LOGIN), (403, overture.REASON_BLOCKED),
                           (429, overture.REASON_LIMIT), (503, overture.REASON_SERVER)):
        _Server.reset()
        WarningsOverlay._messages = []
        # Only the second tile fails: the first one's data is not used either.
        _Server.status = lambda what, query, s=status: s if query["bbox"][0].startswith("13,51.1,") else 200
        with mock.patch.object(fetch_group, "_overpass_request", return_value={"elements": []}) as overpass:
            got = terrain._fetch_all_kinds_parallel(
                [("FOREST", [_BOX, second])], threading.Semaphore(1), settings=_settings(disable_cache=True))
        assert overpass.call_count == 2 and set(got["FOREST"]) == {_BOX, second}
        assert overture.fell_back
        assert len(WarningsOverlay._messages) == 1 and reason in WarningsOverlay._messages[0][0]


def test_no_pass_no_request():
    for saved in ("", _pass("a1"), _pass(expiry=1)):
        patreon_login._cached = saved
        try:
            overture.fetch(_BOX, ["FOREST"], _settings())
            raise AssertionError("no error")
        except overture.OvertureError as e:
            assert str(e) == overture.REASON_LOGIN
    assert not _Server.asked


def test_the_login_pass():
    patreon_login._cached = _pass("a1")
    assert patreon_login.logged_in() and not patreon_login.overture_token()
    patreon_login._cached = _pass()
    assert patreon_login.logged_in() and patreon_login.overture_token()
    for bad in ("a3.99999999999." + "s" * 43, "a2.99999999999." + "s" * 43, "a2.99999999999.short." + "s" * 43):
        patreon_login._cached = bad
        assert not patreon_login.logged_in(), bad
    url = patreon_login.start_login(open_browser=False)
    patreon_login._done.set()
    assert url.endswith("&overture=1"), url


def test_a_map_too_big_is_asked_for_in_parts():
    _Server.answers["map"] = _map((7, "forest", {"natural": "wood"}, [_square(13.0, 51.0, 0.1)]))
    _Server.status = lambda what, query: 413 if query["bbox"] == ["13,51,13.1,51.1"] else 200
    got = overture.fetch(_BOX, ["FOREST"], _settings())
    assert len([e for e in got["FOREST"]["elements"] if e["type"] == "way"]) == 1
    assert [q["bbox"][0] for q in _asked("map")] == ["13,51,13.1,51.05", "13,51.05,13.1,51.1"]
    _Server.reset()
    _Server.status = lambda what, query: 413
    try:
        overture.fetch(_BOX, ["FOREST"], _settings())
        raise AssertionError("no error")
    except overture.OvertureError as e:
        assert str(e) == overture.REASON_TOO_BIG
    assert len(_asked("ticket")) <= overture._MAX_PARTS


def test_broken_answers_are_no_map():
    good = _map((7, "forest", {"natural": "wood"}, [_square(13.0, 51.0, 0.1)]))
    for answer in (b"", b"<html>", good[:-5], good[:9] + b"x" * (len(good) - 9)):
        _Server.answers["map"] = answer
        try:
            overture.fetch(_BOX, ["FOREST"], _settings())
            raise AssertionError(f"no error for {answer[:9]}")
        except overture.OvertureError as e:
            assert str(e) == overture.REASON_BROKEN, e


def _ocean(*tiles):
    out = b"TPO1"
    for x, y, rings in tiles:
        block = _zip([_flat(r) for r in rings]) if rings else b""
        out += struct.pack("<iiI", x, y, len(block)) + block
    return out


def test_the_sea_as_coastlines():
    # Tiles 104 (13.0 to 13.125) x 408 (51.0 to 51.125): sea in the southern
    # half with a round of land in it.
    lap = 2e-5
    west, east, south = 13.0 - lap, 13.125 + lap, 51.0 - lap
    sea = [(west, south), (east, south), (east, 51.06), (west, 51.06), (west, south)]
    island = _square(13.05, 51.02, 0.01, clockwise=True)
    _Server.answers["ocean"] = _ocean((104, 408, [sea, island]))
    box = (51.01, 13.01, 51.1, 13.11)
    got = overture.fetch(box, ["COASTLINE"], _settings(overture_ocean=True))["COASTLINE"]["elements"]
    nodes = {e["id"]: (round(e["lon"], 5), round(e["lat"], 5)) for e in got if e["type"] == "node"}
    lines = [[nodes[n] for n in e["nodes"]] for e in got if e["type"] == "way"]
    assert all(e["tags"] == {"natural": "coastline"} for e in got if e["type"] == "way")
    assert len(lines) == 2, lines
    coast = next(line for line in lines if line[0] != line[-1])
    # Land on the left: the coast of a northern land runs east.
    assert coast[0] == (13.0, 51.06) and coast[-1] == (13.125, 51.06), coast
    ring = next(line for line in lines if line[0] == line[-1])
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in itertools.pairwise(ring))
    assert area > 0, "an island runs anticlockwise"


def test_seas_are_no_lakes():
    _Server.answers["ocean"] = _ocean((104, 408, [_square(13.0, 51.0, 0.05)]))
    _Server.answers["map"] = _map(
        (1, "water", {"natural": "water", "name": "Bay"}, [_square(13.0, 51.0, 0.05)]),
        (2, "water", {"natural": "water", "name": "Lake"}, [_square(13.07, 51.07, 0.01)]),
    )

    def names(**changes):
        got = overture.fetch(_BOX, ["WATER"], _settings(**changes))
        return {e["tags"]["name"] for e in got["WATER"]["elements"] if e.get("tags")} if "WATER" in got else None

    assert names(overture_ocean=True) == {"Lake"}
    assert names() == {"Bay", "Lake"}
    # Without knowing the sea the lakes come from OpenStreetMap.
    _Server.status = lambda what, query: 503 if what == "ocean" else 200
    assert names(overture_ocean=True) is None


def test_trees_and_ski_runs():
    tree = _zip({"p": [13.05, 51.05, 1, 12, 6, 13.5, 51.05, 0, 0, 0], "r": [["x", 2, 13.0, 51.0, 13.01, 51.01]]})
    _Server.answers["trees"] = b"TPT1" + struct.pack("<I", len(tree)) + tree
    runs = _zip([
        ["w5", {"piste:type": "downhill"}, 1, _flat([(13.0, 51.0), (13.05, 51.05)])],
        ["r5", {"piste:type": "downhill", "area": "yes"}, 1, _flat(_square(13.02, 51.02, 0.01))],
    ])
    _Server.answers["ski"] = b"TPS1" + struct.pack("<I", len(runs)) + runs
    got = overture.fetch(_BOX, ["TREES", "SKISLOPE", "SKISLOPEAREA"], _settings())
    assert not _asked("map")
    trees = [e for e in got["TREES"]["elements"] if e.get("tags")]
    assert [e["tags"] for e in trees] == [
        {"natural": "tree", "leaf_type": "broadleaved", "height": "12", "diameter_crown": "6"},
        {"natural": "tree_row", "leaf_type": "needleleaved"},
    ], trees
    kinds = {k: [e["type"] for e in v["elements"] if e.get("tags")] for k, v in got.items() if k != "TREES"}
    assert kinds == {"SKISLOPE": ["way"], "SKISLOPEAREA": ["relation"]}, kinds
    # Without them the map stays Overture's, and Overpass is asked for these.
    _Server.status = lambda what, query: 503
    assert overture.fetch(_BOX, ["TREES", "SKISLOPE"], _settings()) == {}


def test_across_the_180_degree_line():
    _Server.answers["map"] = _map(
        (1, "forest", {"natural": "wood"}, [_square(179.95, -17.0, 0.05)]),
        (2, "forest", {"natural": "wood"}, [_square(-180.0, -17.0, 0.05)]),
    )
    got = overture.fetch((-17.1, 179.9, -16.9, 180.1), ["FOREST"], _settings())
    lons = [e["lon"] for e in got["FOREST"]["elements"] if e["type"] == "node"]
    assert len(_asked("map")) == 2
    assert min(lons) > 179.9 and max(lons) < 180.1 and 180.0 in lons, lons


def test_the_setting():
    tp3d = bpy.context.scene.tp3d
    bpy.context.preferences.system.use_online_access = False  # no login page
    utils.apply_setting_update(tp3d, "elementSource", "OVERTURE")
    assert tp3d.elementSource == "OSM" and tp3d.useOverture
    assert utils.build_settings_row_state(tp3d)["elementSource"] == "OVERTURE"
    assert overture.options(tp3d, 8.0)["overture"]
    # The free version neither offers nor uses it.
    temp.PREMIUMVERSION = False
    assert utils.build_settings_row_state(tp3d)["elementSource"] == "OSM"
    assert not picker_server._offers_overture()
    assert overture.options(tp3d, 8.0) == {}
    utils.apply_setting_update(tp3d, "elementSource", "OVERTURE")
    assert not tp3d.useOverture
    temp.PREMIUMVERSION = True
    utils.apply_setting_update(tp3d, "elementSource", "OVERTURE")
    utils.apply_setting_update(tp3d, "elementSource", "WORLDCOVER")
    assert tp3d.elementSource == "WORLDCOVER" and not tp3d.useOverture
    utils.apply_setting_update(tp3d, "elementSource", "nonsense")
    assert tp3d.elementSource == "WORLDCOVER"
    utils.apply_setting_update(tp3d, "elementSource", "OSM")
    assert overture.page_source(tp3d) == "OSM"


def test_choosing_it_without_a_pass_opens_the_login():
    tp3d = bpy.context.scene.tp3d
    bpy.context.preferences.system.use_online_access = True
    patreon_login.status = "idle"
    with mock.patch.object(patreon_login, "start_login") as login:
        utils.apply_setting_update(tp3d, "elementSource", "OVERTURE")
        assert not login.called
        patreon_login._cached = _pass("a1")
        utils.apply_setting_update(tp3d, "elementSource", "OSM")
        assert not login.called
        utils.apply_setting_update(tp3d, "elementSource", "OVERTURE")
        assert login.call_count == 1
    utils.apply_setting_update(tp3d, "elementSource", "OSM")
    bpy.context.preferences.system.use_online_access = False


def test_detail_follows_the_print():
    assert overture._detail_level(8, 100) == 0
    assert overture._detail_level(100, 100) >= 10
    assert overture._detail_level(100, 0) == 0
    for level in overture._LEVELS:
        assert overture._detail_level(level * 1.4 * 1.5 * 1.01, 100) == level


_premium = temp.PREMIUMVERSION
for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        _run(_name, _fn)
temp.PREMIUMVERSION = _premium
patreon_login._cached = ""
_httpd.shutdown()

_assert = f"{_passed} passed, {_failed} failed"
print(f"\n{'='*60}\n  {_assert}\n{'='*60}\n")
if _failed:
    raise SystemExit(1)
