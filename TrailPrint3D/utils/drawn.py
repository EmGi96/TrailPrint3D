"""Map elements drawn by hand on the Map Generator page (drawing them is
Premium, the page's state and the map files can hold them everywhere): what is
kept of them, and how they get into the map.

Areas and rivers win over every mapped area below them; among each other, the
one drawn later does. They come in through terrain.coloring_main(). Roads and
buildings join the mapped ones (osm/roads.py, osm/buildings.py). All of them
are built whether or not the element itself is turned on, and also when the
map data couldn't be downloaded.

Like the switched-off elements (osm/exclusions.py), they are set for one
generation and cleared after it. The web app has the same rules
(engine/drawn.ts, engine/drawnRegions.ts): files open in both programs."""

import math
import re

AREA_KINDS = ("forest", "water", "city", "greenspace", "farmland", "scree", "glacier")
LINE_KINDS = ("river", "road")
LABELS = {
    "forest": "Forest", "water": "Lake", "river": "River", "city": "City", "greenspace": "Greenspace",
    "farmland": "Farmland", "scree": "Rock", "glacier": "Glacier", "building": "Building", "road": "Road",
}
# As in roof:shape of the map data.
ROOFS = (
    "flat", "gabled", "hipped", "half-hipped", "pyramidal", "skillion", "mansard", "gambrel", "round",
    "dome", "onion",
)
DEFAULT_HEIGHT = 10.0  # metres
_MAX_HEIGHT = 1000.0
_MAX_ELEMENTS = 2000
_MAX_POINTS = 20000
_MAX_LATITUDE = 85.06

# Which element of the map a drawn one belongs to (own_modes.OwnElement.name).
_OWN_NAMES = {
    "forest": "Forest", "water": "Water", "river": "Water", "city": "City", "greenspace": "Greenspace",
    "farmland": "Farmland", "scree": "Scree", "glacier": "Glacier", "road": "Roads",
}

_drawn: list = []


def _number(value):
    """*value* as a finite float, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def clean_points(points, least):
    """The usable [lat, lon] of *points*, or None for fewer than *least*."""
    if not isinstance(points, (list, tuple)) or len(points) > _MAX_POINTS:
        return None
    out = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        lat, lon = _number(point[0]), _number(point[1])
        if lat is not None and lon is not None and abs(lat) <= _MAX_LATITUDE and abs(lon) <= 540:
            out.append([lat, lon])
    return out if len(out) >= least else None


def _clean_edit(edit, points):
    """How an element was drawn (premium/assets/draw_geometry.js pack()), for
    editing it again: {"parts": "s3 c20 f90", "handles"?: [[point, lat, lon,
    lat, lon]]}. None if it isn't that."""
    parts = edit.get("parts") if isinstance(edit, dict) else None
    if not isinstance(parts, str) or len(parts) > 9 * len(points) or not re.fullmatch(r"[scf]\d{1,7}(?: [scf]\d{1,7})*", parts):
        return None
    out = {"parts": parts}
    handles = edit.get("handles")
    if isinstance(handles, list):
        handles = [h for h in handles[:len(points)]
                   if isinstance(h, list) and len(h) == 5 and all(_number(v) is not None for v in h)]
        if handles:
            out["handles"] = handles
    return out


def clean_drawn(entries, editable=False):
    """What can be built of a list from the page, a saved map or a map file:
    [{"kind", "pts", "height"?, "roof"?}]. Anything else in it is left out.
    *editable*: with "edit", what the page needs to change them again."""
    if not isinstance(entries, (list, tuple)):
        return []
    out = []
    for entry in entries[:_MAX_ELEMENTS]:
        kind = entry.get("kind") if isinstance(entry, dict) else None
        if not isinstance(kind, str) or kind not in LABELS:
            continue
        points = clean_points(entry.get("pts"), 2 if kind in LINE_KINDS else 3)
        if points is None:
            continue
        element = {"kind": kind, "pts": points}
        if kind == "building":
            height = _number(entry.get("height"))
            element["height"] = min(height, _MAX_HEIGHT) if height and height > 0 else DEFAULT_HEIGHT
            roof = entry.get("roof")
            if roof in ROOFS and roof != "flat":
                element["roof"] = roof
        if editable and len(points) == len(entry["pts"]):
            edit = _clean_edit(entry.get("edit"), points)
            if edit:
                element["edit"] = edit
        out.append(element)
    return out


