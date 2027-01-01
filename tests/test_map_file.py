"""Map files (map_file.py) and links to a map (map_link.py).

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_map_file.py
"""

import base64
import json
import math
import os
import sys
import tempfile
import traceback
import zlib

import bmesh
import bpy

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import constants, map_file, map_link, picker_server, post_process  # noqa: E402
from TrailPrint3D.props import ensure_road_types, get_road_active  # noqa: E402
from TrailPrint3D.utils import color_styles, ui_state  # noqa: E402
from TrailPrint3D.utils.metadata import GENERATION_NOTES_PROP, read_trail_stats, stamp_trail_stats  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
constants.generator_settings_dir = os.path.join(_TMP.name, "settings")
constants.tree_memory_path = os.path.join(_TMP.name, "tree_positions.json")
post_process.page_state_path = lambda: os.path.join(_TMP.name, "page_state.json")
_PREFS = bpy.context.preferences.addons["TrailPrint3D"].preferences
_PREFS.library_folder = os.path.join(_TMP.name, "library")
_BOX = {"north": 47.02, "south": 46.98, "east": 10.32, "west": 10.26}
_GPX = ('<gpx creator="My Watch"><metadata><author><name>Jo Doe</name></author></metadata><trk><trkseg>'
        '<trkpt lat="47.0" lon="10.28"><ele>1000.5</ele><time>2024-05-01T08:00:00Z</time>'
        '<extensions><hr>150</hr></extensions></trkpt>'
        '<trkpt lat="47.01" lon="10.3"><ele>1100</ele><time>2024-05-01T09:00:00Z</time></trkpt>'
        '</trkseg></trk></gpx>')
_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for collection in list(bpy.data.collections):
        bpy.data.collections.remove(collection)
    map_file.dismiss()
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _fresh_tp3d():
    scene = bpy.data.scenes.new("map_file_test")
    ensure_road_types(scene.tp3d)
    return scene.tp3d


def _write(name, text):
    path = os.path.join(_TMP.name, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _request(**more):
    return {
        "bounds": dict(_BOX), "type": "hexagon", "resolution": 5, "objSize": 120, "shapeRotation": 15,
        "gpx_paths": [_write("trailprint_0123456789abcdef_Tour.gpx", _GPX)], "gpx_names": ["Tour.gpx"], **more,
    }


_PAGE = {
    "lat": 47.0, "lng": 10.29, "zoom": 12, "shape": "hexagon", "resolution": "5", "objSize": "120",
    "shapeRotation": 15, "coords": {**_BOX, "type": "hexagon"}, "gpxPaths": ["/home/jo/secret/Tour.gpx"],
    "prefetch": {"active": True, "excluded": ["way/1", "FOREST"], "hidden": []},
}


def _made_map(name="Alps", offset=(0.0, 0.0), recipe=True):
    """A block with a hill in a generation collection, like a generated map."""
    from TrailPrint3D.utils.scene import GENERATOR_PROP

    half = 50.0
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=24, y_segments=24, size=half)
    for v in bm.verts:
        v.co.z = 3.0 + 12.0 * math.exp(-(v.co.x ** 2 + v.co.y ** 2) / 900)
    top = bmesh.ops.extrude_face_region(bm, geom=list(bm.faces))
    for v in (e for e in top["geom"] if isinstance(e, bmesh.types.BMVert)):
        v.co.z = 0.0
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    material = bpy.data.materials.get("BASE") or bpy.data.materials.new("BASE")
    material.use_nodes = True
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)
    collection.objects.link(obj)
    collection[GENERATOR_PROP] = "map_generator"
    obj.location = (*offset, 0.0)
    square = ((-half, -half), (half, -half), (half, half), (-half, half), (-half, -half))
    for key, value in {
        "Object type": "MAP", "objType": "MAP", "Shape": "SQUARE", "shapeRotation": 0, "objSize": 100.0,
        "minThickness": 3.0, "elementMode": "PAINT", "BottomMark": False, "latitude": 47.0, "longitude": 10.29,
        "outline_wkt": "POLYGON ((" + ", ".join(f"{x} {y}" for x, y in square) + "))",
    }.items():
        obj[key] = value
    bpy.context.view_layer.update()
    if recipe:
        map_file.store_recipe(collection, map_file.capture_recipe(
            bpy.context.scene.tp3d, _request(), {"settings": _PAGE}))
    return obj, collection


def _raises(text):
    try:
        map_file.parse(text)
    except map_file.MapFileError as exc:
        return str(exc)
    raise AssertionError("accepted")


