"""UI/state bridge helpers for the map picker and puzzle picker web front-ends.

These build/apply state dictionaries (fetch progress chips, element toggles,
settings rows, advanced settings) from/to the Scene property group. They are
kept separate from the generation pipeline modules since they don't run as
part of runGeneration()'s phase sequence.
"""

import contextlib
import functools
import json
import os

import bpy  # type: ignore

from .. import constants as const
from . import own_modes as _own_modes
from .element_defaults import ROAD_TYPES_ON, turn_off_missing
from .min_area import keep_old_areas
from .plate_settings import keep_old_border
from .osm import extras as _extras


# ---------------------------------------------------------------------------
# Coloring-element definitions — used by both the OSM prefetch helper and the
# main terrain-element builder.  Tuple layout:
#   (result_key, active_flag_attr, max_size_const, phase_label, fetch_message)
# Built per call rather than at import time -- the size limits are user-
# adjustable in the Add-on Preferences.
# ---------------------------------------------------------------------------
def coloring_elements():
    return [
        (
            "forest",
            "col_fActive",
            const.FOREST_MAXSIZE,
            "Forest",
            "Fetching forest data\u2026",
        ),
        (
            "water",
            lambda t: t.col_wBodiesActive or t.col_wMinorActive or t.col_wMajorActive,
            const.WATER_MAXSIZE,
            "Water",
            "Fetching water data\u2026",
        ),
        (
            "scree",
            "col_scrActive",
            const.SCREE_MAXSIZE,
            "Scree",
            "Fetching scree data\u2026",
        ),
        ("city", "col_cActive", const.CITY_MAXSIZE, "City", "Fetching city data\u2026"),
        (
            "greenspace",
            "col_grActive",
            const.GREENSPACE_MAXSIZE,
            "Greenspace",
            "Fetching greenspace data\u2026",
        ),
        (
            "farmland",
            "col_faActive",
            const.FARMLAND_MAXSIZE,
            "Farmland",
            "Fetching farmland data\u2026",
        ),
        (
            "glacier",
            "col_glActive",
            const.GLACIER_MAXSIZE,
            "Glacier",
            "Fetching glacier data\u2026",
        ),
    ] + _extras.coloring_entries(const.EXTRAS_MAXSIZE)


# ---------------------------------------------------------------------------
# Shared helper: build the fetch-item list for the progress chip strip
# ---------------------------------------------------------------------------


def build_fetch_items(map_km=None):
    """Return the list of fetch-item dicts for the active scene settings."""
    tp3d = bpy.context.scene.tp3d
    if map_km is None:
        map_km = round(tp3d.get("sMapInKm", 0), 1)
    items = [{"key": "elevation", "icon": "E", "label": "Elevation"}]
    if tp3d.elementSource == "WORLDCOVER":
        # WorldCover builds every category off one combined image fetch (see
        # terrain_gen.py's _rg_start_satellite_prefetch / satellite.py's
        # landcover_polygons) and the element phase skips all of the OSM defs below
        # entirely when elementSource == "WORLDCOVER" -- so none of them are
        # ever actually fetched here either, regardless of leftover OSM flags.
        if any_landcover_active(tp3d):
            items.append({"key": "landcover", "icon": "L", "label": "Land Cover"})
        return items
    defs = [
        ("forest", "col_fActive", const.FOREST_MAXSIZE, "F", "Forest"),
        ("water", None, const.WATER_MAXSIZE, "W", "Water"),
        ("scree", "col_scrActive", const.SCREE_MAXSIZE, "S", "Scree"),
        ("city", "col_cActive", const.CITY_MAXSIZE, "C", "City"),
        ("greenspace", "col_grActive", const.GREENSPACE_MAXSIZE, "G", "Green"),
        ("farmland", "col_faActive", const.FARMLAND_MAXSIZE, "A", "Farm"),
        ("glacier", "col_glActive", const.GLACIER_MAXSIZE, "I", "Glacr"),
        ("buildings", "el_bActive", const.BUILDINGS_MAXSIZE, "B", "Build"),
        ("roads", None, const.ROADS_MAXSIZE, "R", "Roads"),
        ("extras", None, const.EXTRAS_MAXSIZE, "X", "Extras"),
    ]
    for key, flag, max_size, icon, label in defs:
        if key == "water":
            water_feats = (
                tp3d.col_wBodiesActive or tp3d.col_wMinorActive or tp3d.col_wMajorActive
            ) and map_km <= const.WATER_MAXSIZE
            active = tp3d.show_water and (
                water_feats
                or (tp3d.el_oActive == 1 and map_km <= const.COASTLINE_MAXSIZE)
            )
            max_size = None
        elif key == "roads":
            from ..props import get_road_active
            from .osm.fetch_utils import (
                allowed_road_tiers,
            )
            from .osm.roads import TIER_TAGS

            _allowed = allowed_road_tiers(map_km)
            active = tp3d.show_roads and (
                any(get_road_active(tp3d, t) and t in _allowed for t in TIER_TAGS)
                # Railways report to the Roads chip too (extras.chip_key).
                or (
                    _extras.kind_active(tp3d, "RAILWAY")
                    and map_km <= const.EXTRAS_MAXSIZE
                )
            )
            max_size = (
                None  # mapsize already folded into `active` via allowed_road_tiers
            )
        elif key == "extras":
            active = _extras.any_active(tp3d)
        else:
            active = bool(flag and getattr(tp3d, flag, 0) == 1)
        if active and (max_size is None or map_km <= max_size):
            items.append({"key": key, "icon": icon, "label": label})
    return items


# 'water' and 'roads' are each an OR of several independent sub-checkboxes
# with no single master flag on the PropertyGroup; 'elevation' has no
# toggle at all (the base terrain height is always fetched). Shared by
# build_element_toggle_states and apply_element_toggle below so the two
# stay in sync by construction rather than by convention.
# 'water' is an OR of several independent sub-checkboxes with no single
# master flag on the PropertyGroup; 'roads' is the same idea but its 9
# sub-checkboxes live in the road_types CollectionProperty instead of plain
# attributes, so it can't share water's getattr/setattr-based tuple -- see
# _road_subflags/_get_composite_flag/_set_composite_flag below. 'elevation'
# has no toggle at all (the base terrain height is always fetched). Shared
# by build_element_toggle_states and apply_element_toggle below so the two
# stay in sync by construction rather than by convention.
_ELEMENT_SINGLE_FLAGS = {
    "forest": "col_fActive",
    "scree": "col_scrActive",
    "city": "col_cActive",
    "greenspace": "col_grActive",
    "farmland": "col_faActive",
    "glacier": "col_glActive",
    "buildings": "el_bActive",
}

