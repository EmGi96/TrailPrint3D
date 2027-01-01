"""Elements drawn on the generator page by hand (utils/drawn.py), offline: what
is kept of them, what they do to the mapped ones, and the finished map in every
print mode, with the maps of test_own_modes.py.

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_drawn_elements.py
"""

import json
import math
import os
import sys
from unittest.mock import patch

import bpy  # type: ignore
from shapely.geometry import LineString, box

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_own_modes as own
from test_own_modes import _area, _generate, _painted, _rect, _top, _tp3d

from TrailPrint3D import post_process
from TrailPrint3D.progress import WarningsOverlay
from TrailPrint3D.utils import drawn
from TrailPrint3D.utils.own_modes import MULTI, PAINT, SINGLE
from TrailPrint3D.utils.paint_picture import PICTURE_PROP

_OFF = {
    "show_water": False, "col_fActive": False, "col_cActive": False, "el_bActive": False, "show_roads": False,
    "el_xSkiActive": False,
}


def _draw(mode, elements, features=(), **settings):
    """The parts of a new map with *elements* drawn on it: [(kind, points in mm
    from the map's center, {height, roof})]."""
    plan = drawn.plan

    def at(south, west, north, east):
        return [
            {"kind": kind, **extra, "pts": [
                [(south + north) / 2 + y * (north - south) / 100, (west + east) / 2 + x * (east - west) / 100]
                for x, y in points
            ]} for kind, points, extra in ((*e, {})[:3] for e in elements)
        ]

    def plan_here(gen, tp3d):
        r = gen.runtime
        drawn.set_drawn(at(r.tbMinLat, r.tbMinLon, r.tbMaxLat, r.tbMaxLon))
        plan(gen, tp3d)

    drawn.set_drawn(at(51.0, 13.7, 51.1, 13.8))  # where exactly, only the map knows
    try:
        with patch.object(drawn, "plan", plan_here):
            return _generate(mode, list(features), **settings)
    finally:
        drawn.clear_drawn()


def _messages():
    return [m for m, _icon in WarningsOverlay._messages]


def _same(area, wanted, what, by=15.0):
    """Painted faces follow the map's own grid, so they are a bit off."""
    assert area.symmetric_difference(wanted).area < by, (what, area.symmetric_difference(wanted).area)


# ---------------------------------------------------------------------------
# What is kept
# ---------------------------------------------------------------------------


def test_only_what_can_be_built_is_kept():
    ring = [[47, 11], [47, 11.01], [47.01, 11.01]]
    kept = drawn.clean_drawn([
        {"kind": "forest", "pts": ring, "edit": {"parts": [3]}, "color": "red"},
        {"kind": "forest", "pts": ring[:2]}, {"kind": "river", "pts": ring[:2]},
        {"kind": "castle", "pts": ring}, {"kind": ["forest"], "pts": ring}, "forest", None,
        {"kind": "water", "pts": [*ring, [99, 11], ["47", 11], [float("nan"), 1], [1], None, [True, 1], [10 ** 400, 1]]},
        {"kind": "building", "pts": ring, "height": 5000, "roof": "onion"},
        {"kind": "building", "pts": ring, "height": "12", "roof": "flat"},
        {"kind": "building", "pts": ring, "height": -3, "roof": {}},
    ])
    assert kept == [
        {"kind": "forest", "pts": ring}, {"kind": "river", "pts": ring[:2]}, {"kind": "water", "pts": ring},
        {"kind": "building", "pts": ring, "height": 1000, "roof": "onion"},
        {"kind": "building", "pts": ring, "height": 10}, {"kind": "building", "pts": ring, "height": 10},
    ], kept
    assert drawn.clean_drawn("forest") == drawn.clean_drawn(None) == drawn.clean_drawn({"kind": "forest"}) == []
    assert len(drawn.clean_drawn([{"kind": "road", "pts": ring}] * 2001)) == 2000


def test_buildings_as_map_data():
    ring = [[47, 11], [47, 11.0004], [47.0002, 11.0004], [47.0002, 11]]
    drawn.set_drawn([{"kind": "building", "pts": ring, "height": 40, "roof": "dome"},
                     {"kind": "building", "pts": ring, "height": 40, "roof": "gabled"}])
    try:
        elements = drawn.building_data()["elements"]
    finally:
        drawn.clear_drawn()
    dome, gabled = (e for e in elements if e["type"] == "way")
    assert dome["nodes"][0] == dome["nodes"][-1] and len(dome["nodes"]) == 5
    # Half as high as the narrow side is wide.
    own._near(float(dome["tags"]["roof:height"]), 0.0002 * 111320 / 2, "dome", 0.01)
    assert gabled["tags"] == {"building": "yes", "height": "40.0", "roof:shape": "gabled"}, gabled["tags"]
    assert len({e["id"] for e in elements}) == len(elements) == 10 and max(e["id"] for e in elements) < 0
    assert drawn.building_data() is None


