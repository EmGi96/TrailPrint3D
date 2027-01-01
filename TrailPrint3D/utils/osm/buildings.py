import math
import time
from collections import Counter

import bmesh  # type: ignore
import bpy  # type: ignore
import numpy as np  # type: ignore
from mathutils import Vector  # type: ignore
from mathutils.bvhtree import BVHTree  # type: ignore

from ... import constants as const
from ... import progress as _progress
from .. import drawn
from .. import geometry2d as g2d
from ..dataclasses import GenerationContext
from ..mesh_ops import recalculateNormals
from ..scene import remove_objects
from .fetch_solo import fetch_osm_data
from .skeleton import clean_rings, straight_skeleton

# Set after each buildings-enabled generation; read by the puzzle flow to clip
# per-building footprints against each jigsaw piece (buildings are otherwise
# a single standalone object never cut along the puzzle's own seams).
_puzzle_buildings_data: tuple | None = None

# create_buildings() result when every request succeeded but no building was
# left in the map area (None means a fetch failed).
BUILDINGS_EMPTY = object()


def _stitch_node_rings(node_lists):
    """Join OSM way node-id lists that share end nodes into closed rings.

    A multipolygon's outer (or inner) ring is often split across several
    member ways, each only a segment of the outline. Returns the closed rings
    (first id == last id); chains that never close are dropped, the same as
    an unclosed building way.
    """
    pending = [list(n) for n in node_lists if len(n) >= 2]
    rings = []
    while pending:
        current = pending.pop(0)
        changed = True
        while current[0] != current[-1] and changed:
            changed = False
            for i, seg in enumerate(pending):
                if current[-1] == seg[0]:
                    current.extend(seg[1:])
                elif current[-1] == seg[-1]:
                    current.extend(reversed(seg[:-1]))
                elif current[0] == seg[-1]:
                    current[:0] = seg[:-1]
                elif current[0] == seg[0]:
                    current[:0] = list(reversed(seg[1:]))
                else:
                    continue
                pending.pop(i)
                changed = True
                break
        if len(current) >= 4 and current[0] == current[-1]:
            rings.append(current)
    return rings


def _uncovered_by_parts(base_poly, part_polys, sliver):
    """The area of a building outline its building:part footprints leave
    uncovered, or None if the parts cover it. Strips are first eroded then
    dilated by *sliver*, so the seams left where parts tile the outline
    exactly (or nearly) vanish instead of becoming hairline walls."""
    rest = g2d.subtract(base_poly, g2d.union(part_polys))
    if rest is None or rest.is_empty:
        return None
    if sliver > 0:
        rest = rest.buffer(-sliver, join_style="mitre").buffer(sliver, join_style="mitre")
    rest = g2d.validate(rest)
    if rest is None or rest.is_empty:
        return None
    return rest


def _fill_missed_cells(grid, z_floor):
    """Fill NaN cells of *grid* in place by growing the hit cells outward one
    ring per pass, each missed cell taking the mean of its already-filled
    4-neighbours. Falls back to z_floor if nothing was hit."""
    missing = np.isnan(grid)
    if not missing.any():
        return
    if missing.all():
        grid[:] = z_floor
        return
    while missing.any():
        vals = np.where(missing, 0.0, grid)
        known = (~missing).astype(np.float64)
        total = np.zeros_like(grid)
        count = np.zeros_like(grid)
        total[1:, :] += vals[:-1, :]
        count[1:, :] += known[:-1, :]
        total[:-1, :] += vals[1:, :]
        count[:-1, :] += known[1:, :]
        total[:, 1:] += vals[:, :-1]
        count[:, 1:] += known[:, :-1]
        total[:, :-1] += vals[:, 1:]
        count[:, :-1] += known[:, 1:]
        grow = missing & (count > 0)
        grid[grow] = total[grow] / count[grow]
        missing &= ~grow


def _build_terrain_height_sampler(
    bvh, x_min, x_max, y_min, y_max, z_cast, z_floor, resolution=160
):
    """Sample terrain height for many (x, y) points fast, via a numpy grid.

    Raycasting a BVHTree is one ray at a time (no batch API), so draping ~200k
    footprint/road vertices one-by-one costs ~30s. Instead this raycasts a
    fixed resolution x resolution grid ONCE (e.g. 160 = 25.6k rays, a few
    seconds, independent of how many buildings/roads there are) and returns a
    vectorized bilinear sampler. Every subsequent height lookup is pure numpy.

    Returns sample(px, py) -> np.ndarray of z, accepting array-likes of equal
    length. Grid cells that miss the terrain (outside a non-rectangular map,
    or exactly on its edge) take the height of the nearest cell that hit, so
    footprints clipped to the map border don't interpolate toward a low
    fallback and sink in. Only a grid with no hits at all falls back to z_floor.

    The grid is a smoothed approximation of the surface (cell spacing ~ map
    width / resolution). For the small, relatively flat maps roads/buildings
    appear on this is visually indistinguishable from per-vertex raycasting;
    raise *resolution* if roads/buildings cut into or float over steep terrain.
    """

    ray_down = Vector((0, 0, -1))
    nx = ny = max(2, int(resolution))
    gxs = np.linspace(x_min, x_max, nx)
    gys = np.linspace(y_min, y_max, ny)
    grid = np.empty((ny, nx), dtype=np.float64)
    for j in range(ny):
        gy = float(gys[j])
        for i in range(nx):
            hit, _, _, _ = bvh.ray_cast(Vector((float(gxs[i]), gy, z_cast)), ray_down)
            grid[j, i] = hit.z if hit is not None else np.nan
    _fill_missed_cells(grid, z_floor)
    dx =(x_max - x_min) / (nx - 1) if nx > 1 else 1.0
    dy = (y_max - y_min) / (ny - 1) if ny > 1 else 1.0

    def sample(px, py):
        px = np.asarray(px, dtype=np.float64)
        py = np.asarray(py, dtype=np.float64)
        fx = np.clip((px - x_min) / dx, 0.0, nx - 1)
        fy = np.clip((py - y_min) / dy, 0.0, ny - 1)
        ix = np.floor(fx).astype(np.intp)
        iy = np.floor(fy).astype(np.intp)
        ix1 = np.minimum(ix + 1, nx - 1)
        iy1 = np.minimum(iy + 1, ny - 1)
        tx = fx - ix
        ty = fy - iy
        z0 = grid[iy, ix] * (1.0 - tx) + grid[iy, ix1] * tx
        z1 = grid[iy1, ix] * (1.0 - tx) + grid[iy1, ix1] * tx
        return z0 * (1.0 - ty) + z1 * ty

    return sample


# ---------------------------------------------------------------------------
# Small shared helpers used by every roof-shape builder below.
# ---------------------------------------------------------------------------


def _poly_rings(poly):
    """Return (ext, holes) as plain coordinate-tuple lists, closing points
    stripped. Returns (None, None) if the exterior is degenerate."""
    ext = list(poly.exterior.coords)
    if len(ext) > 1 and ext[0] == ext[-1]:
        ext = ext[:-1]
    if len(ext) < 3:
        return None, None
    holes = []
    for interior in poly.interiors:
        ring = list(interior.coords)
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring = ring[:-1]
        if len(ring) >= 3:
            holes.append(ring)
    return ext, holes


# Radius (mm) filled in where two rings of a footprint touch: too small to see
# in print, wide enough for the walls to join.
_TOUCH_PATCH_MM = 0.1
# Corners closer together than this (mm) become one.
_FOOTPRINT_GRID_MM = 1e-5


def _clean_footprint(poly):
    """*poly* ready to extrude into a clean solid.

    Cutting footprints can leave the same corner twice, a hair apart, and
    with it spikes without any width: those go. A courtyard that touches the
    outer wall or another courtyard in a single point gets a tiny patch there:
    that outline is valid, but extruded, its four walls share one vertical
    edge (non-manifold). The patch only fills courtyards: the building's outer
    outline stays as it is."""
    import shapely  # deferred: optional at import time, see geometry2d

    corners = shapely.points(np.concatenate(
        [shapely.get_coordinates(ring)[:-1] for ring in (poly.exterior, *poly.interiors)]
    ))
    near = shapely.STRtree(corners).query(corners, predicate="dwithin", distance=_FOOTPRINT_GRID_MM)
    # Only then: snapping a regular outline would spoil its symmetric roof.
    if near.shape[1] > len(corners):
        snapped = shapely.set_precision(poly, _FOOTPRINT_GRID_MM)
        if snapped.geom_type == "Polygon" and not snapped.is_empty:
            poly = g2d.orient(snapped)
    if not poly.interiors:
        return poly
    rings = [poly.exterior, *poly.interiors]
    touching = []
    for i, ring in enumerate(rings):
        corners = shapely.points(shapely.get_coordinates(ring)[:-1])
        for j, other in enumerate(rings):
            if i != j:
                touching.extend(corners[shapely.distance(corners, other) < 1e-4])
    if not touching:
        return poly
    patches = shapely.union_all(shapely.buffer(touching, _TOUCH_PATCH_MM, quad_segs=2))
    inner = patches.intersection(shapely.Polygon(poly.exterior))
    # The grid merges the corners both outlines compute for the same crossing.
    joined = g2d.validate(shapely.union(poly, inner, grid_size=_FOOTPRINT_GRID_MM))
    if joined is None or joined.geom_type != "Polygon":
        return poly
    return g2d.orient(joined)