# ESA WorldCover's own element flags -- each a single BoolProperty (unlike
# OSM's 'water', there's no composite/sub-checkbox breakdown per category),
# used instead of _ELEMENT_SINGLE_FLAGS/_ELEMENT_COMPOSITE_FLAGS whenever
# tp3d.elementSource == "WORLDCOVER". Shares 'water'/'forest'/'city'/
# 'greenspace'/'farmland'/'glacier' keys with the OSM side on purpose (same
# on-screen concept, different data source -- the picker page only ever
# shows one set of chips at a time, per ELEMENT_SOURCE) so ELEMENT_ICONS/
# ELEMENT_CARD_LABELS can be reused as-is; 'mountain' is WorldCover-only,
# mirrors panels.py's _LANDCOVER_COLOR_ROWS.
_LANDCOVER_SINGLE_FLAGS = {
    "water": "col_lcWaterActive",
    "forest": "col_lcForestActive",
    "mountain": "col_lcMountainActive",
    "city": "col_lcCityActive",
    "greenspace": "col_lcGreenspaceActive",
    "farmland": "col_lcFarmlandActive",
    "glacier": "col_lcGlacierActive",
}
_ELEMENT_COMPOSITE_FLAGS = {
    "water": (
        (
            "col_wBodiesActive",
            "col_wMinorActive",
            "col_wMajorActive",
            "el_oActive",
        ),
        ("col_wBodiesActive",),
    ),
    "extras": (_extras.SUB_FLAGS, _extras.BOOTSTRAP_FLAGS),
}

# The N-panel's own master checkbox for each composite -- generation and
# prefetch only use a composite's sub-flags while this is on (e.g.
# props.any_road_active), so the picker's on/off for the category IS this
# checkbox; the sub-flags only pick what's included.
_COMPOSITE_MASTER_FLAGS = {
    "water": "show_water",
    "roads": "show_roads",
    "extras": "show_extras",
}


def _road_subflags():
    """Road tier ids in display order -- the 'roads' composite's sub-flags,
    plus the Railways pseudo tier (a plain BoolProperty, see
    _get_composite_flag). Deferred import: see utils.osm.roads.TIER_TAGS."""
    from .osm.roads import TIER_TAGS

    return (*TIER_TAGS.keys(), _extras.RAILWAY_ROAD_ID)


# Bootstrap sub-flags for the 'roads' composite's toggle-ON with nothing
# ticked (see apply_element_toggle's docstring).
_ROADS_BOOTSTRAP = ("major", "minor")


def _get_composite_flag(tp3d, key, subflag):
    if key == "roads" and subflag == _extras.RAILWAY_ROAD_ID:
        return bool(getattr(tp3d, _extras.RAILWAY_FLAG))
    if key == "roads":
        from ..props import get_road_active

        return get_road_active(tp3d, subflag)
    return bool(getattr(tp3d, subflag))


def _set_composite_flag(tp3d, key, subflag, value):
    if key == "roads" and subflag == _extras.RAILWAY_ROAD_ID:
        setattr(tp3d, _extras.RAILWAY_FLAG, bool(value))
    elif key == "roads":
        from ..props import set_road_active

        set_road_active(tp3d, subflag, value)
    else:
        setattr(tp3d, subflag, bool(value))


def any_landcover_active(tp3d):
    """At least one ESA WorldCover element is ticked -- with none, the
    land-cover fetch would paint nothing, so it's skipped entirely."""
    return any(getattr(tp3d, attr) for attr in _LANDCOVER_SINGLE_FLAGS.values())


def build_element_toggle_states(tp3d=None):
    """Which of the element categories are currently toggled on in the
    scene settings, keyed the same as build_fetch_items / progress_win._ICON_MAP
    for OSM, or _LANDCOVER_SINGLE_FLAGS's own keys when
    tp3d.elementSource == "WORLDCOVER" -- the picker pages' element-status
    strip and Settings modal Elements tab pick whichever set applies
    (element_status.js's ELEMENT_SOURCE).

    Unlike build_fetch_items, this ignores per-category map-size cutoffs
    (const.FOREST_MAXSIZE etc.) -- those only matter once a map_km is known,
    but this is read by the picker pages *before* an area has been drawn, to
    show which elements the current settings would include.
    """
    if tp3d is None:
        tp3d = bpy.context.scene.tp3d
    states = {"elevation": True}
    if tp3d.elementSource == "WORLDCOVER":
        for key, attr in _LANDCOVER_SINGLE_FLAGS.items():
            states[key] = bool(getattr(tp3d, attr))
        return states
    for key, attr in _ELEMENT_SINGLE_FLAGS.items():
        states[key] = bool(getattr(tp3d, attr))
    # Composites follow their N-panel master checkbox alone -- the sub-flags
    # only pick what's included, so unticking all of them leaves the
    # category on (just with nothing in it), same as in the N-panel.
    for key, attr in _COMPOSITE_MASTER_FLAGS.items():
        states[key] = bool(getattr(tp3d, attr))
    return states


def _saves_generator_settings(apply_update):
    """Persist the settings after each edit a generator page makes -- see
    save_generator_settings."""

    @functools.wraps(apply_update)
    def wrapper(tp3d, *args):
        apply_update(tp3d, *args)
        save_generator_settings(tp3d)

    return wrapper


@_saves_generator_settings
def apply_element_toggle(tp3d, key):
    """Flip one element category's enabled state -- applied on Blender's
    main thread from a picker page's element-status chip click (queued by
    picker_server.py's /toggle_element, drained via drain_pending_toggles
    from the calling operator's modal() timer tick; the HTTP server itself
    runs on a background thread and can't safely touch scene data).

    'elevation' has no toggle and is ignored. For the single-flag
    categories this just inverts the one BoolProperty. For the composites
    (water, roads), the toggle flips the N-panel master checkbox
    (_COMPOSITE_MASTER_FLAGS) and leaves the sub-flags alone, so a mix
    fine-tuned in the N-panel (e.g. only Tracks + Footways) survives a quick
    off/on from the picker. Toggling OFF also remembers that mix in a scene
    custom property (shown greyed out while off, see
    build_composite_remembered_state); toggling ON with no sub-flag ticked
    ticks the category's default sub-flags (Ponds & Lakes for water, Major +
    Minor Roads for roads, none for extras).

    ESA WorldCover (tp3d.elementSource == "WORLDCOVER") has none of the OSM
    composites -- every _LANDCOVER_SINGLE_FLAGS category is a plain
    BoolProperty, so it's just inverted directly, same as an OSM single flag.
    """
    if tp3d.elementSource == "WORLDCOVER":
        attr = _LANDCOVER_SINGLE_FLAGS.get(key)
        if attr:
            setattr(tp3d, attr, not getattr(tp3d, attr))
        return

    if key in _ELEMENT_SINGLE_FLAGS:
        attr = _ELEMENT_SINGLE_FLAGS[key]
        setattr(tp3d, attr, not getattr(tp3d, attr))
        return

    if key == "roads":
        subflags, bootstrap = _road_subflags(), _ROADS_BOOTSTRAP
    elif key in _ELEMENT_COMPOSITE_FLAGS:
        subflags, bootstrap = _ELEMENT_COMPOSITE_FLAGS[key]
    else:
        return  # 'elevation' or an unrecognized key -- nothing to toggle

    remember_key = f"_toggle_remember_{key}"
    master = _COMPOSITE_MASTER_FLAGS[key]
    any_sub = any(_get_composite_flag(tp3d, key, f) for f in subflags)
    if getattr(tp3d, master):
        # Off = the master only; the sub-flags stay as they are (generation
        # ignores them while the master is off), so the N-panel keeps them.
        if any_sub:
            tp3d[remember_key] = [
                bool(_get_composite_flag(tp3d, key, f)) for f in subflags
            ]
        setattr(tp3d, master, False)
    else:
        setattr(tp3d, master, True)
        if any_sub:
            return
        for f in bootstrap:
            _set_composite_flag(tp3d, key, f, True)


