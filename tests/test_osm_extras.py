"""Tests for the OSM "Extras" element group (utils/osm/extras.py).

Covers:
  - the extras table is wired everywhere it has to be (color roles in every
    built-in style, texture material names / raster order, overlap
    priority, ui_state composite + advanced fields, the picker JS mirror)
  - Overpass union query + classification (extras ride on top of the
    classic kinds, tunnels / route relations / yard tracks are left out)
  - line vs. area rules and ribbon widths
  - the "extras" composite chip: toggle, bootstrap, fetch-progress item
  - Greenspace now includes vineyards / orchards (and its cache key moved)
  - end-to-end: a full offline generation (synthetic elevation + synthetic
    Overpass response) in every element mode builds every extra kind with
    its own material, and the line extras come out at Line Width

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_osm_extras.py
"""

import math
import os
import re
import sys
import tempfile
import traceback

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_RESOURCES_DIR = os.path.join(os.path.dirname(__file__), "Resources")

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import constants as const
from TrailPrint3D.progress import WarningsOverlay
from TrailPrint3D.props import set_road_active
from TrailPrint3D.utils import color_styles, own_modes, ui_state
from TrailPrint3D.utils import elevation as _elevation_module
from TrailPrint3D.utils.dataclasses import GenerationContext
from TrailPrint3D.utils.generation import elements as _elements
from TrailPrint3D.utils.osm import extras, fetch_group, fetch_utils, trees
from TrailPrint3D.utils.osm.roads import TIER_TAGS

# Synthetic Overpass data must never land in the user's real cache.
_TEMP_DIR = tempfile.TemporaryDirectory()
const.overpass_cache_dir = os.path.join(_TEMP_DIR.name, "overpass")

_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:  # noqa: BLE001 - keep the suite running
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _tp3d():
    return bpy.context.scene.tp3d


def _all_extras_off(tp3d):
    tp3d.show_extras = False
    for flag in extras.SUB_FLAGS:
        setattr(tp3d, flag, False)
    tp3d.el_xSkiDifficulty = False
    extras.kind_active(tp3d, "SKISLOPE")  # re-sync Color by Difficulty
    tp3d.show_roads = False
    tp3d.el_sRailwayActive = False
    _clear_custom(tp3d)
    # The custom-slot tests set colors -- don't leave a modified palette for
    # whatever test file runs next.
    color_styles.set_scene_colors(tp3d, color_styles.style_colors(tp3d.color_style))


def _clear_custom(tp3d):
    ui_state.apply_custom_osm_update(
        tp3d, {"count": 0, "slots": [dict(ui_state._CUSTOM_OSM_DEFAULTS)] * 5}
    )


def _set_custom(tp3d, slots):
    """slots: list of dicts (name/geometry/tags/...) -> slots 0..n-1 in use."""
    _clear_custom(tp3d)
    for i, values in enumerate(slots):
        ui_state.apply_custom_osm_update(tp3d, {"action": "add"})
        for field, value in values.items():
            ui_state.apply_custom_osm_update(
                tp3d, {"action": "set", "index": i, "field": field, "value": value}
            )


# ---------------------------------------------------------------------------
# Table wiring
# ---------------------------------------------------------------------------


def test_every_kind_has_color_role_in_every_style():
    for kind in extras.EXTRA_KIND_NAMES:
        assert kind in color_styles.ROLE_NAMES, kind
        assert hasattr(_tp3d(), color_styles.ROLE_ATTRS[kind]), kind
        for style, (_label, _desc, colors) in color_styles.BUILT_IN_STYLES.items():
            # Custom slots are not part of a palette -- their own default.
            if kind in color_styles.CUSTOM_ROLES:
                assert kind not in colors, (style, kind)
                assert kind in color_styles.CUSTOM_DEFAULT_COLORS, kind
            else:
                assert kind in colors, (style, kind)


def test_every_kind_has_texture_material_and_raster_slot():
    for kind in extras.EXTRA_KIND_NAMES:
        assert const._KIND_MATERIAL_NAME[kind] == kind
        assert const._RASTER_ORDER.count(kind) == 1, kind
    order = const._RASTER_ORDER
    # Ski Area lowest, lines above water, roads/trail still on top.
    assert order[0] == "SKIAREA"
    assert order.index("SKISLOPE") > order.index("WATER")
    assert order.index("SKILIFT") < order.index("ROADS")
    # Broad landuse under specific covers, so a park inside a residential
    # area stays green (same ranking as _terrain_priority_order, inverted).
    assert order.index("CITY") < order.index("GREENSPACE") < order.index("FOREST") < order.index("WATER")


def test_every_kind_is_in_overlap_priority():
    order = _elements._terrain_priority_order()
    assert len(order) == len(set(order))
    for kind in extras.EXTRA_KIND_NAMES:
        assert kind.lower() in order, kind
    assert order.index("skilift") < order.index("water")
    assert order.index("skislope") < order.index("skiarea")
    assert order.index("forest") < order.index("skiarea")
    # The sea outranks all land, water and lines outrank the sea.
    assert order.index("water") + 1 == order.index("ocean")
    assert order.index("ocean") < min(order.index(k) for k in ("sports", "golf", "beach", "forest", "city"))
    # One order for every element mode: the texture's, from its end.
    assert order == [k.lower() for k in reversed(const._RASTER_ORDER) if k not in ("ROADS", "TRAIL")]
    assert order.index("water") < order.index("forest") < order.index("greenspace") < order.index("city")


def test_sub_flags_and_ui_state_composite():
    assert set(extras.SUB_FLAGS) | {extras.RAILWAY_FLAG} == {x.flag for x in extras.EXTRA_KINDS}
    assert extras.RAILWAY_FLAG not in extras.SUB_FLAGS
    flags, bootstrap = ui_state._ELEMENT_COMPOSITE_FLAGS["extras"]
    assert tuple(flags) == extras.SUB_FLAGS
    assert tuple(bootstrap) == extras.BOOTSTRAP_FLAGS
    assert ui_state._COMPOSITE_MASTER_FLAGS["extras"] == extras.MASTER_FLAG
    for flag in extras.SUB_FLAGS:
        assert flag in ui_state._ATTR_TO_ADVANCED_KEY, flag
    for attr in ("ownSkiWidth", "ownSkiHeight", "ownRunwayWidth", "ownRunwayHeight", "ownWallHeight", "el_xWallMultiplier", "el_xArea"):
        assert attr in ui_state._ATTR_TO_ADVANCED_KEY, attr


def test_picker_js_mirrors_sub_flags():
    root = os.path.join(_REPO_ROOT, "TrailPrint3D", "assets")
    # The page has its own order (SUB_FLAGS only ever grows at its end).
    expected = sorted(ui_state._ATTR_TO_ADVANCED_KEY[f] for f in extras.SUB_FLAGS)
    with open(os.path.join(root, "element_status.js"), encoding="utf-8") as fh:
        status_js = fh.read()
    match = re.search(r"extras: \{ subflags: \[([^\]]*)\], bootstrap: \[([^\]]*)\]", status_js)
    assert match, "TP3D_COMPOSITE_FLAGS.extras missing"
    assert sorted(re.findall(r"'(\w+)'", match.group(1))) == expected
    assert re.findall(r"'(\w+)'", match.group(2)) == [
        ui_state._ATTR_TO_ADVANCED_KEY[f] for f in extras.BOOTSTRAP_FLAGS
    ]
    assert "['extras', 'Extras']" in status_js
    roads = re.search(r"roads: \{ subflags: \[([^\]]*)\]", status_js)
    assert re.findall(r"'(\w+)'", roads.group(1)) == [
        ui_state._ROAD_ID_TO_ADVANCED_KEY[r] for r in ui_state._road_subflags()
    ]
    with open(os.path.join(root, "settings_modal.js"), encoding="utf-8") as fh:
        modal_js = fh.read()
    block = modal_js[modal_js.index("    extras: { checkboxes"):]
    block = block[: block.index("    ] }")]
    assert sorted(re.findall(r"key: '(\w+)'", block)) == expected
    assert os.path.exists(os.path.join(root, "prog_extras.svg"))


# ---------------------------------------------------------------------------
# Query + classification
# ---------------------------------------------------------------------------


def _way(wid, tags, nodes=(1, 2)):
    return {"type": "way", "id": wid, "tags": tags, "nodes": list(nodes)}


def test_union_query_contains_extras_and_vineyards():
    settings = fetch_utils.OsmFetchSettings(0, 1, 10.0, {}, False, False, False)
    query = fetch_group._build_union_query(
        46, 7, 46.1, 7.1, ["GREENSPACE", "SKISLOPE", "RAILWAY", "RUNWAY"], settings
    )
    assert 'way["piste:type"="downhill"]' in query
    assert '["tunnel"!~' in query
    assert 'way["aeroway"="runway"]' in query
    assert 'way["landuse"~"^(vineyard|orchard)$"]' in query
    # Not requested -> not queried.
    assert "aerialway" not in query and "golf_course" not in query
    # Only extras requested still yields a query.
    assert fetch_group._build_union_query(46, 7, 46.1, 7.1, ["GOLF"], settings)


