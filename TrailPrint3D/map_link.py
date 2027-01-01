"""Links to a map: the copy button beside Generate on the Map Generator makes
one that opens the web app (app.trailprint3d.com) with the same area, shape and
settings. The format is the web app's (its src/pages/shareLink.ts).

Everything is in the part after "#", which browsers never send to a server.
Free text (map texts, custom elements), file paths, API keys and the imported
GPX / GeoJSON / SVG files are never in a link. No bpy: runs on the page
server's threads.
"""

import base64
import json
import math
import re
import zlib

URL = "https://app.trailprint3d.com/"
PREFIX = "#map="
VERSION = 1
_SHAPES = ("rectangle", "hexagon", "square", "circle", "octagon")
# The settings that shape the map. Not file paths, texts or export choices.
_SETTINGS = (
    "elementSource", "elementMode", "scaleElevation", "elevationMode", "fixedHeightMM", "minThickness",
    "smoothTerrainTop", "smoothTerrainStrength", "pathThickness", "trailStyle", "trailHeight",
    "overwritePathElevation", "singleColorMode", "singleColorModeHeight", "singleColorModeTolerance",
    "texIncludeTrail", "texUseTexture", "texResolution", "api", "openTopographyDataset",
)
_CUSTOM = "elXCustomActive"  # the user's own elements: free text
# The web app has a Smallest area per kind of extra, the addon one for all.
_WEB_EXTRA_AREAS = ("ownSkiArea", "ownPlazaArea", "ownBeachArea", "ownGolfArea", "ownSportsArea")


def _plain(values):
    """On/off, numbers and option codes only."""
    out = {}
    for key, value in values.items():
        if isinstance(value, float):
            value = round(value, 6)
            value = int(value) if value.is_integer() else value
        if isinstance(value, bool) or isinstance(value, (int, float)) or (
                isinstance(value, str) and re.fullmatch(r"[\w.-]{1,40}", value)):
            out[key] = value
    return out


def encode(shared):
    deflate = zlib.compressobj(9, zlib.DEFLATED, -15)  # raw, without zlib's header
    data = deflate.compress(json.dumps(shared, separators=(",", ":")).encode("utf-8")) + deflate.flush()
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def build(request, settings_state, advanced_state, element_states, color_styles):
    """{"url", "missing"}: the link for the page as it is now, and what it
    can't hold (ids for map_file.js's texts). *request*: {"page": the page's
    tp3dBuildStateSnapshot, "box": the area, "boundary" / "svg" / "hidden":
    whether it has a GeoJSON boundary / an SVG shape / hidden elements}."""
    page, box = request["page"], request["box"]
    corners = [round(float(box[side]), 6) for side in ("north", "south", "east", "west")]
    if not all(math.isfinite(c) for c in corners):
        raise ValueError("no area")
    missing = []
    if page.get("gpxPaths"):
        missing.append("trail")
    if page.get("drawn"):
        missing.append("drawn")
    if request.get("boundary"):
        missing.append("boundary")
    shape = str(page.get("shape"))
    if request.get("svg") or shape not in _SHAPES:
        missing.append("svg")
    if request.get("boundary") or shape not in _SHAPES:
        shape = "rectangle"
    if request.get("hidden"):
        missing.append("hidden")

    settings = _plain({k: settings_state[k] for k in _SETTINGS if k in settings_state})
    if settings.get("api") in {"LOCAL_DEM", "OPENTOPODATA"}:  # not (usable) there
        missing.append("dem" if settings.pop("api") == "LOCAL_DEM" else "elevation")
    if element_states.get("extras") and advanced_state.get(_CUSTOM):
        missing.append("custom")
    advanced = _plain({k: v for k, v in advanced_state.items() if not k.startswith("_") and k != _CUSTOM})
    if "elXArea" in advanced:
        advanced.update(dict.fromkeys(_WEB_EXTRA_AREAS, advanced.pop("elXArea")))
    colors = {role: value for role, value in (color_styles.get("currentColors") or {}).items()
              if not role.startswith("CUSTOM")}
    style = str(color_styles.get("currentStyle") or "")
    shared = {
        "v": VERSION,
        "shape": shape,
        "box": corners,
        "rotation": 0 if request.get("boundary") else int(float(page.get("shapeRotation") or 0)),
        "resolution": int(float(page.get("resolution") or 8)),
        "size": int(float(page.get("objSize") or 100)),
        "view": [round(float(page["lat"]), 5), round(float(page["lng"]), 5), page["zoom"]],
        "settings": settings,
        "advanced": advanced,
        "elements": _plain(element_states),
        # A built-in palette's name; every color with it, so it looks the
        # same should the two apps' palettes ever differ.
        **({"style": style} if re.fullmatch(r"[A-Z]{1,20}", style) else {}),
        "colors": colors,
    }
    return {"url": URL + PREFIX + encode(shared), "missing": missing}