# The Settings popup's Map tab -- a small, fixed whitelist of scene fields
# exposed for direct editing from the picker pages (see picker_server.py's
# /update_setting). Keyed by the same name on both sides so
# build_settings_row_state / apply_setting_update stay in sync by
# construction.
_SETTINGS_ROW_FIELDS = {
    "elementSource": ("elementSource", str),
    "elementMode": ("elementMode", str),
    "scaleElevation": ("scaleElevation", float),
    "elevationMode": ("elevationMode", str),
    "fixedHeightMM": ("fixedHeightMM", float),
    "minThickness": ("minThickness", float),
    "shapeRotation": ("shapeRotation", int),
    "smoothTerrainTop": ("smoothTerrainTop", bool),
    "smoothTerrainStrength": ("smoothTerrainStrength", int),
    "pathThickness": ("pathThickness", float),
    "trailStyle": ("trailStyle", str),
    "trailHeight": ("trailHeight", float),
    "overwritePathElevation": ("overwritePathElevation", bool),
    "removePreviousModels": ("removePreviousModels", bool),
    "objSize": ("objSize", int),
    "resolution": ("num_subdivisions", int),
    "singleColorMode": ("singleColorMode", bool),
    "singleColorModeHeight": ("singleColorModeHeight", float),
    "singleColorModeTolerance": ("tolerance", float),
    # Post-processing page's export dock: "Auto-export after generating"
    # (inverted there).
    "disableAutoExport": ("disable_auto_export", bool),
    # Map generator pages' Shape Extras "Text Settings" popup
    # (assets/shape_extras.js) -- mirrors panels.py's Shape Extras box.
    "textFont": ("textFont", str),
    "textSize": ("textSize", int),
    "textSizeTitle": ("textSizeTitle", int),
    "titlefield": ("titlefield", str),
    "textfield1": ("textfield1", str),
    "textfield2": ("textfield2", str),
    "textfield3": ("textfield3", str),
    "textfield4": ("textfield4", str),
    "textfield5": ("textfield5", str),
    "textfield6": ("textfield6", str),
    "textfield7": ("textfield7", str),
    "titleIcon": ("titleIcon", str),
    "iconText1": ("iconText1", str),
    "iconText2": ("iconText2", str),
    "iconText3": ("iconText3", str),
    "iconText4": ("iconText4", str),
    "iconText5": ("iconText5", str),
    "iconText6": ("iconText6", str),
    "iconText7": ("iconText7", str),
    # The Material Design Icon names those use while set to "mdi" (the
    # generator pages' icon picker, picker_ui.js).
    "titleIconMdi": ("titleIconMdi", str),
    "iconText1Mdi": ("iconText1Mdi", str),
    "iconText2Mdi": ("iconText2Mdi", str),
    "iconText3Mdi": ("iconText3Mdi", str),
    "iconText4Mdi": ("iconText4Mdi", str),
    "iconText5Mdi": ("iconText5Mdi", str),
    "iconText6Mdi": ("iconText6Mdi", str),
    "iconText7Mdi": ("iconText7Mdi", str),
    "textPlacement": ("textPlacement", bool),
    "plateThickness": ("plateThickness", float),
    "plateBorder": ("plateBorder", float),
    "plateInsertValue": ("plateInsertValue", float),
    "plateBevel": ("plateBevel", float),
    "shellWallThickness": ("shellWallThickness", float),
    "shellExtraHeight": ("shellExtraHeight", float),
    "handleStyle": ("handleStyle", str),
    "ribbonSlots": ("ribbonSlots", bool),
    "ribbonCutoutWidth": ("ribbonCutoutWidth", float),
    "ribbonSlotHeight": ("ribbonSlotHeight", float),
    # Settings popup's Map tab "Paint Trail" and Other tab texture
    # resolution -- mirror panels.py's "6. Appearance" box and the Advanced
    # box. "Paint Roads" sits on the Elements tab's Roads card instead, see
    # _ADVANCED_SETTINGS_FIELDS.
    "texIncludeTrail": ("tex_include_trail", bool),
    # "Create a texture" -- the stored choice (tex_use_texture_choice), not
    # the 3MF-gated tex_use_texture, see props._get_tex_use_texture_choice.
    "texUseTexture": ("tex_use_texture_choice", bool),
    "texResolution": ("tex_resolution", int),
    # Settings popup's Other tab, API section -- mirrors panels.py's API box.
    # demFilePath is set by picker_server's /pick_dem_path (OS dialog).
    "api": ("api", str),
    "dataset": ("dataset", str),
    "openTopographyDataset": ("openTopographyDataset", str),
    "demFilePath": ("demFilePath", str),
    "disableCache": ("disableCache", bool),
}


def build_settings_row_state(tp3d=None):
    """Current values of the Settings popup's Map tab fields, for the
    picker pages' SETTINGS_STATE snapshot."""
    if tp3d is None:
        tp3d = bpy.context.scene.tp3d
    from .. import temp

    state = {
        key: getattr(tp3d, attr) for key, (attr, _) in _SETTINGS_ROW_FIELDS.items()
    }
    state["has3mf"] = temp.has3mf
    # Only whether there is one: this state also goes into the history.
    state["openTopographyKeySet"] = bool(_openTopography_key())
    state.update(build_online_access_state())
    return state


def build_online_access_state():
    """SETTINGS_STATE keys for threemf_promo.js. onlineAccessLocked means Blender
    was started with --offline-mode: Allow Online Access is read-only then, so
    the page shouldn't point the user at that preference."""
    online = bpy.app.online_access
    return {
        "onlineAccess": online,
        "onlineAccessLocked": not online and bpy.app.online_access_override,
    }


def _apply_export_folder(value):
    """Folder chosen with a generator page's export-folder button (picker_server's
    /pick_export_folder). Deliberately not in _SETTINGS_ROW_FIELDS: those make
    up SETTINGS_STATE, which the history panel replays on restore -- that
    shouldn't switch where exports go.

    Sets only the Default Export Folder add-on preference, never the scene's
    own Export Path (which, when set, still takes priority -- see
    addon_preferences.get_export_folder). Returns False for anything that
    isn't an existing folder.
    """
    from ..addon_preferences import (
        get_prefs,
    )  # deferred to avoid circular import at load time

    path = str(value or "")
    if not path or not os.path.isdir(path):
        return False
    get_prefs().default_export_folder = os.path.join(
        path, ""
    )  # export.py appends file names directly
    return True


def _openTopography_key():
    from ..addon_preferences import get_prefs  # deferred to avoid circular import at load time

    try:
        return get_prefs().openTopographyApiKey
    except (KeyError, AttributeError):
        return ""


def _apply_openTopography_key(value):
    """The key typed into a generator page's Settings goes to the Add-on
    Preferences, never into the scene or the page's saved settings."""
    from ..addon_preferences import get_prefs  # deferred to avoid circular import at load time

    get_prefs().openTopographyApiKey = str(value or "").strip()
    bpy.context.preferences.is_dirty = True  # saved with Blender's own on exit


def _redraw_all_areas():
    """Property changes made from a modal timer don't redraw the sidebar on
    their own -- without this it keeps showing the old value (e.g. ESA
    WorldCover after the page switched to OSM) until the mouse hovers it."""
    wm = getattr(bpy.context, "window_manager", None)
    if wm is not None:
        for window in wm.windows:
            for area in window.screen.areas:
                area.tag_redraw()


