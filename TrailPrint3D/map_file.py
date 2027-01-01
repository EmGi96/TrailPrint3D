"""Map files (.tp3d): everything needed to build a map again, in a small JSON
file to keep or share. The web app (app.trailprint3d.com) reads and writes the
same format (its src/server/mapFile.ts), so a file made in one opens in the
other. No meshes: opening one fills the Map Generator, the user clicks
Generate, and the post-processing steps are applied again afterwards.

What a map would need is kept on its generation collection as its "recipe"
(RECIPE_PROP): capture_recipe before it is generated, record_step after every
Post-processing action (post_process.PostProcessSession.apply). "My Maps"
saves the collection, so a saved map keeps it.

Files come from other people: everything read from one is checked, and paths
in one are never used.
"""

import base64
import datetime
import hashlib
import json
import math
import os
import pathlib
import re
import tempfile
import zlib
from xml.sax.saxutils import quoteattr

from bpy.app.translations import pgettext_rpt as _rpt  # type: ignore

from . import constants as const

EXTENSION = ".tp3d"
FORMAT = "trailprint3d-map"
# Raised when a file written by this version can't be read by older ones.
VERSION = 1
GENERATOR = "map_generator"
RECIPE_PROP = "tp3d_map_recipe"

_MAX_FILE_CHARS = 30 * 1024 * 1024
_MAX_TEXT = 2000
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
_ACTION = re.compile(r"^[a-z_]{1,40}$")
_NUMBER = (int, float)
# Param keys that name an imported file -> the endings such a file can have.
_FILE_PARAMS = {"svgPath": (".svg",), "gpxPath": (".gpx", ".igc")}

# This computer's own settings, never written to a file nor taken from one.
_PRIVATE_ATTRS = frozenset({
    "demFilePath", "disableCache", "disable_auto_export", "removePreviousModels",
})
# Scene property here -> its name in the file (the web app's scene.ts), where
# they differ.
_FILE_NAMES = {"tex_use_texture_choice": "tex_use_texture"}
# Settings from before the elements had their own (ui_state._OLD_ADVANCED_FIELDS).
_OLD_KEYS = {
    "tex_include_roads": "texIncludeRoads",
    "el_xSingleExtruder": "elXSingleExtruder",
    "el_xLineWidth": "elXLineWidth",
    "el_xLineHeight": "elXLineHeight",
}
# The web app has a Smallest area per kind of extra, the addon one for all.
_WEB_EXTRA_AREAS = ("ownSkiArea", "ownPlazaArea", "ownBeachArea", "ownGolfArea", "ownSportsArea")


class MapFileError(ValueError):
    """Its text can be shown to the user as it is."""


def _is_number(value):
    return isinstance(value, _NUMBER) and not isinstance(value, bool) and math.isfinite(value)


def _plain(value):
    """*value* as the file writes it: Blender's floats without their float32 tail."""
    return round(value, 6) if isinstance(value, float) else value


# -- settings --------------------------------------------------------------


def settings_to_file(tp3d):
    """The Map Generator's settings, under the web app's names."""
    from .utils import color_styles, ui_state

    snapshot = ui_state.build_generator_settings_snapshot(tp3d)
    out = {}
    for key, (attr, _caster) in ui_state._SETTINGS_ROW_FIELDS.items():
        if attr not in _PRIVATE_ATTRS:
            out[_FILE_NAMES.get(attr, attr)] = _plain(snapshot["settings"][key])
    out["textFont"] = _font_name(out.get("textFont"))
    # Without it, the web app takes 1.2 and 2 mm for an old default nobody chose.
    out["shellWallTyped"] = True
    if out.get("api") == "OPENTOPODATA":
        # Not in the web app, which reads "api" only.
        out["api"], out["addonApi"] = "MAPTERHORN", "OPENTOPODATA"
    roads = {}
    for field in ui_state._ADVANCED_SETTINGS_FIELDS:
        value = snapshot["advanced"][field["key"]]
        if "road_id" in field:
            roads[field["road_id"]] = bool(value)
        else:
            out[field["attr"]] = _plain(value)
    out["road_types"] = roads
    for key in _WEB_EXTRA_AREAS:
        out[key] = out["el_xArea"]
    out.update(snapshot["elements"])
    slots = snapshot["customOsm"]["slots"]
    out["custom_osm_count"] = snapshot["customOsm"]["count"]
    out["custom_osm"] = [
        {k: _plain(v) for k, v in slot.items() if k not in {"color", "error", "warning"}} for slot in slots
    ]
    # A palette of the user's own: its colors are kept, its name means nothing elsewhere.
    style = snapshot["colorStyle"]
    out["color_style"] = style if style in color_styles.BUILT_IN_STYLES else color_styles.DEFAULT_STYLE
    out["colors"] = snapshot["colors"]
    return out