def test_classify_extras_on_top_of_classic_kinds():
    track_piste = _way(1, {"highway": "track", "piste:type": "downhill"})
    active = ["STREETS", "SKISLOPE", "SKINORDIC"]
    assert fetch_group._classify_element(track_piste, active) == "STREETS"
    assert extras.classify(track_piste, active) == ["SKISLOPE"]
    assert extras.classify(track_piste, ["STREETS"]) == []


def test_classify_exclusions():
    k = list(extras.EXTRA_KIND_NAMES)
    assert extras.classify(_way(1, {"railway": "rail"}), k) == ["RAILWAY"]
    assert extras.classify(_way(2, {"railway": "rail", "tunnel": "yes"}), k) == []
    assert extras.classify(_way(3, {"railway": "rail", "service": "yard"}), k) == []
    assert extras.classify(_way(4, {"railway": "abandoned"}), k) == []
    route = {"type": "relation", "id": 5, "tags": {"type": "route", "piste:type": "nordic"}}
    assert extras.classify(route, k) == []
    mp = {"type": "relation", "id": 6, "tags": {"type": "multipolygon", "piste:type": "downhill"}}
    assert extras.classify(mp, k) == ["SKISLOPEAREA"]
    assert extras.classify(_way(7, {"aerialway": "chair_lift"}), k) == ["SKILIFT"]
    assert extras.classify(_way(8, {"aerialway": "goods"}), k) == []
    assert extras.classify(_way(9, {"aerialway": "zip_line"}), k) == []
    assert extras.classify(_way(10, {"leisure": "track"}), k) == ["SPORTS"]
    assert extras.classify(_way(11, {"natural": "sand"}), k) == ["BEACH"]
    assert extras.classify({"type": "node", "id": 12, "tags": {"natural": "beach"}}, k) == []


def test_ski_slopes_by_difficulty():
    """Color by Difficulty: novice / intermediate / advanced+expert /
    freeride+extreme pistes become their own kinds; SKISLOPE keeps easy
    and untagged ones. Off, SKISLOPE takes every piste."""
    tp3d = _tp3d()
    tp3d.show_extras = True
    tp3d.el_xSkiActive = True

    def piste(wid, difficulty=None):
        tags = {"piste:type": "downhill"}
        if difficulty:
            tags["piste:difficulty"] = difficulty
        return _way(wid, tags)

    def active():
        return [x.kind for x in extras.EXTRA_KINDS if extras.kind_active(tp3d, x.kind)]

    try:
        tp3d.el_xSkiDifficulty = False
        kinds = active()
        assert "SKISLOPE" in kinds
        assert not set(extras.DIFFICULTY_KINDS) & set(kinds), kinds
        assert extras.classify(piste(1, "intermediate"), kinds) == ["SKISLOPE"]
        assert extras.cache_signature("SKISLOPE") == ""
        assert extras.overpass_filters(["SKISLOPE"]) == list(extras.EXTRAS_BY_KIND["SKISLOPE"].filters)

        tp3d.el_xSkiDifficulty = True
        kinds = active()
        assert set(extras.DIFFICULTY_KINDS) <= set(kinds), kinds
        expected = {
            None: "SKISLOPE",
            "easy": "SKISLOPE",
            "novice": "SKINOVICE",
            "intermediate": "SKIINTERMEDIATE",
            "advanced": "SKIADVANCED",
            "expert": "SKIADVANCED",
            "freeride": "SKIFREERIDE",
            "extreme": "SKIFREERIDE",
        }
        for i, (difficulty, kind) in enumerate(expected.items()):
            assert extras.classify(piste(i, difficulty), kinds) == [kind], (difficulty, kind)
        # Areas aren't colored by difficulty; route relations stay out.
        mp = {"type": "relation", "id": 50, "tags": {
            "type": "multipolygon", "piste:type": "downhill", "piste:difficulty": "advanced"}}
        assert extras.classify(mp, kinds) == []
        assert extras.classify(mp, [*kinds, "SKISLOPEAREA"]) == ["SKISLOPEAREA"]
        route = {"type": "relation", "id": 51, "tags": {
            "type": "route", "piste:type": "downhill", "piste:difficulty": "advanced"}}
        assert extras.classify(route, kinds) == []
        # Its own cache files, and Overpass filters for exactly its share.
        assert extras.cache_signature("SKISLOPE") == "bydifficulty"
        assert fetch_utils.cache_kind_version("SKISLOPE") != "SKISLOPE"
        slope = " ".join(extras.overpass_filters(["SKISLOPE"]))
        assert '["piste:difficulty"!~"^(novice|intermediate|advanced|expert|freeride|extreme)$"]' in slope
        adv = " ".join(extras.overpass_filters(["SKIADVANCED"]))
        assert '["piste:difficulty"~"^(advanced|expert)$"]' in adv
        # Lines, in the overlap priority and with a color in every style
        # (test_every_kind_* cover the rest).
        for kind in extras.DIFFICULTY_KINDS:
            assert extras.is_line_kind(kind), kind
        # Off again with Ski Slopes off: no difficulty kind either.
        tp3d.el_xSkiActive = False
        assert not set(extras.DIFFICULTY_KINDS) & set(active())
    finally:
        _all_extras_off(tp3d)


def test_slope_areas():
    """A slope drawn as an area is SKISLOPEAREA (on with Ski Areas), its
    outline no slope line; a closed way without area=yes stays a line."""
    tp3d = _tp3d()
    lines = ["SKISLOPE", "SKINORDIC", *extras.DIFFICULTY_KINDS]
    k = [*lines, "SKISLOPEAREA"]
    ring = (1, 2, 3, 1)
    slope = {"piste:type": "downhill"}
    assert extras.classify(_way(1, slope, ring), k) == ["SKISLOPE"]
    assert extras.classify(_way(2, {**slope, "area": "yes"}, ring), k) == ["SKISLOPEAREA"]
    assert extras.classify(_way(3, {**slope, "area": "yes"}), k) == ["SKISLOPE"]
    assert extras.classify(_way(4, {"piste:type": "sled", "area": "yes"}, ring), k) == []

    relation = {"type": "relation", "id": 9, "tags": {**slope, "type": "multipolygon"},
                "members": [{"type": "way", "ref": r, "role": "outer"} for r in (5, 6, 7)]}
    outline = _way(5, slope)
    nordic = _way(6, {"piste:type": "nordic"})  # a trail along the edge stays
    plain = _way(7, {})
    other = _way(8, slope)
    answer = [relation, outline, nordic, plain, other]
    assert extras.slope_edges(answer) == {5}
    assert [e["id"] for e in extras.split_response("SKISLOPE", answer)] == [8]
    assert [e["id"] for e in extras.split_response("SKINORDIC", answer)] == [6]
    assert extras.split_response("SKISLOPEAREA", answer) is answer
    # The same split of one combined answer.
    edges = extras.slope_edges(answer)
    assert [extras.classify(e, k, edges) for e in answer] == [
        ["SKISLOPEAREA"], [], ["SKINORDIC"], [], ["SKISLOPE"]]
    assert fetch_utils.cache_kind_version("SKISLOPE") != "SKISLOPE"

    try:
        tp3d.show_extras = True
        tp3d.el_xSkiAreaActive = True
        assert extras.kind_active(tp3d, "SKISLOPEAREA") and extras.kind_active(tp3d, "SKIAREA")
        tp3d.el_xSkiAreaActive = False
        tp3d.el_xSkiActive = True
        assert not extras.kind_active(tp3d, "SKISLOPEAREA")
        tp3d.el_minArea = 5
        assert extras.area_threshold(tp3d, "SKISLOPEAREA") == 0
        assert extras.area_threshold(tp3d, "PLAZA") == 5
    finally:
        tp3d.el_minArea = 0
        _all_extras_off(tp3d)


def test_squares():
    k = ["PLAZA"]
    ring = (1, 2, 3, 1)
    area = {"highway": "pedestrian", "area": "yes"}
    assert extras.classify(_way(1, area, ring), k) == k
    assert extras.classify(_way(2, {"area:highway": "footway"}, ring), k) == k
    assert extras.classify({"type": "relation", "id": 3, "tags": {
        "type": "multipolygon", "highway": "pedestrian"}}, k) == k
    assert extras.classify(_way(4, {"highway": "pedestrian"}, ring), k) == []  # a street in a ring
    assert extras.classify(_way(5, {"place": "square"}, ring), k) == []
    for extra in ({"tunnel": "yes"}, {"indoor": "yes"}, {"layer": "-1"}):
        assert extras.classify(_way(6, {**area, **extra}, ring), k) == [], extra
    assert extras.classify(_way(7, {**area, "layer": "1"}, ring), k) == k
    settings = fetch_utils.OsmFetchSettings(0, 1, 10.0, {}, False, False, False)
    query = fetch_group._build_union_query(46, 7, 46.1, 7.1, k, settings)
    assert 'way["area:highway"~"^(pedestrian|footway)$"]' in query
    limits = {key: limit for key, _on, limit, *_rest in extras.coloring_entries(100)}
    assert limits["plaza"] == const.PLAZA_MAXSIZE and limits["beach"] == 100


