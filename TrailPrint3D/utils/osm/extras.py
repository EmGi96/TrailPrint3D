"""OSM "Extras" -- the less-used map elements grouped under one composite
category (the picker's single "Extras" chip, the N-panel's "Extras" box).

Every extra is an ordinary coloring kind: fetched in the same combined
Overpass request as forest/water/..., built by terrain.coloring_main and
colored by its own material / color role (named after the kind). The only
difference to the classic area kinds is that some of them are LINES: open
ways become fixed-width ribbons (Line Width, printed mm) instead of the
water-stream width, and a closed line way only counts as an area when it is
explicitly tagged area=yes.

This table is the single source of truth -- props.py, ui_state.py,
elements.py, fetch_group.py/fetch_solo.py, prefetch.py and panels.py all
loop over it, so adding another extra means adding one row here (plus its
color role in color_styles.py and its props flag).

No bpy import: fetch_group / fetch_solo call into this from worker threads.
"""

import re
from dataclasses import dataclass
from typing import Callable

from ..min_area import min_area, shared_or
from . import custom_osm as _custom

# The composite's N-panel master checkbox (same idea as show_water/show_roads).
MASTER_FLAG = "show_extras"
# Element-status chip / fetch-progress key shared by every extra kind.
CHIP_KEY = "extras"

_LIFT_TYPES = {
    "cable_car",
    "gondola",
    "mixed_lift",
    "chair_lift",
    "drag_lift",
    "t-bar",
    "j-bar",
    "platter",
    "rope_tow",
    "magic_carpet",
}
_RAILWAY_TYPES = {"rail", "narrow_gauge", "light_rail", "funicular", "monorail"}
_RAILWAY_SKIP_SERVICE = {"yard", "siding", "spur", "crossover"}
_RAILWAY_SKIP_TUNNEL = {"yes", "building_passage", "culvert"}
_SPORTS_TYPES = {"pitch", "track", "stadium"}
_CITYWALL_BARRIERS = {"wall", "city_wall", "retaining_wall"}
_CITYWALL_HISTORIC = {"citywalls", "wall"}

# Runways without a width=* tag -- a typical airliner runway is 45 m.
_DEFAULT_RUNWAY_WIDTH_M = 45.0
# Walls without a plausible width=* tag. A wider one is a typo or a value in
# centimetres: no wall is thicker than _MAX_WALL_WIDTH_M.
_CITY_WALL_WIDTH_M = 2.0
_WALL_WIDTH_M = 0.5
_MAX_WALL_WIDTH_M = 15.0

# "Color by Difficulty" (a Ski Slopes & Lifts option): downhill pistes of
# these piste:difficulty values become their own kinds, each in its own
# color (European scheme: green / red / black / orange); SKISLOPE keeps the
# easy (blue) and untagged ones. Off, SKISLOPE takes every piste.
DIFFICULTY_FLAG = "el_xSkiDifficulty"
# A slope mapped as an area (SLOPE_AREA_KIND) is not colored by difficulty: it
# would hide the slope line on it.
_DIFFICULTY_GROUPS = {
    "SKINOVICE": ("novice",),
    "SKIINTERMEDIATE": ("intermediate",),
    "SKIADVANCED": ("advanced", "expert"),
    "SKIFREERIDE": ("freeride", "extreme"),
}
DIFFICULTY_KINDS = tuple(_DIFFICULTY_GROUPS)
_SPLIT_DIFFICULTIES = tuple(v for values in _DIFFICULTY_GROUPS.values() for v in values)


SLOPE_AREA_KIND = "SKISLOPEAREA"
_SLOPE_TYPES = {"downhill", "nordic"}
_WALK_TYPES = {"pedestrian", "footway"}


def _is_slope_area(tags, element):
    """A slope drawn as an area instead of a line: a multipolygon, or a
    closed way tagged area=yes."""
    if tags.get("piste:type") not in _SLOPE_TYPES:
        return False
    if element.get("type") == "relation":
        return tags.get("type") == "multipolygon"
    nodes = element.get("nodes") or ()
    return tags.get("area") == "yes" and len(nodes) > 3 and nodes[0] == nodes[-1]