def _ring_indices(ring_coords, verts2d):
    """Return verts2d indices for each coord in ring_coords, using rounded lookup."""
    vert_map = {(round(x, 8), round(y, 8)): i for i, (x, y) in enumerate(verts2d)}
    return [vert_map[(round(x, 8), round(y, 8))] for x, y in ring_coords]


def _extrude_prism(ext, holes, verts2d, cap_tris, z_bottom, z_top, b_verts, b_faces):
    """Shared plain prism: flat floor cap at z_bottom, flat roof cap at
    z_top, walls around the exterior ring and each hole. This is the flat-roof
    building body, and is reused per-tier for the stadium terrace treatment.
    """
    n2 = len(verts2d)
    base = len(b_verts)
    for vx, vy in verts2d:
        b_verts.append((vx, vy, z_bottom))
    for vx, vy in verts2d:
        b_verts.append((vx, vy, z_top))
    for ia, ib, ic in cap_tris:
        b_faces.append([base + ic, base + ib, base + ia])  # floor (down)
        b_faces.append([base + n2 + ia, base + n2 + ib, base + n2 + ic])  # roof (up)
    for ring in [ext] + holes:
        ring_idxs = _ring_indices(ring, verts2d)
        rn = len(ring_idxs)
        for i in range(rn):
            a = base + ring_idxs[i]
            b = base + ring_idxs[(i + 1) % rn]
            c = base + n2 + ring_idxs[(i + 1) % rn]
            d = base + n2 + ring_idxs[i]
            b_faces.append([a, b, c, d])


def _add_height_field_roof(
    ext, holes, verts2d, cap_tris, z_floor, heights, b_verts, b_faces
):
    """Used by skillion: identical topology to a flat prism, but each roof
    vertex gets its own z from *heights* (parallel to verts2d) instead of one
    constant z_top, so the cap lies on the slope."""
    n2 = len(verts2d)
    base = len(b_verts)
    for vx, vy in verts2d:
        b_verts.append((vx, vy, z_floor))
    for (vx, vy), z in zip(verts2d, heights):
        b_verts.append((vx, vy, z))
    for ia, ib, ic in cap_tris:
        b_faces.append([base + ic, base + ib, base + ia])
        b_faces.append([base + n2 + ia, base + n2 + ib, base + n2 + ic])
    for ring in [ext] + holes:
        ring_idxs = _ring_indices(ring, verts2d)
        rn = len(ring_idxs)
        for i in range(rn):
            a = base + ring_idxs[i]
            b = base + ring_idxs[(i + 1) % rn]
            c = base + n2 + ring_idxs[(i + 1) % rn]
            d = base + n2 + ring_idxs[i]
            b_faces.append([a, b, c, d])


def _skillion_heights(verts2d, z_eave, roof_height, roof_angle_deg, direction_deg):
    """Single sloped plane. direction_deg is a compass bearing (0=north,
    matching this codebase's +y-is-north convention) for the downslope
    direction; roof_height wins if given, else it's derived from roof_angle
    (default 20 deg) times the footprint's span along that direction."""
    ang = math.radians(direction_deg if direction_deg is not None else 0.0)
    dx, dy = math.sin(ang), math.cos(ang)
    proj = [vx * dx + vy * dy for vx, vy in verts2d]
    p_min, p_max = min(proj), max(proj)
    span = max(p_max - p_min, 1e-6)
    if roof_height is None:
        pitch = math.radians(roof_angle_deg if roof_angle_deg is not None else 20.0)
        roof_height = span * math.tan(pitch)
    # `direction_deg` is the compass bearing of the downhill slope, so height
    # must DECREASE moving that way (p_max = the low/eave side), not increase.
    return [z_eave + roof_height * (p_max - p) / span for p in proj]


def _fitted_rect_axes(poly):
    """Fit the footprint's minimum-rotated-rectangle and return its centroid,
    long-axis unit vector, half-extents and *coverage* (the share of the
    rectangle it fills) -- the local frame a straight ridge is built in.
    Returns None if there is no such rectangle."""
    try:
        rect = poly.minimum_rotated_rectangle
    except AttributeError:
        from shapely import oriented_envelope

        rect = oriented_envelope(poly)
    if rect is None or rect.is_empty or rect.area <= 0:
        return None
    coverage = poly.area / rect.area
    coords = list(rect.exterior.coords)[:4]
    if len(coords) < 4:
        return None
    cx = sum(c[0] for c in coords) / 4.0
    cy = sum(c[1] for c in coords) / 4.0
    e0 = Vector((coords[1][0] - coords[0][0], coords[1][1] - coords[0][1], 0))
    e1 = Vector((coords[2][0] - coords[1][0], coords[2][1] - coords[1][1], 0))
    along, cross = (e0, e1) if e0.length >= e1.length else (e1, e0)
    if along.length < 1e-6:
        return None
    along_n = along.normalized()
    return {
        "cx": cx,
        "cy": cy,
        "along": (along_n.x, along_n.y),
        "half_long": along.length / 2.0,
        "half_short": max(cross.length / 2.0, 1e-6),
        "coverage": coverage,
    }


def _across_axes(axes):
    """The same rectangle with its ridge across the long side."""
    ax, ay = axes["along"]
    return {
        **axes,
        "along": (-ay, ax),
        "half_long": axes["half_short"],
        "half_short": axes["half_long"],
    }


# ---------------------------------------------------------------------------
# Sloped roofs on any outline, over the footprint's straight skeleton.
# ---------------------------------------------------------------------------

_ARC_BREAKS = (0.15, 0.3, 0.45, 0.6, 0.75, 0.9)


def _arc(u):
    return math.sqrt(max(0.0, 1.0 - (1.0 - u) ** 2))


def _bend(at, share):
    """Two slopes: up to *share* of the height at *at*, then on to the ridge."""

    def f(u):
        if u <= at:
            return u / at * share
        return share + (u - at) / (1.0 - at) * (1.0 - share)

    return f


# roof kind -> (f, breaks, gable). f maps how far inside the footprint a point
# lies (0 at the eave, 1 at the highest ridge) to its share of the roof height.
# breaks: where f bends. gable: None for sloped ends, otherwise the ends are
# vertical up to this distance (1: a full gable, 0.5: half-hipped, the top half
# slopes back to the ridge).
_ROOF_PROFILES = {
    "hipped": (lambda u: u, (), None),
    "gabled": (lambda u: u, (), 1.0),
    "half-hipped": (lambda u: u, (0.5,), 0.5),
    "mansard": (_bend(0.2, 0.65), (0.2,), None),
    "gambrel": (_bend(0.3, 0.6), (0.3,), 1.0),
    "round": (_arc, _ARC_BREAKS, 1.0),
    "dome": (_arc, _ARC_BREAKS, None),
}

_ROOF_ALIASES = {
    "hip": "hipped",
    "side-hipped": "hipped",
    "quadruple-saltbox": "hipped",
    "saltbox": "gabled",
    "crosspitched": "gabled",
    "side-half-hipped": "half-hipped",
    "cone": "pyramidal",
}


def _roof_kind(roof_shape):
    """One name for the different spellings of a roof:shape value."""
    rs = (roof_shape or "flat").strip().lower().replace("_", "-")
    return _ROOF_ALIASES.get(rs, rs)


def _convexity(poly):
    """Share of its convex hull a footprint fills (1: no inward corner)."""
    hull = poly.convex_hull.area
    return poly.area / hull if hull > 0 else 0.0


