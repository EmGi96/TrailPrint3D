"""A print mode per map element. Every element is built in the Element Mode
all share (tp3d.elementMode) unless it has its own (tp3d.own<Name>Mode, or a
custom slot's mode). An area with its own mode also has its own tolerance or
thickness; roads and other lines share the roads' cut tolerance, since they
keep it from each other too."""

from dataclasses import dataclass

from . import drawn

SHARED = "SHARED"
RAISED = "RAISED"  # roads and other lines: standing on the map
PAINT = "PAINT"
SINGLE = "SINGLECOLORMODE_REMESH"
MULTI = "MULTI_EXTRUDER"

AREA_MODES = (PAINT, SINGLE, MULTI)
LINE_MODES = (RAISED, SINGLE)
CUSTOM_MODES = (SHARED, RAISED, *AREA_MODES)
ROAD_MODES = (RAISED, PAINT, SINGLE)

DEFAULT_GAP = 0.12
DEFAULT_THICKNESS = 1.0
DEFAULT_LINE_WIDTH = 0.6
DEFAULT_LINE_HEIGHT = 0.2

# Set on a map whose elements were built in different ways.
MIXED_PROP = "mixedModes"


@dataclass(frozen=True)
class OwnElement:
    name: str  # in the settings: own<name>Mode, own<name>Gap, own<name>Thick
    label: str  # as the Elements tab names it
    modes: tuple
    kinds: tuple  # the OSM kinds it covers

    @property
    def mode_attr(self):
        return f"own{self.name}Mode"

    @property
    def gap_attr(self):
        return f"own{self.name}Gap"

    @property
    def thickness_attr(self):
        return f"own{self.name}Thick"

    @property
    def is_area(self):
        return self.modes is AREA_MODES


SKI_LINES = (
    "SKISLOPE", "SKINOVICE", "SKIINTERMEDIATE", "SKIADVANCED", "SKIFREERIDE", "SKILIFT", "SKINORDIC",
)
# Areas, but separate only together with their slopes.
SKI_AREAS = ("SKIAREA", "SKISLOPEAREA")

OWN_ELEMENTS = (
    OwnElement("Water", "Water", AREA_MODES, ("WATER", "OCEAN")),
    OwnElement("Forest", "Forest", AREA_MODES, ("FOREST",)),
    OwnElement("Scree", "Scree", AREA_MODES, ("SCREE",)),
    OwnElement("City", "City Boundaries", AREA_MODES, ("CITY",)),
    OwnElement("Greenspace", "Greenspace", AREA_MODES, ("GREENSPACE",)),
    OwnElement("Farmland", "Farmland", AREA_MODES, ("FARMLAND",)),
    OwnElement("Glacier", "Glacier", AREA_MODES, ("GLACIER",)),
    OwnElement("Plaza", "Squares", AREA_MODES, ("PLAZA",)),
    OwnElement("Beach", "Beaches", AREA_MODES, ("BEACH",)),
    OwnElement("Golf", "Golf courses", AREA_MODES, ("GOLF",)),
    OwnElement("Sports", "Sports fields", AREA_MODES, ("SPORTS",)),
    OwnElement("Roads", "Roads", ROAD_MODES, ("ROADS", "RAILWAY")),
    OwnElement("Ski", "Ski", LINE_MODES, SKI_LINES),
    OwnElement("Runway", "Runways", LINE_MODES, ("RUNWAY",)),
    OwnElement("Wall", "City walls", LINE_MODES, ("CITYWALL",)),
)
BY_NAME = {e.name: e for e in OWN_ELEMENTS}
_BY_KIND = {kind: e for e in OWN_ELEMENTS for kind in e.kinds}
AREAS = tuple(e for e in OWN_ELEMENTS if e.is_area)

# Sizes of the elements that used to share el_xLineWidth and el_xLineHeight.
OWN_WIDTHS = ("ownSkiWidth", "ownRunwayWidth")
OWN_HEIGHTS = ("ownSkiHeight", "ownRunwayHeight", "ownWallHeight")

# Every setting of this module, with its default (props.py).
DEFAULTS = {
    **{e.mode_attr: SHARED for e in OWN_ELEMENTS},
    **{e.gap_attr: DEFAULT_GAP for e in AREAS},
    **{e.thickness_attr: DEFAULT_THICKNESS for e in AREAS},
    **dict.fromkeys(OWN_WIDTHS, DEFAULT_LINE_WIDTH),
    **dict.fromkeys(OWN_HEIGHTS, DEFAULT_LINE_HEIGHT),
}
CUSTOM_DEFAULTS = {
    "mode": SHARED, "gap": DEFAULT_GAP, "thick": DEFAULT_THICKNESS, "height": DEFAULT_LINE_HEIGHT,
}