def _is_slope_line(tags, element, piste_type):
    return (
        tags.get("piste:type") == piste_type
        and element.get("type") != "relation"
        and not _is_slope_area(tags, element)
    )


def slope_edges(elements):
    """Ids of the ways that only outline a slope area: members of a slope
    multipolygon tagged like it. They are no slopes of their own."""
    relations = [
        e for e in elements
        if e.get("type") == "relation" and _is_slope_area(e.get("tags") or {}, e)
    ]
    if not relations:
        return frozenset()
    ways = {e["id"]: e.get("tags") or {} for e in elements if e.get("type") == "way"}
    return frozenset(
        m["ref"]
        for relation in relations
        for m in relation.get("members", ())
        if m.get("type") == "way"
        and ways.get(m["ref"], {}).get("piste:type") == relation["tags"]["piste:type"]
    )


def split_response(kind, elements):
    """The elements of a single-kind Overpass answer that belong to *kind*:
    the slope kinds also ask for slope areas, to know their edges."""
    if kind not in SLOPE_LINE_KINDS:
        return elements
    edges = slope_edges(elements)
    return [
        e for e in elements
        if e.get("type") == "node"
        or (e.get("type") == "way" and e["id"] not in edges and classify(e, (kind,)))
    ]


def is_pedestrian_area(tags):
    """A way or relation that outlines a square or paved area instead of
    being a street's line."""
    return (
        tags.get("highway") in _WALK_TYPES
        and (tags.get("area") == "yes" or tags.get("type") == "multipolygon")
    ) or tags.get("area:highway") in _WALK_TYPES


def _is_square(tags, element):
    if not is_pedestrian_area(tags):
        return False
    if element.get("type") == "relation" and tags.get("type") != "multipolygon":
        return False
    # Subway passages and station halls are not on the ground.
    if tags.get("tunnel") in {"yes", "building_passage"} or tags.get("indoor") == "yes":
        return False
    try:
        return float(tags.get("layer") or 0) >= 0
    except ValueError:
        return True


def _downhill_filters(difficulty=""):
    """Downhill piste filters, narrowed by a piste:difficulty condition. The
    slope areas are asked for too: their outlines are left out of the lines
    (slope_edges)."""
    return (
        f'way["piste:type"="downhill"]{difficulty}',
        f'relation["piste:type"="downhill"]{difficulty}["type"="multipolygon"]',
    )


def _difficulty_regex(values):
    return '"^(' + "|".join(values) + ')$"'


# Whether Color by Difficulty is on, as last read from the scene. Written on
# the main thread by _sync_difficulty (every kind_active check of a downhill
# kind), read by the Overpass worker threads -- like _custom_defs below.
_by_difficulty = False


def slope_kind(tags):
    """The kind a downhill piste is colored as with Color by Difficulty."""
    difficulty = tags.get("piste:difficulty")
    return next((k for k, values in _DIFFICULTY_GROUPS.items() if difficulty in values), "SKISLOPE")


def _skislope_match(tags, element):
    if not _is_slope_line(tags, element, "downhill"):
        return False
    return not _by_difficulty or tags.get("piste:difficulty") not in _SPLIT_DIFFICULTIES


@dataclass(frozen=True)
class ExtraKind:
    kind: str  # OSM kind / material / color role, e.g. "SKISLOPE"
    flag: str  # sub-flag on the scene property group
    label: str  # progress / log label
    line: bool  # open ways -> Line Width ribbons; closed ways need area=yes
    filters: tuple  # Overpass QL filter statements (no trailing ';')
    match: Callable  # (tags, element) -> bool
    # Composite whose master checkbox gates this kind: the Extras group, or
    # Roads for railways (a Roads sub-category with its own color + width).
    master: str = "show_extras"
    width_attr: str = "el_xLineWidth"  # Line Width (mm) setting for its ribbons
    height_attr: str = "el_xLineHeight"  # Line Height (mm) of its strips
    requires: str = ""  # a second flag the kind also needs (Color by Difficulty)
    custom_slot: int = -1  # >= 0: a user-defined slot (filters/match/line live in _custom_defs)