def test_squares_replace_their_streets():
    """With Squares on, a pedestrian area isn't drawn as a street as well."""
    from unittest.mock import patch

    from TrailPrint3D.utils.osm import fetch_solo

    tp3d = _tp3d()
    nodes = [{"type": "node", "id": i, "lat": 46.0 + i / 1000, "lon": 7.0} for i in (1, 2, 3)]
    data = {"elements": [*nodes, _way(1, {"highway": "pedestrian", "area": "yes"}, (1, 2, 3, 1)),
                         _way(2, {"highway": "pedestrian"})]}
    saved = tp3d.sMapInKm
    try:
        with patch.object(fetch_solo, "fetch_osm_data", return_value=data):
            def count():
                tiers = fetch_solo.fetch_tier_polylines(
                    46.0, 7.0, 46.1, 7.1, {"pedestrian": {"pedestrian"}}, {"pedestrian": True},
                    False, frozenset())
                return len(tiers["pedestrian"])
            tp3d.show_extras = True
            tp3d.el_xPlazaActive = False
            tp3d.sMapInKm = 5
            assert count() == 2
            tp3d.el_xPlazaActive = True
            assert count() == 1
            tp3d.sMapInKm = const.PLAZA_MAXSIZE + 1  # too big for squares
            assert count() == 2
    finally:
        tp3d.sMapInKm = saved
        _all_extras_off(tp3d)


def test_railways_beside_roads():
    """Railways win where they cross a road; separate pieces keep the cut
    tolerance to each other."""
    from types import SimpleNamespace

    from shapely.geometry import box

    gen = SimpleNamespace(
        elevation=SimpleNamespace(el_sCutTolerance=0.2), runtime=SimpleNamespace(sScaleHor=10.0))
    road, rail = box(-5, -0.5, 5, 0.5), box(-0.5, -5, 0.5, 5)
    left = _elements._beside_railways(gen, {"_line_polys": {"RAILWAY": rail}}, road, False)
    assert math.isclose(left.area, 9.0, abs_tol=1e-6)
    left = _elements._beside_railways(gen, {"_line_polys": {"RAILWAY": rail}}, road, True)
    assert math.isclose(left.area, 8.6, abs_tol=1e-6)
    assert _elements._beside_railways(gen, {}, road, True) is road
    assert _elements._beside_railways(gen, {"_line_polys": {"RAILWAY": road}}, road, False) is None


def test_railways_as_roads():
    tp3d = _tp3d()
    saved = tp3d.el_sMultiplier, tp3d.el_sEnforceMinWidth, tp3d.el_sHeight
    try:
        tp3d.el_sEnforceMinWidth = False
        tp3d.el_sMultiplier = 2.0
        assert math.isclose(extras.line_width(tp3d, "RAILWAY", 100.0), 2 * 3 * 0.2 * 100 * 0.01 * 2, rel_tol=1e-6)
        assert not extras.railways_widened(tp3d, 1.0)
        tp3d.el_sEnforceMinWidth = True
        assert math.isclose(extras.line_width(tp3d, "RAILWAY", 1.0), 0.4, rel_tol=1e-6)
        assert extras.railways_widened(tp3d, 1.0)
        tp3d.el_sHeight = 0.7
        assert math.isclose(extras.line_height(tp3d, "RAILWAY"), 0.7, rel_tol=1e-6)
    finally:
        tp3d.el_sMultiplier, tp3d.el_sEnforceMinWidth, tp3d.el_sHeight = saved


def test_city_walls():
    settings = fetch_utils.OsmFetchSettings(0, 1, 10.0, {}, False, False, False)
    query = fetch_group._build_union_query(46, 7, 46.1, 7.1, ["CITYWALL"], settings)
    assert 'way["barrier"~"^(wall|city_wall|retaining_wall)$"]' in query
    assert 'way["historic"~"^(citywalls|wall)$"]' in query
    k = ["CITYWALL"]
    for tags in ({"barrier": "wall"}, {"barrier": "city_wall"}, {"barrier": "retaining_wall"},
                 {"historic": "citywalls"}, {"historic": "wall"}):
        assert extras.classify(_way(1, tags), k) == ["CITYWALL"], tags
    assert extras.classify(_way(2, {"barrier": "fence"}), k) == []
    assert extras.classify(_way(3, {"historic": "castle"}), k) == []
    # A ring wall around an old town is still a line, not a filled area.
    assert extras.is_line_way("CITYWALL", {"barrier": "city_wall"}, closed=True)
    assert extras.chip_key("CITYWALL") == "extras"
    assert "el_xCityWallActive" in extras.SUB_FLAGS


def test_greenspace_classifies_vineyards():
    for landuse in ("vineyard", "orchard"):
        el = _way(1, {"landuse": landuse})
        assert fetch_group._classify_element(el, ["GREENSPACE"]) == "GREENSPACE"


def test_greenspace_cache_key_versioned():
    assert fetch_utils.cache_kind_version("GREENSPACE") != "GREENSPACE"
    assert fetch_utils.cache_kind_version("FOREST") == "FOREST"
    settings = fetch_utils.OsmFetchSettings(0, 1, 10.0, {}, False, False, False)
    bbox = (46.0, 7.0, 46.1, 7.1)
    assert fetch_group._make_cache_path(bbox, "GREENSPACE", settings) != (
        fetch_group._make_cache_path(bbox, "FOREST", settings)
    )


def test_combined_fetch_splits_one_way_into_two_kinds():
    from unittest.mock import patch

    data = {
        "elements": [
            {"type": "node", "id": 1, "lat": 46.0, "lon": 7.0},
            {"type": "node", "id": 2, "lat": 46.01, "lon": 7.0},
            _way(10, {"highway": "track", "piste:type": "downhill"}),
        ]
    }
    settings = fetch_utils.OsmFetchSettings(
        1, 1, 10.0, {t: t == "track" for t in TIER_TAGS}, False, False, False
    )
    with patch.object(fetch_group, "_overpass_request", return_value=data):
        result = fetch_group.fetch_osm_combined(
            (46.0, 7.0, 46.1, 7.1), ["STREETS", "SKISLOPE"], settings=settings
        )
    for kind in ("STREETS", "SKISLOPE"):
        elements = result[kind][0]["elements"]
        assert any(e["id"] == 10 for e in elements if e["type"] == "way"), kind
        assert sum(e["type"] == "node" for e in elements) == 2, kind


# ---------------------------------------------------------------------------
# Geometry rules
# ---------------------------------------------------------------------------


def test_closed_way_rules():
    assert not extras.closed_way_is_area("SKISLOPE", {"piste:type": "downhill"})
    assert extras.closed_way_is_area("SKISLOPE", {"area": "yes"})
    assert extras.closed_way_is_area("BEACH", {})
    assert extras.is_line_way("RAILWAY", {}, closed=True)
    assert not extras.is_line_way("SKISLOPE", {"area": "yes"}, closed=True)
    assert extras.is_line_way("SPORTS", {"leisure": "track"}, closed=False)
    assert not extras.is_line_way("GOLF", {}, closed=True)
    assert not extras.is_line_way("FOREST", {}, closed=False)


def test_ribbon_half_width():
    assert extras.ribbon_half_width("SKISLOPE", {}, 10.0, 0.6) == 0.3
    # 60 m runway at 10 mm/km = 0.6 mm wide -> wider than a 0.4 mm line.
    assert math.isclose(extras.ribbon_half_width("RUNWAY", {"width": "60"}, 10.0, 0.4), 0.3)
    # Never thinner than Line Width.
    assert extras.ribbon_half_width("RUNWAY", {"width": "60"}, 1.0, 0.6) == 0.3
    # Missing / unparseable width -> 45 m default.
    assert math.isclose(extras.ribbon_half_width("RUNWAY", {"width": "wide"}, 100.0, 0.1), 2.25)
    assert math.isclose(extras.ribbon_half_width("RUNWAY", {"width": "50 m"}, 100.0, 0.1), 2.5)


def test_city_walls_use_their_real_width():
    def width_m(tags, multiplier=1.0):
        # 1000 mm per km: 1 mm is 1 m. Line Width (0.6) plays no part.
        return 2 * extras.ribbon_half_width("CITYWALL", tags, 1000.0, 0.6, multiplier)

    for tags, expected in (
        ({"barrier": "city_wall"}, 2.0),
        ({"historic": "citywalls"}, 2.0),
        ({"barrier": "wall"}, 0.5),
        ({"barrier": "retaining_wall"}, 0.5),
        ({}, 0.5),
        ({"barrier": "wall", "width": "3"}, 3.0),
        ({"barrier": "wall", "width": "1,5 m"}, 1.5),
        # Not metres, or no wall's width: ignored.
        ({"barrier": "wall", "width": "30 cm"}, 0.5),
        ({"barrier": "city_wall", "width": "40"}, 2.0),
        ({"barrier": "city_wall", "width": "6'"}, 2.0),
    ):
        assert math.isclose(width_m(tags), expected), (tags, width_m(tags))
    assert math.isclose(width_m({"barrier": "city_wall"}, 3.0), 6.0)
    # Never an empty shape, however small the scale.
    assert math.isclose(2 * extras.ribbon_half_width("CITYWALL", {}, 1.0, 0.6), 0.02)


