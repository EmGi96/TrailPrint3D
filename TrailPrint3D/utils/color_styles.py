import json
import os
import re
import zlib

import bpy
from bpy.app.translations import pgettext_iface as _
from bpy.app.translations import pgettext_rpt as _rpt
from bpy.app.translations import pgettext_tip as _tip

from .. import constants as const
from . import paint_picture
from .color import material_to_srgb, set_material_srgb

COLOR_ROLES = (
    ("BASE", "element_color_base", "Base Terrain"),
    ("WATER", "element_color_water", "Water"),
    ("FOREST", "element_color_forest", "Forest"),
    ("MOUNTAIN", "element_color_mountain", "Mountain / Scree"),
    ("CITY", "element_color_city", "City"),
    ("GREENSPACE", "element_color_greenspace", "Greenspace"),
    ("FARMLAND", "element_color_farmland", "Farmland"),
    ("GLACIER", "element_color_glacier", "Glacier"),
    ("SKISLOPE", "element_color_skislope", "Ski Slopes"),
    ("SKINOVICE", "element_color_skinovice", "Novice Slopes"),
    ("SKIINTERMEDIATE", "element_color_skiintermediate", "Intermediate Slopes"),
    ("SKIADVANCED", "element_color_skiadvanced", "Advanced / Expert Slopes"),
    ("SKIFREERIDE", "element_color_skifreeride", "Freeride / Extreme Slopes"),
    ("SKILIFT", "element_color_skilift", "Ski Lifts"),
    ("SKINORDIC", "element_color_skinordic", "Cross-Country Trails"),
    ("SKIAREA", "element_color_skiarea", "Ski Area"),
    ("SKISLOPEAREA", "element_color_skislopearea", "Slope Areas"),
    ("RAILWAY", "element_color_railway", "Railways"),
    ("RUNWAY", "element_color_runway", "Runways"),
    ("CITYWALL", "element_color_citywall", "City Walls"),
    ("PLAZA", "element_color_plaza", "Squares"),
    ("BEACH", "element_color_beach", "Beach / Sand"),
    ("GOLF", "element_color_golf", "Golf Course"),
    ("SPORTS", "element_color_sports", "Sports Pitches"),
    ("CUSTOM1", "element_color_custom1", "Custom 1"),
    ("CUSTOM2", "element_color_custom2", "Custom 2"),
    ("CUSTOM3", "element_color_custom3", "Custom 3"),
    ("CUSTOM4", "element_color_custom4", "Custom 4"),
    ("CUSTOM5", "element_color_custom5", "Custom 5"),
    ("BUILDINGS", "element_color_buildings", "Buildings"),
    ("ROADS", "element_color_roads", "Roads"),
    ("TRAIL", "element_color_trail", "Trail"),
    ("YELLOW", "element_color_secondary_trail", "Secondary Trail"),
)
ROLE_NAMES = tuple(role for role, _attr, _label in COLOR_ROLES)
ROLE_ATTRS = {role: attr for role, attr, _label in COLOR_ROLES}
# The Custom element slots are not part of any palette: what a slot draws is
# the user's own choice, so its color is set with the slot (Extras -> Custom
# Elements) and applying, comparing or saving a palette leaves it alone.
CUSTOM_ROLES = ("CUSTOM1", "CUSTOM2", "CUSTOM3", "CUSTOM4", "CUSTOM5")
PALETTE_ROLE_NAMES = tuple(role for role in ROLE_NAMES if role not in CUSTOM_ROLES)
CUSTOM_DEFAULT_COLORS = {
    "CUSTOM1": "#E6194B",
    "CUSTOM2": "#F58231",
    "CUSTOM3": "#911EB4",
    "CUSTOM4": "#42D4F4",
    "CUSTOM5": "#BFEF45",
}
COLOR_ROLES_PROP = "tp3d_color_roles"
MATERIAL_ROLE_PROP = "tp3d_color_role"
USER_STYLE_PREFIX = "USER:"
STYLE_VERSION = 1