EXTRA_KINDS = (
    ExtraKind(
        "SKIAREA",
        "el_xSkiAreaActive",
        "Ski Area",
        False,
        ('way["landuse"="winter_sports"]', 'relation["landuse"="winter_sports"]'),
        lambda t, e: t.get("landuse") == "winter_sports",
    ),
    # Slopes mapped as areas, in one neutral color so the slope lines on them
    # stay visible. On together with the Ski Areas, no switch of its own.
    ExtraKind(
        SLOPE_AREA_KIND,
        "el_xSkiAreaActive",
        "Slope Areas",
        False,
        (
            'way["piste:type"~"^(downhill|nordic)$"]["area"="yes"]',
            'relation["piste:type"~"^(downhill|nordic)$"]["type"="multipolygon"]',
        ),
        lambda t, e: _is_slope_area(t, e),
    ),
    # Paved areas, never the streets drawn as lines. place=square alone
    # doesn't count: it is often a green one.
    ExtraKind(
        "PLAZA",
        "el_xPlazaActive",
        "Squares",
        False,
        (
            'way["highway"~"^(pedestrian|footway)$"]["area"="yes"]',
            'relation["highway"~"^(pedestrian|footway)$"]["type"="multipolygon"]',
            'way["area:highway"~"^(pedestrian|footway)$"]',
            'relation["area:highway"~"^(pedestrian|footway)$"]["type"="multipolygon"]',
        ),
        _is_square,
    ),
    ExtraKind(
        "BEACH",
        "el_xBeachActive",
        "Beach / Sand",
        False,
        ('way["natural"~"^(beach|sand)$"]', 'relation["natural"~"^(beach|sand)$"]'),
        lambda t, e: t.get("natural") in {"beach", "sand"},
    ),
    ExtraKind(
        "GOLF",
        "el_xGolfActive",
        "Golf Course",
        False,
        ('way["leisure"="golf_course"]', 'relation["leisure"="golf_course"]'),
        lambda t, e: t.get("leisure") == "golf_course",
    ),
    ExtraKind(
        "SPORTS",
        "el_xSportsActive",
        "Sports Pitches",
        False,
        (
            'way["leisure"~"^(pitch|track|stadium)$"]',
            'relation["leisure"~"^(pitch|track|stadium)$"]',
        ),
        lambda t, e: t.get("leisure") in _SPORTS_TYPES,
    ),
    ExtraKind(
        "RUNWAY",
        "el_xRunwayActive",
        "Runways",
        True,
        ('way["aeroway"="runway"]',),
        lambda t, e: t.get("aeroway") == "runway",
    ),
    ExtraKind(
        "CITYWALL",
        "el_xCityWallActive",
        "City Walls",
        True,
        (
            'way["barrier"~"^(wall|city_wall|retaining_wall)$"]',
            'way["historic"~"^(citywalls|wall)$"]',
        ),
        lambda t, e: (
            t.get("barrier") in _CITYWALL_BARRIERS or t.get("historic") in _CITYWALL_HISTORIC
        ),
    ),
    ExtraKind(
        "RAILWAY",
        "el_sRailwayActive",
        "Railways",
        True,
        (
            'way["railway"~"^(rail|narrow_gauge|light_rail|funicular|monorail)$"]'
            '["tunnel"!~"^(yes|building_passage|culvert)$"]'
            '["service"!~"^(yard|siding|spur|crossover)$"]',
        ),
        lambda t, e: (
            t.get("railway") in _RAILWAY_TYPES
            and t.get("tunnel") not in _RAILWAY_SKIP_TUNNEL
            and t.get("service") not in _RAILWAY_SKIP_SERVICE
        ),
        master="show_roads",
        width_attr="",  # as wide and high as the roads (line_width / line_height)
        height_attr="el_sHeight",
    ),
    # The ski kinds share one sub-flag ("Ski Slopes & Lifts") but are
    # separate kinds so each gets its own color. SKISLOPE's filters narrow
    # to easy + untagged pistes with Color by Difficulty on (overpass_filters).
    ExtraKind(
        "SKISLOPE",
        "el_xSkiActive",
        "Ski Slopes",
        True,
        _downhill_filters(),
        _skislope_match,
    ),
    *(
        ExtraKind(
            kind,
            "el_xSkiActive",
            label,
            True,
            _downhill_filters(f'["piste:difficulty"~{_difficulty_regex(values)}]'),
            (
                lambda t, e, _v=values: _is_slope_line(t, e, "downhill")
                and t.get("piste:difficulty") in _v
            ),
            requires=DIFFICULTY_FLAG,
        )
        for (kind, values), label in zip(
            _DIFFICULTY_GROUPS.items(),
            (
                "Novice Slopes",
                "Intermediate Slopes",
                "Advanced / Expert Slopes",
                "Freeride / Extreme Slopes",
            ),
        )
    ),
    ExtraKind(
        "SKINORDIC",
        "el_xSkiActive",
        "Cross-Country Trails",
        True,
        (
            'way["piste:type"="nordic"]',
            'relation["piste:type"="nordic"]["type"="multipolygon"]',
        ),
        lambda t, e: _is_slope_line(t, e, "nordic"),
    ),
    ExtraKind(
        "SKILIFT",
        "el_xSkiActive",
        "Ski Lifts",
        True,
        (
            'way["aerialway"~"^(cable_car|gondola|mixed_lift|chair_lift|drag_lift'
            '|t-bar|j-bar|platter|rope_tow|magic_carpet)$"]',
        ),
        lambda t, e: t.get("aerialway") in _LIFT_TYPES,
    ),
    # The user's own tag rules ("Custom" sub-flag), one kind per slot. Their
    # filters, matcher and Line/Area type are only known at runtime -- see
    # _custom_defs / _sync_custom below.
    *(
        ExtraKind(
            kind,
            "el_xCustomActive",
            f"Custom {i + 1}",
            False,
            (),
            lambda t, e: False,
            custom_slot=i,
        )
        for i, kind in enumerate(_custom.KINDS)
    ),
)