@_saves_generator_settings
def apply_setting_update(tp3d, key, value):
    """Apply one Settings popup Map-tab field update -- applied on Blender's
    main thread from a picker page's field edit, queued by
    picker_server.py's /update_setting and drained via
    drain_pending_settings from the calling operator's modal() timer tick
    (see apply_element_toggle's docstring for why this can't happen
    directly on the HTTP server's own background thread).

    *key* is checked against the _SETTINGS_ROW_FIELDS whitelist -- silently
    ignored if unrecognized -- rather than setattr'ing whatever name the
    page sent, since the request body is client-controlled. The extra keys
    are 'exportFolder' (see _apply_export_folder), 'openTopographyApiKey'
    (see _apply_openTopography_key) and 'clearCache' (the
    Other tab's Clear Cache button, *value* ignored).
    """
    if key == "exportFolder":
        if not _apply_export_folder(value):
            return
    elif key == "openTopographyApiKey":
        _apply_openTopography_key(value)
    elif key == "clearCache":
        from .elevation import (
            clear_api_cache,
        )  # deferred to avoid circular import at load time

        clear_api_cache()
        return
    else:
        field = _SETTINGS_ROW_FIELDS.get(key)
        if not field:
            return
        attr, caster = field
        try:
            setattr(tp3d, attr, caster(value))
        except (TypeError, ValueError):
            return
    _redraw_all_areas()


@_saves_generator_settings
def apply_color_update(tp3d, update: dict) -> None:
    """Apply one queued color-style operation on the main thread.

    *tp3d* is ``context.scene.tp3d`` (same convention as
    ``apply_setting_update`` / ``apply_advanced_setting_update``).

    *update* is a dict like picker_server._pending_color_styles entries:
        {'action': 'set',    'key': 'element_color_base', 'value': '#RRGGBB'}
        {'action': 'apply',  'style': 'FOREST' or 'USER:My Palette'}
        {'action': 'reset'}
    """
    from . import color_styles

    # NOTE: no `import bpy` / `tp3d = bpy.context.scene.tp3d` here anymore
    # -- the caller passes tp3d in, matching the other apply_* helpers.

    action = update.get('action')
    if action == 'set':
        key = update.get('key') or ''
        if key.startswith('element_color_'):
            try:
                rgb = color_styles.hex_to_srgb(update.get('value'))
            except ValueError:
                return
            setattr(tp3d, key, color_styles.srgb_to_color(rgb))
    elif action == 'apply':
        style_id = update.get('style')
        if not style_id:
            return
        try:
            colors = color_styles.style_colors(style_id)
        except (OSError, ValueError):
            return
        color_styles.set_scene_colors(tp3d, colors)
        tp3d.color_style = style_id
    elif action == 'reset':
        # "Reset All Settings" -- not just colors, but it rides this queue
        # because its POST handler waits for the main thread and its finish
        # step refreshes every page snapshot (see picker_server /reset_settings).
        reset_generator_settings(tp3d)
    # Repaint the scene's materials so the viewport / preview picks up the change.
    try:
        from . import color
        color.refresh_material_colors()
    except (AttributeError, ImportError):
        pass