def test_slope_kind_in_the_preview():
    for difficulty, kind in ((None, "SKISLOPE"), ("easy", "SKISLOPE"), ("novice", "SKINOVICE"),
                             ("intermediate", "SKIINTERMEDIATE"), ("expert", "SKIADVANCED"),
                             ("extreme", "SKIFREERIDE")):
        assert extras.slope_kind({"piste:difficulty": difficulty} if difficulty else {}) == kind, difficulty


# ---------------------------------------------------------------------------
# Composite chip
# ---------------------------------------------------------------------------


def test_extras_toggle_and_fetch_items():
    from unittest.mock import patch

    tp3d = _tp3d()
    _all_extras_off(tp3d)
    with patch.object(ui_state, "save_generator_settings", lambda _t: None):
        assert ui_state.build_element_toggle_states(tp3d)["extras"] is False
        ui_state.apply_element_toggle(tp3d, "extras")
        assert tp3d.show_extras
        assert not any(getattr(tp3d, f) for f in extras.SUB_FLAGS)  # nothing ticked by itself
        assert ui_state.build_element_toggle_states(tp3d)["extras"] is True
        tp3d.el_xGolfActive = True
        tp3d.el_xSkiActive = True
        ui_state.apply_element_toggle(tp3d, "extras")  # off: remembers the mix
        assert not tp3d.show_extras and tp3d.el_xGolfActive
        remembered = ui_state.build_composite_remembered_state(tp3d)["extras"]
        assert remembered["elXGolfActive"] and remembered["elXSkiActive"]

    tp3d.show_extras = True
    keys = [i["key"] for i in ui_state.build_fetch_items(map_km=10)]
    assert keys.count("extras") == 1
    assert "extras" not in [i["key"] for i in ui_state.build_fetch_items(map_km=const.EXTRAS_MAXSIZE + 1)]
    tp3d.show_extras = False
    assert "extras" not in [i["key"] for i in ui_state.build_fetch_items(map_km=10)]
    _all_extras_off(tp3d)


def test_railways_are_a_roads_subcategory():
    from unittest.mock import patch

    from TrailPrint3D.props import any_road_active

    tp3d = _tp3d()
    _all_extras_off(tp3d)
    for road_id in TIER_TAGS:
        set_road_active(tp3d, road_id, False)
    assert ui_state._road_subflags()[-1] == extras.RAILWAY_ROAD_ID
    assert extras.chip_key("RAILWAY") == "roads" and extras.chip_key("SKILIFT") == "extras"
    tp3d.el_sRailwayActive = True
    assert not extras.kind_active(tp3d, "RAILWAY")  # Roads master off
    tp3d.show_extras = True
    assert not extras.kind_active(tp3d, "RAILWAY")  # Extras master is not its master
    tp3d.show_extras = False
    tp3d.show_roads = True
    assert extras.kind_active(tp3d, "RAILWAY")
    assert not any_road_active(tp3d)  # no road fetch just for railways
    keys = [i["key"] for i in ui_state.build_fetch_items(map_km=10)]
    assert "roads" in keys and "extras" not in keys
    state = ui_state.build_advanced_settings_state(tp3d)
    assert state["elSRailwayActive"] is True
    with patch.object(ui_state, "save_generator_settings", lambda _t: None):
        ui_state.apply_element_toggle(tp3d, "roads")  # off: remembers railways
        assert not tp3d.show_roads and tp3d.el_sRailwayActive
        assert ui_state.build_composite_remembered_state(tp3d)["roads"]["elSRailwayActive"]
    _all_extras_off(tp3d)


def test_coloring_elements_include_extras():
    tp3d = _tp3d()
    _all_extras_off(tp3d)
    rows = {r[0]: r for r in ui_state.coloring_elements()}
    for kind in extras.EXTRA_KIND_NAMES:
        assert kind.lower() in rows
    assert not rows["skislope"][1](tp3d)
    tp3d.show_extras = True
    tp3d.el_xSkiActive = True
    assert rows["skislope"][1](tp3d) and rows["skilift"][1](tp3d) and rows["skinordic"][1](tp3d)
    assert not rows["railway"][1](tp3d)
    tp3d.show_roads = True
    tp3d.el_sRailwayActive = True
    assert rows["railway"][1](tp3d)
    _all_extras_off(tp3d)


# ---------------------------------------------------------------------------
# Custom OSM elements
# ---------------------------------------------------------------------------


def test_custom_rule_parser():
    from TrailPrint3D.utils.osm import custom_osm as c

    parsed = c.parse_rules("natural=beach\nleisure=pitch, sport=tennis; landuse=vineyard|orchard\nhistoric, ruins!=no")
    assert parsed.ok and not parsed.warning, parsed
    assert len(parsed.rules) == 4
    filters = c.overpass_filters(parsed.rules, "AREA")
    assert 'way["natural"="beach"]' in filters
    assert 'relation["natural"="beach"]["type"="multipolygon"]' in filters
    assert 'way["leisure"="pitch"]["sport"="tennis"]' in filters
    assert 'way["landuse"~"^(vineyard|orchard)$"]' in filters
    assert 'way["historic"]["ruins"!="no"]' in filters
    assert c.overpass_filters(parsed.rules, "LINE") == [f for f in filters if f.startswith("way")]
    assert c.matches(parsed.rules, {"leisure": "pitch", "sport": "tennis"})
    assert not c.matches(parsed.rules, {"leisure": "pitch", "sport": "soccer"})
    assert c.matches(parsed.rules, {"historic": "castle"})  # ruins missing counts as != no
    assert not c.matches(parsed.rules, {"historic": "castle", "ruins": "no"})
    assert c.overpass_filters(c.parse_rules("name=St. Ann").rules, "LINE") == ['way["name"="St. Ann"]']
    assert c.overpass_filters(c.parse_rules("a=x.y|z").rules, "LINE") == ['way["a"~"^(x[.]y|z)$"]']
    # Errors -- including attempts to break out of the quoted filter.
    for bad in ("", "   ", 'natural="beach"', 'natural=beach"];out;', "a b=c",
                "railway!=abandoned", "natural=", "na[me]=x", "a=b\\c"):
        assert c.parse_rules(bad).error, bad
    assert "building" in c.parse_rules("building").warning
    assert not c.parse_rules("building=yes").warning
    assert c.signature(parsed.rules, "AREA") != c.signature(parsed.rules, "LINE")


def test_custom_slot_activation_and_registry():
    tp3d = _tp3d()
    _all_extras_off(tp3d)
    _set_custom(tp3d, [
        {"name": "Parking", "geometry": "AREA", "tags": "amenity=parking", "area": 2.5},
        {"name": "Fences", "geometry": "LINE", "tags": "barrier=fence", "width": 0.9},
        {"name": "Broken", "tags": 'natural="x"'},
    ])
    assert tp3d.custom_osm_count == 3
    assert not extras.kind_active(tp3d, "CUSTOM1")  # Extras master + Custom off
    tp3d.show_extras = True
    tp3d.el_xCustomActive = True
    assert extras.kind_active(tp3d, "CUSTOM1") and extras.kind_active(tp3d, "CUSTOM2")
    assert not extras.kind_active(tp3d, "CUSTOM3")  # invalid tags
    assert not extras.kind_active(tp3d, "CUSTOM4")  # slot not in use
    assert extras.display_label("CUSTOM1") == "Parking"
    assert not extras.is_line_kind("CUSTOM1") and extras.is_line_kind("CUSTOM2")
    # An Area slot keeps open ways as Width lines (a lift matched by its tags).
    assert extras.is_line_way("CUSTOM1", {}, closed=False)
    assert not extras.is_line_way("CUSTOM1", {}, closed=True)
    assert extras.area_threshold(tp3d, "CUSTOM1") == tp3d.el_minArea
    tp3d.el_minAreaOwn = True  # from before the shared Smallest area
    assert extras.area_threshold(tp3d, "CUSTOM1") == 2.5
    tp3d.el_minAreaOwn = False
    assert extras.area_threshold(tp3d, "CUSTOM2") == 0.0
    assert math.isclose(extras.line_width(tp3d, "CUSTOM2"), 0.9, rel_tol=1e-6)
    assert extras.overpass_filters(["CUSTOM2"]) == ['way["barrier"="fence"]']
    assert extras.classify(_way(1, {"barrier": "fence"}), ["CUSTOM2"]) == ["CUSTOM2"]
    rel = {"type": "relation", "id": 2, "tags": {"type": "multipolygon", "amenity": "parking"}}
    assert extras.classify(rel, ["CUSTOM1"]) == ["CUSTOM1"]
    assert extras.classify({**rel, "tags": {"amenity": "parking"}}, ["CUSTOM1"]) == []
    keys = [i["key"] for i in ui_state.build_fetch_items(map_km=10)]
    assert keys.count("extras") == 1
    # Customs rank above water, lines and areas alike.
    order = _elements._terrain_priority_order()
    assert max(order.index("custom1"), order.index("custom2")) < order.index("water")
    # Cache key follows the rules.
    key_before = fetch_utils.cache_kind_version("CUSTOM1")
    assert key_before.startswith("CUSTOM1#")
    ui_state.apply_custom_osm_update(tp3d, {"action": "set", "index": 0, "field": "tags", "value": "amenity=parking|fuel"})
    assert extras.kind_active(tp3d, "CUSTOM1")
    assert fetch_utils.cache_kind_version("CUSTOM1") != key_before
    # Disabling a slot drops it from the registry.
    ui_state.apply_custom_osm_update(tp3d, {"action": "set", "index": 0, "field": "enabled", "value": False})
    assert not extras.kind_active(tp3d, "CUSTOM1") and extras.custom_def("CUSTOM1") is None
    _all_extras_off(tp3d)


