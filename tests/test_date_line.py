"""Tests for maps, trails and OSM data across the 180 degree meridian.

Offline: Overpass and OpenTopography are replaced by small fakes.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_date_line.py
"""

import os
import sys
import tempfile
import traceback
from unittest.mock import patch

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import constants as const  # noqa: E402
from TrailPrint3D.utils import elevation, geo, io_gpx  # noqa: E402
from TrailPrint3D.utils.generation import tile_orchestrator  # noqa: E402
from TrailPrint3D.utils.osm import bbox_snap, date_line, fetch_group, fetch_solo  # noqa: E402
from TrailPrint3D.utils.osm import gen as osm_gen  # noqa: E402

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


FIJI = (-17.0, 179.5, -16.5, 180.5)  # south, west, north, east


def test_near_lon():
    assert geo.near_lon(-179.5, 180.2) == 180.5
    assert geo.near_lon(179.5, -180.2) == -180.5
    assert geo.near_lon(-179.5, -170.0) == -179.5
    assert geo.near_lon(10.0, 190.0) == 10.0


def test_unbroken_lon_cut():
    assert geo.unbroken_lon_cut([]) is None
    assert geo.unbroken_lon_cut([5.0, 8.0]) is None
    assert geo.unbroken_lon_cut([-179.0, 179.0, 178.0]) == 178.0
    # All around the world: no gap wide enough to cut at.
    assert geo.unbroken_lon_cut([-180.0, -60.0, 60.0, 180.0]) is None


def test_trail_segments_become_one_piece():
    segs = [[(-17.0, 179.8, 5.0, None), (-17.0, -179.9, 6.0, None)]]
    out = geo.unbroken_segments(segs)
    assert [round(p[1], 6) for p in out[0]] == [179.8, 180.1], out
    assert out[0][1][2:] == (6.0, None)
    # ... on the turn of the world the map is on.
    out = geo.segments_near_lon(segs, -180.1)
    assert [round(p[1], 6) for p in out[0]] == [-180.2, -179.9], out
    europe = [[(48.0, 11.0, 0.0, None), (48.1, 11.2, 0.0, None)]]
    assert geo.segments_near_lon(europe, 11.1) is europe


def test_wrapped_parts():
    assert date_line.wrapped_parts((47, 10, 48, 11)) == [(47, 10, 48, 11)]
    assert date_line.wrapped_parts(FIJI) == [(-17.0, 179.5, -16.5, 180.0), (-17.0, -180.0, -16.5, -179.5)]
    assert date_line.wrapped_parts((-17, -180.5, -16, -179.5)) == [(-17, 179.5, -16, 180.0), (-17, -180.0, -16, -179.5)]
    assert date_line.wrapped_parts((-17, 181.0, -16, 182.0)) == [(-17, -179.0, -16, -178.0)]


def _node(nid, lat, lon):
    return {"type": "node", "id": nid, "lat": lat, "lon": lon}


def _side(west):
    """What Overpass knows on one side: an island cut in two at the line,
    whose relation (with both member ways) comes back for either side."""
    nodes = [
        _node(1, -16.9, 180.0), _node(2, -16.9, 179.8), _node(3, -16.7, 179.8), _node(4, -16.7, 180.0),
        _node(5, -16.9, -179.99999999), _node(6, -16.9, -179.8), _node(7, -16.7, -179.8), _node(8, -16.7, -180.0),
    ]
    tags = {"natural": "wood"}
    ways = [
        {"type": "way", "id": 10, "nodes": [1, 2, 3, 4]},
        {"type": "way", "id": 11, "nodes": [8, 7, 6, 5]},
        {"type": "way", "id": 12 if west > 0 else 13, "nodes": [2, 3] if west > 0 else [6, 7],
         "tags": tags},
    ]
    relation = {
        "type": "relation", "id": 20, "tags": {"type": "multipolygon", **tags},
        "members": [{"type": "way", "ref": w, "role": "outer"} for w in (10, 11)],
    }
    return {"elements": [relation, *ways, *nodes]}