# The Settings popup's Elements tab -- a much larger whitelist than
# _SETTINGS_ROW_FIELDS/_ELEMENT_SINGLE_FLAGS/_ELEMENT_COMPOSITE_FLAGS,
# exposing the individual sub-checkboxes and per-category thresholds those
# only summarize as a single on/off chip. 'group' matches the
# element-status row's own category labels (informational here -- the
# actual per-card grouping/layout is driven by settings_modal.js's own
# SIMPLE_ELEMENT_FIELDS/COMPOSITE_ELEMENTS tables, keyed the same way so
# the two stay in sync by construction); 'Elevation' covers the one deeper
# option that doesn't fit the Map tab's own fixed set. Field
# labels/min/max/step for rendering live in settings_modal.js (static, so
# no need to round-trip them through Python) -- this table is only the
# key -> attr/type mapping needed to read current values and
# validate+apply incoming updates.
_ADVANCED_SETTINGS_FIELDS = [
    {
        "key": "disableElevationOutlierFix",
        "attr": "disableElevationOutlierFix",
        "type": bool,
        "group": "Elevation",
    },
    {
        "key": "colOsmSmoothing",
        "attr": "col_osmSmoothing",
        "type": float,
        "group": "OSM",
    },
    {
        "key": "toleranceElements",
        "attr": "toleranceElements",
        "type": float,
        "group": "OSM",
    },
    {"key": "elKeepEdge", "attr": "el_keepEdge", "type": bool, "group": "OSM"},
    {"key": "elMinPartWidth", "attr": "el_minPartWidth", "type": float, "group": "OSM"},
    {
        "key": "elementShellThickness",
        "attr": "elementShellThickness",
        "type": float,
        "group": "OSM",
    },
    {
        "key": "colWPondsActive",
        "attr": "col_wBodiesActive",
        "type": bool,
        "group": "Water",
    },
    {
        "key": "colWSmallRiversActive",
        "attr": "col_wMinorActive",
        "type": bool,
        "group": "Water",
    },
    {
        "key": "colWBigRiversActive",
        "attr": "col_wMajorActive",
        "type": bool,
        "group": "Water",
    },
    {"key": "elOActive", "attr": "el_oActive", "type": bool, "group": "Water"},
    {"key": "colWArea", "attr": "col_wArea", "type": float, "group": "Water"},
    {
        "key": "colWStreamWidth",
        "attr": "col_wStreamWidth",
        "type": float,
        "group": "Water",
    },
    {
        "key": "elOMinIslandArea",
        "attr": "el_oMinIslandArea",
        "type": float,
        "group": "Water",
    },
    {"key": "elORdpEpsilon", "attr": "el_oRdpEpsilon", "type": float, "group": "Water"},
    {
        "key": "colWFlattenTop",
        "attr": "col_wFlattenTop",
        "type": bool,
        "group": "Water",
    },
    {"key": "colWInsert", "attr": "col_wInsert", "type": float, "group": "Water"},
    {"key": "colFArea", "attr": "col_fArea", "type": float, "group": "Forest"},
    {"key": "colScrArea", "attr": "col_scrArea", "type": float, "group": "Scree"},
    {"key": "colCArea", "attr": "col_cArea", "type": float, "group": "City Boundaries"},
    {"key": "colGrArea", "attr": "col_grArea", "type": float, "group": "Greenspace"},
    {"key": "colFaArea", "attr": "col_faArea", "type": float, "group": "Farmland"},
    {"key": "colGlArea", "attr": "col_glArea", "type": float, "group": "Glacier"},
    {
        "key": "elWcMinFeatureArea",
        "attr": "el_wcMinFeatureArea",
        "type": float,
        "group": "Land Cover",
    },
    {
        "key": "elBHeightMultiplier",
        "attr": "el_bHeightMultiplier",
        "type": float,
        "group": "Buildings",
    },
    {
        "key": "elBMinPrintMM",
        "attr": "el_bMinPrintMM",
        "type": float,
        "group": "Buildings",
    },
    {"key": "elSHighwaysActive", "road_id": "highways", "type": bool, "group": "Roads"},
    {"key": "elSMajorActive", "road_id": "major", "type": bool, "group": "Roads"},
    {"key": "elSMinorActive", "road_id": "minor", "type": bool, "group": "Roads"},
    {
        "key": "elSResidentialActive",
        "road_id": "residential",
        "type": bool,
        "group": "Roads",
    },
    {"key": "elSServiceActive", "road_id": "service", "type": bool, "group": "Roads"},
    {"key": "elSFootwayActive", "road_id": "footway", "type": bool, "group": "Roads"},
    {
        "key": "elSPedestrianActive",
        "road_id": "pedestrian",
        "type": bool,
        "group": "Roads",
    },
    {
        "key": "elSCycleBridleActive",
        "road_id": "cycle_bridle",
        "type": bool,
        "group": "Roads",
    },
    {"key": "elSTrackActive", "road_id": "track", "type": bool, "group": "Roads"},
    {"key": "elSPathActive", "road_id": "path", "type": bool, "group": "Roads"},
    {"key": "elSRacewayActive", "road_id": "raceway", "type": bool, "group": "Roads"},
    {"key": "elSRailwayActive", "attr": "el_sRailwayActive", "type": bool, "group": "Roads"},
    {"key": "elSMultiplier", "attr": "el_sMultiplier", "type": float, "group": "Roads"},
    {
        "key": "elSEnforceMinWidth",
        "attr": "el_sEnforceMinWidth",
        "type": bool,
        "group": "Roads",
    },
    {"key": "elSHeight", "attr": "el_sHeight", "type": float, "group": "Roads"},
    {"key": "elSFlush", "attr": "el_sFlush", "type": bool, "group": "Roads"},
    {
        "key": "elSCutTolerance",
        "attr": "el_sCutTolerance",
        "type": float,
        "group": "Roads",
    },
    {
        "key": "elSCutDepth",
        "attr": "el_sCutDepth",
        "type": float,
        "group": "Roads",
    },
    {"key": "elXSkiActive", "attr": "el_xSkiActive", "type": bool, "group": "Extras"},
    {"key": "elXSkiDifficulty", "attr": "el_xSkiDifficulty", "type": bool, "group": "Extras"},
    {"key": "elXSkiUnion", "attr": "el_xSkiUnion", "type": bool, "group": "Extras"},
    {"key": "elXSkiGaps", "attr": "el_xSkiGaps", "type": bool, "group": "Extras"},
    {"key": "elXSkiAreaActive", "attr": "el_xSkiAreaActive", "type": bool, "group": "Extras"},
    {"key": "elXPlazaActive", "attr": "el_xPlazaActive", "type": bool, "group": "Extras"},
    {"key": "elXBeachActive", "attr": "el_xBeachActive", "type": bool, "group": "Extras"},
    {"key": "elXGolfActive", "attr": "el_xGolfActive", "type": bool, "group": "Extras"},
    {"key": "elXRunwayActive", "attr": "el_xRunwayActive", "type": bool, "group": "Extras"},
    {"key": "elXSportsActive", "attr": "el_xSportsActive", "type": bool, "group": "Extras"},
    {"key": "elXCityWallActive", "attr": "el_xCityWallActive", "type": bool, "group": "Extras"},
    {"key": "elXCustomActive", "attr": "el_xCustomActive", "type": bool, "group": "Extras"},
    {"key": "elXWallMultiplier", "attr": "el_xWallMultiplier", "type": float, "group": "Extras"},
    {"key": "elXArea", "attr": "el_xArea", "type": float, "group": "Extras"},
    {"key": "elTActive", "attr": "el_tActive", "type": bool, "group": "Forest"},
    # In this order: editing the first clears the second.
    {"key": "elMinArea", "attr": "el_minArea", "type": float, "group": "Elements"},
    {"key": "elMinAreaOwn", "attr": "el_minAreaOwn", "type": bool, "group": "Elements"},
    # The elements' own print modes and sizes: same names on both sides.
    *(
        {"key": attr, "attr": attr, "type": type(default), "group": "Elements"}
        for attr, default in _own_modes.DEFAULTS.items()
    ),
]
_ADVANCED_SETTINGS_BY_KEY = {f["key"]: f for f in _ADVANCED_SETTINGS_FIELDS}
# Only in settings from before those (own_modes.upgrade): still read, never saved.
_OLD_ADVANCED_FIELDS = {
    "texIncludeRoads": {"attr": "tex_include_roads", "type": bool},
    "elXSingleExtruder": {"attr": "el_xSingleExtruder", "type": bool},
    "elXLineWidth": {"attr": "el_xLineWidth", "type": float},
    "elXLineHeight": {"attr": "el_xLineHeight", "type": float},
}
_ATTR_TO_ADVANCED_KEY = {
    f["attr"]: f["key"] for f in _ADVANCED_SETTINGS_FIELDS if "attr" in f
}
_ROAD_ID_TO_ADVANCED_KEY = {
    f["road_id"]: f["key"] for f in _ADVANCED_SETTINGS_FIELDS if "road_id" in f
}
_ROAD_ID_TO_ADVANCED_KEY[_extras.RAILWAY_ROAD_ID] = _ATTR_TO_ADVANCED_KEY[_extras.RAILWAY_FLAG]


def _read_advanced_field(tp3d, field):
    if "road_id" in field:
        from ..props import get_road_active

        return get_road_active(tp3d, field["road_id"])
    return getattr(tp3d, field["attr"])


def _write_advanced_field(tp3d, field, value):
    if "road_id" in field:
        from ..props import set_road_active

        set_road_active(tp3d, field["road_id"], bool(value))
        return
    try:
        setattr(tp3d, field["attr"], field["type"](value))
    except (TypeError, ValueError):
        pass


def build_composite_remembered_state(tp3d=None):
    """Per composite category (water, roads), the sub-flag combination the
    Settings modal should show -- greyed out and unclickable -- while that
    category is off. Uses apply_element_toggle's remembered snapshot: the
    live combo if any sub-flag is currently on, else whatever
    was remembered from the last time it got toggled off via a picker
    chip/card-icon (or all-False if that's never happened). Keyed by the
    same camelCase field keys ADVANCED_SETTINGS_STATE itself uses, so the
    page can look values up directly by a checkbox's own field key.
    """
    if tp3d is None:
        tp3d = bpy.context.scene.tp3d
    result = {}
    for cat_key, (subflags, _bootstrap) in _ELEMENT_COMPOSITE_FLAGS.items():
        current = {f: bool(getattr(tp3d, f)) for f in subflags}
        if any(current.values()):
            values = current
        else:
            remembered = tp3d.get(f"_toggle_remember_{cat_key}")
            values = (
                {f: bool(v) for f, v in zip(subflags, remembered)}
                if remembered
                else current
            )
        result[cat_key] = {
            _ATTR_TO_ADVANCED_KEY[f]: v
            for f, v in values.items()
            if f in _ATTR_TO_ADVANCED_KEY
        }

    road_ids = _road_subflags()
    current = {r: _get_composite_flag(tp3d, "roads", r) for r in road_ids}
    if any(current.values()):
        road_values = current
    else:
        remembered = tp3d.get("_toggle_remember_roads")
        road_values = (
            {r: bool(v) for r, v in zip(road_ids, remembered)}
            if remembered
            else current
        )
    result["roads"] = {
        _ROAD_ID_TO_ADVANCED_KEY[r]: v
        for r, v in road_values.items()
        if r in _ROAD_ID_TO_ADVANCED_KEY
    }
    return result