def test_settings_round_trip():
    tp3d = _fresh_tp3d()
    ui_state.apply_setting_update(tp3d, "scaleElevation", 3.5)
    ui_state.apply_setting_update(tp3d, "minThickness", 4.25)
    ui_state.apply_setting_update(tp3d, "api", "OPENTOPODATA")
    ui_state.apply_advanced_setting_update(tp3d, "colFArea", 42.0)
    ui_state.apply_advanced_setting_update(tp3d, "elSTrackActive", True)
    ui_state.apply_element_toggle(tp3d, "forest")
    ui_state.apply_color_update(tp3d, {"action": "set", "key": "element_color_base", "value": "#123456"})
    before = ui_state.build_generator_settings_snapshot(tp3d)
    saved = json.loads(json.dumps(map_file.settings_to_file(tp3d)))
    assert saved["scaleElevation"] == 3.5 and saved["minThickness"] == 4.25
    # The web app reads "api" only, and doesn't have this source.
    assert (saved["api"], saved["addonApi"]) == ("MAPTERHORN", "OPENTOPODATA")
    assert "demFilePath" not in saved and "disableCache" not in saved

    other = _fresh_tp3d()
    ui_state.apply_setting_update(other, "smoothTerrainStrength", 9)
    snapshot, notes = map_file.settings_from_file(other, saved, False)
    ui_state.apply_generator_settings_snapshot(other, snapshot)
    after = ui_state.build_generator_settings_snapshot(other)
    assert notes == []
    for part in ("settings", "advanced", "elements", "colors", "customOsm"):
        assert after[part] == before[part], (part, {
            k: (v, after[part].get(k)) for k, v in before[part].items() if after[part].get(k) != v})
    assert get_road_active(other, "track")


def test_unknown_and_wrong_settings_are_left_alone():
    tp3d = _fresh_tp3d()
    scale = tp3d.scaleElevation
    snapshot, notes = map_file.settings_from_file(tp3d, {
        "scaleElevation": "many", "minThickness": float("nan"), "elementMode": "NOT_A_MODE", "nonsense": 1,
        "demFilePath": "/etc/passwd", "api": "LOCAL_DEM", "elementSource": "OVERTURE",
        "colors": {"BASE": "red;", "FOREST": "#00ff00", "NOPE": "#000000"}, "color_style": "USER:x",
        "road_types": [], "custom_osm": "x", "textFont": "/etc/shadow",
    }, False)
    ui_state.apply_generator_settings_snapshot(tp3d, snapshot)
    assert tp3d.scaleElevation == scale and tp3d.demFilePath == "" and tp3d.api == "MAPTERHORN"
    assert tp3d.elementSource == "OSM" and tp3d.textFont == ""
    assert len(notes) == 2
    assert snapshot["colors"]["FOREST"] == "#00FF00" and "NOPE" not in snapshot["colors"]
    assert snapshot["colors"]["BASE"].startswith("#")
    assert snapshot["colorStyle"] == color_styles.DEFAULT_STYLE


def test_page_has_no_paths():
    page = map_file.clean_page({**_PAGE, "evil": "x", "zoom": 12, "baseLayer": "<script>"})
    assert "gpxPaths" not in page and "evil" not in page and "baseLayer" not in page
    assert page["coords"]["north"] == 47.02 and page["prefetch"]["excluded"] == ["way/1", "FOREST"]
    assert "coords" not in map_file.clean_page({"coords": {"north": 1, "south": 2, "east": 3, "west": 4}})


def test_page_keeps_drawn_elements():
    lake = {"kind": "water", "pts": [[47.0, 10.27], [47.0, 10.28], [47.01, 10.28]],
            "edit": {"parts": "c1 s2 f3", "handles": [[0, 0.1, 0.2, -0.1, -0.2], [1, "x", 0, 0, 0]]}}
    house = {"kind": "building", "pts": [[47.0, 10.29], [47.0, 10.291], [47.001, 10.291]], "height": 12, "roof": "onion"}
    page = map_file.clean_page({**_PAGE, "drawn": [
        {**lake, "onclick": "x"}, {**house, "edit": {"parts": "<b>"}}, {"kind": "volcano", "pts": lake["pts"]},
        {"kind": "constructor", "pts": lake["pts"]}, {"kind": "road", "pts": [[47.0, 10.3]]}, "x"]})
    lake["edit"]["handles"].pop()
    assert page["drawn"] == [lake, house], page["drawn"]
    assert "drawn" not in map_file.clean_page({**_PAGE, "drawn": "x"}) and "drawn" not in map_file.clean_page(_PAGE)