BUILT_IN_STYLES = {
    "FOREST": (
        _("Forest"),
        _tip(
            "A bold, natural green palette with vivid greens, deep forest tones, and classic blue water."
        ),
        {
            "BASE": "#6E9B3A",
            "WATER": "#2F62B8",
            "FOREST": "#345C2E",
            "MOUNTAIN": "#808080",
            "CITY": "#B08950",
            "GREENSPACE": "#6CC24A",
            "FARMLAND": "#4D801A",
            "GLACIER": "#CCE5CC",
            "SKISLOPE": "#1E5BD8",
            "SKINOVICE": "#1FA84F",
            "SKIINTERMEDIATE": "#D62828",
            "SKIADVANCED": "#1A1A1A",
            "SKIFREERIDE": "#F08C1E",
            "SKILIFT": "#8C8C8C",
            "SKINORDIC": "#7A3FC4",
            "SKIAREA": "#E2E2DD",
            "SKISLOPEAREA": "#B4BCC4",
            "RAILWAY": "#6B3A1F",
            "RUNWAY": "#9A9A9A",
            "CITYWALL": "#8A7A66",
            "PLAZA": "#CDBFA6",
            "BEACH": "#F2D98A",
            "GOLF": "#7FD34E",
            "SPORTS": "#C8553D",
            "BUILDINGS": "#C7C7C7",
            "ROADS": "#5E5E5E",
            "TRAIL": "#FF0000",
            "YELLOW": "#FFFF00",
        },
    ),
    "URBAN": (
        _("Urban"),
        _tip(
            "A city-model palette of warm taupe terrain, white buildings, black roads, and vivid blue water."
        ),
        {
            "BASE": "#54504C",
            "WATER": "#3A6096",
            "FOREST": "#3E623C",
            "MOUNTAIN": "#8E8178",
            "CITY": "#847668",
            "GREENSPACE": "#70965C",
            "FARMLAND": "#98A87F",
            "GLACIER": "#EDEDED",
            "SKISLOPE": "#2F6FE0",
            "SKINOVICE": "#2FA552",
            "SKIINTERMEDIATE": "#E03A3A",
            "SKIADVANCED": "#111111",
            "SKIFREERIDE": "#F59A2A",
            "SKILIFT": "#9A9A9A",
            "SKINORDIC": "#8E5CD6",
            "SKIAREA": "#D6D6D2",
            "SKISLOPEAREA": "#B4BABF",
            "RAILWAY": "#5C4A3D",
            "RUNWAY": "#8C8C8C",
            "CITYWALL": "#A39A8E",
            "PLAZA": "#B8AC9A",
            "BEACH": "#E8D3A2",
            "GOLF": "#5DB461",
            "SPORTS": "#B8573F",
            "BUILDINGS": "#F2F2F2",
            "ROADS": "#343436",
            "TRAIL": "#E02424",
            "YELLOW": "#F2C230",
        },
    ),
    "WARMCITY": (
        _("Warm City"),
        _tip(
            "An old-town palette of ivory stone buildings on olive ground, with dark forests, sandy squares, and calm blue-green water."
        ),
        {
            "BASE": "#66753F",
            "WATER": "#3F7286",
            "FOREST": "#2F4A2C",
            "MOUNTAIN": "#9A8C78",
            "CITY": "#A89878",
            "GREENSPACE": "#84934F",
            "FARMLAND": "#A79C5A",
            "GLACIER": "#F2ECDF",
            "SKISLOPE": "#3A6EA5",
            "SKINOVICE": "#4E9A5A",
            "SKIINTERMEDIATE": "#C2412D",
            "SKIADVANCED": "#2A2420",
            "SKIFREERIDE": "#E08A2E",
            "SKILIFT": "#8A8178",
            "SKINORDIC": "#805A90",
            "SKIAREA": "#E2DED4",
            "SKISLOPEAREA": "#BDB9B2",
            "RAILWAY": "#5A4436",
            "RUNWAY": "#9A9184",
            "CITYWALL": "#8C7658",
            "PLAZA": "#CDBFA6",
            "BEACH": "#E6D09A",
            "GOLF": "#93A552",
            "SPORTS": "#B5533A",
            "BUILDINGS": "#E9E1D3",
            "ROADS": "#6A645D",
            "TRAIL": "#D42A20",
            "YELLOW": "#F2BC3C",
        },
    ),
    "DESERT": (
        _("Desert"),
        _tip(
            "A warm, earthy palette of sandstone, clay, and olive tones, accented by blue water and red trails."
        ),
        {
            "BASE": "#D2B078",
            "WATER": "#318BA3",
            "FOREST": "#667744",
            "MOUNTAIN": "#A66F49",
            "CITY": "#D6C09C",
            "GREENSPACE": "#A4B477",
            "FARMLAND": "#B88E50",
            "GLACIER": "#F4E9D5",
            "SKISLOPE": "#3E7FB8",
            "SKINOVICE": "#4E9A5A",
            "SKIINTERMEDIATE": "#C2412D",
            "SKIADVANCED": "#2A2420",
            "SKIFREERIDE": "#E08A2E",
            "SKILIFT": "#8A8178",
            "SKINORDIC": "#8C5A8F",
            "SKIAREA": "#E0DEDA",
            "SKISLOPEAREA": "#BEBCB8",
            "RAILWAY": "#5E4532",
            "RUNWAY": "#9C8B78",
            "CITYWALL": "#A88C68",
            "PLAZA": "#E8DCC4",
            "BEACH": "#EBD49B",
            "GOLF": "#93A55E",
            "SPORTS": "#B5553C",
            "BUILDINGS": "#B67452",
            "ROADS": "#48423C",
            "TRAIL": "#C83F35",
            "YELLOW": "#F0C653",
        },
    ),
    "SNOW": (
        _("Snow"),
        _tip(
            "A crisp winter palette of snowy whites, icy blues, cool grays, and evergreen forests, with orange trail accents."
        ),
        {
            "BASE": "#E8EEF2",
            "WATER": "#68A9D0",
            "FOREST": "#315746",
            "MOUNTAIN": "#A3ADB8",
            "CITY": "#C8D0D8",
            "GREENSPACE": "#A8C7B0",
            "FARMLAND": "#D4DCCB",
            "GLACIER": "#FFFFFF",
            "SKISLOPE": "#2E6BC4",
            "SKINOVICE": "#2E9E4A",
            "SKIINTERMEDIATE": "#D32F2F",
            "SKIADVANCED": "#1A1A1A",
            "SKIFREERIDE": "#F08C1E",
            "SKILIFT": "#7A8794",
            "SKINORDIC": "#7D5BA6",
            "SKIAREA": "#DCDCD8",
            "SKISLOPEAREA": "#B8BABC",
            "RAILWAY": "#5A4E48",
            "RUNWAY": "#8C96A0",
            "CITYWALL": "#7E7A74",
            "PLAZA": "#C9C0B2",
            "BEACH": "#E9DDBF",
            "GOLF": "#8FBF9A",
            "SPORTS": "#C86A52",
            "BUILDINGS": "#8C9EB4",
            "ROADS": "#485563",
            "TRAIL": "#E87532",
            "YELLOW": "#F2C75C",
        },
    ),
    # New styles go at the end: built-ins are stored by position (see
    # color_style_items), so inserting one earlier would shift saved files.
    "AUTUMN": (
        _("Autumn"),
        _tip(
            "A warm fall palette of rust-orange forests, golden meadows, and deep blue water, with light buildings."
        ),
        {
            "BASE": "#BA9660",
            "WATER": "#346078",
            "FOREST": "#A84E28",
            "MOUNTAIN": "#8C7864",
            "CITY": "#968068",
            "GREENSPACE": "#C4963C",
            "FARMLAND": "#CEAA64",
            "GLACIER": "#ECE8DE",
            "SKISLOPE": "#3C6E96",
            "SKINOVICE": "#5A8A3C",
            "SKIINTERMEDIATE": "#B23A2A",
            "SKIADVANCED": "#2A2420",
            "SKIFREERIDE": "#D9822B",
            "SKILIFT": "#8A7F74",
            "SKINORDIC": "#78466E",
            "SKIAREA": "#DADAD6",
            "SKISLOPEAREA": "#B8B6B2",
            "RAILWAY": "#5A3C2C",
            "RUNWAY": "#968C80",
            "CITYWALL": "#6E5A48",
            "PLAZA": "#DCD0B8",
            "BEACH": "#E2C896",
            "GOLF": "#969646",
            "SPORTS": "#8C3228",
            "BUILDINGS": "#E6DCC8",
            "ROADS": "#463A32",
            "TRAIL": "#BE1432",
            "YELLOW": "#FAD246",
        },
    ),
    "NIGHT": (
        _("Night City"),
        _tip(
            "A city at night: dark slate ground, deep blue water, warm-lit buildings, and glowing amber roads."
        ),
        {
            "BASE": "#262A34",
            "WATER": "#1E4678",
            "FOREST": "#284638",
            "MOUNTAIN": "#464854",
            "CITY": "#383C48",
            "GREENSPACE": "#325A46",
            "FARMLAND": "#3C423A",
            "GLACIER": "#C8D2E2",
            "SKISLOPE": "#3264B4",
            "SKINOVICE": "#3CB464",
            "SKIINTERMEDIATE": "#DC3C3C",
            "SKIADVANCED": "#0A0A0C",
            "SKIFREERIDE": "#F0961E",
            "SKILIFT": "#9696A0",
            "SKINORDIC": "#825AB4",
            "SKIAREA": "#B8B8B6",
            "SKISLOPEAREA": "#787C86",
            "RAILWAY": "#6E645A",
            "RUNWAY": "#5A5E68",
            "CITYWALL": "#7A7468",
            "PLAZA": "#5E5A5C",
            "BEACH": "#786E5A",
            "GOLF": "#3C6446",
            "SPORTS": "#6E3C3C",
            "BUILDINGS": "#E2D6AA",
            "ROADS": "#F0B43C",
            "TRAIL": "#FF465A",
            "YELLOW": "#78DCFF",
        },
    ),
    "ARCHITECT": (
        _("Architect"),
        _tip(
            "An architectural model look: white buildings on soft grey ground, grey roads, softly tinted water, and one red trail accent."
        ),
        {
            "BASE": "#CCCAC4",
            "WATER": "#96B6CE",
            "FOREST": "#A2AE9E",
            "MOUNTAIN": "#BAB6AE",
            "CITY": "#BEBCB6",
            "GREENSPACE": "#B4C0AE",
            "FARMLAND": "#D4D2C8",
            "GLACIER": "#ECF0F4",
            "SKISLOPE": "#AABED2",
            "SKINOVICE": "#A6C8A6",
            "SKIINTERMEDIATE": "#D2A6A6",
            "SKIADVANCED": "#3C3C3C",
            "SKIFREERIDE": "#E0C29A",
            "SKILIFT": "#A0A09C",
            "SKINORDIC": "#A09AAE",
            "SKIAREA": "#E0DFDB",
            "SKISLOPEAREA": "#D2DAE2",
            "RAILWAY": "#747472",
            "RUNWAY": "#AAAAA6",
            "CITYWALL": "#8E8C86",
            "PLAZA": "#E2DDD2",
            "BEACH": "#DCD6C4",
            "GOLF": "#ACC4AA",
            "SPORTS": "#BAAAA4",
            "BUILDINGS": "#FAFAF8",
            "ROADS": "#8A8A88",
            "TRAIL": "#C83C32",
            "YELLOW": "#5A5A5A",
        },
    ),
}