def _append_if_closed(tris, b_verts, b_faces):
    """Append one solid given as triangles of (x, y, z) corners, joining the
    corners at the same place. Returns False, adding nothing, unless every
    edge then has exactly two faces that agree on which side is out."""
    index, verts, faces, edges = {}, [], [], set()
    base = len(b_verts)
    for tri in tris:
        ids = []
        for p in tri:
            key = (round(p[0], 4), round(p[1], 4), round(p[2], 4))
            i = index.get(key)
            if i is None:
                i = index[key] = len(verts)
                verts.append(p)
            ids.append(i)
        a, b, c = ids
        if a == b or b == c or c == a:
            continue
        for edge in ((a, b), (b, c), (c, a)):
            if edge in edges:
                return False
            edges.add(edge)
        faces.append([base + a, base + b, base + c])
    if not faces or any((b, a) not in edges for a, b in edges):
        return False
    b_verts.extend(verts)
    b_faces.extend(faces)
    return True


def _fan(points):
    """Triangles of a flat polygon in space, from the corner that gives the
    best ones -- a corner on a straight line with its neighbours must not
    become a triangle without area."""
    n = len(points)
    if n == 3:
        return [tuple(points)]

    def normal(a, b, c):
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        return uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx

    parts = [normal(points[0], points[i], points[i + 1]) for i in range(1, n - 1)]
    nx, ny, nz = (sum(p[k] for p in parts) for k in range(3))
    best, best_area = None, -math.inf
    for s in range(n):
        tris = [
            (points[s], points[(s + i) % n], points[(s + i + 1) % n])
            for i in range(1, n - 1)
        ]
        worst = min(
            tx * nx + ty * ny + tz * nz for tx, ty, tz in (normal(*t) for t in tris)
        )
        if worst > best_area:
            best, best_area = tris, worst
    return best


def _floor_and_walls(rings, z_floor, top):
    """Triangles of the floor and the walls under *rings* (outline
    counter-clockwise, courtyards clockwise); top[i] is the height of the
    walls at corner i, counted through all rings. None if it can't be filled."""
    ec = g2d._cdt_triangulate(g2d.Polygon(rings[0], rings[1:]), rings[0], rings[1:])
    if ec is None:
        return None
    verts2d, cap_tris, _ = ec
    tris = []
    for ids in cap_tris:
        a, b, c = (verts2d[i] for i in ids)
        if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) > 0:
            a, c = c, a  # the floor faces down
        tris.append(((*a, z_floor), (*b, z_floor), (*c, z_floor)))
    start = 0
    for ring in rings:
        for i, a in enumerate(ring):
            j = (i + 1) % len(ring)
            b = ring[j]
            lo_a, lo_b = (*a, z_floor), (*b, z_floor)
            hi_a, hi_b = (*a, top[start + i]), (*b, top[start + j])
            tris += [(lo_a, lo_b, hi_b), (lo_a, hi_b, hi_a)]
        start += len(ring)
    return tris


def _raise_gables(sk, t_to):
    """Stand the triangular ends of a skeleton up over their wall as far as
    *t_to* inside the footprint, which carries the ridge out toward them; what
    is further in keeps its slope. An end is left as it is if its gable would
    not fit on the wall."""
    verts = sk.verts

    def area(ids):
        return 0.5 * sum(
            verts[a][0] * verts[b][1] - verts[b][0] * verts[a][1]
            for a, b in zip(ids, ids[1:] + ids[:1])
        )

    for end, _apex in sk.ends:
        ln = sk.lines[end]
        old = {}
        for line, ids in sk.pieces:
            if line != end:
                continue
            for i in ids:
                v = verts[i]
                if v[2] <= 0 or i in old:
                    continue
                old[i] = (v[0], v[1])
                s = (v[0] - ln.ax) * ln.nx + (v[1] - ln.ay) * ln.ny
                s -= max(0.0, v[2] - t_to)
                v[0] -= s * ln.nx
                v[1] -= s * ln.ny
        tol = ln.len * 1e-6
        ok = all(
            tol < (verts[i][0] - ln.ax) * ln.dx + (verts[i][1] - ln.ay) * ln.dy < ln.len - tol
            for i in old
        ) and all(
            area(ids) >= -tol * ln.len
            for line, ids in sk.pieces
            if line != end and any(i in old for i in ids)
        )
        if not ok:
            for i, (x, y) in old.items():
                verts[i][0], verts[i][1] = x, y


def _add_skeleton_roof(
    poly, z_floor, z_wall, roof_height, kind, b_verts, b_faces, need_gable=False
):
    """A whole building (floor, walls, roof) with its roof over the straight
    skeleton of the footprint, so L-, U-shaped and courtyard outlines get real
    ridges and valleys. The highest ridge is at z_wall + roof_height; narrower
    wings get a lower one at the same slope. Returns False, adding nothing, if
    that doesn't work out (*need_gable*: also if there is no end for a gable)."""
    if roof_height <= 0:
        return False
    f, breaks, gable = _ROOF_PROFILES[kind]
    ext, holes = _poly_rings(g2d.orient(poly))
    if ext is None:
        return False
    minx, miny, maxx, maxy = poly.bounds
    size = math.hypot(maxx - minx, maxy - miny)
    # Corners close together can trip the skeleton; leaving out what is under
    # 0.2 % of the footprint's size (centimetres on a house) usually helps.
    for tol in (1e-5, 2e-3):
        rings = clean_rings([ext, *holes], size * tol)
        sk = straight_skeleton(rings) if rings else None
        if sk is None or sk.t_max <= 0:
            continue
        t_max = sk.t_max
        if breaks:
            sk = straight_skeleton(rings, [u * t_max for u in breaks])
            if sk is None:
                continue
        if gable is not None:
            if need_gable and not sk.ends:
                return False
            _raise_gables(sk, gable * t_max)
        points = [
            (x, y, z_wall + roof_height * f(min(1.0, t / t_max))) for x, y, t in sk.verts
        ]
        tris = _floor_and_walls(rings, z_floor, [p[2] for p in points])
        if tris is None:
            continue
        for _line, ids in sk.pieces:
            tris += _fan([points[i] for i in ids])
        if _append_if_closed(tris, b_verts, b_faces):
            return True
    return False


def _add_ridge_roof(poly, axes, z_floor, z_wall, roof_height, kind, b_verts, b_faces):
    """A whole building with one straight ridge along *axes* and vertical
    ends: for squares, whose skeleton has no ends, and for a ridge across the
    long side. The footprint is cut into strips where the roof bends. Returns
    False, adding nothing, if that doesn't give a closed solid."""
    if roof_height <= 0:
        return False
    f, breaks, _gable = _ROOF_PROFILES[kind]
    cx, cy = axes["cx"], axes["cy"]
    ux, uy = axes["along"]
    half_short = axes["half_short"]
    reach = 2.0 * axes["half_long"] + half_short
    side = [half_short * (1.0 - u) for u in breaks]
    cuts = [-reach, *(-v for v in side), 0.0, *reversed(side), reach]

    def height(x, y):
        off = abs((y - cy) * ux - (x - cx) * uy)
        return z_wall + roof_height * f(min(1.0, max(0.0, 1.0 - off / half_short)))

    tris = []
    for v0, v1 in zip(cuts, cuts[1:]):
        strip = g2d.Polygon(
            [
                (cx + ux * u - uy * v, cy + uy * u + ux * v)
                for u, v in ((-reach, v0), (reach, v0), (reach, v1), (-reach, v1))
            ]
        )
        for part in g2d.iter_polygons(g2d.validate(poly.intersection(strip))):
            ext, holes = _poly_rings(g2d.orient(part))
            if ext is None:
                continue
            rings = [ext, *holes]
            top = [height(x, y) for ring in rings for x, y in ring]
            made = _floor_and_walls(rings, z_floor, top)
            if made is None:
                return False
            n_floor = len(made) - 2 * len(top)
            floor, walls = made[:n_floor], made[n_floor:]
            tris += floor
            tris += [
                tuple((x, y, height(x, y)) for x, y, _z in reversed(tri)) for tri in floor
            ]
            # No wall along the cuts, where the next strip goes on.
            for lo_hi in zip(walls[::2], walls[1::2]):
                a, b = lo_hi[0][0], lo_hi[0][1]
                off_a = (a[1] - cy) * ux - (a[0] - cx) * uy
                off_b = (b[1] - cy) * ux - (b[0] - cx) * uy
                if not any(
                    abs(off_a - c) < 1e-6 and abs(off_b - c) < 1e-6 for c in cuts[1:-1]
                ):
                    tris += lo_hi
    return _append_if_closed(tris, b_verts, b_faces)


