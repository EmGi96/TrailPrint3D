"""Tests for carrying generator settings over into a new Blender session.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_generator_settings.py
"""

import json
import os
import shutil
import sys
import tempfile
import traceback
from unittest.mock import MagicMock, patch

import bpy

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import addon_preferences, constants
from TrailPrint3D.props import ensure_road_types, get_road_active
from TrailPrint3D.utils import color_styles, element_defaults, part_width, presets, ui_state

_passed = 0
_failed = 0
_TEMP_DIR = tempfile.TemporaryDirectory()
constants.generator_settings_dir = os.path.join(_TEMP_DIR.name, "sub")
MAP_FILE = os.path.join(constants.generator_settings_dir, "map.json")


def _fresh_tp3d():
    """A scene with default settings, like a new Blender session's."""
    scene = bpy.data.scenes.new("generator_settings_test")
    ensure_road_types(scene.tp3d)
    return scene.tp3d


def _open_map_generator():
    tp3d = _fresh_tp3d()
    ui_state.restore_generator_settings(tp3d, "map")
    return tp3d


def _run(name, fn):
    global _passed, _failed
    shutil.rmtree(constants.generator_settings_dir, ignore_errors=True)
    ui_state._active_generator = None
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _edit_like_a_page(tp3d):
    ui_state.apply_setting_update(tp3d, "scaleElevation", 3.5)
    ui_state.apply_setting_update(tp3d, "smoothTerrainStrength", 7)
    ui_state.apply_setting_update(tp3d, "elementMode", "SINGLECOLORMODE_REMESH")
    ui_state.apply_advanced_setting_update(tp3d, "colFArea", 42.0)
    ui_state.apply_advanced_setting_update(tp3d, "elSTrackActive", True)
    ui_state.apply_element_toggle(tp3d, "forest")
    ui_state.apply_element_toggle(tp3d, "roads")
    ui_state.apply_color_update(tp3d, {"action": "set", "key": "element_color_base", "value": "#123456"})


def test_page_edits_survive_into_a_new_session():
    tp3d = _open_map_generator()
    forest_before = tp3d.col_fActive
    roads_before = tp3d.show_roads
    _edit_like_a_page(tp3d)

    restored = _open_map_generator()
    assert abs(restored.scaleElevation - 3.5) < 1e-6
    assert restored.smoothTerrainStrength == 7
    assert restored.elementMode == "SINGLECOLORMODE_REMESH"
    assert abs(restored.col_fArea - 42.0) < 1e-6
    assert get_road_active(restored, "track") is True
    assert restored.col_fActive != forest_before
    assert restored.show_roads != roads_before
    assert color_styles.scene_colors(restored)["BASE"] == color_styles.hex_to_srgb("#123456")


def test_worldcover_keeps_its_element_mode():
    # WorldCover supports the extruder modes too, so switching to it must
    # neither force Paint nor lose the restored mode.
    tp3d = _open_map_generator()
    ui_state.apply_setting_update(tp3d, "elementMode", "SINGLECOLORMODE_REMESH")
    ui_state.apply_setting_update(tp3d, "elementSource", "WORLDCOVER")
    assert tp3d.elementMode == "SINGLECOLORMODE_REMESH"

    restored = _fresh_tp3d()
    ui_state.restore_generator_settings(restored, "map")
    assert restored.elementSource == "WORLDCOVER"
    assert restored.elementMode == "SINGLECOLORMODE_REMESH"


def test_reopening_a_generator_keeps_sidebar_changes():
    tp3d = _open_map_generator()
    ui_state.apply_setting_update(tp3d, "scaleElevation", 3.5)

    restored = _fresh_tp3d()
    ui_state.restore_generator_settings(restored, "map")
    restored.scaleElevation = 1.25  # changed from the sidebar afterwards
    ui_state.restore_generator_settings(restored, "map")
    assert abs(restored.scaleElevation - 1.25) < 1e-6