# The first built-in doubles as the default: it is the first enum item (so the
# initial selection) and the source of default_colors().
DEFAULT_STYLE = next(iter(BUILT_IN_STYLES))

_STYLE_ITEMS_CACHE = []

# Blender stores a callback EnumProperty as the integer from the item tuple, not the
# identifier. User styles therefore need a value that depends only on the style's
# name; a positional index shifts whenever another style is saved or deleted, and
# a saved .blend then reopens on the wrong style. Built-ins keep their small
# indices; user styles hash into a range that cannot overlap them.
_USER_STYLE_VALUE_BASE = 1 << 16
_USER_STYLE_VALUE_SPAN = 1 << 24

# Redraws call list_user_styles/style_is_modified, so avoid file reads there. The
# listing is keyed on the style folder's mtime and each parsed style on its own
# file's (mtime, size); both are a single stat() to validate.
_user_styles_cache = {"signature": None, "names": []}
_user_style_colors_cache = {}


def hex_to_srgb(value):
    if not isinstance(value, str) or not re.fullmatch(r"#?[0-9A-Fa-f]{6}", value):
        raise ValueError(_rpt("Invalid color: {value!r}").format(value=value))
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))


def srgb_to_hex(rgb):
    return "#{:02X}{:02X}{:02X}".format(*rgb[:3])