def test_custom_slot_add_remove_and_state():
    tp3d = _tp3d()
    _all_extras_off(tp3d)
    _set_custom(tp3d, [{"name": "A", "tags": "a=1", "color": "#112233"},
                       {"name": "B", "tags": "b=2", "color": "#445566"},
                       {"name": "C", "tags": "c=3", "geometry": "LINE"}])
    state = ui_state.build_custom_osm_state(tp3d)
    assert state["count"] == 3 and len(state["slots"]) == 5
    assert state["slots"][0]["color"] == "#112233"
    ui_state.apply_custom_osm_update(tp3d, {"action": "remove", "index": 0})
    state = ui_state.build_custom_osm_state(tp3d)
    assert state["count"] == 2
    assert [s["name"] for s in state["slots"][:2]] == ["B", "C"]
    assert state["slots"][0]["color"] == "#445566"  # color moves with its slot
    assert state["slots"][1]["geometry"] == "LINE"
    for _ in range(5):
        ui_state.apply_custom_osm_update(tp3d, {"action": "add"})
    assert tp3d.custom_osm_count == 5  # capped
    ui_state.apply_custom_osm_update(tp3d, {"action": "set", "index": 4, "field": "tags", "value": "x="})
    assert ui_state.build_custom_osm_state(tp3d)["slots"][4]["error"]
    # Advanced-settings channel + page state + generator snapshot round trip.
    ui_state.apply_advanced_setting_update(tp3d, "_customOsm", {"action": "set", "index": 1, "field": "name", "value": "Lines"})
    assert ui_state.build_advanced_settings_state(tp3d)["_customOsm"]["slots"][1]["name"] == "Lines"
    snapshot = ui_state.build_generator_settings_snapshot(tp3d)
    _clear_custom(tp3d)
    assert tp3d.custom_osm_count == 0
    ui_state.apply_generator_settings_snapshot(tp3d, snapshot)
    restored = ui_state.build_custom_osm_state(tp3d)
    assert restored["count"] == 5 and restored["slots"][1]["name"] == "Lines"
    assert restored["slots"][0]["name"] == "B"
    _all_extras_off(tp3d)


# ---------------------------------------------------------------------------
# End-to-end generation (offline)
# ---------------------------------------------------------------------------

_original_get_tile_elevation = _elevation_module.get_tile_elevation


def _fake_get_tile_elevation(gen_or_obj, progress_cb=None):
    """Flat-ish synthetic heightfield (same contract as test_model_shape_matrix)."""
    gen = gen_or_obj if isinstance(gen_or_obj, GenerationContext) else None
    obj = gen.runtime.mapObject if gen is not None else gen_or_obj
    world_verts, *_ = _elevation_module.compute_and_store_tile_bounds(obj)
    elevations = [500.0 + 20.0 * math.sin(v.x / 7.0) for v in world_verts]
    tp3d = bpy.context.scene.tp3d
    tp3d["o_verticesMap"] = str(len(obj.data.vertices))
    tp3d.lowestElevation = min(elevations)
    tp3d.highestElevation = max(elevations)
    tp3d.sAdditionalExtrusion = min(elevations)
    diff = max(elevations) - min(elevations)
    if gen is not None:
        gen.runtime.tileVerts = elevations
        gen.runtime.elDiff = diff
    return elevations, diff


# Extra (wid, tags, x) N-S lines a test adds to _fake_overpass.
_FIXTURE_EXTRA_LINES = []
# Extra (wid, tags, x0, x1, y0, y1) boxes, the same way.
_FIXTURE_EXTRA_BOXES = []