def settings_from_file(tp3d, saved, has_opentopography_key):
    """*saved* (a file's settings) as a ui_state.apply_generator_settings_snapshot
    dict: only settings this version knows, each with the type it has here.
    Returns (snapshot, notes on what couldn't be used)."""
    from .utils import color_styles, ui_state

    notes = []
    saved = dict(saved)
    if saved.get("addonApi") == "OPENTOPODATA":
        saved["api"] = "OPENTOPODATA"
    if saved.get("api") == "LOCAL_DEM":
        saved["api"] = "MAPTERHORN"
        notes.append(_rpt("It was made from a local elevation file (DEM), which isn't part of the map file, "
                          "so the default elevation source is used."))
    elif saved.get("api") == "OPENTOPOGRAPHY" and not has_opentopography_key:
        saved["api"] = "MAPTERHORN"
        notes.append(_rpt("It used OpenTopography elevation, which needs your own API key (Add-on Preferences), "
                          "so the default elevation source is used."))
    if saved.get("elementSource") == "OVERTURE":
        saved["elementSource"] = "OSM"
        notes.append(_rpt("Its map elements came from Overture Maps, which only the web app has, "
                          "so OpenStreetMap is used. Some elements can look different."))
    if not saved.get("shellWallTyped") and saved.get("shellWallThickness") in (1.2, 2):
        saved.pop("shellWallThickness")
    if "el_xArea" not in saved:
        areas = [saved[k] for k in _WEB_EXTRA_AREAS if _is_number(saved.get(k))]
        if areas:
            saved["el_xArea"] = max(areas)
    # Maps from before these existed were made without them.
    saved.setdefault("el_keepEdge", False)
    saved.setdefault("el_xSkiUnion", False)

    def value_for(attr, default):
        value = saved.get(_FILE_NAMES.get(attr, attr))
        if isinstance(default, bool):
            return value if isinstance(value, bool) else None
        if isinstance(default, _NUMBER):
            return value if _is_number(value) else None
        return value[:_MAX_TEXT] if isinstance(value, str) else None

    snapshot = {"settings": {}, "advanced": {}, "elements": {}}
    for key, (attr, _caster) in ui_state._SETTINGS_ROW_FIELDS.items():
        value = None if attr in _PRIVATE_ATTRS else value_for(attr, getattr(tp3d, attr))
        if value is not None:
            snapshot["settings"][key] = value
    snapshot["settings"]["textFont"] = _font_path(saved.get("textFont"))
    if _is_number(saved.get("outerBorderSize")) and "plateBorder" not in saved:
        snapshot["settings"]["outerBorderSize"] = saved["outerBorderSize"]
    roads = saved.get("road_types") if isinstance(saved.get("road_types"), dict) else {}
    for field in ui_state._ADVANCED_SETTINGS_FIELDS:
        if "road_id" in field:
            value = roads.get(field["road_id"])
            value = value if isinstance(value, bool) else None
        else:
            value = value_for(field["attr"], getattr(tp3d, field["attr"]))
        if value is not None:
            snapshot["advanced"][field["key"]] = value
    if "ownRoadsMode" not in snapshot["advanced"]:
        for attr, key in _OLD_KEYS.items():
            if isinstance(saved.get(attr), bool) or _is_number(saved.get(attr)):
                snapshot["advanced"][key] = saved[attr]
    for attr in ui_state._GENERATOR_ELEMENT_ATTRS:
        value = value_for(attr, getattr(tp3d, attr))
        if value is not None:
            snapshot["elements"][attr] = value

    style = saved.get("color_style")
    if style not in color_styles.BUILT_IN_STYLES:
        style = color_styles.DEFAULT_STYLE
    snapshot["colorStyle"] = style
    # Roles the file doesn't have (newer than it) get the palette's color.
    colors = color_styles.role_hex_map(color_styles.style_colors(style))
    given = saved.get("colors") if isinstance(saved.get("colors"), dict) else {}
    colors.update({r: h.upper() for r, h in given.items()
                   if r in color_styles.ROLE_NAMES and isinstance(h, str) and _HEX.match(h)})
    snapshot["colors"] = colors
    snapshot["customOsm"] = _custom_osm(saved, colors)
    return snapshot, notes