def test_bad_files_are_refused():
    good = {"format": map_file.FORMAT, "version": 1,
            "recipe": {"generator": "map_generator", "page": {}, "request": {}, "settings": {}}}
    assert map_file.parse(json.dumps(good))["recipe"]["steps"] == []
    for bad in ("", "[]", "{", "[" * 100000, json.dumps({**good, "format": "x"}),
                json.dumps({**good, "version": 0}), json.dumps({**good, "recipe": {**good["recipe"], "page": 1}})):
        assert _raises(bad)
    assert "newer version" in _raises(json.dumps({**good, "version": 2}))
    assert "generator" in _raises(json.dumps({**good, "recipe": {**good["recipe"], "generator": "puzzle"}}))
    doc = map_file.parse(json.dumps({**good, "recipe": {
        **good["recipe"], "trails": [{"name": 1}, "x"], "steps": [{"action": "../x", "params": {}}, {"action": "text"}]}}))
    assert doc["recipe"]["trails"] == [] and doc["recipe"]["steps"] == []


def test_uploads_stay_in_the_temp_folder():
    path = map_file._store_upload({"name": "../../etc/..\\evil.py", "text": "x"}, (".gpx", ".igc"))
    try:
        assert os.path.dirname(path) == tempfile.gettempdir() and path.endswith(".gpx"), path
    finally:
        os.remove(path)


def test_clean_trail():
    clean = map_file.clean_trail({"name": "Tour & more.gpx", "text": _GPX})
    for word in ("time", "Watch", "Jo", "hr", "150"):
        assert word not in clean["text"].replace("http", ""), word
    assert clean["text"].count("<trkpt") == 2 and "<ele>1000.5</ele>" in clean["text"]
    from TrailPrint3D.utils.io_gpx import read_gpx

    points = read_gpx(_write("clean.gpx", clean["text"]))[0]
    assert abs(points[1][0] - 47.01) < 1e-6 and points[1][2] == 1100
    igc = map_file.clean_trail({"name": "f.igc", "text": "AXXX123\r\nHFPLTPILOT:Jo\r\n"
                                "B0812344700123N01017456EA0100001050\r\n"})
    assert "Jo" not in igc["text"] and igc["text"].startswith("B0000004700123N01017456EA0100001050")
    try:
        map_file.clean_trail({"name": "x.gpx", "text": "<broken Jo"})
    except map_file.MapFileError:
        pass
    else:
        raise AssertionError("an unreadable trail must not be passed on")


def test_clean_trail_keeps_how_it_was_drawn():
    mark = '<extensions><drawn xmlns="https://trailprint3d.com/drawn">0 p1</drawn></extensions>'
    drawn = _GPX.replace("<trk><trkseg>", f"<trk><name>Jo</name>{mark}<trkseg>")
    clean = map_file.clean_trail({"name": "a.gpx", "text": drawn})["text"]
    assert f"<name>a</name>{mark}<trkseg>" in clean and "150" not in clean
    # Not for another line, and nothing else in its place.
    for other in ("0 p1 s7", "0 p1 Jo1", "0"):
        assert "drawn" not in map_file.clean_trail({"name": "a.gpx", "text": drawn.replace("0 p1", other)})["text"], other


def test_recipe_survives_saving():
    _obj, collection = _made_map()
    path = os.path.join(_TMP.name, "saved.blend")
    bpy.data.libraries.write(path, {collection})
    before = map_file.read_recipe(collection)
    with bpy.data.libraries.load(path) as (_src, dst):
        dst.collections = [collection.name]
    loaded = map_file.read_recipe(dst.collections[0])
    assert loaded == before and loaded["trails"][0] == {"name": "Tour.gpx", "text": _GPX}
    assert loaded["settings"]["objSize"] == 120 and loaded["settings"]["num_subdivisions"] == 5


def test_no_recipe_for_trail_only():
    assert map_file.capture_recipe(bpy.context.scene.tp3d, {"gpx_paths": []}, None) is None