def build_advanced_settings_state(tp3d=None):
    """Current values for every Advanced Settings popup field, for the
    picker pages' ADVANCED_SETTINGS_STATE snapshot. '_compositeRemembered'
    is a reserved key (no real field uses a leading underscore) carrying
    build_composite_remembered_state's per-category snapshot alongside it."""
    if tp3d is None:
        tp3d = bpy.context.scene.tp3d
    state = {f["key"]: _read_advanced_field(tp3d, f) for f in _ADVANCED_SETTINGS_FIELDS}
    state["_compositeRemembered"] = build_composite_remembered_state(tp3d)
    state[CUSTOM_OSM_STATE_KEY] = build_custom_osm_state(tp3d)
    # Same reserved-key idea: the N-panel's per-category master checkbox
    # (see _COMPOSITE_MASTER_FLAGS), which the page's tp3dCompositeIsActive
    # needs to agree with build_element_toggle_states.
    state["_compositeMaster"] = {
        k: bool(getattr(tp3d, a)) for k, a in _COMPOSITE_MASTER_FLAGS.items()
    }
    return state


@_saves_generator_settings
def apply_advanced_setting_update(tp3d, key, value):
    """Apply one Advanced Settings popup field update -- same main-thread-only
    rationale as apply_setting_update (see its docstring), queued by
    picker_server.py's /update_advanced_setting and drained via
    drain_pending_advanced_settings. *key* is checked against
    _ADVANCED_SETTINGS_FIELDS -- silently ignored if unrecognized.
    """
    if key == CUSTOM_OSM_STATE_KEY:
        apply_custom_osm_update(tp3d, value)
        return
    if key == OLD_AREAS_KEY:
        keep_old_areas(tp3d, always=True)
        return
    if key == OLD_PRINT_MODES_KEY:
        _own_modes.upgrade(tp3d)
        return
    field = _ADVANCED_SETTINGS_BY_KEY.get(key) or _OLD_ADVANCED_FIELDS.get(key)
    if not field:
        return
    _write_advanced_field(tp3d, field, value)


# ---------------------------------------------------------------------------
# Custom OSM elements ("Custom" in the Extras group): 5 fixed slots per scene
# (props.TP3D_CustomOsmItem), custom_osm_count of them in use. The picker
# pages see them as ADVANCED_SETTINGS_STATE._customOsm and edit them through
# /update_advanced_setting with key "_customOsm" (apply_custom_osm_update).
# ---------------------------------------------------------------------------
CUSTOM_OSM_STATE_KEY = "_customOsm"
# Sent last by history_panel.js for an entry from before the shared Smallest area.
OLD_AREAS_KEY = "_oldAreas"
# The same for one from before the elements' own print modes.
OLD_PRINT_MODES_KEY = "_oldPrintModes"
_CUSTOM_OSM_DEFAULTS = {
    "enabled": True,
    "name": "",
    "geometry": "AREA",
    "tags": "",
    "width": 0.6,
    "area": 1.0,
    **_own_modes.CUSTOM_DEFAULTS,
}
_CUSTOM_OSM_CASTS = {
    "enabled": bool,
    "name": lambda v: str(v)[:64],
    "geometry": lambda v: "LINE" if v == "LINE" else "AREA",
    "tags": lambda v: str(v)[:2000],
    "width": float,
    "area": float,
    "mode": lambda v: v if v in _own_modes.CUSTOM_MODES else _own_modes.SHARED,
    "gap": float,
    "thick": float,
    "height": float,
}


def _custom_color_attr(index):
    return f"element_color_custom{index + 1}"


def _read_custom_slot(tp3d, index):
    from . import color_styles
    from .osm.custom_osm import parse_rules

    item = tp3d.custom_osm[index]
    parsed = parse_rules(item.tags)
    return {
        "enabled": bool(item.enabled),
        "name": item.name,
        "geometry": item.geometry,
        "tags": item.tags,
        "width": float(item.width),
        "area": float(item.area),
        "mode": item.mode,
        "gap": float(item.gap),
        "thick": float(item.thick),
        "height": float(item.height),
        "color": color_styles.srgb_to_hex(
            color_styles.color_to_srgb(getattr(tp3d, _custom_color_attr(index)))
        ),
        # Empty tags on a fresh slot aren't an error worth shouting about.
        "error": parsed.error if item.tags.strip() else "",
        "warning": parsed.warning,
    }


def _write_custom_slot(tp3d, index, values):
    from . import color_styles

    item = tp3d.custom_osm[index]
    for field, cast in _CUSTOM_OSM_CASTS.items():
        if field in values:
            try:
                setattr(item, field, cast(values[field]))
            except (TypeError, ValueError):
                pass
    if values.get("color"):
        try:
            setattr(
                tp3d,
                _custom_color_attr(index),
                color_styles.srgb_to_color(color_styles.hex_to_srgb(values["color"])),
            )
        except ValueError:
            pass


def build_custom_osm_state(tp3d=None):
    """{"count", "slots": [...]} -- every slot (in use or not), for the
    picker pages and the generator settings snapshot."""
    from ..props import CUSTOM_OSM_SLOTS, ensure_custom_osm

    if tp3d is None:
        tp3d = bpy.context.scene.tp3d
    if len(tp3d.custom_osm) != CUSTOM_OSM_SLOTS:
        try:
            ensure_custom_osm(tp3d)
        except (AttributeError, RuntimeError):  # read-only context
            pass
    return {
        "count": int(tp3d.custom_osm_count),
        "slots": [_read_custom_slot(tp3d, i) for i in range(len(tp3d.custom_osm))],
    }


def apply_custom_osm_update(tp3d, data):
    """One custom-slot edit from a picker page or the sidebar operators.

    {"action": "add"}                       -- use the next free slot
    {"action": "remove", "index": i}        -- drop slot i, later ones move up
    {"action": "set", "index": i, "field": f, "value": v}
    {"count": n, "slots": [...]}            -- replace everything (snapshot /
                                               history restore)
    """
    from ..props import CUSTOM_OSM_SLOTS, ensure_custom_osm

    if not isinstance(data, dict):
        return
    ensure_custom_osm(tp3d)
    action = data.get("action")
    if action is None and isinstance(data.get("slots"), list):
        for i, values in enumerate(data["slots"][:CUSTOM_OSM_SLOTS]):
            if isinstance(values, dict):
                _write_custom_slot(tp3d, i, values)
        try:
            tp3d.custom_osm_count = max(0, min(CUSTOM_OSM_SLOTS, int(data.get("count", 0))))
        except (TypeError, ValueError):
            pass
        return
    if action == "add":
        if tp3d.custom_osm_count >= CUSTOM_OSM_SLOTS:
            return
        index = tp3d.custom_osm_count
        _write_custom_slot(tp3d, index, _CUSTOM_OSM_DEFAULTS)
        tp3d.custom_osm_count = index + 1
        return
    try:
        index = int(data.get("index"))
    except (TypeError, ValueError):
        return
    if not 0 <= index < tp3d.custom_osm_count:
        return
    if action == "remove":
        states = [_read_custom_slot(tp3d, i) for i in range(CUSTOM_OSM_SLOTS)]
        moved = states[index + 1:] + [states[index]]
        for offset, values in enumerate(moved):
            _write_custom_slot(tp3d, index + offset, values)
        last = tp3d.custom_osm_count - 1
        _write_custom_slot(tp3d, last, _CUSTOM_OSM_DEFAULTS)
        tp3d.custom_osm_count = last
    elif action == "set":
        field = data.get("field")
        if field in _CUSTOM_OSM_CASTS or field == "color":
            _write_custom_slot(tp3d, index, {field: data.get("value")})