# ---------------------------------------------------------------------------
# The running generation
# ---------------------------------------------------------------------------


def set_drawn(entries):
    global _drawn
    _drawn = clean_drawn(entries)


def clear_drawn():
    set_drawn(())


def get_drawn():
    return list(_drawn)


def has(kind):
    return any(e["kind"] == kind for e in _drawn)


def on_map(name):
    """Whether something drawn belongs to the element *name* (own_modes.py)."""
    return any(_OWN_NAMES.get(e["kind"]) == name for e in _drawn)


def summary():
    """[[label, how many]] in the order they were drawn first, for the Model info."""
    count = {}
    for element in _drawn:
        label = LABELS[element["kind"]]
        count[label] = count.get(label, 0) + 1
    return [[label, n] for label, n in count.items()]


def _xy(points):
    from .geo import convert_to_blender_coordinates  # deferred to avoid circular import

    return [convert_to_blender_coordinates(lat, lon, 0, 0)[:2] for lat, lon in points]


def _outline(gen):
    """The map's shape in convert_to_blender_coordinates space."""
    from shapely.affinity import translate

    from .geometry2d import map_footprint_polygon

    obj, outline = gen.runtime.mapObject, gen.runtime.mapOutline
    if obj is None:
        return None
    if outline is not None and not outline.is_empty:
        return translate(outline, xoff=obj.location.x, yoff=obj.location.y)
    return map_footprint_polygon(obj)


def _shape(element, half_width):
    """A drawn element seen from above, in world mm, or None."""
    from . import geometry2d as g2d

    xy = _xy(element["pts"])
    if element["kind"] in LINE_KINDS:
        return g2d.line_to_ribbon(xy, half_width)
    return g2d.validate(g2d.xy_ring_to_polygon(xy))


def plan(gen, tp3d):
    """Work out what the drawn areas and rivers cover on this map:
    gen.runtime.drawnRegions {KIND: polygon}, none over another, and the rivers'
    middle lines in gen.runtime.drawnRivers. Warns about what isn't on the map."""
    from .. import progress
    from . import geometry2d as g2d
    from .geo import near_lon  # deferred to avoid circular import

    regions = {}
    gen.runtime.drawnRegions = regions
    gen.runtime.drawnRivers = []
    if not _drawn:
        return
    if gen.runtime.tbMinLon is not None and gen.runtime.tbMaxLon is not None:
        # A map across the 180 degree line runs on past it.
        centre = (gen.runtime.tbMinLon + gen.runtime.tbMaxLon) / 2
        for element in _drawn:
            element["pts"] = [[lat, near_lon(lon, centre)] for lat, lon in element["pts"]]
    outline = _outline(gen)
    # As wide as the mapped rivers (terrain.coloring_main).
    half_width = (gen.runtime.sScaleHor or 1) * 0.02 * tp3d.col_wStreamWidth
    outside = []
    for element in _drawn:
        kind = element["kind"]
        shape = _shape(element, half_width)
        if shape is not None and not shape.is_empty and outline is not None:
            shape = g2d.validate(shape.intersection(outline))
        # Only the surface: a shape may touch the edge in a line or a point.
        shape = g2d.union(list(g2d.iter_polygons(shape))) if shape is not None else None
        if shape is None or shape.is_empty:
            outside.append(LABELS[kind])
            continue
        if kind in ("road", "building"):
            continue
        if kind == "river":
            gen.runtime.drawnRivers.append(_xy(element["pts"]))
        key = "WATER" if kind == "river" else kind.upper()
        for other in [k for k in regions if k != key]:
            regions[other] = g2d.subtract(regions[other], shape)
        regions[key] = g2d.union([regions[key], shape]) if regions.get(key) is not None else shape
    for key in [k for k, region in regions.items() if region is None or region.is_empty]:
        del regions[key]
    if outside:
        from bpy.app.translations import pgettext_rpt as _rpt

        names = ", ".join(_rpt(label) for label in dict.fromkeys(outside))
        text = (
            _rpt("A drawn element lies outside the map: {names}") if len(outside) == 1
            else _rpt("{count} drawn elements lie outside the map: {names}")
        )
        progress.WarningsOverlay.add_warning(text.format(count=len(outside), names=names), "warn")