def _fetch(fetcher):
    asked = []

    def fake(query, *_args, **_kwargs):
        box = query.split("[bbox:")[1].split("]")[0]
        asked.append(tuple(float(v) for v in box.split(",")))
        return _side(asked[-1][1])

    with tempfile.TemporaryDirectory() as folder, patch.object(const, "overpass_cache_dir", folder):
        bbox_snap.clear()
        with patch.object(fetch_solo, "_overpass_request", fake), patch.object(fetch_group, "_overpass_request", fake):
            data = fetcher()
            again = fetcher()
    assert asked == [(-17.0, 179.5, -16.5, 180.0), (-17.0, -180.0, -16.5, -179.5)], asked
    assert again == data, "the cached answer differs"
    return data


def _check_island(data):
    nodes = osm_gen.build_osm_nodes(data)
    assert all(179.0 < n["lon"] < 181.0 for n in nodes.values()), nodes
    assert {e["id"] for e in data["elements"] if e["type"] == "way"} == {10, 11, 12, 13}
    outer, _inner = osm_gen.extract_multipolygon_bodies(data["elements"], nodes)
    assert len(outer) == 1, f"the two halves did not join: {len(outer)} rings"
    assert outer[0][0] == outer[0][-1], "ring is not closed"


def test_fetch_solo_asks_both_sides():
    _check_island(_fetch(lambda: fetch_solo.fetch_osm_data(FIJI, "FOREST")))


def test_fetch_combined_asks_both_sides():
    _check_island(_fetch(lambda: fetch_group.fetch_osm_combined(FIJI, ["FOREST"])["FOREST"][0]))


def test_half_an_answer_is_none():
    answers = [_side(1), None]
    assert date_line.request_elements(FIJI, lambda *_b: answers.pop(0)) is None


def test_away_from_the_line_is_untouched():
    data = {"elements": [_node(1, 48.0, 11.0)]}
    asked = []

    def request(*bbox):
        asked.append(bbox)
        return data

    assert date_line.request_elements((47.0, 10.0, 48.0, 11.0), request) is data
    assert asked == [(47.0, 10.0, 48.0, 11.0)]


class _AscGrid:
    status_code = 200

    def __init__(self, params):
        west = float(params["west"])
        self.value = 100.0 if west > 0 else 200.0
        assert -180.0 <= west < float(params["east"]) <= 180.0, params
        self.content = (
            f"ncols 2\nnrows 2\nxllcorner {west}\nyllcorner {params['south']}\ncellsize 0.5\n"
            f"NODATA_value -9999\n{self.value} {self.value}\n{self.value} {self.value}\n"
        ).encode()

    def raise_for_status(self):
        pass


def test_open_topography_asks_both_sides():
    coords = [(-16.8, 179.9), (-16.8, -179.9), (-16.7, 179.8)]
    with patch.object(elevation.requests, "get", lambda _url, params, timeout: _AscGrid(params)):
        assert elevation.get_elevation_openTopography(coords) == [100.0, 200.0, 100.0]


GPX = """<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>
<trkpt lat="-16.8" lon="179.9"/><trkpt lat="-16.8" lon="-179.9"/><trkpt lat="-16.75" lon="-179.85"/>
</trkseg></trk></gpx>"""


def test_generated_trail_lies_on_the_map():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    scene = bpy.context.scene
    scene.tp3d["sScaleHor"] = 5.0
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "taveuni.gpx")
        with open(path, "w", encoding="utf-8") as f:
            f.write(GPX)
        scene.tp3d.file_path = path
        bounds, _name = io_gpx.compute_gpx_details(path)
        assert bounds[3] - bounds[2] < 1.0, bounds
        for west, east in ((179.7, 180.2), (-180.3, -179.8)):
            assert geo.ensure_projection_origin(-17.0, west, -16.5, east)
            crv = tile_orchestrator.generateJustTrail(raycast=False)
            xs = [(crv.matrix_world @ p.co.to_3d()).x for sp in crv.data.splines for p in sp.points]
            half = geo.parallel_distance(0.0, west, east) * 5.0 / 2
            assert xs and max(abs(x) for x in xs) <= half, (west, xs, half)
            bpy.data.objects.remove(crv, do_unlink=True)


if __name__ == "__main__":
    print("\n=== TrailPrint3D 180 degree meridian tests ===\n")
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _run(_name[5:], _fn)
    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)