def _custom_osm(saved, colors):
    slots = []
    given = saved.get("custom_osm") if isinstance(saved.get("custom_osm"), list) else []
    for i, slot in enumerate(given[:5]):
        out = {}
        for key, value in (slot.items() if isinstance(slot, dict) else ()):
            if (
                (key == "enabled" and isinstance(value, bool))
                or (key in {"width", "area", "gap", "thick", "height"} and _is_number(value))
                or (key in {"name", "tags", "geometry", "mode"} and isinstance(value, str))
            ):
                out[key] = value
        color = colors.get(f"CUSTOM{i + 1}")
        if color:
            out["color"] = color
        slots.append(out)
    count = saved.get("custom_osm_count")
    return {"count": min(int(count), len(slots)) if _is_number(count) else 0, "slots": slots}


def _reset_missing(tp3d, saved):
    """Settings the file doesn't have -- the addon's own, in one from the web
    app -- start at their defaults, not at whatever was set here last."""
    from .utils import ui_state

    attrs = [attr for attr, _caster in ui_state._SETTINGS_ROW_FIELDS.values()]
    attrs += [f["attr"] for f in ui_state._ADVANCED_SETTINGS_FIELDS if "attr" in f]
    for attr in attrs:
        if attr not in _PRIVATE_ATTRS and _FILE_NAMES.get(attr, attr) not in saved and attr != "tex_use_texture_choice":
            ui_state._reset_property(tp3d, attr)


# -- fonts -----------------------------------------------------------------
# A font is a file path here; the map file only gets its file name.


def _font_name(path):
    return os.path.basename(str(path or "").replace("\\", "/"))


def _font_path(name):
    """The installed font whose file is called *name*, or "" (the default font)."""
    if not isinstance(name, str) or not name:
        return ""
    from .utils import font_list

    wanted = _font_name(name).casefold()
    for font in font_list.list_fonts():
        if os.path.basename(font["path"]).casefold() == wanted:
            return font["path"]
    return ""


# -- the page's state ------------------------------------------------------

_SHAPES = ("rectangle", "square", "hexagon", "circle", "octagon", "svg")


def _numbers(value, keys):
    """{key: number} of *value*, or None unless it has them all."""
    if not isinstance(value, dict) or not all(_is_number(value.get(k)) for k in keys):
        return None
    return {k: value[k] for k in keys}


def _box(value):
    box = _numbers(value, ("north", "south", "east", "west"))
    if box is None or not (-90 <= box["south"] < box["north"] <= 90) or not 0 < box["east"] - box["west"] <= 360:
        return None
    return box if abs(box["east"]) <= 3600 and abs(box["west"]) <= 3600 else None


def _ids(value):
    """OSM ids and element kinds of the prefetch preview ("way/123", "FOREST")."""
    if not isinstance(value, list):
        return []
    return [v for v in value[:100000] if isinstance(v, str) and re.fullmatch(r"[\w/:.-]{1,60}", v)]


