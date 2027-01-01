"""The map's elements as Paint would color them, seen from above: one small
picture for the Post-processing page's Compare, drawn while a map with Single
Extruder pieces is generated. Everything is in it as it is mapped: also what is
under the Smallest area, before Minimum part width and before the pieces are
planned and cut. Roads and lines that stand on the map are left out, they look
the same in Paint.

It is kept on the map object as the image data of a PNG with a palette. The
pixels say which color role is there, so new colors only change the palette."""

import base64
import json
import struct
import zlib

import numpy as np

from .. import constants as const
from . import own_modes

# On the map object. The underscore keeps it out of the Generation Data.
PICTURE_PROP = "_PaintPicture"
# Pixels along the map's longer side: about 0.05 mm each on a 100 mm map.
PICTURE_SIZE = 2048

_ROLE_OF_KIND = {"SCREE": "MOUNTAIN", "OCEAN": "WATER"}
_AREAS = [kind for kind in const._RASTER_ORDER if kind not in ("ROADS", "TRAIL")]
_LINES = [f"{kind}_LINES" for kind in _AREAS if kind != "RAILWAY"]
# From the bottom up, whatever order they are drawn in: the areas, the lines,
# the roads and the railways, which win over them.
_LAYERS = ["BASE", *_AREAS, *_LINES, "ROADS", "RAILWAY_LINES", "TRAIL", "YELLOW"]
_LAYER_INDEX = {name: i for i, name in enumerate(_LAYERS)}


def _layer_role(name):
    kind = name.removesuffix("_LINES")
    return _ROLE_OF_KIND.get(kind, kind)


def coverage(geom, bounds, width, height):
    """(height, width) bool array, north up: the pixels whose middle lies in
    the polygon(s) *geom*. *bounds*: west, south, east, north of the picture."""
    import shapely

    from .geometry2d import iter_polygons

    covered = np.zeros((height, width), dtype=bool)
    polygons = list(iter_polygons(geom))
    if not polygons:
        return covered
    x0, y0, x1, y1 = bounds
    coords, ring = shapely.get_coordinates(shapely.get_rings(polygons, return_index=False), return_index=True)
    px = (coords[:, 0] - x0) * width / (x1 - x0)
    py = (y1 - coords[:, 1]) * height / (y1 - y0)
    edge = np.flatnonzero(ring[1:] == ring[:-1])
    ax, ay, bx, by = px[edge], py[edge], px[edge + 1], py[edge + 1]
    # The pixel rows whose middle each edge crosses.
    first = np.clip(np.ceil(np.minimum(ay, by) - 0.5), 0, height).astype(np.int64)
    last = np.clip(np.ceil(np.maximum(ay, by) - 0.5), 0, height).astype(np.int64)
    count = last - first
    crossing = count > 0
    if not crossing.any():
        return covered
    ax, ay, bx, by, first, count = (a[crossing] for a in (ax, ay, bx, by, first, count))
    of = np.repeat(np.arange(len(count)), count)
    row = first[of] + np.arange(len(of)) - np.repeat(np.cumsum(count) - count, count)
    x = ax[of] + (row + 0.5 - ay[of]) * ((bx - ax) / (by - ay))[of]
    # Along a row, every second crossing leaves the polygons again.
    order = np.lexsort((x, row))
    column = np.clip(np.ceil(x[order] - 0.5), 0, width).astype(np.int64)
    at = row[order] * (width + 1) + column
    cells = height * (width + 1)
    steps = np.bincount(at[::2], minlength=cells) - np.bincount(at[1::2], minlength=cells)
    return np.cumsum(steps.reshape(height, width + 1), axis=1)[:, :width] > 0