def _add_dome_roof(
    ext, holes, verts2d, cap_tris, z_floor, z_eave, roof_height, style, b_verts, b_faces
):
    """Vertical walls up to z_eave, then a curved cap revolved around the
    footprint centroid instead of a flat roof: 'dome' tapers smoothly
    (hemisphere-like), 'onion' bulges outward before narrowing to a point.
    Vertices are scaled toward the centroid ring-by-ring, which holds up well
    for roughly convex footprints and degrades gracefully (slight overlap) on
    very concave ones -- acceptable for a roof silhouette."""
    n2 = len(verts2d)
    base = len(b_verts)
    for vx, vy in verts2d:
        b_verts.append((vx, vy, z_floor))
    for ia, ib, ic in cap_tris:
        b_faces.append([base + ic, base + ib, base + ia])  # floor
    eave_base = len(b_verts)
    for vx, vy in verts2d:
        b_verts.append((vx, vy, z_eave))
    start = 0
    for ring in [ext] + holes:
        rn = len(ring)
        for i in range(rn):
            a = base + start + i
            b = base + start + (i + 1) % rn
            c = eave_base + start + (i + 1) % rn
            d = eave_base + start + i
            b_faces.append([a, b, c, d])
        start += rn

    cx = sum(v[0] for v in verts2d) / n2
    cy = sum(v[1] for v in verts2d) / n2

    if style == "onion":
        # Skip t=0 -- that ring is identical to the eave ring already added above.
        profile = [(0.28, 1.18), (0.5, 1.0), (0.72, 0.45), (0.88, 0.16)]
    else:  # dome / hemisphere-like
        profile = [(t, math.cos(t * math.pi / 2.0)) for t in (0.25, 0.5, 0.75)]

    prev_base = eave_base
    for t, r in profile:
        z = z_eave + roof_height * t
        ring_base = len(b_verts)
        for vx, vy in verts2d:
            b_verts.append((cx + (vx - cx) * r, cy + (vy - cy) * r, z))
        start = 0
        for ring in [ext] + holes:
            rn = len(ring)
            for i in range(rn):
                a = prev_base + start + i
                b = prev_base + start + (i + 1) % rn
                c = ring_base + start + (i + 1) % rn
                d = ring_base + start + i
                b_faces.append([a, b, c, d])
            start += rn
        prev_base = ring_base

    apex_idx = len(b_verts)
    b_verts.append((cx, cy, z_eave + roof_height))
    start = 0
    for ring in [ext] + holes:
        rn = len(ring)
        for i in range(rn):
            a = prev_base + start + i
            b = prev_base + start + (i + 1) % rn
            b_faces.append([a, b, apex_idx])
        start += rn


def _add_stadium_bowl(
    poly, z_floor, z_eave, roof_height, roof_shape, b_verts, b_faces, n_tiers=4
):
    """Bowl-shaped stadium: the outermost tier is at full eave height and each
    inward tier steps down, giving a recessed-seating silhouette rather than a
    flat-topped block. Returns False if the footprint is too small/thin to inset
    at all (caller falls back to a plain prism).

    Built as one closed shell: a floor under the whole footprint, the outer
    walls, a cap per tier, and one riser between each tier and the next lower
    one. Separate per-tier prisms would touch along their shared walls and
    floors, which leaves non-manifold edges in the export."""
    if poly.geom_type != "Polygon" or len(poly.interiors):
        return False
    total_rise = max(z_eave - z_floor, 0.1)
    minx, miny, maxx, maxy = poly.bounds
    span = max(maxx - minx, maxy - miny)
    if span <= 0:
        return False
    step_inset = span * 0.12

    # Pre-build all inset rings so we know how many tiers actually fit.
    rings = [poly]
    current = poly
    for _ in range(n_tiers):
        candidate = g2d.validate(current.buffer(-step_inset))
        if (
            candidate is None
            or candidate.is_empty
            or candidate.geom_type != "Polygon"
            or len(candidate.interiors)
            or candidate.area < current.area * 0.05
        ):
            break
        rings.append(candidate)
        current = candidate

    if len(rings) < 2:
        return False

    n_actual = len(rings) - 1
    actual_tier_rise = total_rise / n_actual
    field_top = z_floor + actual_tier_rise * 0.1

    # Triangulate everything first, so a failure leaves b_verts untouched.
    ext_rings = []
    for r in rings:
        ext, _ = _poly_rings(r)
        if ext is None:
            return False
        ext_rings.append(ext)
    outer_ec = g2d._cdt_triangulate(poly, ext_rings[0], [])
    field_ec = g2d._cdt_triangulate(rings[-1], ext_rings[-1], [])
    if outer_ec is None or field_ec is None:
        return False
    tier_ecs = []
    for i in range(n_actual):
        band = g2d.Polygon(ext_rings[i], [ext_rings[i + 1]])
        ec = g2d._cdt_triangulate(band, ext_rings[i], [ext_rings[i + 1]])
        if ec is None:
            return False
        tier_ecs.append(ec)

    # Welded output: one vertex per (x, y, z), so caps, walls and risers
    # share their edges.
    vert_index = {}

    def vid(x, y, z):
        key = (round(x, 6), round(y, 6), round(z, 6))
        idx = vert_index.get(key)
        if idx is None:
            idx = len(b_verts)
            b_verts.append((x, y, z))
            vert_index[key] = idx
        return idx

    def cap(ec, z, up):
        verts2d, tris, _ = ec
        ids = [vid(x, y, z) for x, y in verts2d]
        for ia, ib, ic in tris:
            if up:
                b_faces.append([ids[ia], ids[ib], ids[ic]])
            else:
                b_faces.append([ids[ic], ids[ib], ids[ia]])

    def wall(ring, z_low, z_high):
        rn = len(ring)
        for i in range(rn):
            (ax, ay), (bx, by) = ring[i], ring[(i + 1) % rn]
            b_faces.append(
                [vid(ax, ay, z_low), vid(bx, by, z_low), vid(bx, by, z_high), vid(ax, ay, z_high)]
            )

    cap(outer_ec, z_floor, up=False)  # floor under the whole stadium
    wall(ext_rings[0], z_floor, z_eave)  # outer walls
    cap(field_ec, field_top, up=True)  # the open playing field
    for i in range(n_actual):
        z_top = z_eave - i * actual_tier_rise
        cap(tier_ecs[i], z_top, up=True)
        # The riser down to the next tier (or the field).
        z_lower = z_eave - (i + 1) * actual_tier_rise if i + 1 < n_actual else field_top
        wall(ext_rings[i + 1], z_lower, z_top)

    return True