def test_generators_keep_separate_settings_across_sessions():
    tp3d = _fresh_tp3d()
    ui_state.restore_generator_settings(tp3d, "map")
    ui_state.apply_setting_update(tp3d, "scaleElevation", 3.5)
    ui_state.apply_advanced_setting_update(tp3d, "colFArea", 42.0)
    tp3d = _fresh_tp3d()
    ui_state.restore_generator_settings(tp3d, "puzzle")
    ui_state.apply_setting_update(tp3d, "scaleElevation", 1.5)

    default_area = _fresh_tp3d().col_fArea
    restored = _fresh_tp3d()
    ui_state.restore_generator_settings(restored, "puzzle")
    assert abs(restored.scaleElevation - 1.5) < 1e-6
    assert restored.col_fArea == default_area
    restored = _fresh_tp3d()
    ui_state.restore_generator_settings(restored, "map")
    assert abs(restored.scaleElevation - 3.5) < 1e-6
    assert abs(restored.col_fArea - 42.0) < 1e-6


def test_switching_generators_in_one_scene_swaps_their_settings():
    tp3d = _fresh_tp3d()
    ui_state.restore_generator_settings(tp3d, "map")
    ui_state.apply_setting_update(tp3d, "scaleElevation", 3.5)
    ui_state.restore_generator_settings(tp3d, "puzzle")
    ui_state.apply_setting_update(tp3d, "scaleElevation", 1.5)

    ui_state.restore_generator_settings(tp3d, "map")
    assert abs(tp3d.scaleElevation - 3.5) < 1e-6
    # Not the default (4), or the check below can't tell.
    ui_state.apply_setting_update(tp3d, "minThickness", 6.0)  # saved to map, not puzzle
    ui_state.restore_generator_settings(tp3d, "puzzle")
    assert abs(tp3d.scaleElevation - 1.5) < 1e-6
    assert tp3d.minThickness != 6.0


def test_opening_a_page_does_not_overwrite_saved_settings():
    """Every page refreshes its print profile list when it opens."""
    import threading

    from TrailPrint3D import picker_server

    tp3d = _open_map_generator()
    request = {"action": "select", "name": "", "done": threading.Event()}
    picker_server._pending_slicer_profiles.put(request)
    picker_server.process_slicer_profile_requests(tp3d)
    assert request["result"]["ok"] and request["done"].is_set()
    assert not os.path.exists(MAP_FILE)


def test_missing_or_broken_file_keeps_defaults():
    default = _fresh_tp3d().scaleElevation
    tp3d = _open_map_generator()
    assert tp3d.scaleElevation == default

    os.makedirs(constants.generator_settings_dir, exist_ok=True)
    with open(MAP_FILE, "w", encoding="utf-8") as f:
        f.write("{ not json")
    tp3d = _open_map_generator()
    assert tp3d.scaleElevation == default


def test_unusable_values_are_skipped():
    tp3d = _open_map_generator()
    ui_state.save_generator_settings(tp3d)
    with open(MAP_FILE, encoding="utf-8") as f:
        data = json.load(f)
    data["settings"]["api"] = "REMOVED_API"
    data["settings"]["scaleElevation"] = 3.5
    data["settings"]["notASetting"] = 1
    data["colorStyle"] = "USER:Deleted Style"
    with open(MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)

    restored = _open_map_generator()
    assert restored.api == tp3d.api
    assert abs(restored.scaleElevation - 3.5) < 1e-6


class _StubScene(dict):
    """Stands in for a scene's tp3d where the test needs a profile the 3MF
    add-on would provide (the real enum only accepts installed profiles).
    Setting the profile runs the real update callback, like the property does."""

    _profile = "NONE"
    on_save = staticmethod(lambda tp3d: None)  # stands in for save_generator_settings

    @property
    def slicer_profile_name(self):
        return self._profile

    @slicer_profile_name.setter
    def slicer_profile_name(self, value):
        self._profile = value
        with patch.object(ui_state, "save_generator_settings", self.on_save):
            ui_state.slicer_profile_changed(self)