EXTRAS_BY_KIND = {x.kind: x for x in EXTRA_KINDS}
EXTRA_KIND_NAMES = frozenset(EXTRAS_BY_KIND)
EXTRA_KEYS = frozenset(k.lower() for k in EXTRAS_BY_KIND)
LINE_KINDS = frozenset(x.kind for x in EXTRA_KINDS if x.line)  # built-in lines only
SLOPE_LINE_KINDS = frozenset(("SKISLOPE", "SKINORDIC", *DIFFICULTY_KINDS))
CUSTOM_KINDS = frozenset(_custom.KINDS)
# The Extras composite's distinct sub-flags in display order (the three ski
# kinds share one); mirrors COMPOSITE_ELEMENTS.extras in settings_modal.js.
# Railways are not among them -- they sit in the Roads composite instead
# (ui_state._road_subflags, RAILWAY_ROAD_ID).
SUB_FLAGS = (
    "el_xSkiActive",
    "el_xSkiAreaActive",
    "el_xBeachActive",
    "el_xGolfActive",
    "el_xRunwayActive",
    "el_xSportsActive",
    "el_xCityWallActive",
    "el_xCustomActive",
    "el_xPlazaActive",  # last: remembered values are kept by position
)
assert set(SUB_FLAGS) == {x.flag for x in EXTRA_KINDS if x.master == MASTER_FLAG}
# Pseudo road-tier id of the railway checkbox inside the Roads composite.
RAILWAY_ROAD_ID = "railway"
RAILWAY_FLAG = EXTRAS_BY_KIND["RAILWAY"].flag
# Sub-flags ticked when the composite is switched on with nothing ticked: none,
# the user picks what they want.
BOOTSTRAP_FLAGS = ()


@dataclass(frozen=True)
class CustomDef:
    """One enabled, valid custom slot, as last read from the scene."""

    name: str
    geometry: str  # "LINE" or "AREA"
    rules: tuple
    width: float
    area: float
    signature: str