def clean_page(page):
    """The Map Generator page's own state (tp3dBuildStateSnapshot) with only
    the fields known here, each checked -- and no file paths."""
    from .utils import drawn

    out = {}
    for key, low, high in (("lat", -90, 90), ("lng", -3600, 3600), ("zoom", 0, 25), ("shapeRotation", -360, 360)):
        if _is_number(page.get(key)) and low <= page[key] <= high:
            out[key] = page[key]
    if not {"lat", "lng", "zoom"} <= out.keys():
        for key in ("lat", "lng", "zoom"):
            out.pop(key, None)
    for key, low, high in (("resolution", 1, 10), ("objSize", 5, 10000)):
        try:
            number = float(page.get(key))
        except (TypeError, ValueError):
            continue
        if low <= number <= high:
            out[key] = int(number)
    if page.get("shape") in _SHAPES:
        out["shape"] = page["shape"]
    if page.get("drawMode") in {"corner", "center"}:
        out["drawMode"] = page["drawMode"]
    for key in ("baseLayer", "settingsTab"):
        if isinstance(page.get(key), str) and re.fullmatch(r"[\w .-]{1,40}", page[key]):
            out[key] = page[key]
    center = _numbers(page.get("shapeCenter"), ("lat", "lng"))
    if center:
        out["shapeCenter"] = center
    box = _box(page.get("coords"))
    if box:
        out["coords"] = box
        if page["coords"].get("type") in _SHAPES:
            box["type"] = page["coords"]["type"]
    prefetch = page.get("prefetch")
    if isinstance(prefetch, dict):
        out["prefetch"] = {
            "active": prefetch.get("active") is True,
            "excluded": _ids(prefetch.get("excluded")),
            "hidden": _ids(prefetch.get("hidden")),
        }
    drawn_elements = drawn.clean_drawn(page.get("drawn"), editable=True)
    if drawn_elements:
        out["drawn"] = drawn_elements
    return out


# -- recording -------------------------------------------------------------


def _read_file(path, name=None):
    """{"name", "text"} of the file at *path*, or None if it's gone."""
    if not path or not isinstance(path, str):
        return None
    try:
        text = pathlib.Path(path).read_bytes().decode("utf-8", errors="replace")
    except OSError as exc:
        print(f"[TP3D] map file: could not read {path}: {exc}")
        return None
    if not name:
        # Uploads are stored as trailprint_[<hash>_]<name>.
        name = re.sub(r"^trailprint_(?:[0-9a-f]{16}_)?", "", os.path.basename(path))
    return {"name": os.path.basename(str(name).replace("\\", "/")), "text": text}


def capture_recipe(tp3d, data, entry):
    """The recipe of the map about to be built from the Map Generator's
    request *data*; *entry* is its history entry (the page's state). None
    without an area: that makes only a trail, no map."""
    trails = []
    names = data.get("gpx_names") or []
    for i, path in enumerate(data.get("gpx_paths") or []):
        trail = _read_file(path, names[i] if i < len(names) else None)
        if trail:
            trails.append(trail)
    boundary = _read_file((data.get("geojson_paths") or [None])[0])
    if not boundary and not data.get("bounds"):
        return None
    page = (entry or {}).get("settings")
    recipe = {
        "generator": GENERATOR,
        "page": clean_page(page if isinstance(page, dict) else {}),
        "request": {
            key: data.get(key)
            for key in ("bounds", "type", "resolution", "objSize", "shapeRotation", "excluded_ids", "excluded_summary")
            if data.get(key) is not None
        },
        "trails": trails,
        "settings": settings_to_file(tp3d),
        "steps": [],
    }
    # What the request says is what the map gets, whatever the scene had.
    for key, attr in (("resolution", "num_subdivisions"), ("objSize", "objSize"), ("shapeRotation", "shapeRotation")):
        if _is_number(data.get(key)):
            recipe["settings"][attr] = int(data[key])
    if boundary:
        recipe["boundary"] = boundary
    elif data.get("type") == "svg":
        shape = _read_file(data.get("svg_path"))
        if shape:
            recipe["svgShape"] = shape
    return recipe


def store_recipe(collection, recipe):
    """Compressed: a recipe holds whole trail files. As text: Blender can cut
    a property of raw bytes at a zero byte."""
    packed = zlib.compress(json.dumps(recipe).encode("utf-8"), 6)
    collection[RECIPE_PROP] = base64.b64encode(packed).decode("ascii")