def color_to_srgb(color):
    return tuple(round(max(0.0, min(1.0, channel)) * 255.0) for channel in color[:3])


def srgb_to_color(rgb):
    return tuple(channel / 255.0 for channel in rgb[:3])


def default_colors():
    return normalize_colors(BUILT_IN_STYLES[DEFAULT_STYLE][2])


def normalize_colors(colors):
    normalized = {
        role: hex_to_srgb(value)
        for role, value in {
            **BUILT_IN_STYLES[DEFAULT_STYLE][2],
            **CUSTOM_DEFAULT_COLORS,
        }.items()
    }
    if not isinstance(colors, dict):
        return normalized
    for role in ROLE_NAMES:
        if role in colors:
            normalized[role] = hex_to_srgb(colors[role])
    return normalized


def palette_colors(colors):
    """*colors* without the Custom slot roles (see CUSTOM_ROLES)."""
    return {role: rgb for role, rgb in colors.items() if role not in CUSTOM_ROLES}


def scene_colors(tp3d=None):
    if tp3d is None:
        scene = getattr(bpy.context, "scene", None)
        tp3d = getattr(scene, "tp3d", None)
    colors = default_colors()
    if tp3d is None:
        return colors
    for role, attr in ROLE_ATTRS.items():
        value = getattr(tp3d, attr, None)
        if value is not None:
            colors[role] = color_to_srgb(value)
    return colors


