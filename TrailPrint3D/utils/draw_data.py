"""Map data for drawing trails on the generator page (Premium,
premium/assets/draw_mode.js): the paths a line snaps to, and the ground's
height along it. Both come from where the generated map gets them.

No bpy scene access: the page's requests run on the picker server's threads."""

import hashlib
import json
import math
import os
import threading
import time

import numpy as np
import requests

from .. import constants as const

_CACHE_HOURS = 720
# Degrees along a side: the page asks for the surroundings of a few clicks.
_MAX_SIDE = 1.0
_MAX_TILES = 12
_MAX_ZOOM = 13
_MAX_POINTS = 50000

# One request to the map server at a time (it allows two per address).
_paths_turn = threading.Lock()
# So that no tile is read while another request still writes it.
_heights_turn = threading.Lock()


def _box(box):
    """(south, west, north, east) of what the page sent, or None."""
    try:
        south, west, north, east = (float(box[k]) for k in ("minLat", "minLon", "maxLat", "maxLon"))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(map(math.isfinite, (south, west, north, east))):
        return None
    if not (-86 <= south < north <= 86 and west < east and abs(west) <= 540 and abs(east) <= 540):
        return None
    return (south, west, north, east) if max(north - south, east - west) <= _MAX_SIDE else None


def _paths_query(south, west, north, east):
    from .osm.roads import TIER_TAGS

    tags = {tag for tier, tags in TIER_TAGS.items() if tier != "raceway" for tag in tags} | {"steps"}
    return (
        f"[out:json][timeout:25][bbox:{south},{west},{north},{east}];\n"
        f'way["highway"~"^({"|".join(sorted(tags))})$"];\nout body;\n>;\nout skel qt;'
    )


def paths(box, use_cache=True):
    """[{"highway", "pts": [[lat, lon], ...]}] of every path and road in *box*
    ({"minLat", ...}), or None if it couldn't be loaded. Raises ValueError for
    a box that is none, or too large."""
    from .osm.date_line import request_elements
    from .osm.fetch_utils import OVERPASS_URL, _overpass_request

    bbox = _box(box)
    if bbox is None:
        raise ValueError("no such area")
    key = json.dumps({"kind": "DRAW_PATHS", "bbox": [round(v, 6) for v in bbox]})
    cached = os.path.join(const.overpass_cache_dir, hashlib.sha256(key.encode()).hexdigest() + ".json")
    with _paths_turn:
        if use_cache:
            try:
                if time.time() - os.path.getmtime(cached) < _CACHE_HOURS * 3600:
                    with open(cached, encoding="utf-8") as f:
                        return json.load(f)
            except (OSError, ValueError):
                pass
        # Two servers, once each: someone is waiting for the next click.
        data = request_elements(bbox, lambda *part: _overpass_request(
            _paths_query(*part), OVERPASS_URL, timeout=30, max_retries=2))
    if data is None:
        return None
    nodes = {e["id"]: [e["lat"], e["lon"]] for e in data["elements"] if e.get("type") == "node"}
    found = []
    for element in data["elements"]:
        highway = (element.get("tags") or {}).get("highway")
        if element.get("type") == "way" and highway:
            points = [nodes[n] for n in element.get("nodes", []) if n in nodes]
            if len(points) > 1:
                found.append({"highway": highway, "pts": points})
    try:
        os.makedirs(const.overpass_cache_dir, exist_ok=True)
        with open(cached, "w", encoding="utf-8") as f:
            json.dump(found, f)
    except OSError as exc:
        print(f"[TP3D draw] could not keep the paths: {exc}")
    return found


def _webp_rgb(path):
    """A WebP tile's pixels. Blender's own image loading belongs to the main
    thread, its OpenImageIO module doesn't."""
    import OpenImageIO  # type: ignore

    pixels = OpenImageIO.ImageBuf(path).get_pixels(OpenImageIO.UINT8)
    if pixels is None:
        raise ValueError("the tile could not be read")
    return np.asarray(pixels)[:, :, :3]