def read_recipe(collection):
    raw = collection.get(RECIPE_PROP) if collection is not None else None
    if not raw:
        return None
    try:
        recipe = json.loads(zlib.decompress(base64.b64decode(raw)))
    except (TypeError, ValueError, zlib.error) as exc:
        print(f"[TP3D] map file: unreadable recipe on {collection.name}: {exc}")
        return None
    return recipe if isinstance(recipe, dict) else None


def _step_params(action, params, map_obj):
    """*params* without what only means something in this scene: tile names,
    and positions counted from where the map stands."""
    out = {k: _plain(v) for k, v in params.items() if k not in {"map", "tileTexts"}}
    for i, axis in enumerate("xy"):
        if _is_number(out.get(axis)):
            out[axis] = round(out[axis] - map_obj.location[i], 4)
    if "font" in out:
        out["font"] = _font_name(out["font"])
    if isinstance(out.get("settings"), dict):
        out["settings"] = dict(out["settings"])
        if "textFont" in out["settings"]:
            out["settings"]["textFont"] = _font_name(out["settings"]["textFont"])
    if action == "backplate_text" and isinstance(out.get("texts"), dict):
        out["texts"] = {"": out["texts"].get(map_obj.name) or {}}
    if action == "colors" and str(out.get("style") or "").startswith("USER:"):
        out["style"] = ""
    return out


def record_step(collection, action, params, map_obj):
    """Add an applied Post-processing step to *collection*'s recipe (if it has
    one). Returns the stored recipe from before, for Undo."""
    recipe = read_recipe(collection)
    if recipe is None:
        return None
    before = collection[RECIPE_PROP]
    step = {"action": action, "params": _step_params(action, params, map_obj)}
    for key in _FILE_PARAMS:
        if key in step["params"]:
            file = _read_file(step["params"].pop(key))
            if file:
                step.setdefault("files", {})[key] = file
                step["params"][key] = file["name"]
    recipe["steps"].append(step)
    store_recipe(collection, recipe)
    return before


# -- personal data in trails -----------------------------------------------


# How a trail drawn on the page was drawn (premium/assets/draw_geometry.js
# toGpx): only counts and letters. Kept, so it can still be edited.
_DRAWN_MARK = re.compile(
    r'<extensions><drawn xmlns="https://trailprint3d\.com/drawn">0(?: [psdf]\d{1,7})* [psdf](\d{1,7})</drawn></extensions>')


def clean_trail(file):
    """The trail with only positions and elevations (no times, heart rate,
    device, ...). An IGC flight log stays one: it is built differently."""
    from .utils import io_gpx

    name, text = file["name"], file["text"]
    if io_gpx.is_igc_path(name):
        fixes = [f"B000000{line[7:35]}" for line in text.splitlines() if re.match(r"B\d{13}[NS]\d{8}[EW]", line)]
        return {"name": name, "text": "\r\n".join(fixes) + "\r\n"}
    with tempfile.TemporaryDirectory(prefix="trailprint_") as folder:
        path = os.path.join(folder, "trail.gpx")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            segments = io_gpx.read_gpx(path)
        except RuntimeError as exc:
            # Never pass it on unchanged: the user asked for a clean one.
            raise MapFileError(_rpt("The trail {name} could not be read, so its personal data can't be removed.")
                               .format(name=name)) from exc
    out = []
    for segment in segments:
        points = []
        for lat, lon, ele, *_time in segment:
            height = f"<ele>{round(ele, 2):g}</ele>" if _is_number(ele) else ""
            points.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{height}</trkpt>')
        out.append("<trkseg>" + "".join(points) + "</trkseg>")
    drawn = _DRAWN_MARK.search(text)
    # Its counts are of this very line.
    mark = drawn[0] if drawn and len(segments) == 1 and int(drawn[1]) == len(segments[0]) - 1 else ""
    stem = re.sub(r"\.gpx$", "", name, flags=re.IGNORECASE)
    title = quoteattr(stem)[1:-1]
    return {
        "name": stem + ".gpx",
        "text": '<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="TrailPrint3D" '
                f'xmlns="http://www.topografix.com/GPX/1/1"><trk><name>{title}</name>{mark}{"".join(out)}</trk></gpx>\n',
    }