# A generator page's settings otherwise live only in the Scene property group,
# so a new Blender session starts over from the defaults while the page's own
# /save_state blob (the drawn map etc.) survives. Each generator keeps its own
# saved settings, but they all share the one scene: this custom property names
# the generator whose settings the scene currently holds, so reopening that
# generator doesn't undo changes made from the sidebar since.
_GENERATOR_SETTINGS_LOADED = "_generator_settings_loaded"
# Which generator's file edits are saved to, set when a generator opens. Not
# read from the scene property above, which an undo can roll back.
_active_generator = None
_GENERATOR_ELEMENT_ATTRS = (
    *_ELEMENT_SINGLE_FLAGS.values(),
    *_LANDCOVER_SINGLE_FLAGS.values(),
    *_COMPOSITE_MASTER_FLAGS.values(),
)


def build_generator_settings_snapshot(tp3d):
    """Every setting a generator page can edit, as JSON-ready values. Dict
    order is restore order, and it matters: colorStyle must come before
    colors (its update callback overwrites the swatches)."""
    from . import color_styles

    remembered = {}
    for key in _COMPOSITE_MASTER_FLAGS:
        values = tp3d.get(f"_toggle_remember_{key}")
        if values:
            remembered[key] = [bool(v) for v in values]
    return {
        "settings": {
            key: getattr(tp3d, attr) for key, (attr, _) in _SETTINGS_ROW_FIELDS.items()
        },
        "advanced": {
            f["key"]: _read_advanced_field(tp3d, f) for f in _ADVANCED_SETTINGS_FIELDS
        },
        "elements": {attr: getattr(tp3d, attr) for attr in _GENERATOR_ELEMENT_ATTRS},
        "remembered": remembered,
        "customOsm": build_custom_osm_state(tp3d),
        "colorStyle": tp3d.color_style,
        "colors": color_styles.role_hex_map(color_styles.scene_colors(tp3d)),
        "slicerProfile": tp3d.slicer_profile_name,
    }


def apply_generator_settings_snapshot(tp3d, data):
    """Write a build_generator_settings_snapshot dict back to the scene. A
    value this build can't take (a since-deleted color style or print
    profile, an enum item that was removed) is skipped, not fatal."""
    from . import color_styles

    def assign(attr, value, caster=lambda v: v):
        try:
            setattr(tp3d, attr, caster(value))
        except (TypeError, ValueError):
            pass

    for key, value in data.get("settings", {}).items():
        field = _SETTINGS_ROW_FIELDS.get(key)
        if field:
            assign(field[0], value, field[1])
    if "outerBorderSize" in data.get("settings", {}):
        assign("outerBorderSize", data["settings"]["outerBorderSize"], int)
        keep_old_border(tp3d)
    for key, value in data.get("advanced", {}).items():
        field = _ADVANCED_SETTINGS_BY_KEY.get(key) or _OLD_ADVANCED_FIELDS.get(key)
        if field:
            _write_advanced_field(tp3d, field, value)
    for attr, value in data.get("elements", {}).items():
        if attr in _GENERATOR_ELEMENT_ATTRS:
            assign(attr, value)
    if data.get("elements"):
        saved = [f for f in _ADVANCED_SETTINGS_FIELDS if f["key"] in data.get("advanced", {})]
        turn_off_missing(
            tp3d,
            {*data["elements"], *(f["attr"] for f in saved if "attr" in f)},
            {f["road_id"] for f in saved if "road_id" in f},
        )
    for key, values in data.get("remembered", {}).items():
        if key in _COMPOSITE_MASTER_FLAGS:
            tp3d[f"_toggle_remember_{key}"] = [bool(v) for v in values]
    if isinstance(data.get("customOsm"), dict):
        apply_custom_osm_update(tp3d, data["customOsm"])
    if data.get("advanced") and "elMinArea" not in data["advanced"]:
        keep_old_areas(tp3d)
    if data.get("advanced") and "ownRoadsMode" not in data["advanced"]:
        _own_modes.upgrade(tp3d)
    if data.get("advanced") and "elMinPartWidth" not in data["advanced"]:
        tp3d.el_minPartWidth = 0.0  # as maps were made before it
    if data.get("colorStyle"):
        assign("color_style", data["colorStyle"])
    if data.get("colors"):
        try:
            color_styles.set_scene_colors(tp3d, color_styles.normalize_colors(data["colors"]))
        except (TypeError, ValueError) as e:
            print(f"[TP3D] Could not restore generator colors: {e}")
    # An explicit Default 3MF Export Profile preference wins over the
    # remembered one; with none set this is the last-used behaviour.
    if data.get("slicerProfile") and _preferred_slicer_profile() is None:
        assign("slicer_profile_name", data["slicerProfile"])


# _SETTINGS_ROW_FIELDS keys the Settings popup's "Reset All Settings" button
# (reset_generator_settings) leaves alone: the Shape Extras "Text Settings"
# popup, whose titles and texts are the user's content rather than settings.
_RESET_SKIPPED_SETTINGS = frozenset(
    {
        "textFont",
        "textSize",
        "textSizeTitle",
        "titlefield",
        *(f"textfield{i}" for i in range(1, 8)),
        "titleIcon",
        *(f"iconText{i}" for i in range(1, 8)),
        "titleIconMdi",
        *(f"iconText{i}Mdi" for i in range(1, 8)),
        "textPlacement",
        "plateThickness",
        "plateBorder",
        "plateInsertValue",
        "plateBevel",
        "shellWallThickness",
        "shellExtraHeight",
        "handleStyle",
        "ribbonSlots",
        "ribbonCutoutWidth",
        "ribbonSlotHeight",
    }
)


def _reset_property(tp3d, attr):
    """Set one scene property back to its declared default. Assigned rather
    than property_unset() so update callbacks run (color_style repaints the
    swatches)."""
    prop = tp3d.bl_rna.properties.get(attr)
    if prop is None:
        return
    if prop.type == "ENUM":
        value = set(prop.default_flag) if prop.is_enum_flag else prop.default
    elif getattr(prop, "is_array", False):
        value = tuple(prop.default_array)
    else:
        value = prop.default
    try:
        setattr(tp3d, attr, value)
    except (TypeError, ValueError, AttributeError):
        tp3d.property_unset(attr)