# kind -> CustomDef for every custom slot currently in use. Written on the
# main thread by _sync_custom (every kind_active check of a custom kind --
# generation, prefetch and progress planning all go through it before any
# worker starts), read by the Overpass worker threads. Replaced, never
# mutated, so a worker always sees a consistent dict.
_custom_defs: dict = {}


def custom_slot(tp3d, index):
    """The scene's custom slot *index*, or None if it isn't in use."""
    slots = getattr(tp3d, "custom_osm", None)
    if slots is None or index >= min(len(slots), getattr(tp3d, "custom_osm_count", 0)):
        return None
    return slots[index]


def _sync_custom(tp3d, kind):
    global _custom_defs
    extra = EXTRAS_BY_KIND[kind]
    slot = custom_slot(tp3d, extra.custom_slot)
    definition = None
    if slot is not None and slot.enabled:
        parsed = _custom.parse_rules(slot.tags)
        if parsed.ok:
            definition = CustomDef(
                name=slot.name.strip() or extra.label,
                geometry=slot.geometry,
                rules=parsed.rules,
                width=slot.width,
                area=slot.area,
                signature=_custom.signature(parsed.rules, slot.geometry),
            )
    if _custom_defs.get(kind) != definition:
        defs = dict(_custom_defs)
        if definition is None:
            defs.pop(kind, None)
        else:
            defs[kind] = definition
        _custom_defs = defs
    return definition is not None


def _sync_difficulty(tp3d):
    global _by_difficulty
    _by_difficulty = bool(getattr(tp3d, DIFFICULTY_FLAG, False))
    return _by_difficulty


def kind_active(tp3d, kind):
    """Its composite's master checkbox + the kind's own sub-flag (map size
    not checked). A custom slot must also be in use, enabled and have valid
    tags; a difficulty kind needs Color by Difficulty on."""
    extra = EXTRAS_BY_KIND[kind]
    on = bool(getattr(tp3d, extra.master, False) and getattr(tp3d, extra.flag, False))
    if kind == "SKISLOPE" or extra.requires == DIFFICULTY_FLAG:
        by_difficulty = _sync_difficulty(tp3d)
        if extra.requires:
            on = on and by_difficulty
    if extra.custom_slot >= 0:
        return _sync_custom(tp3d, kind) and on
    return on


def custom_def(kind):
    return _custom_defs.get(kind)


def is_line_kind(kind):
    """Built-in line extras, and custom slots set to Line."""
    if kind in LINE_KINDS:
        return True
    definition = _custom_defs.get(kind)
    return definition is not None and definition.geometry == "LINE"


def area_threshold(tp3d, kind):
    """Area threshold (mm2) of an extra kind: 0 for lines."""
    if is_line_kind(kind) or kind == SLOPE_AREA_KIND:
        return 0.0  # slope areas are long and narrow, small ones count too
    definition = _custom_defs.get(kind)
    if definition is not None:
        return shared_or(tp3d, definition.area)
    return min_area(tp3d, "el_xArea")


def cache_signature(kind):
    """Extra cache-key part for a custom slot's current rules, and for
    SKISLOPE narrowed by Color by Difficulty ('' otherwise)."""
    if kind == "SKISLOPE":
        return "bydifficulty" if _by_difficulty else ""
    definition = _custom_defs.get(kind)
    return definition.signature if definition is not None else ""


def display_label(kind):
    """A custom slot's own name, else the kind's label."""
    definition = _custom_defs.get(kind)
    if definition is not None:
        return definition.name
    return EXTRAS_BY_KIND[kind].label


def any_active(tp3d, master=MASTER_FLAG):
    """Any kind of the Extras group (or of *master*'s composite) is on."""
    return any(kind_active(tp3d, x.kind) for x in EXTRA_KINDS if x.master == master)


def chip_key(kind):
    """Fetch-progress chip a kind reports to: Roads for railways, else Extras."""
    return "roads" if EXTRAS_BY_KIND[kind].master == "show_roads" else CHIP_KEY