def _mapterhorn(zoom, x, y):
    from . import elevation

    path = elevation._mapterhorn_tile_path(zoom, x, y)
    if not os.path.exists(path):
        elevation._download_mapterhorn_tile(zoom, x, y)
    return _webp_rgb(path)


def _terrain_tiles(zoom, x, y):
    from . import elevation

    path = elevation._terrarium_tile_path(zoom, x, y)
    if not os.path.exists(path):
        elevation._download_terrarium_tile(zoom, x, y)
    with open(path, "rb") as f:
        return np.array(elevation.parse_png_rgb_data(f.read()), dtype=np.uint8)


def _tile_heights(source, zoom, x, y):
    """The heights of one tile: from a lower zoom where there is none at this
    one (Mapterhorn has the finer ones for some regions only)."""
    for up in range(4):
        try:
            rgb = source(zoom - up, x >> up, y >> up).astype(np.float64)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404 and zoom - up > 0:
                continue
            raise
        heights = rgb[:, :, 0] * 256 + rgb[:, :, 1] + rgb[:, :, 2] / 256 - 32768
        return heights, up
    return None, 0


def heights(points, api="MAPTERHORN"):
    """Metres above sea level at each [lat, lon], None where there is no data.
    Raises ValueError for points that are none."""
    at = np.array(points, dtype=np.float64)
    if at.ndim != 2 or at.shape[1] != 2 or not 0 < len(at) <= _MAX_POINTS or not np.isfinite(at).all():
        raise ValueError("no points")
    lat = np.radians(np.clip(at[:, 0], -85.05, 85.05))
    fx = (at[:, 1] + 180.0) / 360.0
    fy = (1.0 - np.arcsinh(np.tan(lat)) / np.pi) / 2.0
    zoom = _MAX_ZOOM
    while zoom > 2:
        cols, rows = (np.floor(f * 2**zoom) for f in (fx, fy))
        if (np.ptp(cols) + 1) * (np.ptp(rows) + 1) <= _MAX_TILES:
            break
        zoom -= 1
    n = 2**zoom
    cols, rows = np.floor(fx * n).astype(np.int64), np.floor(fy * n).astype(np.int64)
    # A file of one's own or OpenTopography's few daily requests: Mapterhorn instead.
    sources = [_terrain_tiles] if api == "TERRAIN-TILES" else [_mapterhorn, _terrain_tiles]
    out = np.full(len(at), np.nan)
    for col, row in sorted(set(zip(cols.tolist(), rows.tolist()))):
        here = np.flatnonzero((cols == col) & (rows == row))
        for source in sources:
            try:
                with _heights_turn:
                    tile, up = _tile_heights(source, zoom, col % n, row)
            except (requests.RequestException, OSError, ImportError, AssertionError, ValueError) as exc:
                print(f"[TP3D draw] no heights from {source.__name__}: {exc}")
                continue
            if tile is None:
                continue
            size, scale = tile.shape[0], 2 ** (zoom - up)
            # Between the middles of the pixels around it.
            px = np.clip((fx[here] * scale) % 1 * size - 0.5, 0, size - 1)
            py = np.clip((fy[here] * scale) % 1 * size - 0.5, 0, size - 1)
            x0, y0 = px.astype(np.int64), py.astype(np.int64)
            x1, y1 = np.minimum(x0 + 1, size - 1), np.minimum(y0 + 1, size - 1)
            tx, ty = px - x0, py - y0
            out[here] = (
                (tile[y0, x0] * (1 - tx) + tile[y0, x1] * tx) * (1 - ty)
                + (tile[y1, x0] * (1 - tx) + tile[y1, x1] * tx) * ty
            )
            break
    return [round(h, 2) if math.isfinite(h) else None for h in out.tolist()]