def _kind(kind):
    kind = str(kind).upper()
    return kind[: -len("_LINES")] if kind.endswith("_LINES") else kind


def custom_slot(tp3d, kind):
    """The custom element *kind* ("CUSTOM1", ...) stands for, or None."""
    kind = _kind(kind)
    if not kind.startswith("CUSTOM") or not kind[6:].isdigit():
        return None
    index = int(kind[6:]) - 1
    return tp3d.custom_osm[index] if 0 <= index < len(tp3d.custom_osm) else None


def custom_choice(slot):
    """A custom element's print mode; SHARED for one its type can't have."""
    modes = LINE_MODES if slot.geometry == "LINE" else AREA_MODES
    return slot.mode if slot.mode in modes else SHARED


def own_choice(tp3d, kind):
    """What *kind* is set to: SHARED or one of its modes."""
    kind = _kind(kind)
    slot = custom_slot(tp3d, kind)
    if slot is not None:
        return custom_choice(slot)
    if kind in SKI_AREAS:
        return SINGLE if tp3d.ownSkiMode == SINGLE else SHARED
    element = _BY_KIND.get(kind)
    if element is None:
        return SHARED
    choice = getattr(tp3d, element.mode_attr)
    return choice if choice in element.modes else SHARED


def element_mode(tp3d, kind):
    """The Element Mode the area element *kind* is built in."""
    choice = own_choice(tp3d, kind)
    return tp3d.elementMode if choice in (SHARED, RAISED) else choice


def strip_apart(tp3d, kind):
    """Whether *kind*'s strips (roads, railways, lines) are separate pieces
    in a slot. An Area custom slot's open ways follow its areas."""
    choice = own_choice(tp3d, kind)
    return (tp3d.elementMode if choice == SHARED else choice) == SINGLE


def strip_mode(tp3d, kind):
    """The Element Mode to note on *kind*'s strip: one standing on the map is
    no Single Extruder piece."""
    if strip_apart(tp3d, kind):
        return SINGLE
    return PAINT if tp3d.elementMode == SINGLE else tp3d.elementMode


def has_own_fit(tp3d, kind):
    choice = own_choice(tp3d, kind)
    return choice not in (SHARED, RAISED) and choice != tp3d.elementMode


def gap(tp3d, kind):
    """Tolerance (mm) around *kind* as a Single Extruder piece."""
    own = tp3d.toleranceElements
    if has_own_fit(tp3d, kind):
        slot, element = custom_slot(tp3d, kind), _BY_KIND.get(_kind(kind))
        if slot is not None:
            own = slot.gap
        elif element is not None and element.is_area:
            own = getattr(tp3d, element.gap_attr)
    return max(0.025, float(own))


def thickness(tp3d, kind):
    """Thickness (mm) of *kind* in Multi Extruder Mode."""
    own = tp3d.elementShellThickness
    if has_own_fit(tp3d, kind):
        slot, element = custom_slot(tp3d, kind), _BY_KIND.get(_kind(kind))
        if slot is not None:
            own = slot.thick
        elif element is not None and element.is_area:
            own = getattr(tp3d, element.thickness_attr)
    return max(0.2, float(own))


# ---------------------------------------------------------------------------
# What is on, and what follows from it
# ---------------------------------------------------------------------------

_LANDCOVER_FLAGS = {
    "Water": "col_lcWaterActive", "Forest": "col_lcForestActive", "Scree": "col_lcMountainActive",
    "City": "col_lcCityActive", "Greenspace": "col_lcGreenspaceActive",
    "Farmland": "col_lcFarmlandActive", "Glacier": "col_lcGlacierActive",
}
_OSM_FLAGS = {
    "Water": "show_water", "Forest": "col_fActive", "Scree": "col_scrActive", "City": "col_cActive",
    "Greenspace": "col_grActive", "Farmland": "col_faActive", "Glacier": "col_glActive",
    "Roads": "show_roads",
}
_EXTRA_FLAGS = {
    "Ski": ("el_xSkiActive", "el_xSkiAreaActive"), "Plaza": ("el_xPlazaActive",),
    "Beach": ("el_xBeachActive",), "Golf": ("el_xGolfActive",), "Sports": ("el_xSportsActive",),
    "Runway": ("el_xRunwayActive",), "Wall": ("el_xCityWallActive",),
}