def set_scene_colors(tp3d, colors):
    for role in ROLE_NAMES:
        if role in colors:
            setattr(tp3d, ROLE_ATTRS[role], srgb_to_color(colors[role]))


def _safe_style_name(name):
    name = " ".join(str(name).split())
    if not name or len(name) > 64 or re.search(r'[<>:"/\\|?*]', name):
        raise ValueError(_('Use 1-64 characters without < > : " / \\ | ? *.'))
    if name.rstrip(" .") != name or name.upper() in {"CON", "PRN", "AUX", "NUL"}:
        raise ValueError(_("Use a regular file-safe style name."))
    return name


def _style_path(name):
    return os.path.join(const.color_style_dir, _safe_style_name(name) + ".json")


def list_user_styles():
    try:
        signature = (const.color_style_dir, os.stat(const.color_style_dir).st_mtime_ns)
    except OSError:
        _user_styles_cache.update(signature=None, names=[])
        return []
    if _user_styles_cache["signature"] == signature:
        return list(_user_styles_cache["names"])
    styles = []
    for filename in sorted(os.listdir(const.color_style_dir), key=str.lower):
        name, ext = os.path.splitext(filename)
        if ext.lower() != ".json":
            continue
        try:
            styles.append(_safe_style_name(name))
        except ValueError:
            continue
    _user_styles_cache.update(signature=signature, names=styles)
    return list(styles)


def _user_style_enum_values(names):
    """Map each user style name to a stable enum value (see _USER_STYLE_VALUE_BASE)."""
    values = {}
    used = set()
    for name in names:
        value = (
            _USER_STYLE_VALUE_BASE
            + zlib.crc32(name.casefold().encode("utf-8")) % _USER_STYLE_VALUE_SPAN
        )
        while value in used:  # astronomically rare; stays deterministic for a given set
            value += 1
        used.add(value)
        values[name] = value
    return values