class PaintCanvas:
    """The picture while its map is generated. Everything is drawn in world mm."""

    def __init__(self, outline, origin, size=PICTURE_SIZE):
        self.bounds = outline.bounds
        self.origin = origin
        w, h = self.bounds[2] - self.bounds[0], self.bounds[3] - self.bounds[1]
        self.width = max(1, round(size * w / max(w, h)))
        self.height = max(1, round(size * h / max(w, h)))
        self.pixels = np.zeros((self.height, self.width), dtype=np.uint8)
        self._on_map = coverage(outline, self.bounds, self.width, self.height)
        self.has_separate = False  # a Single Extruder element, road or line is in it
        self.has_landcover = False

    def _draw(self, covered, layer, separate):
        covered = covered & self._on_map
        if not covered.any():
            return
        self.has_separate = self.has_separate or separate
        self.pixels[covered] = np.maximum(self.pixels[covered], _LAYER_INDEX[layer])

    def draw(self, layer, geom, separate):
        """Draw the polygon(s) *geom*. *layer*: an area's kind, "<kind>_LINES",
        "ROADS". *separate*: it is built as Single Extruder pieces."""
        if geom is not None and not geom.is_empty:
            self._draw(coverage(geom, self.bounds, self.width, self.height), layer, separate)

    def draw_trail(self, role, geom):
        """Draw a trail over everything, also over the ones before it."""
        self.pixels[coverage(geom, self.bounds, self.width, self.height) & self._on_map] = _LAYER_INDEX[role]

    def draw_landcover(self, class_grid, geo_bounds, tp3d):
        """Draw ESA WorldCover's classes. *geo_bounds*: the grid's south, west,
        north, east; its first row is the southern one."""
        from .geo import convert_to_blender_coordinates
        from .satellite import _LANDCOVER_KINDS, _kind_grid, active_landcover_kinds

        south, west, north, east = geo_bounds
        rows, cols = class_grid.shape
        edges_x = [convert_to_blender_coordinates(south, lon, 0, 0)[0] for lon in np.linspace(west, east, cols + 1)]
        edges_y = [convert_to_blender_coordinates(lat, west, 0, 0)[1] for lat in np.linspace(south, north, rows + 1)]
        x0, y0, x1, y1 = self.bounds
        x = x0 + (np.arange(self.width) + 0.5) / self.width * (x1 - x0)
        y = y1 - (np.arange(self.height) + 0.5) / self.height * (y1 - y0)
        col = np.clip(np.searchsorted(edges_x, x) - 1, 0, cols - 1)
        row = np.clip(np.searchsorted(edges_y, y) - 1, 0, rows - 1)
        kinds = _kind_grid(class_grid)[np.ix_(row, col)]
        for kind in active_landcover_kinds(tp3d):
            separate = own_modes.element_mode(tp3d, kind) == own_modes.SINGLE
            self._draw(kinds == _LANDCOVER_KINDS.index(kind), kind.upper(), separate)
        self.has_landcover = True

    def draw_by_hand(self, regions, tp3d):
        """Draw what is drawn by hand ({KIND: polygon}) over the classes."""
        for kind, region in regions.items():
            self.pixels[coverage(region, self.bounds, self.width, self.height) & self._on_map] = _LAYER_INDEX[kind]
            self.has_separate = self.has_separate or own_modes.element_mode(tp3d, kind) == own_modes.SINGLE

    def store(self, map_obj, colors):
        """Put the picture on *map_obj*. *colors*: {role: (r, g, b)}."""
        from .color_styles import srgb_to_hex

        used = np.unique(self.pixels)
        roles = ["BASE"]
        lut = np.zeros(256, dtype=np.uint8)
        for layer in used:
            role = _layer_role(_LAYERS[layer])
            if role not in roles:
                roles.append(role)
            lut[layer] = roles.index(role)
        x, y = self.origin
        west, south, east, north = self.bounds
        _write(map_obj, {
            "size": [self.width, self.height],
            "bounds": [west - x, south - y, east - x, north - y],  # from the map's origin
            "roles": roles,
            "colors": [srgb_to_hex(colors[role]) for role in roles],
        }, lut[self.pixels])


# ---------------------------------------------------------------------------
# During a generation
# ---------------------------------------------------------------------------


def begin(gen, tp3d):
    """The canvas for this map (gen.runtime.paintPicture), or None: only the
    Map Generator's whole maps, and only where something can be separate."""
    from shapely.affinity import translate

    runtime = gen.runtime
    if PICTURE_PROP in runtime.mapObject:
        del runtime.mapObject[PICTURE_PROP]
    if not runtime.keepEdge or not own_modes.any_single_extruder(tp3d):
        return None
    x, y = runtime.mapObject.location[:2]
    # A rotated shape is cut out of the finished map later on.
    outline = runtime.keepEdge if runtime.keepEdge is not True else None
    if outline is None:
        if runtime.mapOutline is None or runtime.mapOutline.is_empty:
            return None
        outline = translate(runtime.mapOutline, xoff=x, yoff=y)
    canvas = PaintCanvas(outline, (x, y))
    if runtime.landcoverMapped:
        canvas.draw_landcover(runtime.landcoverMapped["classes"], runtime.landcoverMapped["bounds"], tp3d)
        runtime.landcoverMapped = {}
        canvas.draw_by_hand(runtime.drawnRegions, tp3d)
    return canvas


def finish(gen, tp3d):
    """Add the separate trail and keep the picture on the map, if anything on
    the map is a separate piece. Before the trail's curves become pieces."""
    from .color_styles import scene_colors

    canvas, gen.runtime.paintPicture = gen.runtime.paintPicture, None
    if canvas is None or not canvas.has_separate:
        return
    if gen.settings.singleColorMode:
        # Where trails cross, the first one keeps its ground.
        for role, ribbon in reversed(_trail_ribbons(gen)):
            canvas.draw_trail(role, ribbon)
    canvas.store(gen.runtime.mapObject, scene_colors(tp3d))