# -- writing ---------------------------------------------------------------


def status(collection):
    """{"available", "reason", "hasTrail"} for the Post-processing page."""
    from .utils.scene import GENERATOR_PROP

    if collection is None:
        return {"available": False, "reason": _rpt("The map is no longer in the scene."), "hasTrail": False}
    recipe = read_recipe(collection)
    if recipe is not None:
        has_trail = bool(recipe.get("trails")) or any(
            "gpxPath" in (s.get("files") or {}) for s in recipe.get("steps") or [])
        return {"available": True, "reason": "", "hasTrail": has_trail}
    if collection.get(GENERATOR_PROP) not in (None, GENERATOR):
        reason = _rpt("Map files are only available for maps from the Map Generator for now.")
    else:
        reason = _rpt("This map was made before map files existed. Generate it again to save it as a map file.")
    return {"available": False, "reason": reason, "hasTrail": False}


def build(collection, map_obj, clean, name=""):
    """The map file (a dict) of the map in *collection*."""
    from .utils.metadata import read_trail_stats

    recipe = read_recipe(collection)
    if recipe is None:
        raise MapFileError(status(collection)["reason"])
    if clean:
        recipe["trails"] = [clean_trail(t) for t in recipe["trails"]]
        for step in recipe["steps"]:
            if "gpxPath" in (step.get("files") or {}):
                step["files"]["gpxPath"] = clean_trail(step["files"]["gpxPath"])
    stats = read_trail_stats(map_obj) or {}
    request = recipe["request"]
    return {
        "format": FORMAT,
        "version": VERSION,
        "app": f"TrailPrint3D Blender {'.'.join(str(v) for v in const.ADDON_VERSION)}",
        "created": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "name": name or collection.name,
        "trail": stats if "length" in stats else None,
        "location": {
            "latitude": round(float(map_obj.get("latitude", 0.0)), 5),
            "longitude": round(float(map_obj.get("longitude", 0.0)), 5),
            "sizeMm": request.get("objSize", 0),
            "shape": "geojson" if "boundary" in recipe else str(request.get("type") or ""),
        },
        "trailCleaned": bool(clean),
        "recipe": recipe,
    }


def write(path, doc):
    """Through a temporary file, so a failure can't leave half a file."""
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# -- reading ---------------------------------------------------------------


def _is_file(value):
    return isinstance(value, dict) and isinstance(value.get("name"), str) and isinstance(value.get("text"), str)


def parse(text):
    """Read and check a map file. Raises MapFileError."""
    if len(text) > _MAX_FILE_CHARS:
        raise MapFileError(_rpt("That map file is too large."))
    damaged = _rpt("That map file is damaged.")
    try:
        doc = json.loads(text.removeprefix("\ufeff"))
    except (ValueError, RecursionError) as exc:
        raise MapFileError(_rpt("That isn't a TrailPrint3D map file (.tp3d), or it is damaged.")) from exc
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or not isinstance(doc.get("recipe"), dict):
        raise MapFileError(_rpt("That isn't a TrailPrint3D map file (.tp3d)."))
    if not _is_number(doc.get("version")) or doc["version"] < 1:
        raise MapFileError(damaged)
    if doc["version"] > VERSION:
        raise MapFileError(_rpt("That map file was made with a newer version of TrailPrint3D. "
                                "Update the add-on, then open it again."))
    recipe = doc["recipe"]
    if recipe.get("generator") != GENERATOR:
        raise MapFileError(_rpt("That map file is for a generator this version can't open yet."))
    if not all(isinstance(recipe.get(k), dict) for k in ("page", "request", "settings")):
        raise MapFileError(damaged)
    trails = recipe.get("trails")
    recipe["trails"] = [t for t in trails if _is_file(t)] if isinstance(trails, list) else []
    for key in ("boundary", "svgShape"):
        if not _is_file(recipe.get(key)):
            recipe.pop(key, None)
    steps = recipe.get("steps")
    recipe["steps"] = [
        s for s in (steps if isinstance(steps, list) else [])
        if isinstance(s, dict) and isinstance(s.get("params"), dict)
        and isinstance(s.get("action"), str) and _ACTION.match(s["action"])
    ]
    name = doc.get("name")
    doc["name"] = " ".join(name.split())[:200] if isinstance(name, str) else ""
    return doc