def load_user_style(name):
    path = _style_path(name)
    stat = os.stat(path)  # raises OSError when missing, like open() would
    signature = (stat.st_mtime_ns, stat.st_size)
    cached = _user_style_colors_cache.get(path)
    if cached is not None and cached[0] == signature:
        return dict(cached[1])
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("version") != STYLE_VERSION:
        raise ValueError(_rpt("Unsupported color style version"))
    # Styles saved before Custom slots left the palette still list them.
    colors = palette_colors(normalize_colors(data.get("colors")))
    _user_style_colors_cache[path] = (signature, colors)
    return dict(colors)


def _user_style_name(name):
    """*name* cleaned up for a saved style; ValueError if it can't be one."""
    name = _safe_style_name(name)
    if name.upper() in BUILT_IN_STYLES or name.lower() in {
        label.lower() for label, _description, _colors in BUILT_IN_STYLES.values()
    }:
        raise ValueError(_("Built-in style names are reserved."))
    return name


def _forget_user_style_listing():
    # The listing is keyed on the folder's mtime, which Windows may not have
    # bumped yet right after a write -- a style saved a moment ago would then
    # be missing from the enum, and selecting it fails.
    _user_styles_cache["signature"] = None


def save_user_style(name, colors):
    name = _user_style_name(name)
    os.makedirs(const.color_style_dir, exist_ok=True)
    data = {
        "version": STYLE_VERSION,
        "name": name,
        "colors": role_hex_map(palette_colors(normalize_colors(role_hex_map(colors)))),
    }
    path = _style_path(name)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.replace(temp_path, path)
    _forget_user_style_listing()
    return USER_STYLE_PREFIX + name


def delete_user_style(identifier):
    if not identifier.startswith(USER_STYLE_PREFIX):
        raise ValueError(_("Only saved styles can be deleted."))
    path = _style_path(identifier[len(USER_STYLE_PREFIX) :])
    os.remove(path)
    _user_style_colors_cache.pop(path, None)
    _forget_user_style_listing()


def rename_user_style(identifier, new_name):
    """Rename the saved style *identifier* ("USER:<name>") to *new_name*,
    keeping its colors. Returns the new identifier. ValueError for a bad or
    taken name, OSError if the style is gone."""
    if not identifier.startswith(USER_STYLE_PREFIX):
        raise ValueError(_("Only saved styles can be renamed."))
    old_name = identifier[len(USER_STYLE_PREFIX) :]
    new_name = _user_style_name(new_name)
    colors = load_user_style(old_name)
    old_path, new_path = _style_path(old_name), _style_path(new_name)
    # A change of case only is the same file on Windows: write it anew
    # under the new spelling (os.replace would keep the old one).
    same_file = os.path.normcase(os.path.abspath(old_path)) == os.path.normcase(os.path.abspath(new_path))
    if same_file:
        if old_name == new_name:
            return identifier
        delete_user_style(identifier)
        return save_user_style(new_name, colors)
    if os.path.exists(new_path):
        raise ValueError(_rpt("A palette called {name} already exists.").format(name=new_name))
    new_identifier = save_user_style(new_name, colors)
    delete_user_style(identifier)
    return new_identifier


def style_colors(identifier):
    """A palette's colors: every role but the Custom slots, which
    set_scene_colors therefore leaves as they are."""
    if identifier in BUILT_IN_STYLES:
        return palette_colors(normalize_colors(BUILT_IN_STYLES[identifier][2]))
    if identifier.startswith(USER_STYLE_PREFIX):
        return load_user_style(identifier[len(USER_STYLE_PREFIX) :])
    raise ValueError(
        _rpt("Unknown color style: {identifier}").format(identifier=identifier)
    )  # noqa: UP032


def color_style_items(_self, _context):
    # Labels and descriptions are already translated at definition time in
    # BUILT_IN_STYLES (via _() and _tip()), so do not re-wrap them here.
    items = [
        (key, label, description, index)
        for index, (key, (label, description, _colors)) in enumerate(
            BUILT_IN_STYLES.items()
        )
    ]
    names = list_user_styles()
    for name, value in _user_style_enum_values(names).items():
        items.append((USER_STYLE_PREFIX + name, name, _("Saved color style"), value))
    _STYLE_ITEMS_CACHE[:] = items
    return _STYLE_ITEMS_CACHE