# ---------------------------------------------------------------------------
# On a map
# ---------------------------------------------------------------------------


def test_painted_areas_take_the_place_of_the_mapped_ones():
    parts = _draw(PAINT, [
        ("forest", _rect(-30, 10, 0, 40)), ("water", _rect(-10, 20, 20, 30)), ("glacier", _rect(30, 10, 40, 20)),
    ], [own._FOREST, own._CITY])
    lake = box(-10, 20, 20, 30)
    _same(_painted(parts, "WATER"), lake, "lake")
    # The lake was drawn later; the mapped wood in the south stays.
    _same(_painted(parts, "FOREST"), box(-30, 10, 0, 40).difference(lake).union(box(-40, -40, 40, -10)), "forest", 90)
    _same(_painted(parts, "GLACIER"), box(30, 10, 40, 20), "glacier")  # not turned on
    assert _painted(parts, "CITY").intersection(lake).area < 1
    notes = [n["text"] for n in post_process.generation_notes(parts["MAP"])]
    assert "Drawn by hand: Forest, Lake, Glacier" in notes, notes
    assert not own._open_edges(parts["MAP"])


def test_everything_drawn_with_all_elements_off():
    for mode in (PAINT, SINGLE, MULTI):
        parts = _draw(mode, [
            ("forest", _rect(-40, 10, -10, 40)), ("river", [(20, -45), (20, 45)]),
            ("road", [(-45, 30), (45, 30)]), ("building", _rect(30, -30, 40, -20), {"height": 60}),
            ("building", _rect(-40, -30, -30, -20), {"height": 60, "roof": "pyramidal"}),
        ], [own._FOREST, own._CITY, own._ROAD, own._RIVER, own._house(0, -30, 10, -20)], **_OFF)
        houses = _area(parts, "BUILDINGS")
        _same(houses, box(30, -30, 40, -20).union(box(-40, -30, -30, -20)), (mode, "houses"), 1)
        forest = _painted(parts, "FOREST") if mode == PAINT else _area(parts, "FOREST")
        road = LineString([(-45, 30), (45, 30)]).buffer(1.2)
        assert forest.difference(box(-40, 10, -10, 40).buffer(1 if mode == PAINT else 0.1)).area < 1, mode
        assert box(-40, 10, -10, 40).difference(road).difference(forest).area < 8, mode
        water = _painted(parts, "WATER") if mode == PAINT else _area(parts, "WATER")
        assert water.area > 20 and box(18, -47, 22, 47).covers(water), (mode, water.bounds)
        assert "CITY" not in parts and "ROADS" in parts
        for kind in parts:
            if kind != "TRAIL":
                assert not own._open_edges(parts[kind]), (mode, kind, own._open_edges(parts[kind]))


def test_drawn_building_takes_the_place_of_a_mapped_one():
    mapped = [own._house(-30, 20, -20, 30), own._house(20, 20, 30, 30)]
    full = _top(_generate(PAINT, mapped)["BUILDINGS"])
    low = _draw(PAINT, [("building", _rect(-35, 15, -15, 35), {"height": 20})], mapped)
    houses = _area(low, "BUILDINGS")
    _same(houses, box(-35, 15, -15, 35).union(box(20, 20, 30, 30)), "houses", 1)
    own._near(_top(low["BUILDINGS"]), full, "the other one's height")
    alone = _draw(PAINT, [("building", _rect(-35, 15, -15, 35), {"height": 20})], mapped, el_bActive=False)
    assert _top(alone["BUILDINGS"]) < full - 1
    _same(_area(alone, "BUILDINGS"), box(-35, 15, -15, 35), "alone", 1)


def test_drawn_road_joins_the_mapped_ones():
    parts = _draw(PAINT, [("road", [(-30, -45), (-30, 45)])], [own._ROAD])
    roads = _area(parts, "ROADS")
    for line in (LineString([(-30, -44), (-30, 44)]), LineString([(-45, 20), (45, 20)])):
        missing = line.difference(roads)
        assert missing.length < 4, missing  # where the trail is