def test_steps_export_open_and_replay():
    obj, collection = _made_map(offset=(200.0, 30.0))
    stamp_trail_stats(obj, name="Tour", length=12.5, elevation=600, hours=3.5, date="2024-05-01")
    session = post_process.PostProcessSession([obj.name])
    assert session.info(bpy.context)["mapFile"] == {"available": True, "reason": "", "hasTrail": True}
    result = session.apply(bpy.context, "magnets", {"diameter": 6, "height": 2})
    assert result.get("applied"), result
    result = session.apply(bpy.context, "text", {
        "map": obj.name, "text": "Hello", "size": 8, "x": 210.0, "y": 25.0, "rotation": 0, "bottom": True})
    assert result.get("applied"), result
    recorded = map_file.read_recipe(collection)["steps"]
    assert recorded[0]["action"] == "magnets", recorded
    # Counted from the map, which stands elsewhere the next time.
    assert (recorded[1]["params"]["x"], recorded[1]["params"]["y"]) == (10.0, -5.0)
    assert "map" not in recorded[1]["params"]
    session.undo(bpy.context)
    assert len(map_file.read_recipe(collection)["steps"]) == 1

    folder = tempfile.mkdtemp(dir=_TMP.name)
    bpy.context.scene.tp3d.export_path = folder
    result = session.export_map_file(bpy.context, "My map", True)
    path = os.path.join(folder, "My map.tp3d")
    assert os.path.isfile(path), result
    with open(path, encoding="utf-8") as f:
        written = f.read()
    for private in ("Jo", "secret", "2024-05-01T", _TMP.name):
        assert private not in written, private
    session.dispose()

    page = map_file.open_file(bpy.context, map_file.parse(written))
    assert page["gpxNames"] == ["Tour.gpx"] and os.path.isfile(page["gpxPaths"][0])
    assert page["objSize"] == 120 and page["shape"] == "hexagon"
    waiting = map_file.pending()
    assert waiting["name"] == "Alps" and len(waiting["steps"]) == 1
    # The original request had nothing excluded; the page's ids stay in the page.
    data = {"excluded_ids": ["way/9"]}
    map_file.merge_excluded(data)
    assert data["excluded_ids"] == ["way/9"]

    again, home = _made_map("Again", offset=(-300.0, 0.0))
    stamp_trail_stats(again, name="Tour", length=12.4, elevation=600, hours=0, date="")
    before = len(again.data.vertices)
    seen = []
    map_file.replay(bpy.context, home, lambda *step: seen.append(step[1:]))
    assert seen == [(1, 1)] and map_file.pending() is None
    assert len(again.data.vertices) != before, "the magnet holes were cut again"
    assert home.name.startswith("Alps") and read_trail_stats(again)["hours"] == 3.5
    assert len(map_file.read_recipe(home)["steps"]) == 1, "saving it again keeps the step"
    assert "map file" in str(again[GENERATION_NOTES_PROP])
    post_process.PostProcessSession([again.name]).dispose()


def test_map_without_recipe_says_why():
    obj, collection = _made_map(recipe=False)
    state = map_file.status(collection)
    assert not state["available"] and "before map files" in state["reason"]
    session = post_process.PostProcessSession([obj.name])
    assert session.export_map_file(bpy.context)["messages"][0]["level"] == "ERROR"
    session.dispose()


def test_failed_step_is_reported():
    map_file._replay = {"name": "", "trail": None, "steps": [{"action": "no_such_tool", "params": {}}],
                        "excluded_ids": ["way/1"], "notes": ["A note."]}
    data = {}
    map_file.merge_excluded(data)
    assert data["excluded_ids"] == ["way/1"]
    obj, collection = _made_map()
    map_file.replay(bpy.context, collection)
    notes = str(obj[GENERATION_NOTES_PROP])
    assert "no_such_tool" in notes and "A note." in notes, notes


def _link(request, **settings):
    tp3d = _fresh_tp3d()
    for key, value in settings.items():
        ui_state.apply_setting_update(tp3d, key, value)
    result = map_link.build(
        request, ui_state.build_settings_row_state(tp3d), ui_state.build_advanced_settings_state(tp3d),
        ui_state.build_element_toggle_states(tp3d), picker_server.build_color_styles_state(tp3d))
    assert result["url"].startswith(map_link.URL + map_link.PREFIX)
    data = result["url"].split(map_link.PREFIX)[1]
    return result, json.loads(zlib.decompress(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)), -15))


def test_link():
    result, shared = _link({"page": _PAGE, "box": _BOX, "hidden": True}, scaleElevation=2.5)
    assert result["missing"] == ["trail", "hidden"]
    assert shared["shape"] == "hexagon" and shared["box"] == [47.02, 46.98, 10.32, 10.26]
    assert shared["size"] == 120 and shared["resolution"] == 5 and shared["rotation"] == 15
    assert shared["settings"]["scaleElevation"] == 2.5
    text = json.dumps(shared)
    assert "secret" not in text and "Tour" not in text and "Path" not in shared["settings"]


def test_link_with_boundary_is_a_rectangle():
    result, shared = _link({"page": {**_PAGE, "gpxPaths": []}, "box": _BOX, "boundary": True}, api="OPENTOPODATA")
    assert result["missing"] == ["boundary", "elevation"]
    assert _link({"page": {**_PAGE, "gpxPaths": [], "drawn": [{}]}, "box": _BOX})[0]["missing"] == ["drawn"]
    assert shared["shape"] == "rectangle" and shared["rotation"] == 0 and "api" not in shared["settings"]


def test_script_json():
    out = picker_server._script_json(json.dumps({"a": "</script>__PORT__"}).encode())
    assert "<" not in out and "__" not in out and json.loads(out) == {"a": "</script>__PORT__"}


for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("test_") and callable(f)]:
    _run(_name, _fn)
_TMP.cleanup()
print(f"\n{_passed} passed, {_failed} failed")
sys.exit(1 if _failed else 0)