def element_label(tp3d, element):
    return "Mountain" if element.name == "Scree" and tp3d.elementSource == "WORLDCOVER" else element.label


def element_on(tp3d, name):
    """Whether the element *name* (OwnElement.name) is part of the map."""
    if drawn.on_map(name):
        return True
    if tp3d.elementSource == "WORLDCOVER":
        flag = _LANDCOVER_FLAGS.get(name)
        return flag is not None and bool(getattr(tp3d, flag))
    if name in _OSM_FLAGS:
        return bool(getattr(tp3d, _OSM_FLAGS[name]))
    return bool(tp3d.show_extras) and any(getattr(tp3d, f) for f in _EXTRA_FLAGS[name])


def custom_slots_on(tp3d):
    """The custom elements that are on, as [(kind, slot)]."""
    if tp3d.elementSource == "WORLDCOVER" or not (tp3d.show_extras and tp3d.el_xCustomActive):
        return []
    slots = list(tp3d.custom_osm)[: tp3d.custom_osm_count]
    return [(f"CUSTOM{i + 1}", slot) for i, slot in enumerate(slots) if slot.enabled]


def roads_painted(tp3d):
    """Paint Roads: they go into the map's texture."""
    return own_choice(tp3d, "ROADS") == PAINT and bool(tp3d.tex_use_texture)


def _on_with_mode(tp3d):
    """[(name, kind, label, own mode)] of everything that is on and has a
    print mode of its own that differs from the shared one."""
    shared = tp3d.elementMode
    rows = [
        (e.name, e.kinds[0], element_label(tp3d, e), own_choice(tp3d, e.kinds[0]))
        for e in OWN_ELEMENTS if element_on(tp3d, e.name)
    ]
    for kind, slot in custom_slots_on(tp3d):
        rows.append((kind, kind, slot.name or f"Custom {kind[6:]}", custom_choice(slot)))
    out = []
    for name, kind, label, mode in rows:
        if mode == SHARED:
            continue
        if name == "Roads" and mode == PAINT:
            # On a painted map they'd stand on it otherwise.
            if not roads_painted(tp3d):
                continue
        elif mode == shared or (mode == RAISED and shared != SINGLE):
            continue
        out.append((name, kind, label, mode))
    return out


def any_separate_element(tp3d):
    """Element Mode Single Extruder: whether anything that is on is a separate
    piece then -- not when all of it has a print mode of its own that leaves
    it on the map. With nothing on, it counts as yes. (The Elements tab has
    the same rule: elements_tab.js tp3dElForcesTrail.)"""
    kinds = [e.kinds[0] for e in OWN_ELEMENTS if element_on(tp3d, e.name)]
    kinds += [kind for kind, _slot in custom_slots_on(tp3d)]
    own = {kind: mode for _name, kind, _label, mode in _on_with_mode(tp3d)}
    modes = [own.get(kind, SINGLE) for kind in kinds]
    return not modes or SINGLE in modes


def forces_separate_trail(tp3d):
    """Single Extruder Mode elements bring the separate trail with them."""
    return tp3d.elementMode == SINGLE and any_separate_element(tp3d)


def any_single_extruder(tp3d):
    """Whether anything on the map can be a separate piece."""
    return forces_separate_trail(tp3d) or any(row[3] == SINGLE for row in _on_with_mode(tp3d))


def any_single_area(tp3d):
    """Whether any area, or anything ski, can be a separate piece: what
    Minimum part width is for."""
    if tp3d.elementMode == SINGLE:
        return True
    for name, kind, _label, mode in _on_with_mode(tp3d):
        if mode != SINGLE:
            continue
        slot, element = custom_slot(tp3d, kind), _BY_KIND.get(_kind(kind))
        if name == "Ski" or (slot.geometry != "LINE" if slot is not None else element is not None and element.is_area):
            return True
    return False


def any_multi_extruder(tp3d):
    return tp3d.elementMode == MULTI or any(row[3] == MULTI for row in _on_with_mode(tp3d))


def anything_painted(tp3d):
    """Whether the map can have painted elements, so a texture has a use."""
    return (
        tp3d.elementMode == PAINT
        or any(row[3] == PAINT for row in _on_with_mode(tp3d))
    )


_MODE_TEXT = {PAINT: "Paint", SINGLE: "Single Extruder", MULTI: "Multi Extruder", RAISED: "Raised"}


def mixed_text(tp3d):
    """"Paint, except Water (Single Extruder)": the shared print mode and
    what has its own."""
    own = []
    for _name, _kind_name, label, mode in _on_with_mode(tp3d):
        own.append(f"{label} ({_MODE_TEXT[mode]})")
    shared = _MODE_TEXT.get(tp3d.elementMode, "Paint")
    return shared + (f", except {', '.join(own)}" if own else "")