def _fake_overpass(query, *_args, **_kwargs):
    """One feature of every extra kind around the tile's center, plus a
    railway tunnel that must be dropped."""
    s, w, n, e = (float(v) for v in re.search(r"\[bbox:([^\]]+)\]", query).group(1).split(","))
    clat, clon = (s + n) / 2, (w + e) / 2
    dlat, dlon = (n - s) / 10, (e - w) / 10
    elements, nid = [], [0]

    def node(lat, lon):
        nid[0] += 1
        elements.append({"type": "node", "id": nid[0], "lat": lat, "lon": lon})
        return nid[0]

    def line(wid, tags, x, y0, y1):
        elements.append(_way(wid, tags, [node(clat + y0 * dlat, clon + x * dlon),
                                         node(clat + y1 * dlat, clon + x * dlon)]))

    def square(wid, tags, x, y, r):
        ids = [node(clat + (y + dy) * dlat, clon + (x + dx) * dlon)
               for dx, dy in ((-r, -r), (r, -r), (r, r), (-r, r))]
        elements.append(_way(wid, tags, ids + [ids[0]]))

    # N-S lines, so a line's printed width is its X extent.
    line(101, {"piste:type": "downhill", "highway": "track"}, -2.0, -1.5, 1.5)
    line(102, {"aerialway": "chair_lift"}, -1.0, -1.5, 1.5)
    line(103, {"piste:type": "nordic"}, 0.0, -1.5, 1.5)
    line(104, {"railway": "rail"}, 1.0, -1.5, 1.5)
    line(105, {"railway": "rail", "tunnel": "yes"}, 1.5, -1.5, 1.5)
    line(106, {"aeroway": "runway", "width": "60"}, 2.5, -1.5, 1.5)
    square(201, {"landuse": "winter_sports"}, -1.0, 0.0, 2.5)
    square(202, {"natural": "beach"}, 1.5, -2.5, 0.4)
    square(203, {"leisure": "golf_course"}, -1.5, -2.5, 0.4)
    square(204, {"leisure": "pitch"}, 0.0, 2.5, 0.4)
    square(205, {"landuse": "vineyard"}, 2.0, 2.5, 0.4)
    square(206, {"amenity": "parking"}, -2.5, 2.5, 0.4)  # custom area slot
    square(207, {"highway": "pedestrian", "area": "yes"}, 3.0, -2.5, 0.4)
    square(208, {"piste:type": "downhill", "area": "yes"}, -3.0, -2.5, 0.4)
    line(107, {"barrier": "fence"}, 3.5, -1.5, 1.5)  # custom line slot
    line(109, {"barrier": "city_wall"}, -3.0, -1.5, 1.5)
    # An open way the custom AREA slot's tags match (a lift-like thin
    # feature): built as a raised Width strip like roads, not dropped.
    line(108, {"amenity": "parking"}, -3.5, -1.5, 1.5)
    for wid, tags, x in _FIXTURE_EXTRA_LINES:
        line(wid, tags, x, -1.5, 1.5)
    for wid, tags, x0, x1, y0, y1 in _FIXTURE_EXTRA_BOXES:
        ids = [node(clat + y * dlat, clon + x * dlon) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        elements.append(_way(wid, tags, ids + [ids[0]]))
    return {"elements": elements}


def _reset_generation_scene(mode):
    tp3d = _tp3d()
    tp3d.plateModeCache = "NONE"
    tp3d.textLayoutCache = "NONE"
    tp3d.shape = "SQUARE"
    tp3d.shapeExtrasActive = False
    tp3d.objSize = 100
    tp3d.num_subdivisions = 5
    tp3d.scaleElevation = 1.0
    tp3d.elevationMode = "PROPORTIONAL"
    tp3d.singleColorMode = False
    tp3d.elementChoice = True
    tp3d.elementSource = "OSM"
    tp3d.elementMode = mode
    _separate_lines(tp3d, False)
    tp3d.disableCache = True
    tp3d.disable_auto_export = True
    tp3d.disable_3mf_export = True
    tp3d.tex_use_texture_choice = False
    tp3d.api = "MAPTERHORN"
    for attr in ("col_fActive", "col_wBodiesActive", "col_wMinorActive", "col_wMajorActive",
                 "col_cActive", "col_scrActive", "col_faActive", "col_glActive", "el_bActive",
                 "el_oActive"):
        setattr(tp3d, attr, False)
    for road_id in TIER_TAGS:
        set_road_active(tp3d, road_id, False)
    tp3d.col_grActive = True  # vineyard square
    tp3d.el_minArea = 0
    tp3d.show_extras = True
    for flag in extras.SUB_FLAGS:
        setattr(tp3d, flag, True)
    tp3d.show_roads = True  # railways only -- every road tier stays off
    tp3d.el_sRailwayActive = True
    tp3d.el_xSkiDifficulty = False
    tp3d.el_sMultiplier = 2.0  # the railways' width too
    tp3d.ownSkiWidth = tp3d.ownRunwayWidth = 0.6
    tp3d.el_xWallMultiplier = 20.0  # a 2 m city wall comes out 40 m wide
    # Lines have their own height, different from the roads' and railways'.
    tp3d.el_sHeight = 0.4
    tp3d.ownSkiHeight = tp3d.ownRunwayHeight = tp3d.ownWallHeight = 0.3
    tp3d.el_minArea = 0
    _set_custom(tp3d, [
        {"name": "Parking", "geometry": "AREA", "tags": "amenity=parking", "area": 0, "height": 0.3},
        {"name": "Fences", "geometry": "LINE", "tags": "barrier=fence", "width": 0.7, "height": 0.3},
    ])
    tp3d.file_path = os.path.join(_RESOURCES_DIR, "3BergeTour.gpx")
    tp3d.trailName = f"extras_{mode.lower()}"
    export_dir = os.path.join(_TEMP_DIR.name, "export")
    os.makedirs(export_dir, exist_ok=True)
    tp3d.export_path = export_dir + os.sep


# LineKind -> the height finalize_roads built that strip with (last run).
_STRIP_HEIGHTS = {}
# LineKind -> whether it was built full depth (cut into the map), last run.
_STRIP_FULL_DEPTH = {}


def _run_generation():
    """runGeneration against the fixtures, recording each line strip's
    height (_STRIP_HEIGHTS)."""
    from unittest.mock import patch

    from TrailPrint3D.utils.generation.orchestrator import runGeneration
    from TrailPrint3D.utils.osm import roads as _roads

    real_finalize = _roads.finalize_roads

    def _spy(roads_obj, terrain_tris, polygon, height, *args, **kwargs):
        if roads_obj.get("LineKind"):
            _STRIP_HEIGHTS[roads_obj["LineKind"]] = height
            _STRIP_FULL_DEPTH[roads_obj["LineKind"]] = bool(
                args[0] if args else kwargs.get("full_depth"))
        return real_finalize(roads_obj, terrain_tris, polygon, height, *args, **kwargs)

    _STRIP_HEIGHTS.clear()
    _STRIP_FULL_DEPTH.clear()
    _elevation_module.get_tile_elevation = _fake_get_tile_elevation
    try:
        with patch.object(fetch_group, "_overpass_request", side_effect=_fake_overpass), \
                patch.object(_roads, "finalize_roads", _spy):
            runGeneration(0)
    finally:
        _elevation_module.get_tile_elevation = _original_get_tile_elevation


def _generate(mode):
    _reset_generation_scene(mode)
    before = set(bpy.data.objects)
    _run_generation()
    new = [o for o in bpy.data.objects if o not in before]
    errors = [m for m, icon in WarningsOverlay._messages if icon == "error"
              or m == "There was an error, see console for details."]
    return new, errors


def _cleanup(objects):
    for obj in objects:
        try:
            bpy.data.objects.remove(obj, do_unlink=True)
        except ReferenceError:
            pass


# Every line of the fixture (_fake_overpass) and its printed width (mm);
# the runway's is its real 60 m, scaled (see _check_line_strips).
_LINE_WIDTHS = {
    "SKISLOPE": 0.6, "SKILIFT": 0.6, "SKINORDIC": 0.6, "RAILWAY": "road",
    "RUNWAY": None, "CITYWALL": None, "CUSTOM1": 0.6, "CUSTOM2": 0.7,
}
# Kinds left with a colored area once their lines are strips.
_AREA_KINDS = {"SKIAREA", "SKISLOPEAREA", "PLAZA", "BEACH", "GOLF", "SPORTS", "CUSTOM1", "GREENSPACE"}


def _line_strips(new):
    """The extras' line strips, built like roads: {kind: object}."""
    return {o["LineKind"]: o for o in new if o.type == "MESH" and o.get("LineKind")}


def _check_line_strips(mode, new, widths=None):
    """Every line extra -- ski lifts, pistes, railways, runways, custom
    lines -- stands on the map as its own road-like object: in its
    element's color, its width wide and taller than flat."""
    widths = widths or _LINE_WIDTHS
    strips = _line_strips(new)
    assert set(strips) == set(widths), (mode, sorted(strips))
    for kind, line_w in widths.items():
        strip = strips[kind]
        assert strip.get("Object type") == "ROADS", (mode, kind)
        assert strip.data.materials[0].name == kind, (mode, kind)
        co = [strip.matrix_world @ v.co for v in strip.data.vertices]
        assert co, (mode, kind)
        width = max(c.x for c in co) - min(c.x for c in co)
        if line_w == "road":
            line_w = extras.line_width(_tp3d(), kind, _tp3d().sScaleHor)
        if line_w is None:
            real = 0.060 if kind == "RUNWAY" else 0.040
            line_w = max(0.6 if kind == "RUNWAY" else 0.0, real * _tp3d().sScaleHor)
        assert 0.6 * line_w < width < 1.5 * line_w, (mode, kind, width, line_w)
        # Line Height, not the roads' (railways: theirs):
        # its top sits that far above its bottom (on the terrain, or
        # deeper for Single Extruder's full-depth piece).
        height = extras.line_height(_tp3d(), kind)
        expected = _tp3d().el_sHeight if kind == "RAILWAY" else 0.3
        assert math.isclose(height, expected, rel_tol=1e-6), (mode, kind, height)
        assert math.isclose(_STRIP_HEIGHTS.get(kind, -1), height, rel_tol=1e-6), (
            mode, kind, _STRIP_HEIGHTS.get(kind), height)
        assert max(c.z for c in co) - min(c.z for c in co) >= 0.9 * height, (mode, kind)


def _check_solid_mode(mode):
    new, errors = _generate(mode)
    try:
        assert not errors, errors
        by_type = {o.get("Object type"): o for o in new if o.type == "MESH" and not o.get("LineKind")}
        missing = _AREA_KINDS - set(by_type)
        assert not missing, f"{mode}: no object for {sorted(missing)}"
        # Lines are strips only -- no flush colored piece of their own.
        flush_lines = (set(_LINE_WIDTHS) - _AREA_KINDS) & set(by_type)
        assert not flush_lines, (mode, sorted(flush_lines))
        for kind in _AREA_KINDS:
            obj = by_type[kind]
            assert obj.data.vertices, kind
            assert obj.data.materials[0].name == kind, (kind, obj.data.materials[0].name)
        # CUSTOM1 (Area) keeps only its square; its open way is a strip.
        def x_extent(obj):
            xs = [(obj.matrix_world @ v.co).x for v in obj.data.vertices]
            return max(xs) - min(xs)
        square_w = x_extent(by_type["GREENSPACE"])
        assert x_extent(by_type["CUSTOM1"]) < 1.3 * square_w, (
            mode, x_extent(by_type["CUSTOM1"]), square_w)
        _check_line_strips(mode, new)
    finally:
        _cleanup(new)


def _generate_textured(include_roads):
    """PAINT with the paint texture on (needs 3MF export, faked here; the
    auto export itself stays off)."""
    from TrailPrint3D import temp

    saved = temp.has3mf
    tp3d = _tp3d()
    temp.has3mf = True
    try:
        _reset_generation_scene("PAINT")
        tp3d.disable_3mf_export = False
        tp3d.tex_use_texture = True
        tp3d.ownRoadsMode = "PAINT" if include_roads else "SHARED"
        assert tp3d.tex_use_texture
        before = set(bpy.data.objects)
        _run_generation()
        new = [o for o in bpy.data.objects if o not in before]
        errors = [m for m, icon in WarningsOverlay._messages if icon == "error"
                  or m == "There was an error, see console for details."]
        return new, errors
    finally:
        temp.has3mf = saved
        tp3d.disable_3mf_export = True
        tp3d.ownRoadsMode = "SHARED"


def test_generation_texture_lines_ignore_paint_roads():
    """With a paint texture, lines stand on the map as strips -- also when
    roads go into the texture (Paint Roads): that setting is the roads'
    alone."""
    for include_roads in (False, True):
        new, errors = _generate_textured(include_roads=include_roads)
        try:
            assert not errors, (include_roads, errors)
            _check_line_strips(f"PAINT+texture roads={include_roads}", new)
        finally:
            _cleanup(new)


def test_generation_ski_difficulty():
    """Color by Difficulty: each difficulty's piste is its own strip in its
    own color; off, every piste is part of the Ski Slopes strip."""
    _FIXTURE_EXTRA_LINES[:] = [
        (110, {"piste:type": "downhill", "piste:difficulty": "novice"}, 4.2),
        (111, {"piste:type": "downhill", "piste:difficulty": "intermediate"}, -4.2),
        (112, {"piste:type": "downhill", "piste:difficulty": "expert"}, 0.5),
        (113, {"piste:type": "downhill", "piste:difficulty": "freeride"}, -0.5),
    ]
    tp3d = _tp3d()
    try:
        _reset_generation_scene("PAINT")
        tp3d.el_xSkiDifficulty = True
        before = set(bpy.data.objects)
        _run_generation()
        new = [o for o in bpy.data.objects if o not in before]
        try:
            widths = dict(_LINE_WIDTHS)
            widths.update({k: 0.6 for k in extras.DIFFICULTY_KINDS})
            # Includes SKISLOPE being only the untagged piste's width.
            _check_line_strips("PAINT by difficulty", new, widths)
        finally:
            _cleanup(new)

        _reset_generation_scene("PAINT")  # Color by Difficulty off
        before = set(bpy.data.objects)
        _run_generation()
        new = [o for o in bpy.data.objects if o not in before]
        try:
            strips = _line_strips(new)
            assert "SKISLOPE" in strips, sorted(strips)
            assert not set(extras.DIFFICULTY_KINDS) & set(strips), sorted(strips)
            xs = [(strips["SKISLOPE"].matrix_world @ v.co).x
                  for v in strips["SKISLOPE"].data.vertices]
            assert max(xs) - min(xs) > 5.0, "every piste in the one Ski Slopes strip"
        finally:
            _cleanup(new)
    finally:
        _FIXTURE_EXTRA_LINES.clear()
        tp3d.el_xSkiDifficulty = False


def _outline_of(map_obj):
    from shapely.affinity import translate

    from TrailPrint3D.utils.outline import map_outline_local

    return translate(map_outline_local(map_obj), xoff=map_obj.location.x, yoff=map_obj.location.y)


def test_generation_keep_outer_edge():
    """Single Extruder Mode: with Keep outer edge the map keeps its full
    height all around, and every piece ends more than 1 mm before the
    outline. Without it, or in Paint, elements reach the edge."""
    from TrailPrint3D.utils import geometry2d as g2d

    tp3d = _tp3d()
    # A golf course across the whole map, a beach only in the very edge.
    _FIXTURE_EXTRA_BOXES[:] = [
        (301, {"leisure": "golf_course"}, -9, 9, 3.2, 3.8),
        (302, {"natural": "beach"}, -4.95, -4.85, -2, 2),
    ]
    _FIXTURE_EXTRA_LINES[:] = [(303, {"railway": "rail"}, 4.5)]
    try:
        for keep, mode in ((True, "SINGLECOLORMODE_REMESH"), (False, "SINGLECOLORMODE_REMESH"), (True, "PAINT")):
            _reset_generation_scene(mode)
            tp3d.el_keepEdge = keep
            before = set(bpy.data.objects)
            _run_generation()
            new = [o for o in bpy.data.objects if o not in before]
            try:
                notes = [m for m, _icon in WarningsOverlay._messages]
                map_obj = next(o for o in new if o.get("Object type") == "MAP" and o.type == "MESH")
                if mode == "PAINT":
                    assert not any("Keep outer edge" in m for m in notes), notes
                    continue
                outline = _outline_of(map_obj)
                pieces = [o for o in new if o.type == "MESH" and o is not map_obj
                          and o.get("Object type") not in ("BUILDINGS", None)]
                assert len(pieces) > 8, [o.name for o in pieces]
                reach = {}
                for o in pieces:
                    fp = g2d.footprint_with_holes(o)
                    reach[o.name] = outline.boundary.distance(fp)
                golf = next(d for n, d in reach.items() if n.endswith("GOLF"))
                if keep:
                    assert min(reach.values()) > 1.0, reach
                    assert golf < 1.2, golf
                    # The map's own rim is whole: no recess floor in it.
                    rim = outline.difference(outline.buffer(-0.9, join_style="mitre"))
                    x, y = rim.bounds[0] + 0.45, outline.centroid.y
                    top = _hit_from_above(map_obj, x, y + 34)
                    inner = _hit_from_above(map_obj, x + 2, y + 34)
                    assert top > inner + 0.5, (top, inner)
                else:
                    assert golf < 0.01, golf
                    assert not any("Keep outer edge" in m for m in notes), notes
            finally:
                _cleanup(new)
    finally:
        tp3d.el_keepEdge = True
        _FIXTURE_EXTRA_BOXES.clear()
        _FIXTURE_EXTRA_LINES.clear()


def _separate_lines(tp3d, on):
    """Every extras line in Single Extruder Mode of its own, or as all are."""
    mode = own_modes.SINGLE if on else own_modes.SHARED
    tp3d.ownSkiMode = tp3d.ownRunwayMode = tp3d.ownWallMode = mode
    for slot in tp3d.custom_osm:
        slot.mode = mode if slot.geometry == "LINE" else own_modes.SHARED


def test_generation_single_extruder():
    _check_solid_mode("SINGLECOLORMODE_REMESH")


def test_generation_multi_extruder():
    _check_solid_mode("MULTI_EXTRUDER")


def test_print_mode_of_the_lines():
    """Separate extras lines are the ski lines, runways, walls and custom
    lines -- not the Roads card's railways, which follow the roads."""
    tp3d = _tp3d()
    saved = tp3d.elementMode
    kinds = ("SKISLOPE", "SKILIFT", "SKINORDIC", "SKIADVANCED", "RUNWAY", "CITYWALL", "CUSTOM2")
    try:
        _set_custom(tp3d, [{"geometry": "AREA"}, {"geometry": "LINE"}])
        _separate_lines(tp3d, True)
        for mode in ("PAINT", "MULTI_EXTRUDER"):
            tp3d.elementMode = mode
            for kind in kinds:
                assert own_modes.strip_mode(tp3d, kind) == own_modes.SINGLE, (mode, kind)
            assert own_modes.strip_apart(tp3d, "skilift_lines")
            assert own_modes.strip_mode(tp3d, "RAILWAY") == mode
        tp3d.ownRoadsMode = own_modes.SINGLE
        assert own_modes.strip_apart(tp3d, "RAILWAY") and own_modes.strip_apart(tp3d, "ROADS")
        tp3d.ownRoadsMode = own_modes.SHARED
        _separate_lines(tp3d, False)
        for kind in kinds:
            assert own_modes.strip_mode(tp3d, kind) == "MULTI_EXTRUDER"
    finally:
        tp3d.elementMode, tp3d.ownRoadsMode = saved, own_modes.SHARED
        _separate_lines(tp3d, False)


def _hit_from_above(obj, x, y):
    """World z where a ray straight down at (x, y) first hits *obj*, or None."""
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    bvh = BVHTree.FromObject(obj, bpy.context.evaluated_depsgraph_get())
    top = max((obj.matrix_world @ v.co).z for v in obj.data.vertices) + 5.0
    hit = bvh.ray_cast(obj.matrix_world.inverted() @ Vector((x, y, top)), Vector((0, 0, -1)))
    return None if hit[0] is None else (obj.matrix_world @ hit[0]).z


def _hit_from_below(obj, x, y):
    """World z where a ray straight up at (x, y) first hits *obj*, or None."""
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    bvh = BVHTree.FromObject(obj, bpy.context.evaluated_depsgraph_get())
    bottom = min((obj.matrix_world @ v.co).z for v in obj.data.vertices) - 5.0
    hit = bvh.ray_cast(obj.matrix_world.inverted() @ Vector((x, y, bottom)), Vector((0, 0, 1)))
    return None if hit[0] is None else (obj.matrix_world @ hit[0]).z


def test_generation_extras_single_extruder():
    """Separate lines on a Paint and a Multi Extruder map: they are cut into
    the map and printed apart, and the ski areas with their slopes; railways
    and every other area keep the map's mode."""
    tp3d = _tp3d()
    try:
        for mode in ("PAINT", "MULTI_EXTRUDER"):
            _reset_generation_scene(mode)
            _separate_lines(tp3d, True)
            before = set(bpy.data.objects)
            _run_generation()
            new = [o for o in bpy.data.objects if o not in before]
            try:
                errors = [m for m, icon in WarningsOverlay._messages if icon == "error"
                          or m == "There was an error, see console for details."]
                assert not errors, (mode, errors)
                areas = [o for o in new if o.type == "MESH" and not o.get("LineKind")
                         and o.get("Object type") in _AREA_KINDS]
                ski = set(own_modes.SKI_AREAS)
                kinds = {o.get("Object type") for o in areas}
                assert kinds == (_AREA_KINDS & ski if mode == "PAINT" else _AREA_KINDS), (mode, kinds)
                for piece in areas:
                    single = piece.get("Object type") in ski
                    assert piece.get("elementMode") == ("SINGLECOLORMODE_REMESH" if single else mode), piece.name
                    assert piece.get("ExportGroup") == (0 if single else 1), piece.name
                strips = _line_strips(new)
                for kind, strip in strips.items():
                    # CUSTOM1, an Area element, has a few open ways too: they follow its areas.
                    single = kind not in {"RAILWAY", "CUSTOM1"}
                    assert _STRIP_FULL_DEPTH.get(kind) == single, (mode, kind, _STRIP_FULL_DEPTH.get(kind))
                    assert strip.get("elementMode") == ("SINGLECOLORMODE_REMESH" if single else mode)
                    assert strip.get("ExportGroup") == (0 if single else 1), (mode, kind)
                _check_line_strips(mode, new)

                # The lift is cut into what lies under it (the painted map, or
                # the ski area's shell): there that surface is lower than the
                # mean of both sides (a slope cancels out), and the lift's
                # underside rests on it.
                map_obj = next(o for o in new if o.get("Object type") == "MAP" and o.type == "MESH")
                lift = strips["SKILIFT"]
                co = [lift.matrix_world @ v.co for v in lift.data.vertices]
                lx = (min(c.x for c in co) + max(c.x for c in co)) / 2
                ly = (min(c.y for c in co) + max(c.y for c in co)) / 2

                def surface(x, y):
                    hits = [_hit_from_above(o, x, y) for o in [map_obj, *areas]]
                    return max(z for z in hits if z is not None)

                at_lift = surface(lx, ly)
                sides = (surface(lx - 1.2, ly) + surface(lx + 1.2, ly)) / 2
                assert sides - at_lift > 0.5 * tp3d.el_sCutDepth, (mode, sides, at_lift)
                underside = _hit_from_below(lift, lx, ly)
                assert underside is not None and abs(underside - at_lift) < 0.02, (mode, underside, at_lift)
                # Contour lines / snow refuse a map with cutouts in it.
                from TrailPrint3D.post_process import recess_elements_reason

                assert recess_elements_reason(map_obj), mode
                assert map_obj.get(extras.SEPARATE_LINES_PROP) is True, mode
            finally:
                _cleanup(new)
    finally:
        _separate_lines(tp3d, False)


def test_single_extruder_lines_without_lines_leave_a_paint_map():
    """Single Extruder Lines on, but no Extras line on the map (only the
    Roads card's railway): a plain Paint map -- Contour Lines and Snow
    stay open for it."""
    from TrailPrint3D.post_process import recess_elements_reason

    tp3d = _tp3d()
    _reset_generation_scene("PAINT")
    _separate_lines(tp3d, True)
    for flag in extras.SUB_FLAGS:
        setattr(tp3d, flag, False)
    before = set(bpy.data.objects)
    try:
        _run_generation()
        new = [o for o in bpy.data.objects if o not in before]
        try:
            map_obj = next(o for o in new if o.get("Object type") == "MAP" and o.type == "MESH")
            assert set(_line_strips(new)) <= {"RAILWAY"}, sorted(_line_strips(new))
            assert map_obj.get(extras.SEPARATE_LINES_PROP) is False
            assert recess_elements_reason(map_obj) is None, recess_elements_reason(map_obj)
        finally:
            _cleanup(new)
    finally:
        _separate_lines(tp3d, False)
        for flag in extras.SUB_FLAGS:
            setattr(tp3d, flag, True)


def test_generation_paint():
    new, errors = _generate("PAINT")
    try:
        assert not errors, errors
        maps = [o for o in new if o.get("Object type") == "MAP" and o.type == "MESH"]
        assert maps, "no map generated"
        mesh = maps[0].data
        used = {mesh.materials[p.material_index].name for p in mesh.polygons
                if mesh.materials[p.material_index] is not None}
        for kind in _AREA_KINDS:
            assert kind in used, f"PAINT: {kind} not painted ({sorted(used)})"
        # Lines aren't painted at all -- they stand on the map instead.
        painted_lines = (set(_LINE_WIDTHS) - _AREA_KINDS) & used
        assert not painted_lines, sorted(painted_lines)
        _check_line_strips("PAINT", new)
    finally:
        _cleanup(new)


def _tree_node(nid, lat, lon, **tags):
    return {"type": "node", "id": nid, "lat": lat, "lon": lon, "tags": {"natural": "tree", **tags}}


def test_real_trees_query_and_buckets():
    settings = fetch_utils.OsmFetchSettings(0, 1, 10.0, {}, False, False, False)
    query = fetch_group._build_union_query(46, 7, 46.1, 7.1, ["GREENSPACE", "TREES"], settings)
    assert 'node["natural"="tree"]' in query and 'way["natural"="tree_row"]' in query
    assert "tree" not in fetch_group._build_union_query(46, 7, 46.1, 7.1, ["GREENSPACE"], settings)
    tp3d = _tp3d()
    source = tp3d.elementSource
    try:
        tp3d.elementSource, tp3d.el_tActive = "OSM", True
        assert trees.fetch_status(tp3d, 3) is None
        assert trees.fetch_status(tp3d, 6.5) == "too-big"
        tp3d.el_tActive = False
        assert trees.fetch_status(tp3d, 3) == "off"
        tp3d.elementSource = "WORLDCOVER"
        assert trees.fetch_status(tp3d, 3) == "worldcover"
    finally:
        tp3d.elementSource, tp3d.el_tActive = source, True


def test_real_trees_collect():
    data = {"elements": [
        _tree_node(1, 1.0, 1.0, diameter_crown="8 m", leaf_type="needleleaved"),
        _tree_node(2, 2.0, 2.0, height="40 ft"),
        _tree_node(3, 50.0, 50.0),
        {"type": "node", "id": 4, "lat": 0.0, "lon": 0.0},
        {"type": "node", "id": 5, "lat": 0.0, "lon": 10.0},
        _way(6, {"natural": "tree_row", "leaf_type": "broadleaved"}, [4, 5]),
    ]}
    # Two tiles holding the same trees: each one counts once.
    tiles = {(0, 0, 1, 1): (data, False), (1, 0, 2, 1): (data, True)}
    found, rows = trees.collect(tiles, lambda lat, lon: (lon, lat), lambda x, y: x < 20)
    assert found == [[1.0, 1.0, 8.0, 0.0, 2], [2.0, 2.0, 0.0, 12.2, 0]], found
    assert rows == [[1, [[0.0, 0.0], [10.0, 0.0]]]], rows
    assert trees.crown_width(8.0, 0, 0, 18) == 8.0
    assert trees.crown_width(0, 10.0, 2, 18) == 4.0 and trees.crown_width(0, 10.0, 1, 18) == 6.0
    assert trees.crown_width(0, 0, 0, 18) == 18
    assert trees._meters("12-15", 1, 40) == 0.0 and trees._meters("400", 1, 40) == 0.0
    line = trees.row_points([(0.0, 0.0), (5.0, 0.0), (5.0, 5.0)], 4.0)
    assert line == [(0, 2.0, 0.0), (1, 5.0, 1.0), (2, 5.0, 5.0)], line


def test_generation_keeps_real_trees():
    """The fetched trees end up on the map, in its own mm: one mapped in the
    middle of the beach stands on the beach."""
    from unittest.mock import patch

    from shapely.geometry import Point, Polygon

    fixture = _fake_overpass
    centers = []

    def with_trees(query, *args, **kwargs):
        data = fixture(query, *args, **kwargs)
        if 'node["natural"="tree"]' in query:
            s, w, n, e = (float(v) for v in re.search(r"\[bbox:([^\]]+)\]", query).group(1).split(","))
            lat, lon = (s + n) / 2 - 2.5 * (n - s) / 10, (w + e) / 2 + 1.5 * (e - w) / 10
            centers.append((lat, lon))
            data["elements"].append(_tree_node(900000 + len(centers), lat, lon, diameter_crown="9"))
            data["elements"].append(_tree_node(990000 + len(centers), lat + 5, lon))  # far away
        return data

    new = []
    try:
        with patch.dict(globals(), _fake_overpass=with_trees), patch.object(const, "TREES_MAXSIZE", 1000):
            new, errors = _generate("PAINT")
        assert not errors, errors
        assert centers, "trees were not asked for"
        map_obj = next(o for o in new if o.get("Object type") == "MAP" and o.type == "MESH")
        found, rows = trees.read(map_obj)
        assert trees.TREES_STATUS_PROP not in map_obj, map_obj.get(trees.TREES_STATUS_PROP)
        assert found and not rows and all(t[2] == 9.0 for t in found), (found, rows)
        mesh = map_obj.data
        beach = [Polygon([mesh.vertices[v].co.xy for v in p.vertices]) for p in mesh.polygons
                 if mesh.materials[p.material_index].name == "BEACH"]
        assert any(p.distance(Point(t[0], t[1])) < 0.1 for t in found for p in beach), found
    finally:
        _cleanup(new)


for _test in (
    test_every_kind_has_color_role_in_every_style,
    test_every_kind_has_texture_material_and_raster_slot,
    test_every_kind_is_in_overlap_priority,
    test_sub_flags_and_ui_state_composite,
    test_picker_js_mirrors_sub_flags,
    test_slope_areas,
    test_squares,
    test_squares_replace_their_streets,
    test_railways_beside_roads,
    test_railways_as_roads,
    test_union_query_contains_extras_and_vineyards,
    test_classify_extras_on_top_of_classic_kinds,
    test_classify_exclusions,
    test_ski_slopes_by_difficulty,
    test_city_walls,
    test_greenspace_classifies_vineyards,
    test_greenspace_cache_key_versioned,
    test_combined_fetch_splits_one_way_into_two_kinds,
    test_closed_way_rules,
    test_ribbon_half_width,
    test_city_walls_use_their_real_width,
    test_slope_kind_in_the_preview,
    test_extras_toggle_and_fetch_items,
    test_railways_are_a_roads_subcategory,
    test_coloring_elements_include_extras,
    test_custom_rule_parser,
    test_custom_slot_activation_and_registry,
    test_custom_slot_add_remove_and_state,
    test_real_trees_query_and_buckets,
    test_real_trees_collect,
    test_generation_keeps_real_trees,
    test_generation_paint,
    test_generation_texture_lines_ignore_paint_roads,
    test_generation_ski_difficulty,
    test_generation_keep_outer_edge,
    test_generation_single_extruder,
    test_generation_multi_extruder,
    test_print_mode_of_the_lines,
    test_generation_extras_single_extruder,
    test_single_extruder_lines_without_lines_leave_a_paint_map,
):
    _run(_test.__name__, _test)

_all_extras_off(_tp3d())
_TEMP_DIR.cleanup()
print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    raise SystemExit(1)