def _append_building(
    poly,
    z_offset,
    sample_z,
    b_verts,
    b_faces,
    roof_shape=None,
    roof_height=None,
    roof_angle=None,
    roof_direction=None,
    roof_orientation=None,
    z_min_offset=0.0,
    building_type=None,
):
    """Append one manifold building volume to b_verts/b_faces.

    poly: shapely Polygon (single, possibly with holes) footprint.
    z_offset: eave height above the local terrain max, already scaled to
        print units (see create_buildings).
    z_min_offset: OSM min_height, already scaled to print units -- absolute
        height above the real terrain where this part's own volume starts
        (0 for a normal ground-level building; >0 for e.g. a rooftop
        cupola or an antenna/spire mast whose `height` tag is its own
        absolute top, not a segment length relative to min_height). A solid
        pedestal is extruded from the real terrain up to that start height
        using the same footprint (see below) so the part is never left
        floating with no manifold path to the ground, without inflating a
        thin mast into a full-height spike by pretending it starts at grade.
    roof_shape / roof_height / roof_angle / roof_direction /
        roof_orientation: OSM roof:* tag values, already unit-converted by the caller where relevant.
    building_type: OSM building=* value, used only to detect stadiums/
        grandstands for the tiered-terrace treatment.
    """
    poly = _clean_footprint(poly)
    ext, holes = _poly_rings(poly)
    if ext is None:
        return
    ec = g2d._cdt_triangulate(poly, ext, holes or [])
    if ec is None:
        return
    verts2d, cap_tris, _ = ec
    _vx = [v[0] for v in verts2d]
    _vy = [v[1] for v in verts2d]
    zs = sample_z(_vx, _vy)
    z_ground = float(zs.min())
    z_floor = z_ground + z_min_offset
    z_eave = float(zs.max()) + z_offset
    # One continuous shell from the ground to the roof: a part that starts
    # above the ground (min_height) is filled down to it. A separate pedestal
    # under it would touch the part's own floor and leave non-manifold edges.
    # z_floor still sets where the walls end and the roof starts.
    z_base = z_ground

    rs = _roof_kind(roof_shape)
    bt = (building_type or "").strip().lower()
    rh_default = (
        roof_height if roof_height is not None else max(z_eave - z_floor, 0.1) * 0.5
    )
    # OSM `height` is the absolute peak including the roof; `roof:height` is the
    # roof's own vertical span, subtracted from it to get the eave -- NOT added
    # on top of `height` (that previously turned e.g. One WTC's skillion facets,
    # height=417 roof:height=362, into a spike to 417+362 instead of tapering
    # from 417-362=55 up to the correct peak at 417).
    wall_top = max(z_floor, z_eave - rh_default)

    if bt in ("stadium", "grandstand") and _add_stadium_bowl(poly, z_base, z_eave, rh_default, rs, b_verts, b_faces):
        return
    # _add_stadium_bowl returned False (footprint too small/thin to inset) -- fall through to normal building.

    # What is left of `height` above the walls: a part lower than its own roof
    # must not end up higher than its tag says.
    slope_height = min(rh_default, z_eave - wall_top)

    if rs in ("dome", "onion", "pyramidal") and _convexity(poly) < 0.98:
        # Rings scaled toward the middle would leave an outline with inward
        # corners: a rounded or hipped roof over its skeleton instead.
        kind = "hipped" if rs == "pyramidal" else "dome"
        if not _add_skeleton_roof(
            poly, z_base, wall_top, slope_height, kind, b_verts, b_faces
        ):
            _extrude_prism(ext, holes, verts2d, cap_tris, z_base, z_eave, b_verts, b_faces)
        return

    if rs in ("dome", "onion"):
        _add_dome_roof(
            ext,
            holes,
            verts2d,
            cap_tris,
            z_base,
            wall_top,
            rh_default,
            rs,
            b_verts,
            b_faces,
        )
        return

    if rs == "tomb-pyramid":
        # Ground-to-apex with no vertical walls — tomb=pyramid only.
        n2 = len(verts2d)
        base = len(b_verts)
        cx = poly.centroid.x
        cy = poly.centroid.y
        apex_idx = base + n2
        for vx, vy in verts2d:
            b_verts.append((vx, vy, z_base))
        b_verts.append((cx, cy, z_eave))
        for ia, ib, ic in cap_tris:
            b_faces.append([base + ic, base + ib, base + ia])  # floor
        start = 0
        for ring in [ext] + holes:
            rn = len(ring)
            for i in range(rn):
                a = base + start + i
                b = base + start + (i + 1) % rn
                b_faces.append([a, b, apex_idx])
            start += rn
        return

    if rs == "pyramidal":
        # Vertical walls up to eave, then a pyramidal cap — a tower with a pointed roof.
        n2 = len(verts2d)
        base = len(b_verts)
        cx = poly.centroid.x
        cy = poly.centroid.y
        for vx, vy in verts2d:
            b_verts.append((vx, vy, z_base))
        eave_base = len(b_verts)
        for vx, vy in verts2d:
            b_verts.append((vx, vy, wall_top))
        for ia, ib, ic in cap_tris:
            b_faces.append([base + ic, base + ib, base + ia])  # floor
        start = 0
        for ring in [ext] + holes:
            rn = len(ring)
            for i in range(rn):
                a = base + start + i
                b = base + start + (i + 1) % rn
                c = eave_base + start + (i + 1) % rn
                d = eave_base + start + i
                b_faces.append([a, b, c, d])  # vertical wall
            start += rn
        apex_idx = len(b_verts)
        b_verts.append((cx, cy, z_eave))  # peak == the tag height, already incl. roof
        start = 0
        for ring in [ext] + holes:
            rn = len(ring)
            for i in range(rn):
                a = eave_base + start + i
                b = eave_base + start + (i + 1) % rn
                b_faces.append([a, b, apex_idx])  # pyramidal cap
            start += rn
        return

    if rs == "skillion":
        heights = _skillion_heights(
            verts2d, wall_top, roof_height, roof_angle, roof_direction
        )
        _add_height_field_roof(
            ext, holes, verts2d, cap_tris, z_base, heights, b_verts, b_faces
        )
        return

    if rs in _ROOF_PROFILES:
        axes = _fitted_rect_axes(poly)
        if axes is not None and (axes["coverage"] < 0.97 or _convexity(poly) < 0.98):
            axes = None  # not a rectangle
        gabled = _ROOF_PROFILES[rs][2] is not None
        solid = (z_base, wall_top, slope_height, rs, b_verts, b_faces)
        across = (roof_orientation or "").strip().lower() == "across"
        # A ridge across a rectangle's long side can't come from the skeleton.
        if axes and gabled and across and _add_ridge_roof(poly, _across_axes(axes), *solid):
            return
        if _add_skeleton_roof(poly, *solid, need_gable=gabled and axes is not None):
            return
        if axes and _add_ridge_roof(poly, axes, *solid):
            return
        # Too degenerate an outline: a flat cap below.

    # Flat roof: also the fallback for any roof shape not modeled above.
    _extrude_prism(ext, holes, verts2d, cap_tris, z_base, z_eave, b_verts, b_faces)


def buildings_geometry_for_polygon(piece_polygon, buildings_data):
    """Return (verts, faces) for every building footprint clipped to *piece_polygon*.

    Mirrors roads_geometry_for_polygon but for buildings: `buildings_data` is
    the (footprints, sample_z) tuple cached in `_puzzle_buildings_data` by
    create_buildings during the puzzle blank's own generation, since buildings
    are otherwise a single standalone object never cut along the jigsaw seams.
    """
    footprints, sample_z = buildings_data
    b_verts, b_faces = [], []
    for fp in footprints:
        clipped = g2d.validate(fp["poly"].intersection(piece_polygon))
        if clipped is None or clipped.is_empty:
            continue
        for part in g2d.iter_polygons(clipped):
            _append_building(
                part,
                fp["z_offset"],
                sample_z,
                b_verts,
                b_faces,
                roof_shape=fp["roof_shape"],
                roof_height=fp["roof_height"],
                roof_angle=fp["roof_angle"],
                roof_direction=fp["roof_direction"],
                roof_orientation=fp["roof_orientation"],
                z_min_offset=fp["z_min_offset"],
                building_type=fp["building_type"],
            )
    if not b_verts:
        return None, None
    return b_verts, b_faces


# A part of a house cut at the edge of a separate piece is left out if it is
# less than this share of the house, or nowhere this wide (mm) though the
# house is: no pillars and no loose walls. The biggest part always stays.
_HOUSE_PART_MIN_SHARE = 0.25
_HOUSE_PART_MIN_WIDTH = 0.4


def share_buildings(buildings_data, zones, recesses, min_side):
    """Each building goes with what it stands on: the footprints in
    *buildings_data* (_puzzle_buildings_data) cut along the edges of the
    separate pieces. *zones*: the pieces' regions, *recesses*: their cutouts,
    gaps included -- what stands over a gap is left out. Returns
    [(verts, faces)] for the map and then every zone (None, None: nothing),
    or None if no building stands on a piece."""
    from shapely import STRtree, prepare

    footprints, sample_z = buildings_data
    prepare(recesses)
    if not any(recesses.intersects(fp["poly"]) for fp in footprints):
        return None
    # Pieces and cutouts of a whole map are big: only the parts nearby count.
    recess_parts = list(g2d.iter_polygons(recesses))
    recess_tree = STRtree(recess_parts)
    zone_parts = [(i, part) for i, zone in enumerate(zones) for part in g2d.iter_polygons(zone)]
    zone_tree = STRtree([part for _i, part in zone_parts])
    out = [([], []) for _ in range(len(zones) + 1)]
    min_area = min_side**2

    def add(index, part, fp, clipped):
        if part.area < min_area:
            return
        if clipped and min_side > 0 and part.buffer(-min_side / 2.0, join_style="mitre").is_empty:
            return
        _append_building(
            part, fp["z_offset"], sample_z, *out[index],
            roof_shape=fp["roof_shape"], roof_height=fp["roof_height"],
            roof_angle=fp["roof_angle"], roof_direction=fp["roof_direction"],
            roof_orientation=fp["roof_orientation"],
            z_min_offset=fp["z_min_offset"], building_type=fp["building_type"],
        )

    for fp in footprints:
        poly = fp["poly"]
        if not recesses.intersects(poly):
            add(0, poly, fp, False)
            continue
        near = [recess_parts[int(i)] for i in recess_tree.query(poly)]
        cut = [(0, p) for p in g2d.iter_polygons(g2d.validate(poly.difference(g2d.union(near))))]
        for i in zone_tree.query(poly):
            index, zone = zone_parts[int(i)]
            cut += [(index + 1, p) for p in g2d.iter_polygons(g2d.validate(poly.intersection(zone)))]
        cut.sort(key=lambda item: -item[1].area)
        if len(cut) == 1 and cut[0][1].area > poly.area - 1e-6:
            add(cut[0][0], poly, fp, False)  # all of it stands on one thing
            continue
        width = _HOUSE_PART_MIN_WIDTH / 2.0
        wide = not poly.buffer(-width, join_style="mitre").is_empty
        for n, (index, part) in enumerate(cut):
            small = part.area < _HOUSE_PART_MIN_SHARE * poly.area or (
                wide and part.buffer(-width, join_style="mitre").is_empty
            )
            if n == 0 or not small:
                add(index, part, fp, True)
    return [(verts, faces) if verts else (None, None) for verts, faces in out]