def _trail_ribbons(gen):
    """[(role, footprint)] of the trails, as single_color_mode_curve makes them."""
    from .geometry2d import polylines_to_ribbon
    from .io_gpx import TRAIL_INDEX_KEY, trail_material_name
    from .mesh_ops import _smooth_polyline_2d

    ribbons = []
    for i, curve in enumerate(gen.runtime.curveObjs or []):
        if curve.type != "CURVE":
            continue
        lines = []
        for spline in curve.data.splines:
            points = spline.points if len(spline.points) > 0 else spline.bezier_points
            if len(points) > 1:
                line = [tuple((curve.matrix_world @ p.co.xyz)[:2]) for p in points]
                lines.append(_smooth_polyline_2d(line, passes=3))
        ribbon = polylines_to_ribbon(lines, gen.settings.pathThickness / 2, quad_segs=4) if lines else None
        if ribbon is not None and not ribbon.is_empty:
            ribbons.append((trail_material_name(curve.get(TRAIL_INDEX_KEY, i)), ribbon))
    return ribbons


# ---------------------------------------------------------------------------
# On the finished map
# ---------------------------------------------------------------------------


def _write(map_obj, picture, pixels):
    """*pixels*: (height, width) uint8 indexes into picture["roles"]."""
    rows = np.zeros((pixels.shape[0], pixels.shape[1] + 1), dtype=np.uint8)  # each row after its filter type, 0
    rows[:, 1:] = pixels
    picture["data"] = base64.b64encode(zlib.compress(rows.tobytes(), 6)).decode("ascii")
    map_obj[PICTURE_PROP] = json.dumps(picture, separators=(",", ":"))


def read(map_obj):
    """The picture kept on *map_obj*, or None."""
    try:
        picture = json.loads(map_obj.get(PICTURE_PROP) or "null")
    except (TypeError, ValueError):
        return None
    return picture if isinstance(picture, dict) and picture.get("data") else None


def pixels_of(picture):
    """(height, width) indexes into picture["roles"], north up."""
    width, height = picture["size"]
    rows = np.frombuffer(zlib.decompress(base64.b64decode(picture["data"])), dtype=np.uint8)
    return rows.reshape(height, width + 1)[:, 1:].copy()


def add_painted_trail(map_obj, ribbon, role, rgb):
    """A trail was painted on the finished map: *ribbon* in world mm."""
    from .color_styles import srgb_to_hex

    picture = read(map_obj)
    if picture is None:
        return
    x, y = map_obj.matrix_world.translation[:2]
    west, south, east, north = picture["bounds"]
    covered = coverage(ribbon, (west + x, south + y, east + x, north + y), *picture["size"])
    if not covered.any():
        return
    if role not in picture["roles"]:
        picture["roles"].append(role)
        picture["colors"].append(srgb_to_hex(rgb))
    pixels = pixels_of(picture)
    pixels[covered] = picture["roles"].index(role)
    _write(map_obj, picture, pixels)


def recolor(map_obj, colors):
    """The map gets new *colors* ({role: (r, g, b)})."""
    from .color_styles import srgb_to_hex

    picture = read(map_obj)
    if picture is None:
        return
    picture["colors"] = [
        srgb_to_hex(colors[role]) if role in colors else old
        for role, old in zip(picture["roles"], picture["colors"])
    ]
    map_obj[PICTURE_PROP] = json.dumps(picture, separators=(",", ":"))


def world_bounds(map_obj, picture):
    """West, south, east, north of the picture in the scene, or None for a map
    that was turned in Blender."""
    matrix = map_obj.matrix_world
    if any(abs(matrix[i][j]) > 1e-5 for i in range(3) for j in range(3) if i != j) or min(matrix[0][0], matrix[1][1]) <= 0:
        return None
    west, south, east, north = picture["bounds"]
    x, y = matrix.translation[:2]
    return [west * matrix[0][0] + x, south * matrix[1][1] + y, east * matrix[0][0] + x, north * matrix[1][1] + y]


def png(picture, colors):
    """The PNG with these *colors* ("#RRGGBB", one per role)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", *picture["size"], 8, 3, 0, 0, 0)  # 8 bits, palette
    palette = b"".join(bytes.fromhex(color[1:7]) for color in colors)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"PLTE", palette)
            + chunk(b"IDAT", base64.b64decode(picture["data"])) + chunk(b"IEND", b""))