def over_mapped(gen, kind, geom):
    """The region *geom* of the element *kind* (or None) with what is drawn:
    its own drawn areas added, those of the others cut out."""
    from . import geometry2d as g2d

    regions = gen.runtime.drawnRegions
    if not regions:
        return geom
    others = g2d.union([region for key, region in regions.items() if key != kind])
    if geom is not None and not geom.is_empty and others is not None:
        geom = g2d.validate(g2d.subtract(geom, others))
    own = regions.get(kind)
    if own is not None:
        geom = own if geom is None or geom.is_empty else g2d.validate(g2d.union([geom, own]))
    return geom


def beside_ocean(gen, polygons):
    """The ocean's *polygons* without what the drawn areas cover."""
    from . import geometry2d as g2d

    if not gen.runtime.drawnRegions:
        return polygons
    left = g2d.subtract(g2d.union(list(polygons)), g2d.union(list(gen.runtime.drawnRegions.values())))
    return list(g2d.iter_polygons(g2d.validate(left), min_area=1.0)) if left is not None else []


def road_lines():
    """The drawn roads as polylines in world mm."""
    return [_xy(e["pts"]) for e in _drawn if e["kind"] == "road"]


def _roof_height(element):
    """A dome is as high as it looks right for the building's narrow side, at
    most 60 % of its height. The other roofs: as on mapped houses."""
    roof = element.get("roof")
    if roof not in ("dome", "onion"):
        return None
    lats, lons = [p[0] for p in element["pts"]], [p[1] for p in element["pts"]]
    side = min(max(lats) - min(lats), (max(lons) - min(lons)) * math.cos(math.radians(lats[0]))) * 111320
    return round(min(0.6 * element["height"], side * (0.5 if roof == "dome" else 0.9)), 2)


def building_data():
    """The drawn buildings as the map data would have them (an Overpass
    answer), or None without any. Their ids are negative."""
    elements, ids = [], iter(range(-1, -10**9, -1))
    for building in _drawn:
        if building["kind"] != "building":
            continue
        nodes = []
        for lat, lon in building["pts"]:
            nodes.append(next(ids))
            elements.append({"type": "node", "id": nodes[-1], "lat": lat, "lon": lon})
        tags = {"building": "yes", "height": str(building["height"]), "roof:shape": building.get("roof", "flat")}
        roof_height = _roof_height(building)
        if roof_height is not None:
            tags["roof:height"] = str(roof_height)
        elements.append({"type": "way", "id": next(ids), "nodes": [*nodes, nodes[0]], "tags": tags})
    return {"elements": elements} if elements else None


def building_outlines():
    """The drawn buildings seen from above, prepared for replaced()."""
    from shapely import prepare

    outlines = [_shape(e, 0) for e in _drawn if e["kind"] == "building"]
    outlines = [outline for outline in outlines if outline is not None and not outline.is_empty]
    for outline in outlines:
        prepare(outline)
    return outlines


def replaced(footprint, outlines):
    """Whether the mapped building *footprint* stands in a drawn one, which
    takes its place."""
    if not outlines:
        return False
    middle = footprint.centroid
    return any(outline.contains(middle) for outline in outlines)