def _write_remembered(profile, generator="map", mtime=None):
    os.makedirs(constants.generator_settings_dir, exist_ok=True)
    path = os.path.join(constants.generator_settings_dir, f"{generator}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"slicerProfile": profile}, f)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def _with_preferred(stored, available):
    """Patch the Default 3MF Export Profile preference: *stored* is what the
    preference holds, *available* the profile names that currently exist."""
    prefs = MagicMock(default_slicer_profile_id=stored)
    items = [(n, n, "") for n in available]
    return (
        patch.object(addon_preferences, "get_prefs", return_value=prefs),
        patch("TrailPrint3D.props._slicer_profile_items_uncached", return_value=items),
    )


def test_default_profile_pref_applies_once_to_a_new_scene():
    scene = _StubScene()
    p1, p2 = _with_preferred("My Printer", ["NONE", "My Printer"])
    with p1, p2:
        ui_state.apply_default_slicer_profile(scene)
        assert scene.slicer_profile_name == "My Printer"
        scene.slicer_profile_name = "NONE"  # a later sidebar pick must stick
        ui_state.apply_default_slicer_profile(scene)
        assert scene.slicer_profile_name == "NONE"


def test_remember_last_used_with_nothing_remembered_changes_nothing():
    scene = _StubScene()
    p1, p2 = _with_preferred("", ["NONE", "My Printer"])
    with p1, p2:
        ui_state.apply_default_slicer_profile(scene)
    assert scene.slicer_profile_name == "NONE"


def test_default_profile_pref_waits_for_an_unavailable_profile():
    scene = _StubScene()
    p1, p2 = _with_preferred("My Printer", ["NONE"])  # 3MF add-on not loaded yet
    with p1, p2:
        ui_state.apply_default_slicer_profile(scene)
        assert scene.slicer_profile_name == "NONE"
    p1, p2 = _with_preferred("My Printer", ["NONE", "My Printer"])
    with p1, p2:
        ui_state.apply_default_slicer_profile(scene)
    assert scene.slicer_profile_name == "My Printer"


def test_default_profile_pref_skips_saved_files():
    scene = _StubScene()
    p1, p2 = _with_preferred("My Printer", ["NONE", "My Printer"])
    with p1, p2, patch.object(ui_state.bpy, "data", MagicMock(filepath="/tmp/x.blend")):
        ui_state.apply_default_slicer_profile(scene)
    assert scene.slicer_profile_name == "NONE"


def test_remembered_profile_is_overridden_only_by_an_explicit_pref():
    snapshot = {"slicerProfile": "Remembered"}
    scene = _StubScene()
    scene.slicer_profile_name = "NONE"
    p1, p2 = _with_preferred("My Printer", ["NONE", "My Printer", "Remembered"])
    with p1, p2:
        ui_state.apply_generator_settings_snapshot(scene, snapshot)
    assert scene.slicer_profile_name == "NONE"  # pref set: remembered one ignored

    p1, p2 = _with_preferred("", ["NONE", "My Printer", "Remembered"])
    with p1, p2:
        ui_state.apply_generator_settings_snapshot(scene, snapshot)
    assert scene.slicer_profile_name == "Remembered"  # pref unset: as before


def test_remember_last_used_applies_the_remembered_profile_at_startup():
    _write_remembered("My Printer")
    scene = _StubScene()
    p1, p2 = _with_preferred("", ["NONE", "My Printer"])
    with p1, p2:
        ui_state.apply_default_slicer_profile(scene)
    assert scene.slicer_profile_name == "My Printer"


def test_remember_last_used_takes_the_most_recently_saved_generator():
    _write_remembered("Older", "map", mtime=1000)
    _write_remembered("Newer", "puzzle", mtime=2000)
    scene = _StubScene()
    p1, p2 = _with_preferred("", ["NONE", "Older", "Newer"])
    with p1, p2:
        ui_state.apply_default_slicer_profile(scene)
    assert scene.slicer_profile_name == "Newer"


def test_explicit_pref_beats_the_remembered_profile_at_startup():
    _write_remembered("Remembered")
    scene = _StubScene()
    p1, p2 = _with_preferred("My Printer", ["NONE", "My Printer", "Remembered"])
    with p1, p2:
        ui_state.apply_default_slicer_profile(scene)
    assert scene.slicer_profile_name == "My Printer"


def test_sidebar_pick_is_saved_but_addon_writes_are_not():
    save = MagicMock()
    _StubScene.on_save = staticmethod(save)
    try:
        scene = _StubScene()
        scene.slicer_profile_name = "Picked"
        assert save.call_count == 1
        save.reset_mock()
        with ui_state._suppress_slicer_profile_save():
            scene.slicer_profile_name = "Restored"
        assert save.call_count == 0
        _write_remembered("My Printer")
        p1, p2 = _with_preferred("", ["NONE", "My Printer"])
        with p1, p2:
            ui_state.apply_default_slicer_profile(_StubScene())
        assert save.call_count == 0  # startup restore doesn't rewrite the file
    finally:
        _StubScene.on_save = staticmethod(lambda tp3d: None)


def test_default_profile_pref_stores_the_name_not_an_index():
    prefs = addon_preferences.get_prefs()
    prefs.default_slicer_profile = "NONE"
    assert prefs.default_slicer_profile_id == "NONE"
    prefs.default_slicer_profile = "__UNSET__"
    assert prefs.default_slicer_profile_id == ""
    # A profile that has gone away shows as "Remember last used" but is kept for when it returns.
    prefs.default_slicer_profile_id = "Gone Printer"
    assert prefs.default_slicer_profile == "__UNSET__"
    assert prefs.default_slicer_profile_id == "Gone Printer"
    assert addon_preferences.get_default_slicer_profile() is None
    prefs.default_slicer_profile_id = ""


def test_picking_a_default_profile_switches_the_sidebar():
    save = MagicMock()
    _StubScene.on_save = staticmethod(save)
    try:
        scene = _StubScene()
        p1, p2 = _with_preferred("My Printer", ["NONE", "My Printer"])
        with p1, p2, patch.object(ui_state.bpy, "data", MagicMock(filepath="/tmp/x.blend")):
            ui_state.default_slicer_profile_changed(scene)
        assert scene.slicer_profile_name == "My Printer"  # saved .blend or not
        assert save.call_count == 0  # not a user pick, stays out of the remembered file
        scene = _StubScene()
        p1, p2 = _with_preferred("My Printer", ["NONE", "My Printer"])
        with p1, p2:
            ui_state.default_slicer_profile_changed(scene)
            scene.slicer_profile_name = "NONE"  # a later sidebar pick must stick
            ui_state.apply_default_slicer_profile(scene)
        assert scene.slicer_profile_name == "NONE"
    finally:
        _StubScene.on_save = staticmethod(lambda tp3d: None)


def test_remember_last_used_leaves_the_sidebar_alone():
    scene = _StubScene()
    scene.slicer_profile_name = "Current"
    p1, p2 = _with_preferred("", ["NONE", "Current"])
    with p1, p2:
        ui_state.default_slicer_profile_changed(scene)
    assert scene.slicer_profile_name == "Current"


def test_default_profile_pref_runs_its_update_callback():
    prefs = addon_preferences.get_prefs()
    with patch.object(ui_state, "default_slicer_profile_changed") as changed:
        prefs.default_slicer_profile = "NONE"
    changed.assert_called_once_with(bpy.context.scene.tp3d)
    prefs.default_slicer_profile = "__UNSET__"


def _without_skipped(snapshot):
    snapshot = dict(snapshot)
    snapshot["settings"] = {
        k: v for k, v in snapshot["settings"].items() if k not in ui_state._RESET_SKIPPED_SETTINGS
    }
    return snapshot


def test_reset_restores_every_default():
    """The Settings popup's Reset All Settings, through the same queue action
    picker_server's /reset_settings sends."""
    tp3d = _open_map_generator()
    _edit_like_a_page(tp3d)
    ui_state.apply_setting_update(tp3d, "elementSource", "WORLDCOVER")
    ui_state.apply_element_toggle(tp3d, "forest")  # the WorldCover flag
    ui_state.apply_setting_update(tp3d, "elementSource", "OSM")
    ui_state.apply_setting_update(tp3d, "api", "OPENTOPODATA")
    ui_state.apply_setting_update(tp3d, "texUseTexture", False)
    ui_state.apply_setting_update(tp3d, "disableCache", True)
    ui_state.apply_element_toggle(tp3d, "roads")  # off again: remembers Track + the bootstrap tiers
    ui_state.apply_color_update(tp3d, {"action": "apply", "style": list(color_styles.BUILT_IN_STYLES)[-1]})
    tp3d.disable_3mf_export = True
    ui_state.apply_setting_update(tp3d, "objSize", 150)
    ui_state.apply_setting_update(tp3d, "titlefield", "My Title")  # Shape Extras text: kept
    assert "_toggle_remember_roads" in tp3d.keys()

    ui_state.apply_color_update(tp3d, {"action": "reset"})

    fresh = _fresh_tp3d()
    reset = ui_state.build_generator_settings_snapshot(tp3d)
    expected = ui_state.build_generator_settings_snapshot(fresh)
    assert _without_skipped(reset) == _without_skipped(expected), (reset, expected)
    assert tp3d.tex_use_texture_choice is True
    assert tp3d.disable_3mf_export is False
    assert "_toggle_remember_roads" not in tp3d.keys()
    assert tp3d.objSize == 100
    assert tp3d.titlefield == "My Title"
    # Saved, so the next session also starts from the defaults.
    with open(MAP_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    saved.pop("defaults")
    assert _without_skipped(saved) == _without_skipped(json.loads(json.dumps(expected)))


def test_settings_from_before_the_shared_smallest_area():
    """Changed thresholds stay, untouched ones become the shared value."""
    from TrailPrint3D.utils.min_area import min_area

    tp3d = _open_map_generator()

    def reopened(**old):
        ui_state.save_generator_settings(tp3d)
        with open(MAP_FILE, encoding="utf-8") as f:
            data = json.load(f)
        for key in ("elMinArea", "elMinAreaOwn"):
            del data["advanced"][key]
        data["advanced"].update(old)
        with open(MAP_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
        fresh = _fresh_tp3d()
        ui_state.restore_generator_settings(fresh, "map")
        return fresh

    fresh = reopened()
    assert (fresh.el_minArea, fresh.el_minAreaOwn) == (10, False)
    assert min_area(fresh, "col_wArea") == 10

    fresh = reopened(colFArea=25.0)
    assert (fresh.el_minArea, fresh.el_minAreaOwn) == (25, True)
    assert min_area(fresh, "col_fArea") == 25 and min_area(fresh, "col_wArea") == 1
    # Kept over the next session, until the shared one is edited.
    ui_state.save_generator_settings(fresh)
    again = _fresh_tp3d()
    ui_state.restore_generator_settings(again, "map")
    assert again.el_minAreaOwn and min_area(again, "col_wArea") == 1
    ui_state.apply_advanced_setting_update(again, "elMinArea", 4)
    assert not again.el_minAreaOwn and min_area(again, "col_fArea") == 4

    # A history entry from before it: always as it was.
    ui_state.apply_advanced_setting_update(again, "colFArea", 10)
    ui_state.apply_advanced_setting_update(again, "_oldAreas", True)
    assert again.el_minAreaOwn and min_area(again, "col_scrArea") == 1


def test_scene_from_before_the_shared_smallest_area():
    from TrailPrint3D.utils.min_area import upgrade_scene

    tp3d = _fresh_tp3d()
    upgrade_scene(tp3d)
    assert not tp3d.el_minAreaOwn and tp3d.el_minArea == 10
    tp3d.col_grArea = 3
    upgrade_scene(tp3d)
    assert tp3d.el_minAreaOwn and tp3d.el_minArea == 10
    tp3d.el_minArea = 2
    upgrade_scene(tp3d)  # decided once
    assert not tp3d.el_minAreaOwn and tp3d.el_minArea == 2


def test_border_from_before_it_was_in_mm():
    """A chosen percentage becomes mm on the map's size, an untouched one the
    new default. Decided once."""
    from TrailPrint3D.utils.plate_settings import upgrade_built_plate, upgrade_scene

    tp3d = _fresh_tp3d()
    upgrade_scene(tp3d)
    assert (tp3d.plateBorder, tp3d.shellExtraHeight, tp3d.plateThickness) == (10, 2, 5)
    tp3d.objSize = 150
    tp3d.outerBorderSize = 20
    upgrade_scene(tp3d)
    assert tp3d.plateBorder == 10 and not tp3d.is_property_set("outerBorderSize")
    tp3d.outerBorderSize = 30
    upgrade_scene(tp3d)
    assert tp3d.plateBorder == 22.5
    tp3d.outerBorderSize = 80
    upgrade_scene(tp3d)
    assert tp3d.plateBorder == 22.5

    shell = {"outerBorderSize": 20, "plateThickness": 7, "shellWallThickness": 1.2}
    upgrade_built_plate("SHELL", shell, 200)
    assert shell == {"plateBorder": 20, "shellExtraHeight": 7, "shellWallThickness": 1.2}


def test_a_file_opens_with_the_upgrades():
    """startup_function runs on every opened file."""
    import TrailPrint3D as addon

    tp3d = _fresh_tp3d()
    tp3d.objSize = 100
    tp3d.outerBorderSize = 40
    tp3d.col_grArea = 3
    addon.startup_function(bpy.context.scene)
    assert tp3d.plateBorder == 20 and tp3d.el_minAreaOwn


def test_changed_defaults_replace_old_saved_ones_once():
    tp3d = _open_map_generator()
    ui_state.apply_advanced_setting_update(tp3d, "colWFlattenTop", True)
    ui_state.apply_advanced_setting_update(tp3d, "elXSkiDifficulty", False)

    def reopened():
        fresh = _fresh_tp3d()
        ui_state.restore_generator_settings(fresh, "map")
        return fresh.col_wFlattenTop, fresh.el_xSkiDifficulty

    assert reopened() == (True, False)  # picked now: kept
    with open(MAP_FILE, encoding="utf-8") as f:
        data = json.load(f)
    del data["defaults"]  # a file from before the defaults changed
    with open(MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    assert reopened() == (False, True)




def test_profile_manager_deletes_and_renames():
    """The post-process page's profile manager: delete/rename go to the 3MF
    add-on's storage, and a scene using the profile follows (rename) or falls
    back to the built-in one (delete). The built-in one can't be touched."""
    from types import SimpleNamespace

    from TrailPrint3D import picker_server

    stored = ["Bambu P1S", "Prusa MK4"]

    class FakeStorage:
        @staticmethod
        def list_profiles():
            return [SimpleNamespace(name=n) for n in stored]

        @staticmethod
        def delete_profile(name):
            if name not in stored:
                return False
            stored.remove(name)
            return True

        @staticmethod
        def rename_profile(old, new):
            stored[stored.index(old)] = new
            return True

    tp3d = SimpleNamespace(slicer_profile_name="Bambu P1S", slicer_profile_id="Bambu P1S")
    with patch.object(picker_server, "_shared_profile_storage", lambda: FakeStorage):
        ok, _msg = picker_server._rename_slicer_profile(tp3d, "Bambu P1S", "Prusa MK4")
        assert not ok and stored == ["Bambu P1S", "Prusa MK4"]  # name taken
        ok, _msg = picker_server._rename_slicer_profile(tp3d, "Bambu P1S", "  My P1S ")
        assert ok and stored == ["My P1S", "Prusa MK4"]
        assert tp3d.slicer_profile_name == "My P1S"

        ok, _msg = picker_server._delete_slicer_profile(tp3d, "Prusa MK4")
        assert ok and stored == ["My P1S"] and tp3d.slicer_profile_name == "My P1S"
        ok, _msg = picker_server._delete_slicer_profile(tp3d, "My P1S")
        assert ok and stored == [] and tp3d.slicer_profile_name == "NONE"

        assert not picker_server._delete_slicer_profile(tp3d, "NONE")[0]
        assert not picker_server._rename_slicer_profile(tp3d, "NONE", "X")[0]
        assert not picker_server._delete_slicer_profile(tp3d, "Gone")[0]





def test_generator_menu_lists_the_registered_generators():
    """The page header's generator dropdown: the page's own generator is
    current, and only registered generators are offered (the Premium ones
    only in the Premium build)."""
    from TrailPrint3D import picker_server

    menu = picker_server.build_generator_menu("generators/map_generator.html")
    ids = [item["id"] for item in menu["items"]]
    assert menu["current"] == "map_generator", menu
    for op_id in ("map_generator", "puzzle_configurator", "medal_holder_generator",
                  "backplate_generator", "post_process_generator"):
        assert op_id in ids, (op_id, ids)
    for op_id in ids:
        assert picker_server._generator_registered(op_id), op_id
    assert picker_server.build_generator_menu("premium/generators/puzzleGenerator_pe.html")["current"] == "puzzle_configurator"
    assert picker_server.build_generator_menu("postProcessGenerator.html")["current"] == "post_process_generator"


def _elements(tp3d):
    return {a: getattr(tp3d, a) for a in element_defaults.ELEMENTS_ON}


def _roads_on(tp3d):
    return {item.road_id for item in tp3d.road_types if item.active}


def _load_scene(tp3d):
    """What opening a saved file does to its scene."""
    part_width.upgrade_scene(tp3d, True)
    element_defaults.upgrade_scene(tp3d)
    ensure_road_types(tp3d)


def test_new_users_start_with_the_elements_on():
    tp3d = bpy.data.scenes.new("generator_settings_test").tp3d
    _load_scene(tp3d)
    assert all(_elements(tp3d).values()), _elements(tp3d)
    assert _roads_on(tp3d) == element_defaults.ROAD_TYPES_ON
    # Changing something else and opening the file again keeps them.
    tp3d.objSize = 123
    _load_scene(tp3d)
    assert all(_elements(tp3d).values()), _elements(tp3d)
    assert _roads_on(tp3d) == element_defaults.ROAD_TYPES_ON

    ui_state.apply_element_toggle(tp3d, "roads")
    ui_state.apply_advanced_setting_update(tp3d, "elSMinorActive", False)
    tp3d.col_fActive = False
    ui_state.reset_generator_settings(tp3d)
    assert all(_elements(tp3d).values()), _elements(tp3d)
    assert _roads_on(tp3d) == element_defaults.ROAD_TYPES_ON


def test_scenes_from_before_keep_their_elements_off():
    tp3d = bpy.data.scenes.new("generator_settings_test").tp3d
    tp3d.objSize = 123
    tp3d.col_fActive = True
    _load_scene(tp3d)
    assert {a for a, on in _elements(tp3d).items() if on} == {"col_fActive"}
    assert _roads_on(tp3d) == set()


def test_settings_from_before_keep_their_elements_off():
    tp3d = _open_map_generator()
    ui_state.apply_setting_update(tp3d, "scaleElevation", 3.5)
    with open(MAP_FILE, encoding="utf-8") as fh:
        saved = json.load(fh)
    saved["elements"] = {"col_fActive": True}
    for field in ui_state._ADVANCED_SETTINGS_FIELDS:
        if field.get("attr") in element_defaults.ELEMENTS_ON or "road_id" in field:
            saved["advanced"].pop(field["key"], None)
    with open(MAP_FILE, "w", encoding="utf-8") as fh:
        json.dump(saved, fh)

    ui_state._active_generator = None
    restored = _open_map_generator()
    assert abs(restored.scaleElevation - 3.5) < 1e-6
    assert {a for a, on in _elements(restored).items() if on} == {"col_fActive"}
    assert _roads_on(restored) == set()


def test_presets_from_before_keep_their_elements_off():
    tp3d = bpy.context.scene.tp3d
    before = _elements(tp3d)
    with patch.object(constants, "preset_dir", os.path.join(_TEMP_DIR.name, "presets")):
        try:
            presets.save_myproperties_to_csv("old")
            path = os.path.join(constants.preset_dir, "old.csv")
            with open(path, encoding="utf-8", newline="") as fh:
                lines = fh.readlines()
            gone = (*element_defaults.ELEMENTS_ON, "road_types.")
            kept = [line for line in lines if not line.lstrip('"').startswith(gone)]
            assert len(kept) < len(lines)
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.writelines(kept)
            for attr in element_defaults.ELEMENTS_ON:
                setattr(tp3d, attr, True)
            presets.load_myproperties_from_csv("old")
            assert not any(_elements(tp3d).values()), _elements(tp3d)
            assert not _roads_on(tp3d) & element_defaults.ROAD_TYPES_ON
        finally:
            for attr, on in before.items():
                setattr(tp3d, attr, on)


def test_opentopography_key_goes_to_the_preferences_only():
    prefs = addon_preferences.get_prefs()
    before = prefs.openTopographyApiKey
    try:
        tp3d = _open_map_generator()
        ui_state.apply_setting_update(tp3d, "openTopographyApiKey", "  secret-key ")
        assert prefs.openTopographyApiKey == "secret-key"
        state = ui_state.build_settings_row_state(tp3d)
        assert state["openTopographyKeySet"] is True
        assert "secret-key" not in json.dumps(state)
        ui_state.apply_setting_update(tp3d, "scaleElevation", 3.5)
        with open(MAP_FILE, encoding="utf-8") as fh:
            assert "secret-key" not in fh.read()
        ui_state.apply_setting_update(tp3d, "openTopographyApiKey", "")
        assert ui_state.build_settings_row_state(tp3d)["openTopographyKeySet"] is False
    finally:
        prefs.openTopographyApiKey = before


_run("new users start with the elements on", test_new_users_start_with_the_elements_on)
_run("scenes from before keep their elements off", test_scenes_from_before_keep_their_elements_off)
_run("settings from before keep their elements off", test_settings_from_before_keep_their_elements_off)
_run("presets from before keep their elements off", test_presets_from_before_keep_their_elements_off)
_run("the OpenTopography key goes to the preferences only", test_opentopography_key_goes_to_the_preferences_only)
_run("page edits survive into a new session", test_page_edits_survive_into_a_new_session)
_run("reset restores every default", test_reset_restores_every_default)
_run("changed defaults replace old saved ones once", test_changed_defaults_replace_old_saved_ones_once)
_run("WorldCover keeps its element mode", test_worldcover_keeps_its_element_mode)
_run("reopening a generator keeps sidebar changes", test_reopening_a_generator_keeps_sidebar_changes)
_run("generators keep separate settings across sessions", test_generators_keep_separate_settings_across_sessions)
_run("switching generators in one scene swaps their settings", test_switching_generators_in_one_scene_swaps_their_settings)
_run("opening a page doesn't overwrite saved settings", test_opening_a_page_does_not_overwrite_saved_settings)
_run("missing or broken file keeps defaults", test_missing_or_broken_file_keeps_defaults)
_run("unusable values are skipped", test_unusable_values_are_skipped)
_run("default profile pref applies once to a new scene", test_default_profile_pref_applies_once_to_a_new_scene)
_run("remember last used with nothing remembered changes nothing", test_remember_last_used_with_nothing_remembered_changes_nothing)
_run("default profile pref waits for an unavailable profile", test_default_profile_pref_waits_for_an_unavailable_profile)
_run("default profile pref skips saved files", test_default_profile_pref_skips_saved_files)
_run("remembered profile overridden only by an explicit pref", test_remembered_profile_is_overridden_only_by_an_explicit_pref)
_run("remember last used applies the remembered profile at startup", test_remember_last_used_applies_the_remembered_profile_at_startup)
_run("remember last used takes the most recently saved generator", test_remember_last_used_takes_the_most_recently_saved_generator)
_run("explicit pref beats the remembered profile at startup", test_explicit_pref_beats_the_remembered_profile_at_startup)
_run("sidebar pick is saved but add-on writes are not", test_sidebar_pick_is_saved_but_addon_writes_are_not)
_run("default profile pref stores the name, not an index", test_default_profile_pref_stores_the_name_not_an_index)
_run("picking a default profile switches the sidebar", test_picking_a_default_profile_switches_the_sidebar)
_run("remember last used leaves the sidebar alone", test_remember_last_used_leaves_the_sidebar_alone)
_run("default profile pref runs its update callback", test_default_profile_pref_runs_its_update_callback)
_run("profile manager deletes and renames", test_profile_manager_deletes_and_renames)
_run("generator menu lists the registered generators", test_generator_menu_lists_the_registered_generators)

_TEMP_DIR.cleanup()
print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    raise SystemExit(1)
