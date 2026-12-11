"""Remembered tree choices of the Post-processing page's Trees tool.

Trees placed by hand and forest trees switched off are saved as latitude /
longitude when Trees is applied, in one file for every .blend
(constants.tree_memory_path). A map generated later that covers those spots
-- the same map regenerated, at any size, shape or resolution -- starts its
Trees preview with them again (post_process: the map's "treeMemory" info and
the preview's "offAt").

Applying Trees on a map replaces what was remembered inside its area, so a
tree removed before Apply is forgotten too.

MAIN THREAD ONLY (reads object matrices).
"""

import json
import math
import os

from mathutils import Vector

from .. import constants as const
from .geo import mercator_km, unproject_xy

# Oldest dropped first, per list.
MAX_POINTS = 50000


def _empty():
    return {"version": 1, "hand": [], "off": []}


def load():
    try:
        with open(const.tree_memory_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return _empty()
    out = _empty()
    if isinstance(data, dict):
        for key in ("hand", "off"):
            for point in data.get(key) or ():
                try:
                    lat, lon = float(point[0]), float(point[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if math.isfinite(lat) and math.isfinite(lon):
                    out[key].append([lat, lon])
    return out


def _save(data):
    path = const.tree_memory_path
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError as exc:
        print(f"[tree_memory] could not save tree positions: {exc}")


def _frame(map_obj):
    """(local anchor XY, anchor Mercator km, mm per Mercator km, world ->
    local matrix) of *map_obj*, or None without scale/position metadata.

    "latitude"/"longitude" are the geo point at world ("centerx",
    "centery") when the map was built. A map sits with its origin on that
    point, so the anchor is its own origin and it may be moved since; a
    multi-tile tile shares the whole area's point instead, which stays at
    that world spot."""
    try:
        scale = float(map_obj.get("Horizontal Scale") or 0.0)
        lat = float(map_obj["latitude"])
        lon = float(map_obj["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if scale <= 0 or not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    to_local = map_obj.matrix_world.inverted_safe()
    if "MultitileIndex" in map_obj:
        try:
            world = Vector((float(map_obj["centerx"]), float(map_obj["centery"]), 0.0))
        except (KeyError, TypeError, ValueError):
            return None
        anchor = (to_local @ world).xy
    else:
        anchor = Vector((0.0, 0.0))
    return anchor, mercator_km(lat, lon), scale, to_local


def world_to_latlon(map_obj, points):
    """World XY mm on *map_obj* -> [[lat, lon], ...] ([] without a frame)."""
    frame = _frame(map_obj)
    if frame is None:
        return []
    anchor, merc, scale, to_local = frame
    out = []
    for x, y in points:
        local = (to_local @ Vector((float(x), float(y), 0.0))).xy - anchor
        out.append(list(unproject_xy(local.x, local.y, scale, merc)))
    return out


def latlon_to_world(map_obj, latlons):
    """[[lat, lon], ...] -> world XY mm on *map_obj* ([] without a frame)."""
    frame = _frame(map_obj)
    if frame is None:
        return []
    anchor, merc, scale, to_local = frame
    to_world = to_local.inverted_safe()
    out = []
    for lat, lon in latlons:
        mx, my = mercator_km(lat, lon)
        local = Vector(((mx - merc[0]) * scale + anchor.x, (my - merc[1]) * scale + anchor.y, 0.0))
        world = to_world @ local
        out.append([world.x, world.y])
    return out


def _geo_bounds(map_obj):
    """(min lat, min lon, max lat, max lon) of *map_obj*'s mesh, or None."""
    if map_obj.type != "MESH" or not map_obj.data.vertices:
        return None
    mw = map_obj.matrix_world
    xs, ys = [], []
    for v in map_obj.data.vertices:
        w = mw @ v.co
        xs.append(w.x)
        ys.append(w.y)
    corners = world_to_latlon(map_obj, [(min(xs), min(ys)), (max(xs), max(ys))])
    if len(corners) != 2:
        return None
    (lat1, lon1), (lat2, lon2) = corners
    return min(lat1, lat2), min(lon1, lon2), max(lat1, lat2), max(lon1, lon2)


def _inside(bounds, point):
    return bounds[0] <= point[0] <= bounds[2] and bounds[1] <= point[1] <= bounds[3]


def remember(map_obj, hand_points, off_points, replace=True):
    """Save the trees placed by hand / switched off on *map_obj* (world XY
    mm). *replace*: forget what was remembered inside its area first (a
    fresh planting); otherwise only add (more hand trees on a planted map)."""
    bounds = _geo_bounds(map_obj)
    if bounds is None:
        return
    data = load()
    if replace:
        for key in ("hand", "off"):
            data[key] = [p for p in data[key] if not _inside(bounds, p)]
    data["hand"] += world_to_latlon(map_obj, hand_points)
    data["off"] += world_to_latlon(map_obj, off_points)
    for key in ("hand", "off"):
        del data[key][:-MAX_POINTS]
    _save(data)


def recall(map_obj, data=None):
    """{"add": [[x, y], ...], "off": [[x, y], ...]} world XY mm of what is
    remembered inside *map_obj*'s area (empty lists if nothing)."""
    out = {"add": [], "off": []}
    bounds = _geo_bounds(map_obj)
    if bounds is None:
        return out
    data = data if data is not None else load()
    out["add"] = latlon_to_world(map_obj, [p for p in data["hand"] if _inside(bounds, p)])
    out["off"] = latlon_to_world(map_obj, [p for p in data["off"] if _inside(bounds, p)])
    return out