def _store_upload(file, endings):
    """Write one of the file's own files next to the pages' uploads (same
    names as picker_server's /upload_gpx) and return its path."""
    name = pathlib.PurePosixPath(file["name"].replace("\\", "/")).name
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name).lstrip(".")
    stem, ending = os.path.splitext(safe)
    if ending.lower() not in endings:
        stem, ending = safe, endings[0]
    data = file["text"].encode("utf-8", errors="replace")
    path = pathlib.Path(tempfile.gettempdir()) / (
        f"trailprint_{hashlib.sha256(data).hexdigest()[:16]}_{stem[:80] or 'file'}{ending}")
    path.write_bytes(data)
    return str(path)


# -- opening ---------------------------------------------------------------

# What waits for the next generated map: {"name", "trail", "steps",
# "excluded_ids", "notes"}. Lost when Blender closes, like the page's window.
_replay = None


def pending():
    """GET /map_file_pending: what the note on the Map Generator says."""
    from .post_process import PostProcessSession

    if _replay is None:
        return None
    labels = PostProcessSession._LABELS
    return {
        "name": _replay["name"],
        "steps": [labels.get(s["action"], s["action"]) for s in _replay["steps"]],
        "notes": _replay["notes"],
    }


def dismiss():
    global _replay
    _replay = None


def open_file(context, doc):
    """Put a parsed map file into the Map Generator's settings. Returns the
    state its page starts with; the steps wait for the next generated map.
    Main thread only."""
    global _replay
    from . import addon_preferences, temp
    from .utils import ui_state

    recipe = doc["recipe"]
    tp3d = context.scene.tp3d
    # First: loading the generator's saved settings later would replace the file's.
    ui_state.restore_generator_settings(tp3d, "map")
    snapshot, notes = settings_from_file(
        tp3d, recipe["settings"], bool(addon_preferences.get_prefs().openTopographyApiKey))
    _reset_missing(tp3d, recipe["settings"])
    ui_state.apply_generator_settings_snapshot(tp3d, snapshot)
    ui_state.save_generator_settings(tp3d)
    ui_state._redraw_all_areas()

    trails = recipe["trails"]
    if len(trails) > 1 and not temp.PREMIUMVERSION:
        notes.append(_rpt("It has {count} trails. Several trails on one map are a Premium feature, "
                          "so only the first one is used.").format(count=len(trails)))
        trails = trails[:1]
    request = recipe["request"]
    # What was generated wins over the page's own state (an edited file may lack that).
    fields = {k: request[k] for k in ("resolution", "objSize", "shapeRotation") if _is_number(request.get(k))}
    page = clean_page({**recipe["page"], **fields})
    box = _box(request.get("bounds"))
    if box and "coords" not in page:
        page["coords"] = box
    if "shape" not in page and request.get("type") in _SHAPES:
        page["shape"] = request["type"]
    page["gpxPaths"] = [_store_upload(t, _FILE_PARAMS["gpxPath"]) for t in trails]
    page["gpxNames"] = [t["name"][:200] for t in trails]
    for key, kind, endings in (("boundary", "geojson", (".geojson", ".json")), ("svgShape", "svg", (".svg",))):
        if key in recipe:
            file = recipe[key]
            page["mapFileShape"] = {"kind": kind, "name": file["name"][:200], "text": file["text"],
                                    "path": _store_upload(file, endings)}
            break
    excluded = [] if recipe["settings"].get("elementSource") == "OVERTURE" else _ids(request.get("excluded_ids"))
    if recipe["settings"].get("elementSource") == "OVERTURE" and "prefetch" in page:
        page["prefetch"]["excluded"] = []  # another source's ids
    _replay = {
        "name": doc["name"], "trail": _trail_stats(doc.get("trail")), "steps": recipe["steps"],
        "excluded_ids": excluded, "notes": notes,
    }
    return page


