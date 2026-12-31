"""Real trees: the single trees and tree rows mapped in OpenStreetMap, kept on
the map object for the Trees tool in Post-processing, which plants them where
they stand (post_process.osm_trees_on)."""

import json
import math
import re

from ... import constants as const

KIND = "TREES"
FILTERS = ('node["natural"="tree"]', 'way["natural"="tree_row"]')

# On the map object: {"trees": [[x, y, crown m, height m, leaf], ...],
# "rows": [[leaf, [[x, y], ...]], ...]} in the map's own mm. 0 = not mapped;
# leaf 1 broadleaved, 2 needleleaved.
TREES_DATA_PROP = "OsmTrees"
# Why it has none: one of the keys of post_process._OSM_TREES_STATUS.
TREES_STATUS_PROP = "OsmTreesStatus"
_LEAF = {"broadleaved": 1, "needleleaved": 2}


def is_tree(element):
    return element.get("type") == "node" and (element.get("tags") or {}).get("natural") == "tree"


def is_tree_row(element):
    return element.get("type") == "way" and (element.get("tags") or {}).get("natural") == "tree_row"


def fetch_status(tp3d, map_km):
    """None when a generation fetches the trees, else why it doesn't."""
    if tp3d.elementSource != "OSM":
        return "worldcover"
    if not tp3d.el_tActive:
        return "off"
    if map_km > const.TREES_MAXSIZE:
        return "too-big"
    return None


def _meters(text, low, high):
    """'12', '12.5 m', '40 ft' in meters, 0 for anything else."""
    match = re.match(r"\s*(\d+(?:[.,]\d+)?)\s*(m|ft|')?\s*$", str(text or ""))
    if not match:
        return 0.0
    value = float(match.group(1).replace(",", "."))
    if match.group(2) in ("ft", "'"):
        value *= 0.3048
    return round(value, 1) if low <= value <= high else 0.0


def collect(tiles, to_xy, inside):
    """(trees, rows) of the fetched *tiles* ({bbox: (data, cached)}).
    *to_xy*: (lat, lon) to the map's mm; *inside*: whether a point is on it.
    Rows keep all their points: only their trees are clipped to the map."""
    trees, rows, seen = [], [], set()
    for data, _cached in tiles.values():
        nodes = {}
        for element in data.get("elements", ()):
            if element.get("type") == "node" and "lat" in element:
                nodes[element["id"]] = (element["lat"], element["lon"])
        for element in data.get("elements", ()):
            key = (element.get("type"), element.get("id"))
            tags = element.get("tags") or {}
            leaf = _LEAF.get(tags.get("leaf_type"), 0)
            if key in seen:
                continue
            if is_tree(element):
                x, y = to_xy(element["lat"], element["lon"])
                if inside(x, y):
                    seen.add(key)
                    trees.append([
                        round(x, 3), round(y, 3),
                        _meters(tags.get("diameter_crown"), 1, 40),
                        _meters(tags.get("height"), 1, 100), leaf,
                    ])
            elif is_tree_row(element):
                points = [to_xy(*nodes[n]) for n in element.get("nodes", ()) if n in nodes]
                if len(points) > 1:
                    seen.add(key)
                    rows.append([leaf, [[round(x, 3), round(y, 3)] for x, y in points]])
    return trees, rows


def store(map_obj, tp3d, map_km, prefetched, outline):
    """Put the fetched trees on *map_obj* (*outline*: its own 2D outline)."""
    from shapely import contains_xy, prepare
    from shapely.geometry import LineString

    from ..geo import convert_to_blender_coordinates

    for key in (TREES_DATA_PROP, TREES_STATUS_PROP):
        if key in map_obj:
            del map_obj[key]
    status = fetch_status(tp3d, map_km)
    if status is None and not prefetched.get(KIND):
        status = "failed"
    if status is not None:
        map_obj[TREES_STATUS_PROP] = status
        return
    location = map_obj.matrix_world.translation

    def to_xy(lat, lon):
        x, y, _z = convert_to_blender_coordinates(lat, lon, 0, 0)
        return x - location.x, y - location.y

    if outline is not None:
        prepare(outline)
    trees, rows = collect(
        prefetched[KIND], to_xy, lambda x, y: outline is None or bool(contains_xy(outline, x, y))
    )
    found = bool(trees or rows)
    if outline is not None:
        rows = [row for row in rows if LineString(row[1]).intersects(outline)]
    if trees or rows:
        map_obj[TREES_DATA_PROP] = json.dumps({"trees": trees, "rows": rows}, separators=(",", ":"))
    else:
        map_obj[TREES_STATUS_PROP] = "outside" if found else "none"


def read(map_obj):
    """(trees, rows) stored on *map_obj*, or ([], [])."""
    try:
        data = json.loads(map_obj.get(TREES_DATA_PROP) or "{}")
        return data.get("trees") or [], data.get("rows") or []
    except (TypeError, ValueError, AttributeError):
        return [], []


def crown_width(crown, height, leaf, default):
    """The crown width (m) of a mapped tree; *default* when nothing is mapped."""
    if not crown and height:
        crown = height * (0.4 if leaf == 2 else 0.6)
    return min(30.0, max(2.0, crown)) if crown else default


def row_points(points, step):
    """[(row tree index, x, y)] every *step* along a row, half a step in."""
    result = []
    travelled, wanted = 0.0, step / 2.0
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        length = math.hypot(bx - ax, by - ay)
        while length > 0 and wanted <= travelled + length:
            t = (wanted - travelled) / length
            result.append((len(result), ax + (bx - ax) * t, ay + (by - ay) * t))
            wanted += step
        travelled += length
    return result


def to_piece(piece, source_location, outline):
    """A puzzle piece got a copy of the whole map's properties: keep the trees
    within *outline* (the piece's own), in the piece's coordinates."""
    from shapely import contains_xy
    from shapely.geometry import LineString

    trees, rows = read(piece)
    if not (trees or rows):
        return
    dx = source_location.x - piece.location.x
    dy = source_location.y - piece.location.y
    trees = [[round(t[0] + dx, 3), round(t[1] + dy, 3), *t[2:]] for t in trees]
    trees = [t for t in trees if contains_xy(outline, t[0], t[1])]
    rows = [[leaf, [[round(x + dx, 3), round(y + dy, 3)] for x, y in points]] for leaf, points in rows]
    rows = [row for row in rows if LineString(row[1]).intersects(outline)]
    if trees or rows:
        piece[TREES_DATA_PROP] = json.dumps({"trees": trees, "rows": rows}, separators=(",", ":"))
    else:
        del piece[TREES_DATA_PROP]
        piece[TREES_STATUS_PROP] = "outside"