def line_width(tp3d, kind, scale_hor=0.0):
    """The printed width (mm) setting a kind's ribbons use. Railways are as
    wide as the roads, which takes the map's scale."""
    if kind == "RAILWAY":
        from .roads import road_half_width

        return 2.0 * road_half_width(tp3d, scale_hor)[0]
    definition = _custom_defs.get(kind)
    if definition is not None:
        return definition.width
    return getattr(tp3d, EXTRAS_BY_KIND[kind].width_attr)


def railways_widened(tp3d, scale_hor):
    """Whether Widen Thin Roads makes the railways wider than they are."""
    from .roads import road_half_width

    return road_half_width(tp3d, scale_hor or 0.0)[1]


# The Extras card's own "Single Extruder Mode" (like the trail's): its
# LINES -- ski slopes, lifts, runways, city walls, custom lines -- become
# separate pieces seated in a cutout, whatever the map's Element Mode. Its
# areas keep the map's mode; railways sit in the Roads card and keep it too.
SINGLE_EXTRUDER_FLAG = "el_xSingleExtruder"
SINGLE_EXTRUDER_MODE = "SINGLECOLORMODE_REMESH"
# Set on a map whose roads or railways are level with the ground, in a cutout.
FLUSH_ROADS_PROP = "roadsFlush"
# Set on a map that got Extras lines as separate pieces through
# SINGLE_EXTRUDER_FLAG (its own mode being Paint / Multi Extruder).
SEPARATE_LINES_PROP = "extrasSeparateLines"


def single_extruder(tp3d, kind, mode=None):
    """Whether *kind*'s line strip (an extras kind, "<kind>_lines" too) is
    built as a separate piece because of the Extras card's Single Extruder
    Mode -- only in Paint and Multi Extruder Mode: in Single Extruder Mode
    every strip already is. Only asked for line strips: the areas always
    keep the map's mode. *mode*: the map's Element Mode (default: the
    scene's)."""
    if not getattr(tp3d, SINGLE_EXTRUDER_FLAG, False):
        return False
    mode = mode or getattr(tp3d, "elementMode", "")
    if mode not in ("PAINT", "MULTI_EXTRUDER"):
        return False
    kind = str(kind).upper()
    if kind.endswith("_LINES"):
        kind = kind[: -len("_LINES")]
    extra = EXTRAS_BY_KIND.get(kind)
    return extra is not None and extra.master == MASTER_FLAG


def line_mode(tp3d, kind, mode=None):
    """The Element Mode *kind*'s line strip is built in: the map's, or
    Single Extruder for the Extras card's lines while its Single Extruder
    Mode is on."""
    mode = mode or getattr(tp3d, "elementMode", "")
    return SINGLE_EXTRUDER_MODE if single_extruder(tp3d, kind, mode) else mode


def line_height(tp3d, kind):
    """The height (mm) a kind's line strips stand above the terrain --
    their own setting, not the road Height (railways use that). Custom Line
    slots use Line Height."""
    height = float(getattr(tp3d, EXTRAS_BY_KIND[kind].height_attr))
    return max(0.2, height) if kind == "RAILWAY" else height


def coloring_entries(max_size):
    """(result_key, active_flag, max_size, phase_label, fetch_message) rows,
    the same layout as ui_state.coloring_elements()."""
    from ... import constants as const

    return [
        (
            x.kind.lower(),
            (lambda t, _k=x.kind: kind_active(t, _k)),
            min(max_size, const.PLAZA_MAXSIZE) if x.kind == "PLAZA" else max_size,
            x.label,
            f"Fetching {x.label.lower()} data…",
        )
        for x in EXTRA_KINDS
    ]