def _trail_stats(stats):
    if not isinstance(stats, dict) or not all(_is_number(stats.get(k)) for k in ("length", "elevation", "hours")):
        return None
    return {
        "name": str(stats.get("name") or "")[:200],
        "length": stats["length"], "elevation": stats["elevation"], "hours": stats["hours"],
        "date": str(stats.get("date") or "")[:40],
    }


def merge_excluded(data):
    """The map elements switched off in an opened map file's preview stay off,
    even when the page's preview wasn't loaded."""
    if _replay and _replay["excluded_ids"]:
        data["excluded_ids"] = list(dict.fromkeys([*(data.get("excluded_ids") or []), *_replay["excluded_ids"]]))


def _replay_params(step, map_obj):
    """The step's params for *map_obj*, its files stored like imports."""
    params = {k: v for k, v in step["params"].items() if k not in {"map", "tileTexts"}}
    for i, axis in enumerate("xy"):
        if _is_number(params.get(axis)):
            params[axis] = params[axis] + map_obj.location[i]
    files = step.get("files") if isinstance(step.get("files"), dict) else {}
    for key, endings in _FILE_PARAMS.items():
        params.pop(key, None)  # never a path from the file
        if _is_file(files.get(key)):
            params[key] = _store_upload(files[key], endings)
    if "font" in params:
        params["font"] = _font_path(params["font"])
    if isinstance(params.get("settings"), dict):
        params["settings"] = {**params["settings"]}
        if "textFont" in params["settings"]:
            params["settings"]["textFont"] = _font_path(params["settings"]["textFont"])
    if step["action"] == "backplate_text" and isinstance(params.get("texts"), dict):
        params["texts"] = {map_obj.name: next(iter(params["texts"].values()), {})}
    return params


def replay(context, collection, progress=None):
    """Apply the opened map file's steps to the map just generated from it
    (used up then), with its name and trail stats. *progress* is called with
    the step's label, its number and how many there are."""
    global _replay
    from . import library
    from .post_process import PostProcessSession, collection_targets
    from .utils.metadata import add_generation_note, read_trail_stats, stamp_trail_stats

    if _replay is None or collection is None:
        return
    names, _puzzle = collection_targets(collection)
    map_obj = context.scene.objects.get(names[0]) if names else None
    if map_obj is None:
        return
    waiting, _replay = _replay, None
    # A cleaned trail has no times left for {duration} and {date}.
    if waiting["trail"] and "length" in (read_trail_stats(map_obj) or {}):
        stamp_trail_stats(map_obj, **waiting["trail"])
    if waiting["name"]:
        collection.name = library.unique_name(context.scene, collection, waiting["name"])

    failed = []
    steps = waiting["steps"]
    if steps:
        session = PostProcessSession([map_obj.name])
        try:
            for i, step in enumerate(steps):
                label = _rpt(session._LABELS.get(step["action"], step["action"]))
                if progress is not None:
                    progress(label, i + 1, len(steps))
                map_obj = context.scene.objects.get(names[0])
                try:
                    applied = map_obj is not None and session.apply(
                        context, step["action"], _replay_params(step, map_obj)).get("applied")
                except (OSError, TypeError, ValueError) as exc:
                    print(f"[TP3D] map file: step {step['action']} failed: {exc}")
                    applied = False
                if not applied:
                    failed.append(label)
                session.clear_undo()
        finally:
            session.dispose()
    map_obj = context.scene.objects.get(names[0])
    if map_obj is None:
        return
    done = len(steps) - len(failed)
    add_generation_note(map_obj, _rpt("Built from a map file with {count} post-processing step(s)").format(count=done)
                        if steps else _rpt("Built from a map file"), "ok")
    for text in waiting["notes"]:
        add_generation_note(map_obj, text, "warn")
    if failed:
        add_generation_note(map_obj, _rpt(
            "These post-processing steps from the map file could not be applied: {steps}.").format(
                steps=", ".join(failed)), "warn")