def test_small_drawn_areas_are_kept():
    parts = _draw(PAINT, [("forest", _rect(-20, 20, -18, 22))], [], el_minArea=50)
    _same(_painted(parts, "FOREST"), box(-20, 20, -18, 22), "small wood", 2)


def test_minimum_part_width():
    parts = _draw(SINGLE, [("river", [(-40, 30), (40, 30)]), ("forest", _rect(-40, -40, -10, -10))],
                  [own._CITY], el_minPartWidth=1.2)
    water = _area(parts, "WATER")
    assert water.geom_type == "Polygon" and water.area > 80 * 1.1, water.area
    for kind in ("WATER", "FOREST", "CITY", "MAP"):
        assert not own._open_edges(parts[kind]), kind
    assert _area(parts, "CITY").distance(_area(parts, "FOREST")) > 0.09
    assert parts["MAP"].get(PICTURE_PROP)


def test_what_is_not_on_the_map_is_named():
    parts = _draw(PAINT, [("forest", _rect(200, 200, 220, 220)), ("building", _rect(0, 300, 9, 309))], [own._CITY])
    assert "2 drawn elements lie outside the map: Forest, Building" in _messages(), _messages()
    assert _painted(parts, "FOREST").is_empty and "BUILDINGS" not in parts
    _draw(PAINT, [("road", [(0, 300), (9, 309)])], [own._CITY])
    assert "A drawn element lies outside the map: Road" in _messages(), _messages()


def test_without_map_data():
    with patch.object(own, "_fake_overpass", lambda *_args, **_kwargs: None):
        try:
            _draw(PAINT, [
                ("forest", _rect(-40, 10, -10, 40)), ("road", [(-45, 30), (45, 30)]),
                ("building", _rect(20, 20, 30, 30)),
            ])
        except AssertionError as error:  # own._generate() wants a map without one
            assert "Failed to fetch" in str(error), error
    parts = {o["Object type"]: o for o in bpy.data.objects if o.get("Object type")}
    _same(_painted(parts, "FOREST"), box(-40, 10, -10, 40), "forest", 40)
    assert "ROADS" in parts and "BUILDINGS" in parts
    assert any("Failed to fetch" in m for m in _messages()), _messages()


def test_on_land_cover():
    from shapely.affinity import translate

    from TrailPrint3D.utils.generation import elements, orchestrator

    def areas(gen, _tp3d):
        at = gen.runtime.mapObject.matrix_world.translation
        return {"forest": translate(box(-40, -40, 40, -10), at.x, at.y)}

    with patch.object(elements, "_landcover_polygons", side_effect=areas), \
            patch.object(orchestrator, "_rg_start_satellite_prefetch"), \
            patch.object(orchestrator, "_rg_create_satellite_plane"):
        parts = _draw(MULTI, [
            ("water", _rect(-10, -45, 10, 20)), ("forest", _rect(20, 20, 40, 40)), ("road", [(-45, 30), (45, 30)]),
            ("building", _rect(-30, 10, -20, 20)),
        ], elementSource="WORLDCOVER", col_lcForestActive=True, col_lcWaterActive=False)
    lake = box(-10, -45, 10, 20)
    _same(_area(parts, "FOREST"), box(-40, -40, 40, -10).difference(lake).union(box(20, 20, 40, 40)), "forest", 20)
    _same(_area(parts, "WATER"), lake, "lake", 5)
    assert "ROADS" in parts and "BUILDINGS" in parts


def test_ocean_leaves_room():
    from TrailPrint3D.utils.dataclasses import GenerationContext

    gen = GenerationContext(settings=None, elevation=None, jmap=None)
    gen.runtime.drawnRegions = {"FOREST": box(0, 0, 5, 5), "WATER": box(20, 0, 25, 5)}
    left = drawn.beside_ocean(gen, [box(-10, -10, 10, 10), box(19, -1, 21, 6)])
    own._near(sum(p.area for p in left), 400 - 25 + 14 - 5, "ocean")
    gen.runtime.drawnRegions = {}
    assert drawn.beside_ocean(gen, [box(0, 0, 1, 1)]) == [box(0, 0, 1, 1)]


_only = os.environ.get("TP3D_TESTS", "")
for _name, _test in list(globals().items()):
    if _name.startswith("test_") and callable(_test) and _only in _name:
        own._run(_name, _test)

own._TEMP_DIR.cleanup()
print(f"\n{own._passed} passed, {own._failed} failed")
if own._failed:
    raise SystemExit(1)