# ---------------------------------------------------------------------------
# On the finished map
# ---------------------------------------------------------------------------


@dataclass
class Built:
    """How the elements that are really on a map were built."""

    areas: dict  # kind -> mode
    strips: dict  # kind -> separate piece?
    painted_roads: bool = False

    @property
    def any_single_area(self):
        return SINGLE in self.areas.values()

    @property
    def any_single(self):
        return self.any_single_area or any(self.strips.values())

    def differs(self, shared):
        """Whether what each piece covers has to be planned together."""
        standing = self.painted_roads or not all(self.strips.values())
        return (
            any(mode != shared for mode in self.areas.values())
            or (standing and (self.any_single_area or shared == SINGLE))
            or (self.painted_roads and shared != PAINT)
        )

    def record(self, shared):
        """(elementMode, mixed) for the map."""
        only_strips = shared != SINGLE and any(self.strips.values())
        if not (self.differs(shared) or only_strips):
            return shared, False
        if self.any_single:
            return SINGLE, True
        return (MULTI if MULTI in self.areas.values() else PAINT), True


def settings_dict(tp3d):
    """Every setting of this module, for a map's metadata."""
    out = {}
    for attr, default in DEFAULTS.items():
        value = getattr(tp3d, attr)
        out[attr] = value if isinstance(default, str) else round(float(value), 4)
    return out


def stamp_map(map_obj, tp3d, built):
    """Note on the finished map how its elements were built."""
    mode, mixed = built.record(tp3d.elementMode)
    map_obj["elementMode"] = mode
    map_obj[MIXED_PROP] = mixed
    map_obj["mixedModesText"] = mixed_text(tp3d) if mixed else ""
    # What Post-processing keeps from the pieces: the widest gap there is.
    gaps = [gap(tp3d, kind) for kind, m in built.areas.items() if m == SINGLE]
    if gaps:
        map_obj["toleranceElements"] = max(gaps)


# ---------------------------------------------------------------------------
# Settings from before elements had their own print mode
# ---------------------------------------------------------------------------


def upgrade(tp3d, slots=True):
    """Fill in the new settings so the map they describe stays the same: the
    old shared line sizes, the Extras' Single Extruder Lines and Roads in
    texture become the elements' own. *slots*: the custom elements, too."""
    shared = tp3d.elementMode
    for element in AREAS:
        setattr(tp3d, element.gap_attr, tp3d.toleranceElements)
        setattr(tp3d, element.thickness_attr, tp3d.elementShellThickness)
    for attr in OWN_WIDTHS:
        setattr(tp3d, attr, tp3d.el_xLineWidth)
    for attr in OWN_HEIGHTS:
        setattr(tp3d, attr, tp3d.el_xLineHeight)
    single = bool(tp3d.el_xSingleExtruder) and shared != SINGLE
    for element in OWN_ELEMENTS:
        mode = SHARED
        if element.modes is LINE_MODES and single:
            mode = SINGLE
        elif element.name == "Roads" and tp3d.tex_include_roads and shared == PAINT:
            mode = PAINT
        setattr(tp3d, element.mode_attr, mode)
    for slot in tp3d.custom_osm if slots else ():
        slot.mode = SINGLE if single and slot.geometry == "LINE" else SHARED
        slot.gap = tp3d.toleranceElements
        slot.thick = tp3d.elementShellThickness
        slot.height = tp3d.el_xLineHeight
    _forget_old(tp3d)


# What upgrade() replaces, and its default.
OLD_SETTINGS = {
    "el_xLineWidth": 0.6, "el_xLineHeight": 0.2, "el_xSingleExtruder": False, "tex_include_roads": False,
}


def _forget_old(tp3d):
    for attr in OLD_SETTINGS:
        tp3d.property_unset(attr)


def upgrade_scene(tp3d):
    """A scene saved before the own print modes. Blender only stores what was
    changed, so a scene with none of the old settings needs nothing but the
    shared tolerance and thickness."""
    if any(tp3d.is_property_set(attr) for attr in DEFAULTS):
        return
    if any(tp3d.is_property_set(attr) for attr in OLD_SETTINGS) or any(
        tp3d.is_property_set(attr) for attr in ("toleranceElements", "elementShellThickness")
    ):
        upgrade(tp3d)
        # Marks the scene as done, also where every value is the default.
        tp3d.ownRoadsMode = tp3d.ownRoadsMode