def create_buildings(
    gen: GenerationContext, default_height=10, scaleHor=1.0, prefetched_tiles=None,
    surface_obj=None, mapped=True,
):
    """Build every OSM building in the map area, and those drawn by hand, as
    one mesh, each footprint draped onto the terrain. *mapped* False: only the
    drawn ones. *surface_obj*, if given, is sampled for that
    terrain height instead of the map -- Multi Extruder Mode passes a copy
    with its water already lowered (terrain.water_lowered_surface)."""

    # Mercator scale and projection origin used by convert_to_blender_coordinates
    # (it reads both from the scene). Read once so the vectorized node
    # conversion matches.
    from ..geo import projection_origin  # deferred to avoid circular import at load time

    _sScaleHor = bpy.context.scene.tp3d.sScaleHor
    _origin_x, _origin_y = projection_origin()
    _t_setup = time.time()

    # Copy map and extrude vertical faces outward
    map = gen.runtime.mapObject
    wall_obj = map.copy()
    wall_obj.data = map.data.copy()
    bpy.context.collection.objects.link(wall_obj)
    bpy.ops.object.select_all(action="DESELECT")
    wall_obj.select_set(True)
    bpy.context.view_layer.objects.active = wall_obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    bm = bmesh.from_edit_mesh(wall_obj.data)
    for f in bm.faces:
        f.select = abs(f.normal.normalized().z) < 0.1  # near-vertical faces
    bmesh.update_edit_mesh(wall_obj.data)
    bpy.ops.mesh.extrude_region_shrink_fatten(
        TRANSFORM_OT_shrink_fatten={"value": 20.0}
    )
    bpy.ops.object.mode_set(mode="OBJECT")

    # Build BVH once from the terrain, then bake a terrain heightmap grid so the
    # per-vertex drape is a vectorized numpy lookup instead of ~200k one-by-one
    # BVH raycasts (which were the ~30s cost).
    _surface = surface_obj if surface_obj is not None else map
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_terrain = _surface.evaluated_get(depsgraph)
    bm_terrain = bmesh.new()
    bm_terrain.from_mesh(eval_terrain.to_mesh())
    bm_terrain.transform(_surface.matrix_world)
    terrain_bvh = BVHTree.FromBMesh(bm_terrain)
    bm_terrain.free()

    _ov = _progress.ProgressOverlay.get()
    if _ov.active:
        _ov.set_fetch_progress("buildings", 0.0)

    minThickness = bpy.context.scene.tp3d.minThickness

    _mc = [map.matrix_world @ Vector(c) for c in map.bound_box]
    _x_min = min(v.x for v in _mc)
    _x_max = max(v.x for v in _mc)
    _y_min = min(v.y for v in _mc)
    _y_max = max(v.y for v in _mc)
    _z_cast = max(v.z for v in _mc) + 10.0
    _sample_z = _build_terrain_height_sampler(
        terrain_bvh, _x_min, _x_max, _y_min, _y_max, _z_cast, minThickness
    )

    minLat = gen.runtime.tbMinLat
    minLon = gen.runtime.tbMinLon
    maxLat = gen.runtime.tbMaxLat
    maxLon = gen.runtime.tbMaxLon
    # Printed so two separate runs (e.g. "normal" vs "puzzle") can be diffed
    # for an EXACT bbox match after the fact, instead of trying to hand-match
    # UI inputs beforehand -- this is what fetch_osm_data's cache key is
    # actually built from (see make_cache_key's 7-decimal rounding).
    print(
        f"[TP3D buildings] tile bounds: minLat={minLat:.7f} minLon={minLon:.7f} "
        f"maxLat={maxLat:.7f} maxLon={maxLon:.7f}"
    )

    # Geometry for ALL buildings across every tile is accumulated here and built
    # into one mesh at the very end.
    b_verts = []
    b_faces = []
    # Every footprint entry that fed the mesh above, cached into
    # _puzzle_buildings_data at the end of this function -- the puzzle flow
    # re-clips these per piece since the mesh itself is never cut along the
    # jigsaw seams. Each entry is a dict; see the fields appended below.
    _puzzle_footprints = []
    b_height_mult = bpy.context.scene.tp3d.el_bHeightMultiplier

    # Diagnostics only -- lets two generation runs (e.g. "normal" vs "puzzle")
    # over the same area be compared from the console instead of guessing why
    # one looks more detailed: how many buildings actually carry a roof:shape/
    # roof:height/building:part tag from Overpass, and how many footprints
    # survive the el_bMinPrintMM cull below.
    _roof_shape_counts = Counter()
    _has_roof_height_tag = 0
    _is_part_count = 0
    _entries_seen = 0
    _parts_kept = 0

    # Clip footprints to the map outline in 2D so buildings never spill past the
    # map edge -- robust, unlike a 3D boolean against a non-manifold building mesh.
    # Inset slightly so a building wall cut along the edge isn't coplanar with
    # the map's side wall (z-fighting that makes it look like it pokes outside).
    map_fp = g2d.map_footprint_polygon(map)
    if map_fp is not None:
        map_fp = g2d.validate(map_fp.buffer(-0.05, join_style="mitre"))
    print(
        f"[TP3D buildings] setup (wall extrude + BVH + map outline) took {time.time() - _t_setup:.1f}s"
    )
    if _ov.active:
        _ov.set_fetch_progress("buildings", 0.15)

    # Stage timers accumulated across all tiles.
    _t_fetch = 0.0
    _t_convert = 0.0
    _t_geom = 0.0

    # Cull buildings whose PRINTED footprint is too small to print cleanly. The
    # footprint coords are already in print units (same space as the map; 1 unit
    # ≈ 1 mm on the model), so the threshold is a direct printed-size cutoff. This
    # is inherently scale-aware: the same mm cutoff culls a larger real-world
    # building on a larger-km map, where everything prints smaller.
    min_side = bpy.context.scene.tp3d.el_bMinPrintMM
    min_area = min_side**2

    lat_step = 2
    lon_step = 2

    lat_step = min(lat_step, maxLat - minLat)
    lon_step = min(lon_step, maxLon - minLon)

    lats = math.ceil((maxLat - minLat) / lat_step)
    lons = math.ceil((maxLon - minLon) / lon_step)

    if not mapped:
        _tile_sources = []
    elif prefetched_tiles is not None:
        # A prefetch dataset may be tiled differently than this tile's own
        # lat_step/lon_step grid -- e.g. one combined fetch shared across
        # every physical tile of a multi-tile batch (see
        # generation/terrain_gen.py's fetch_combined_osm_data). Iterate
        # whatever was actually fetched instead of an exact-bbox-tuple
        # lookup against our own grid, which would silently miss a building
        # whose footprint is bigger than one tile. Every footprint is still
        # clipped to the map outline below (map_fp intersection), so extra
        # cells from a wider prefetch are safe to scan.
        _tile_sources = [
            (bbox, tile_result[0] if tile_result else None)
            for bbox, tile_result in prefetched_tiles.items()
        ]
    elif lats * lons < 20:
        _tile_sources = [
            (
                (
                    minLat + k * lat_step,
                    minLon + l * lon_step,
                    minLat + k * lat_step + lat_step,
                    minLon + l * lon_step + lon_step,
                ),
                None,
            )
            for k in range(lats)
            for l in range(lons)
        ]
    else:
        _tile_sources = []

    # (type, id) of every relation/way already turned into a footprint --
    # dedups an element whose nodes straddle two prefetch cells. Buildings
    # are appended directly into b_verts/b_faces (never Shapely-unioned like
    # coloring/roads), so a duplicate would be a real overlapping
    # double-height volume, not just wasted work.
    _seen_element_ids = set()
    # Way ids that are the outline of a building relation (see below).
    _building_relation_ways = set()

    _fetch_failed = mapped and not _tile_sources  # area too big to fetch at all
    # The drawn buildings are one more tile, which is there already. Mapped
    # ones standing in them make room.
    _drawn_data = drawn.building_data()
    _drawn_outlines = drawn.building_outlines() if _drawn_data else []
    if _drawn_data:
        _tile_sources.append((None, _drawn_data))
    _maxcntr = len(_tile_sources)
    for _idx, (bbox, data) in enumerate(_tile_sources, start=1):
        _cntr = _idx
        print(f"Buildings loop: {_cntr}/{_maxcntr}")
        _ov = _progress.ProgressOverlay.get()
        if _ov.active:
            _ov.update(
                message=f"Buildings: tile {_cntr}/{_maxcntr} — processing…"
            )

        _t0 = time.time()
        if prefetched_tiles is None and bbox is not None:
            data = fetch_osm_data(bbox, "BUILDINGS")
        _t_fetch += time.time() - _t0

        if not data or "elements" not in data:
            print("No Building data returned")
            _fetch_failed = True
            continue

        assert isinstance(data, dict)
        n_buildings = len([e for e in data["elements"] if e["type"] == "way"])
        if _ov.active:
            _ov.update(
                message=f"Buildings: tile {_cntr}/{_maxcntr} — calculating {n_buildings} buildings…"
            )
        # Cache node id -> (lat, lon) and node id -> (x, y, z_base) to avoid repeated conversions
        raw_nodes = {
            n["id"]: (n["lat"], n["lon"])
            for n in data["elements"]
            if n["type"] == "node"
        }

        # Compute 2D coordinates for every node in one vectorized numpy
        # pass instead of a per-node convert_to_blender_coordinates call
        # (each of which re-reads scene properties).
        _t0 = time.time()
        node_xy = {}
        if raw_nodes:
            nid_list = list(raw_nodes.keys())
            arr = np.array(
                [raw_nodes[nid] for nid in nid_list], dtype=np.float64
            )  # (N, 2) lat, lon
            xs = (const.R * np.radians(arr[:, 1]) - _origin_x) * _sScaleHor
            ys = (
                const.R
                * np.log(np.tan(np.pi / 4.0 + np.radians(arr[:, 0]) / 2.0))
                - _origin_y
            ) * _sScaleHor
            for nid, x, y, (nlat, nlon) in zip(
                nid_list, xs.tolist(), ys.tolist(), arr.tolist()
            ):
                node_xy[nid] = (x, y, nlat, nlon)
        _t_convert += time.time() - _t0

        def safe_float_height(h):
            # supports strings like "10", "10.0", "10 m"
            if h is None:
                return float(default_height)
            if isinstance(h, (int, float)):
                return float(h)
            try:
                s = str(h).strip().lower()
                # strip units like "m"
                if s.endswith("m"):
                    s = s[:-1].strip()
                return float(s)
            except (ValueError, TypeError):
                return float(default_height)

        # Build a lookup for ways by id, so relations can reference them
        ways_by_id = {
            e["id"]: e for e in data["elements"] if e["type"] == "way"
        }

        # Outline ways of building relations. A relation and a tagged way
        # that is also its outline must not both be extruded: coincident
        # shells make non-manifold geometry. Every tile that returns such a
        # way also returns its relation (a relation is in a bbox when one of
        # its members is), so collecting them per tile is enough. Building
        # parts stay separate volumes and are kept.
        for element in data["elements"]:
            if element["type"] != "relation":
                continue
            members = [
                m for m in element.get("members", [])
                if m.get("type") == "way" and m.get("role", "") in ("outer", "")
            ]
            rel_tags = element.get("tags") or next(
                (
                    ways_by_id[m["ref"]].get("tags", {})
                    for m in members
                    if m["ref"] in ways_by_id
                ),
                {},
            )
            if "building" not in rel_tags or "building:part" in rel_tags:
                continue
            for m in members:
                way = ways_by_id.get(m["ref"])
                if way is None or "building:part" not in way.get("tags", {}):
                    _building_relation_ways.add(m["ref"])

        _t0 = time.time()
        _tile_total = max(1, len(data["elements"]))

        # First pass: parse every element in this tile into a footprint
        # entry (poly + tags) without building geometry yet. Elements
        # tagged building:part=* are rendered individually instead of
        # the building outline they sit inside (see the containment
        # pass below). This depends on fetch_osm_data's Overpass query
        # actually requesting building:part ways -- if it doesn't, no
        # entry will ever have is_part=True and behavior is identical
        # to before: every element renders as a stand-alone building.
        tile_entries = []
        for i, element in enumerate(data["elements"]):
            if _ov.active and i % max(1, _tile_total // 20) == 0:
                _elem_frac = ((_cntr - 1) + i / _tile_total) / _maxcntr
                _ov.set_fetch_progress("buildings", 0.15 + 0.60 * _elem_frac)
            relation_rings = None
            if element["type"] == "relation":
                # Stitch every outer member way into closed rings (an outline
                # is often split across several ways -- taking just the first
                # one left an open fragment and the building vanished), and
                # every inner way into the courtyard holes. An empty role is
                # treated as outer, per the multipolygon convention.
                outer_nodes, inner_nodes = [], []
                first_way = None
                for member in element.get("members", []):
                    if member.get("type") != "way":
                        continue
                    way = ways_by_id.get(member["ref"])
                    if way is None:
                        continue
                    if member.get("role") == "inner":
                        inner_nodes.append(way.get("nodes", []))
                    elif member.get("role", "") in ("outer", ""):
                        outer_nodes.append(way.get("nodes", []))
                        if first_way is None:
                            first_way = way
                if first_way is None:
                    continue
                relation_rings = (
                    _stitch_node_rings(outer_nodes),
                    _stitch_node_rings(inner_nodes),
                )
                node_ids = ()
                # Use the relation's tags, falling back to the outer way's.
                tags = element.get("tags") or first_way.get("tags", {})
            elif element["type"] == "way":
                node_ids = element.get("nodes", [])
                tags = element.get("tags", {})
            else:
                continue

            # A way/relation whose nodes straddle two prefetch cells is
            # returned in full by both -- skip it the second time so it
            # isn't appended into b_verts/b_faces twice (see _seen_element_ids).
            _elem_key = (element["type"], element["id"])
            if _elem_key in _seen_element_ids:
                continue
            _seen_element_ids.add(_elem_key)

            is_part = "building:part" in tags
            if not is_part and "building" not in tags:
                continue
            # Built through its relation instead (see _building_relation_ways).
            if (
                element["type"] == "way"
                and not is_part
                and element["id"] in _building_relation_ways
            ):
                continue

            def ring_xy(ids):
                """2D footprint coords of a node-id ring from cached node_xy."""
                return [node_xy[nid][:2] for nid in ids if nid in node_xy]

            if relation_rings is None:
                footprint = ring_xy(node_ids)
                if len(footprint) < 3:
                    continue
                poly = g2d.xy_ring_to_polygon(footprint)
            else:
                outer_rings, inner_rings = relation_rings
                poly = g2d.union(g2d.xy_ring_to_polygon(ring_xy(r)) for r in outer_rings)
                holes = g2d.union(g2d.xy_ring_to_polygon(ring_xy(r)) for r in inner_rings)
                if poly is not None and holes is not None:
                    poly = g2d.validate(g2d.subtract(poly, holes))
            if poly is None or poly.is_empty:
                continue
            if data is not _drawn_data and drawn.replaced(poly, _drawn_outlines):
                continue

            # An explicit height tag is real surveyed/modeled data and always
            # wins; building:levels * 2.7m is only a fallback guess for
            # buildings with no height tag at all. Previously this was
            # backwards (levels always overrode height when present), which
            # under-measured buildings like 28 Liberty (height=248 but
            # building:levels=60 -> a wrong 162m) whenever a sibling
            # building:part lacked a levels tag and kept its own correct
            # height -- producing a mismatched, apparently "too tall" part.
            if tags.get("height") is not None:
                height = safe_float_height(tags.get("height"))
            else:
                levels = safe_float_height(tags.get("building:levels", 0))
                height = levels * 2.7 if levels != 0 else float(default_height)
            min_height = safe_float_height(
                tags.get("min_height") or tags.get("building:min_height") or 0
            )

            roof_shape = (
                "tomb_pyramid"
                if tags.get("tomb") == "pyramid"
                else tags.get("roof:shape")
            )
            _entries_seen += 1
            _roof_shape_counts[roof_shape or "flat"] += 1
            if is_part:
                _is_part_count += 1
            if tags.get("roof:height") is not None:
                _has_roof_height_tag += 1
            roof_height_tag = tags.get("roof:height")
            if roof_height_tag is not None:
                roof_height = (
                    safe_float_height(roof_height_tag)
                    * 0.002
                    * scaleHor
                    * b_height_mult
                )
            else:
                # Clamp at 25 m so a skyscraper tagged pyramidal doesn't
                # get a cap hundreds of metres tall.
                roof_height = (
                    min(height * 0.3, 25.0) * 0.002 * scaleHor * b_height_mult
                )
            roof_angle = None
            if tags.get("roof:angle") is not None:
                try:
                    roof_angle = float(tags["roof:angle"])
                except (ValueError, TypeError):
                    roof_angle = None
            roof_direction = None
            if tags.get("roof:direction") is not None:
                try:
                    roof_direction = float(tags["roof:direction"])
                except (ValueError, TypeError):
                    roof_direction = None

            z_offset = height * 0.002 * scaleHor * b_height_mult
            z_min_offset = min_height * 0.002 * scaleHor * b_height_mult

            # Validate the footprint and clip it to the map shape in 2D.
            # validate() repairs self-touching OSM outlines; the clip keeps
            # buildings from spilling past the map edge.
            clipped_by_edge = False
            if map_fp is not None:
                full_area = poly.area
                poly = g2d.validate(poly.intersection(map_fp))
                if poly is not None and not poly.is_empty:
                    clipped_by_edge = poly.area < full_area * 0.999
            if poly is None or poly.is_empty:
                continue

            tile_entries.append(
                {
                    "poly": poly,
                    "is_part": is_part,
                    "z_offset": z_offset,
                    "z_min_offset": z_min_offset,
                    "roof_shape": roof_shape,
                    "roof_height": roof_height,
                    "roof_angle": roof_angle,
                    "roof_direction": roof_direction,
                    "roof_orientation": tags.get("roof:orientation"),
                    "building_type": tags.get("building"),
                    "clipped_by_edge": clipped_by_edge,
                }
            )

        # Second pass: a base building outline that a building:part
        # sits inside is skipped in favor of rendering its parts
        # individually (otherwise you'd get a solid block AND the
        # detailed parts overlapping it). A building with no parts
        # (the common case today) renders exactly as before.
        # Uses an STRtree bbox query per base instead of an O(bases *
        # parts) brute-force scan -- with tens of thousands of
        # buildings in one tile (e.g. a dense city-center marathon
        # route) the brute-force version could mean billions of
        # shapely .contains() calls and looked like a hang.
        parts = [e for e in tile_entries if e["is_part"]]
        bases = [e for e in tile_entries if not e["is_part"]]
        if parts:
            from shapely.strtree import STRtree

            part_polys = [p["poly"] for p in parts]
            part_reps = [p.representative_point() for p in part_polys]
            tree = STRtree(part_reps)
            # Parts are often mapped for only some of a building (e.g.
            # Dresden's Residenzschloss: 16 towers/wings covering ~13% of
            # it), so a base with parts still renders whatever its parts
            # leave uncovered -- flat-roofed, since its own roof shape was
            # modelled for the whole outline. The erode/dilate drops the
            # thin slivers left along part edges when parts DO tile the
            # outline, anything narrower than the min printable size.
            _sliver = math.sqrt(min_area) / 2.0
            remainders = []
            for b in bases:
                # predicate kwarg is broken in Blender's Shapely build --
                # bbox-only query then filter manually (see terrain.py).
                inside = [
                    part_polys[int(idx)]
                    for idx in tree.query(b["poly"])
                    if b["poly"].contains(part_reps[int(idx)])
                ]
                b["has_parts"] = bool(inside)
                rest = _uncovered_by_parts(b["poly"], inside, _sliver) if inside else None
                if rest is None:
                    continue
                remainders.append(
                    {**b, "poly": rest, "roof_shape": None, "has_parts": False}
                )
        else:
            remainders = []
            for b in bases:
                b["has_parts"] = False
        render_entries = (
            parts + [b for b in bases if not b["has_parts"]] + remainders
        )

        if _ov.active:
            _ov.update(
                message=f"Buildings: tile {_cntr}/{_maxcntr} — creating {n_buildings} buildings…"
            )

        # Each (clipped) polygon part becomes its own manifold volume.
        # This triangulation/extrusion loop is the actual heavy cost for
        # large tiles, so it gets its own progress slice (0.75-0.98)
        # instead of silently running after the 0.75 parsing checkpoint.
        _n_render = max(1, len(render_entries))
        for _ri, entry in enumerate(render_entries):
            if _ov.active and _ri % max(1, _n_render // 20) == 0:
                _render_frac = ((_cntr - 1) + _ri / _n_render) / _maxcntr
                _ov.set_fetch_progress("buildings", 0.75 + 0.23 * _render_frac)
            for part in g2d.iter_polygons(entry["poly"], min_area=min_area):
                # A building cut off by the map edge keeps only what's left
                # on the map, often a thin pillar or sliver: drop a piece no
                # wider than the min footprint anywhere (eroding it by half
                # that width leaves nothing).
                if (
                    entry["clipped_by_edge"]
                    and min_side > 0
                    and part.buffer(-min_side / 2.0, join_style="mitre").is_empty
                ):
                    continue
                _parts_kept += 1
                _puzzle_footprints.append(
                    {
                        "poly": part,
                        "z_offset": entry["z_offset"],
                        "z_min_offset": entry["z_min_offset"],
                        "roof_shape": entry["roof_shape"],
                        "roof_height": entry["roof_height"],
                        "roof_angle": entry["roof_angle"],
                        "roof_direction": entry["roof_direction"],
                        "roof_orientation": entry["roof_orientation"],
                        "building_type": entry["building_type"],
                    }
                )
                _append_building(
                    part,
                    entry["z_offset"],
                    _sample_z,
                    b_verts,
                    b_faces,
                    roof_shape=entry["roof_shape"],
                    roof_height=entry["roof_height"],
                    roof_angle=entry["roof_angle"],
                    roof_direction=entry["roof_direction"],
                    roof_orientation=entry["roof_orientation"],
                    z_min_offset=entry["z_min_offset"],
                    building_type=entry["building_type"],
                )

        _t_geom += time.time() - _t0

    print(
        f"[TP3D buildings] fetch={_t_fetch:.1f}s  convert={_t_convert:.1f}s  "
        f"geometry(clip+earcut+raycast)={_t_geom:.1f}s"
    )
    print(
        f"[TP3D buildings] DIAGNOSTIC: {_entries_seen} tagged elements parsed, "
        f"{_is_part_count} building:part, {_has_roof_height_tag} with roof:height tag, "
        f"{_parts_kept} footprints survived el_bMinPrintMM={bpy.context.scene.tp3d.el_bMinPrintMM} cull. "
        f"roof:shape distribution: {dict(_roof_shape_counts)}"
    )
    if _ov.active:
        _ov.set_fetch_progress("buildings", 0.985)
        _ov.update(message="Buildings: building mesh…")
    _t0 = time.time()
    remove_objects(wall_obj)

    global _puzzle_buildings_data
    _puzzle_buildings_data = (_puzzle_footprints, _sample_z)

    if not b_verts:
        return None if _fetch_failed else BUILDINGS_EMPTY

    obj = buildings_object(map, b_verts, b_faces, "Buildings")
    if _ov.active:
        _ov.set_fetch_progress("buildings", 1.0)

    print(
        f"[TP3D buildings] final mesh build ({len(b_verts)} verts) took {time.time() - _t0:.1f}s"
    )
    return obj


def buildings_object(map_obj, b_verts, b_faces, name):
    """One object of all the buildings in *b_verts* (world space)."""
    # b_verts are float64, but mesh vertices are float32 -- at real-world map
    # locations that snaps them to a ~0.06 mm grid and makes edges clipped
    # along the map outline zigzag. Store them relative to the map instead.
    _off = map_obj.matrix_world.translation
    _ox, _oy = float(_off.x), float(_off.y)
    mesh = bpy.data.meshes.new("building_mesh")
    mesh.from_pydata([(x - _ox, y - _oy, z) for x, y, z in b_verts], [], b_faces)
    mesh.update(calc_edges=True)

    obj = bpy.data.objects.new(name, mesh)
    obj.location = (_ox, _oy, 0.0)
    bpy.context.collection.objects.link(obj)

    mesh.validate(verbose=False)
    mesh.update(calc_edges=True)
    bpy.context.view_layer.update()

    for poly in mesh.polygons:
        poly.use_smooth = False  # flat shading for buildings

    recalculateNormals(obj)

    obj.data.materials.clear()
    obj.data.materials.append(bpy.data.materials.get("BUILDINGS"))

    obj["Object type"] = "BUILDINGS"
    obj["ExportGroup"] = 1
    return obj