def overpass_filters(kinds):
    """Filter statements for every extra kind in *kinds*."""
    out = []
    for kind in kinds:
        extra = EXTRAS_BY_KIND.get(kind)
        if extra is None:
            continue
        definition = _custom_defs.get(kind)
        if definition is not None:
            out.extend(_custom.overpass_filters(definition.rules, definition.geometry))
        elif kind == "SKISLOPE" and _by_difficulty:
            # Easy + untagged only. A negated regex also matches ways that
            # have no piste:difficulty tag at all.
            out.extend(
                _downhill_filters(
                    f'["piste:difficulty"!~{_difficulty_regex(_SPLIT_DIFFICULTIES)}]'
                )
            )
        else:
            out.extend(extra.filters)
    return out


def _custom_matches(kind, tags, element):
    definition = _custom_defs.get(kind)
    if definition is None or not _custom.matches(definition.rules, tags):
        return False
    if element.get("type") == "relation":
        return definition.geometry == "AREA" and tags.get("type") == "multipolygon"
    return True


def classify(element, active_kinds, edges=frozenset()):
    """Every extra kind in *active_kinds* that *element* belongs to. *edges*:
    slope_edges() of the whole answer.

    Separate from fetch_group._classify_element (which picks exactly one
    kind): a ski slope is very often the same way as a highway=track, a
    railway can be a bridge over a river -- an extra must not steal the way
    from roads/water, nor be lost to them.
    """
    if element.get("type") == "node":
        return []
    tags = element.get("tags") or {}
    if not tags:
        return []
    out = []
    for kind in active_kinds:
        extra = EXTRAS_BY_KIND.get(kind)
        if extra is None:
            continue
        if extra.custom_slot >= 0:
            if _custom_matches(kind, tags, element):
                out.append(kind)
        elif kind in SLOPE_LINE_KINDS and element.get("type") == "way" and element.get("id") in edges:
            continue
        elif extra.match(tags, element):
            out.append(kind)
    return out


def closed_way_is_area(kind, tags):
    """A closed way of a line kind (a loop piste, a circular railway) is
    still a line unless tagged area=yes; every other kind keeps the usual
    closed-way-is-a-polygon rule."""
    if is_line_kind(kind):
        return (tags or {}).get("area") == "yes"
    return True


def is_line_way(kind, tags, closed):
    """Whether a way of *kind* is drawn as a line (prefetch preview)."""
    if kind not in EXTRAS_BY_KIND:
        return False
    if is_line_kind(kind):
        return not (closed and closed_way_is_area(kind, tags))
    return not closed


def _parse_width_m(value):
    if not value:
        return None
    try:
        width = float(str(value).split()[0].replace(",", "."))
    except (ValueError, IndexError):
        return None
    return width if width > 0 else None


def _wall_width_m(tags):
    """Real width (m) of a wall: its width tag if that is a plausible number
    of metres, else 2 m for a city wall and 0.5 m for any other wall."""
    value = str(tags.get("width") or "")
    if re.fullmatch(r"\s*\d+([.,]\d+)?\s*m?\s*", value):
        width = _parse_width_m(value.replace("m", ""))
        if width and width <= _MAX_WALL_WIDTH_M:
            return width
    if tags.get("barrier") == "city_wall" or tags.get("historic") == "citywalls":
        return _CITY_WALL_WIDTH_M
    return _WALL_WIDTH_M


def ribbon_half_width(kind, tags, scale_hor, line_width_mm, wall_multiplier=1.0):
    """Half width (Blender units = printed mm) of the ribbon an open way of
    *kind* becomes. Runways use their real width (width=*, default 45 m),
    never thinner than Line Width; city walls their real width times
    *wall_multiplier*; everything else is exactly Line Width."""
    if kind == "CITYWALL":
        width = _wall_width_m(tags or {}) / 1000.0 * float(scale_hor)
        # The floor only keeps the shape valid; it is far too thin to print.
        return max(0.02, width * float(wall_multiplier)) / 2.0
    half = max(0.01, float(line_width_mm)) / 2.0
    if kind == "RUNWAY":
        width_m = _parse_width_m((tags or {}).get("width")) or _DEFAULT_RUNWAY_WIDTH_M
        # scale_hor is mm per km (geo.convert_to_blender_coordinates).
        half = max(half, width_m / 1000.0 * float(scale_hor) / 2.0)
    return half