def reset_generator_settings(tp3d):
    """Put every setting a generator page can edit back to its default -- the
    Settings popup's "Reset All Settings" button (picker_server's
    /reset_settings, applied via apply_color_update's 'reset' action). Covers
    what build_generator_settings_snapshot saves, minus _RESET_SKIPPED_SETTINGS,
    plus the Export tab's 3MF switch."""
    from . import color_styles

    for key, (attr, _caster) in _SETTINGS_ROW_FIELDS.items():
        if key in _RESET_SKIPPED_SETTINGS:
            continue
        if attr == "tex_use_texture_choice":
            # Computed from the stored "tex_use_texture" ID property, which
            # reads as True (the default) when absent.
            if "tex_use_texture" in tp3d.keys():
                del tp3d["tex_use_texture"]
            continue
        _reset_property(tp3d, attr)
    for field in _ADVANCED_SETTINGS_FIELDS:
        if "road_id" in field:
            _write_advanced_field(tp3d, field, field["road_id"] in ROAD_TYPES_ON)
        else:
            _reset_property(tp3d, field["attr"])
    for attr in _GENERATOR_ELEMENT_ATTRS:
        _reset_property(tp3d, attr)
    for key in _COMPOSITE_MASTER_FLAGS:
        if f"_toggle_remember_{key}" in tp3d.keys():
            del tp3d[f"_toggle_remember_{key}"]
    from ..props import CUSTOM_OSM_SLOTS

    apply_custom_osm_update(
        tp3d, {"count": 0, "slots": [dict(_CUSTOM_OSM_DEFAULTS)] * CUSTOM_OSM_SLOTS}
    )
    tp3d.color_style = color_styles.DEFAULT_STYLE
    color_styles.set_scene_colors(tp3d, color_styles.default_colors())
    _reset_property(tp3d, "disable_3mf_export")
    # The Default 3MF Export Profile preference, else the built-in template.
    with _suppress_slicer_profile_save():
        try:
            tp3d.slicer_profile_name = _preferred_slicer_profile() or "NONE"
        except (TypeError, ValueError):
            tp3d.slicer_profile_name = "NONE"
    _redraw_all_areas()


def _generator_settings_path(generator):
    return os.path.join(const.generator_settings_dir, f"{generator}.json")


# Written into every settings file since these two defaults changed (water no
# longer flattened, ski slopes colored by difficulty). A file from before holds
# every setting, so it would keep the old defaults forever: they are left out of
# it once. What is picked after that stays.
_SETTINGS_FILE_DEFAULTS = 1
_CHANGED_DEFAULTS = ("colWFlattenTop", "elXSkiDifficulty")


def _drop_old_defaults(data):
    if data.get("defaults") != _SETTINGS_FILE_DEFAULTS and isinstance(data.get("advanced"), dict):
        for key in _CHANGED_DEFAULTS:
            data["advanced"].pop(key, None)


def save_generator_settings(tp3d):
    """Write the scene's generator settings to the open generator's file, for
    restore_generator_settings in the next session. Written to a temp file
    first, so a crash mid-write can't leave a truncated JSON behind."""
    if _active_generator is None:
        return
    path = _generator_settings_path(_active_generator)
    tmp_path = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(
                {**build_generator_settings_snapshot(tp3d), "defaults": _SETTINGS_FILE_DEFAULTS},
                f,
                indent=1,
            )
        os.replace(tmp_path, path)
    except OSError as e:
        print(f"[TP3D] Failed to write {path}: {e}")


# Marks a scene that has had its starting 3MF export profile applied (or has
# none to apply), so later opens can't undo a sidebar change.
_DEFAULT_SLICER_PROFILE_APPLIED = "_default_slicer_profile_applied"

# Set while the add-on itself writes slicer_profile_name (restoring settings,
# applying the preference), so those writes aren't mistaken for the user's
# pick and saved as the new remembered profile.
_slicer_profile_save_suppressed = False


@contextlib.contextmanager
def _suppress_slicer_profile_save():
    global _slicer_profile_save_suppressed
    previous = _slicer_profile_save_suppressed
    _slicer_profile_save_suppressed = True
    try:
        yield
    finally:
        _slicer_profile_save_suppressed = previous


def slicer_profile_changed(tp3d):
    """Update callback of the sidebar's 3MF Export Profile dropdown: remember
    the pick like a generator page edit does, so the next session starts on it
    (restore_generator_settings / apply_default_slicer_profile)."""
    if not _slicer_profile_save_suppressed:
        save_generator_settings(tp3d)


def _preferred_slicer_profile():
    from .. import addon_preferences

    return addon_preferences.get_default_slicer_profile()


def _assign_starting_slicer_profile(tp3d, name):
    """Put the scene on *name* as the add-on's own write, and mark its starting
    profile as applied so a later generator open can't undo a sidebar change.
    Returns False if the profile isn't available."""
    try:
        with _suppress_slicer_profile_save():
            tp3d.slicer_profile_name = name
    except (TypeError, ValueError):
        return False
    tp3d[_DEFAULT_SLICER_PROFILE_APPLIED] = True
    return True


def default_slicer_profile_changed(tp3d):
    """Update callback of the Default 3MF Export Profile preference: a picked
    profile also switches the current scene's sidebar dropdown, saved .blend or
    not. "Remember last used" leaves the scene alone."""
    name = _preferred_slicer_profile()
    if name is not None and _assign_starting_slicer_profile(tp3d, name):
        _redraw_all_areas()


def _remembered_slicer_profile():
    """The profile in the most recently saved generator settings file, or
    None. A new scene has no generator open yet, so the newest file stands in
    for "last used" across the per-generator files."""
    folder = const.generator_settings_dir
    try:
        paths = [
            os.path.join(folder, name)
            for name in os.listdir(folder)
            if name.endswith(".json")
        ]
        paths.sort(key=os.path.getmtime, reverse=True)
    except OSError:
        return None
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        name = data.get("slicerProfile") if isinstance(data, dict) else None
        if isinstance(name, str) and name:
            return name
    return None


def apply_default_slicer_profile(tp3d):
    """Start a new, unsaved scene on its 3MF export profile: the one chosen in
    the Add-on Preferences, or with "Remember last used" the one last picked
    (sidebar or generator page). Runs once per scene and never for a saved
    .blend, whose own profile wins. Left unmarked while the profile isn't
    available yet (the 3MF add-on can load after this first runs) so a later
    call can still apply it."""
    if bpy.data.filepath or tp3d.get(_DEFAULT_SLICER_PROFILE_APPLIED):
        return
    from .. import addon_preferences

    try:
        stored = addon_preferences.get_prefs().default_slicer_profile_id
    except (KeyError, AttributeError):
        return
    name = addon_preferences.get_default_slicer_profile() if stored else _remembered_slicer_profile()
    if name is None:
        if stored:
            return  # chosen profile not available yet
        tp3d[_DEFAULT_SLICER_PROFILE_APPLIED] = True  # nothing remembered
        return
    _assign_starting_slicer_profile(tp3d, name)  # False: not available (yet)


def restore_generator_settings(tp3d, generator):
    """Load *generator*'s last-used settings into the scene -- call from each
    generator operator's invoke(), before its page-load snapshots are built.
    *generator* names its settings file; a free/premium page pair shares one.
    Skipped when the scene already holds this generator's settings, and for a
    saved .blend, whose own settings win."""
    global _active_generator
    _active_generator = generator
    apply_default_slicer_profile(tp3d)
    if bpy.data.filepath or tp3d.get(_GENERATOR_SETTINGS_LOADED) == generator:
        return
    tp3d[_GENERATOR_SETTINGS_LOADED] = generator
    path = _generator_settings_path(generator)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        print(f"[TP3D] Could not read {path}: {e}")
        return
    if isinstance(data, dict):
        _drop_old_defaults(data)
        with _suppress_slicer_profile_save():
            apply_generator_settings_snapshot(tp3d, data)
        _redraw_all_areas()