def style_is_modified(tp3d):
    try:
        return palette_colors(scene_colors(tp3d)) != style_colors(tp3d.color_style)
    except (OSError, ValueError, json.JSONDecodeError):
        return True


def material_role_colors():
    colors = default_colors()
    for role in ROLE_NAMES:
        material = bpy.data.materials.get(role)
        if material is not None:
            colors[role] = material_to_srgb(material, colors[role])
    return colors


def material_role(material):
    """Color role a TrailPrint3D element material stands for, or None.

    The shared materials are named after their role ("BASE", "WATER", ...);
    per-map copies made by recolor_object_materials carry MATERIAL_ROLE_PROP.
    """
    if material is None:
        return None
    role = material.get(MATERIAL_ROLE_PROP)
    if role in ROLE_NAMES:
        return role
    return material.name if material.name in ROLE_NAMES else None


def recolor_object_materials(objects, colors):
    """Recolor only *objects*' element materials to *colors*.

    The shared role materials stay untouched (every other map and every
    by-name lookup keeps using them); each one used by *objects* is swapped
    for a tagged copy, shared between the objects of this call. A copy that
    no object outside *objects* uses is recolored in place instead of copied
    again. Returns the number of material slots recolored.
    """
    objects = set(objects)
    users = {}
    for obj in bpy.data.objects:
        for slot in obj.material_slots:
            if slot.material is not None:
                users.setdefault(slot.material.name, set()).add(obj)

    copies = {}
    changed = 0
    for obj in objects:
        for slot in obj.material_slots:
            material = slot.material
            role = material_role(material)
            if role is None:
                continue
            if (
                material.get(MATERIAL_ROLE_PROP)
                and users.get(material.name, set()) <= objects
            ):
                target = material
            else:
                target = copies.get(material.name)
                if target is None:
                    target = material.copy()
                    target[MATERIAL_ROLE_PROP] = role
                    copies[material.name] = target
                slot.material = target
            set_material_srgb(target, colors[role])
            changed += 1
        paint_picture.recolor(obj, colors)
    return changed


def detach_role_material_users(colors):
    """Keep already generated maps' colors before the shared role materials
    take on *colors* (primitives.setupColors, at the start of a generation).

    Every object still using a shared role material whose color is about to
    change moves onto a tagged copy that keeps the old color -- one copy per
    material, shared by all its current users -- so switching palettes only
    affects maps generated from then on. Returns the number of copies made.
    """
    copied = 0
    for role, rgb in colors.items():
        material = bpy.data.materials.get(role)
        if material is None or material.get(MATERIAL_ROLE_PROP):
            continue
        if srgb_to_hex(material_to_srgb(material, rgb)) == srgb_to_hex(rgb):
            continue
        slots = [
            slot
            for obj in bpy.data.objects
            for slot in obj.material_slots
            if slot.material == material
        ]
        if not slots:
            continue
        frozen = material.copy()
        frozen[MATERIAL_ROLE_PROP] = role
        for slot in slots:
            slot.material = frozen
        copied += 1
    return copied


def role_hex_map(colors):
    return {role: srgb_to_hex(rgb) for role, rgb in colors.items()}


def write_mesh_color_roles(mesh, colors=None):
    mesh[COLOR_ROLES_PROP] = json.dumps(
        role_hex_map(colors or scene_colors()), sort_keys=True
    )


def read_mesh_color_roles(mesh, fallback):
    raw = mesh.get(COLOR_ROLES_PROP)
    if not raw:
        return dict(fallback)
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise TypeError(_rpt("Color roles must be an object"))
        # Roles missing from an older snapshot take the caller's fallback (the
        # current material color), not DEFAULT, which would recolor the wrong pixels.
        roles = dict(fallback)
        for role in ROLE_NAMES:
            if role in parsed:
                roles[role] = hex_to_srgb(parsed[role])
        return roles
    except (TypeError, ValueError, json.JSONDecodeError):
        print(
            _rpt(
                "[TP3D colors] Invalid {COLOR_ROLES_PROP} on {mesh_name}; using current materials"
            ).format(COLOR_ROLES_PROP=COLOR_ROLES_PROP, mesh_name=mesh.name)
        )
        return dict(fallback)
