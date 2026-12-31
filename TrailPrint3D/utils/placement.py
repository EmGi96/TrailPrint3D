"""Text and SVG on top of a map (operators.finish_text_placement /
finish_svg_placement): painted onto whatever is seen from above, cut into the
ground, or set into it as a part of its own.

The ground is the map and everything set into it (ocean, forest, ...). What
stands on it -- roads, the trail, buildings, trees, pins -- stays whole, and
the shape leaves it out; only Paint colors its top.

2D shapes are Shapely areas in the map's frame: world XY minus the map's
location, which can be far from the world origin. Heights are world Z."""

import math
from collections import Counter

import bmesh  # type: ignore
import bpy  # type: ignore
import numpy as np
from bpy.app.translations import pgettext_rpt as _rpt
from mathutils import Matrix, Vector  # type: ignore
from mathutils.bvhtree import BVHTree  # type: ignore

from .. import constants as const
from . import geometry2d as _g2d

SEM = "singleColorMode_remesh"
MEM = "multiExtruder"
NEGATIVE = "negative"
PAINT = "paint"

# Object types that stand on the map: only Paint touches them.
_STANDING = {"ROADS", "TRAIL", "BUILDINGS", "TREES", "PIN"}
# Never part of the ground, never painted from above.
_NOT_ON_MAP = {"PLATE", "SHELL", "HOLDER", "TEXT", "CONNECTOR"}
# Printed with the piece they stand on, not in a cutout of their own.
_ON_PIECE = {"BUILDINGS", "TREES"}

_LEVEL = 2e-3  # mm: tops this close in height are both seen
_CLEAR = 2e-3  # mm between an area and the edge of what covers the rest, so no cut runs along a wall
_HAIRLINE = 0.01  # mm: half the width up to which a leftover strip is dropped
_MAX_GAP = 1.5  # mm: the widest printing gap looked for around a piece
_FLOOR_LEVEL = 0.05  # mm: how far such a gap's floor may lie above the piece's bottom
_MIN_AREA = 1e-3  # mm²
_UP = 0.01  # flatter than this counts as facing up

_STANDING_CLEAR = 0.02  # mm between the shape and what stands on the map
_THIN = 0.1  # mm: half the width up to which what is left beside a road is dropped
_EDGE = 0.15  # mm: this close to an area's edge its height isn't measured
_FILM = 0.01  # mm an area reaches into the gap around a separate piece
_SLIVER = 0.02  # mm
_SPECK = 0.02  # mm³: smaller bits can't be printed
_LAYER_FLOOR = 0.2  # mm of the map that stay under a layer
_PART_FLOOR = 0.4  # mm a cut leaves at least of a separate piece's bottom: two layers
_PART_MIN = 0.4  # mm: a Single Extruder part's thickness at its lowest spot over a hole
_LOWERED_WIDER = 0.03  # mm: the lowered map is wider, so its walls don't lie on the map's own
_CUT_DEPTH = 1.0  # mm
_SAME = 1e-4  # mm: points this close are one


def _grow(geom, by, round_=False):
    if by == 0 or geom.is_empty:
        return geom
    return geom.buffer(by, quad_segs=8) if round_ else geom.buffer(by, join_style="mitre")


def _union(geoms):
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    if not geoms:
        return _g2d.Polygon()
    return _g2d.validate(_g2d.union(geoms))


def _areas(geom):
    """Only the polygons of *geom*: cutting along a shared line leaves lines."""
    return geom if geom.geom_type in ("Polygon", "MultiPolygon") else _union(list(_g2d.iter_polygons(geom)))


def _has_area(geom, least=_MIN_AREA):
    return geom is not None and not geom.is_empty and geom.area > least


def _group(obj):
    try:
        return int(obj.get("ExportGroup", 1))
    except (TypeError, ValueError):
        return 1


def _stands_on_piece(obj):
    from .trail_strips import PART_OF_KEY

    kind = obj.get("Object type")
    return kind in _ON_PIECE or (kind == "TRAIL" and PART_OF_KEY in obj)


def _is_ground(obj):
    return obj.get("Object type") not in _STANDING


# ── Meshes ──────────────────────────────────────────────────────────────


def _triangles(obj, origin):
    """(T, 3, 3) corners of *obj*'s triangles in the map's frame."""
    mesh = obj.data
    mesh.calc_loop_triangles()
    co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", tris)
    mw = np.array(obj.matrix_world, dtype=np.float64)
    points = co.reshape(-1, 3).astype(np.float64) @ mw[:3, :3].T + mw[:3, 3]
    points[:, 0] -= origin.x
    points[:, 1] -= origin.y
    return points[tris.reshape(-1, 3)]


def _z_range(obj):
    zs = [(obj.matrix_world @ Vector(c)).z for c in obj.bound_box]
    return min(zs), max(zs)


def _islands(mesh):
    """The number of the loose part every vertex of *mesh* belongs to."""
    count = len(mesh.vertices)
    edges = np.empty(len(mesh.edges) * 2, dtype=np.int32)
    mesh.edges.foreach_get("vertices", edges)
    a, b = edges.reshape(-1, 2).T
    label = np.arange(count)
    while True:
        low = np.minimum(label[a], label[b])
        new = label.copy()
        np.minimum.at(new, label[a], low)
        np.minimum.at(new, label[b], low)
        new = new[new]
        if np.array_equal(new, label):
            return label
        label = new


def _drop_islands(obj, unwanted):
    """Remove the loose parts of *obj* for which unwanted(volume, lowest z,
    highest z) holds -- never all of them. True if some went."""
    mesh = obj.data
    if not mesh.polygons:
        return False
    tris = _triangles(obj, obj.matrix_world.translation)
    corner = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", corner)
    label = _islands(mesh)
    names, of_tri = np.unique(label[corner.reshape(-1, 3)[:, 0]], return_inverse=True)
    if len(names) < 2:
        return False
    volume = np.zeros(len(names))
    np.add.at(volume, of_tri, np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])) / 6.0)
    low, high = np.full(len(names), np.inf), np.full(len(names), -np.inf)
    np.minimum.at(low, of_tri, tris[:, :, 2].min(axis=1))
    np.maximum.at(high, of_tri, tris[:, :, 2].max(axis=1))
    gone = [n for n, v, z0, z1 in zip(names, volume, low, high) if unwanted(v, z0, z1)]
    if not gone or len(gone) == len(names):
        return False
    drop = np.isin(label, gone)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.verts[i] for i in np.flatnonzero(drop)], context="VERTS")
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    return True


def _without_specks(obj):
    """Drop the bits too small to print that cuts along steep ground leave."""
    # A hollow inside a solid has a negative volume: not a speck.
    _drop_islands(obj, lambda volume, _z0, _z1: abs(volume) < _SPECK)


class _Border:
    """The outline of an area as single straight lines, quick to look up."""

    def __init__(self, area):
        import shapely

        self.corners = shapely.get_coordinates(area.boundary)
        runs = [np.array(ring.coords)[:, :2] for poly in _g2d.iter_polygons(area)
                for ring in (poly.exterior, *poly.interiors)]
        self.lines = shapely.linestrings(np.concatenate([np.stack([r[:-1], r[1:]], axis=1) for r in runs]))
        self.tree = shapely.STRtree(self.lines)
        self.corner_tree = shapely.STRtree(shapely.points(self.corners))

    def crossing(self, geoms):
        """{index in *geoms*: [the bits of the outline in it]}"""
        import shapely

        found = {}
        at, line = self.tree.query(geoms, predicate="intersects")
        for i, bit in zip(at.tolist(), shapely.intersection(self.lines[line], geoms[at])):
            if not bit.is_empty:
                found.setdefault(i, []).append(bit)
        return found


def _split_edges(bm, faces, at, border):
    """A new vertex wherever *border* crosses an edge of *faces*. *at*: a
    vertex's 2D place."""
    import shapely

    edges = list({e for f in faces for e in f.edges})
    ends = [(at(e.verts[0]), at(e.verts[1])) for e in edges]
    lines = shapely.linestrings(np.array(ends))
    # Corners of the border that lie on an edge, give or take a hair.
    beside = {}
    for i, k in zip(*border.corner_tree.query(lines, predicate="dwithin", distance=_SAME)):
        beside.setdefault(int(i), []).append(border.corners[k])
    crossing = border.crossing(lines)
    for i, (edge, (a, b)) in enumerate(zip(edges, ends)):
        length = math.dist(a, b)
        if length < 2 * _SAME:
            continue
        spots = [math.dist(a, xy) for xy in (*shapely.get_coordinates(crossing.get(i, [])), *beside.get(i, ()))]
        start, done, last = edge.verts[0], 0.0, edge.verts[1]
        for t in sorted(spots):
            if t - done < _SAME or length - t < _SAME:
                continue
            _edge, start = bmesh.utils.edge_split(edge, start, (t - done) / (length - done))
            edge = next(e for e in start.link_edges if e.other_vert(start) == last)
            done = t


def _sides(tri):
    return [frozenset((tri[i], tri[i - 1])) for i in range(len(tri))]


def _split_face(bm, face, at, across, place):
    """Replace *face* by triangles that follow the lines *across* it: the new
    faces, or None (nothing changed) if that can't be done cleanly. *place*:
    (x, y, z) in the map's frame to a vertex position."""
    from mathutils.geometry import delaunay_2d_cdt  # type: ignore

    ring = list(face.verts)
    flat = [at(v) for v in ring]
    count = len(ring)
    points = [Vector(p) for p in flat]
    known = {}  # rounded place -> index in points, for the border's own points
    lines = set()

    def index_of(xy):
        near = min(range(count), key=lambda i: math.dist(flat[i], xy))
        if math.dist(flat[near], xy) < 2 * _SAME:
            return near
        key = (round(xy[0] / _SAME), round(xy[1] / _SAME))
        if key not in known:
            known[key] = len(points)
            points.append(Vector(xy))
        return known[key]

    for part in across:
        if part.geom_type != "LineString":
            continue
        run = [index_of(xy[:2]) for xy in part.coords]
        for i, k in zip(run, run[1:]):
            if i != k and not (i < count and k < count and (i - k) % count in (1, count - 1)):
                lines.add((min(i, k), max(i, k)))
    if not lines:
        return None
    spots, _edges, tris, came_from, *_rest = delaunay_2d_cdt(points, sorted(lines), [list(range(count))], 1, 1e-6)
    corner, used = [], set()
    for source in came_from:
        own = [i for i in source if i < count]
        if len(own) > 1:
            return None
        corner.append(own[0] if own else None)
        used.update(own)
    if len(used) < count:
        return None
    ring_sides = {frozenset((i, (i + 1) % count)) for i in range(count)}
    at_corner = {i: k for k, i in enumerate(corner) if i is not None}
    ring_sides = {frozenset(at_corner[i] for i in side) for side in ring_sides}
    while True:
        sides = Counter(side for t in tris for side in _sides(t))
        # A flat triangle on points in a line: it lies outside the face.
        inside = [t for t in tris if all(sides[s] == 2 or s in ring_sides for s in _sides(t))]
        if len(inside) == len(tris):
            break
        tris = inside
    if not tris or any(sides[s] != 1 for s in ring_sides):
        return None
    normal = face.normal
    middle = face.calc_center_median()
    slot, smooth = face.material_index, face.smooth
    verts = [ring[i] if i is not None else bm.verts.new(place(spots[k], normal, middle)) for k, i in enumerate(corner)]
    bm.faces.remove(face)  # its edges stay
    made = []
    for tri in tris:
        a, b, c = (spots[i] for i in tri[:3])
        turn = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)
        made.append(bm.faces.new([verts[i] for i in (tri if turn > 0 else reversed(tri))]))
        made[-1].material_index, made[-1].smooth = slot, smooth
    for vert, i in zip(verts, corner):
        if i is None and not vert.link_faces:
            bm.verts.remove(vert)
    return made


class _Top:
    """The upward faces of an object inside a region."""

    def __init__(self, obj, region, origin):
        import shapely

        self.obj = obj
        x0, y0, x1, y1 = region.bounds
        tris = _triangles(obj, origin)
        near = (
            (tris[:, :, 0].max(axis=1) >= x0) & (tris[:, :, 0].min(axis=1) <= x1)
            & (tris[:, :, 1].max(axis=1) >= y0) & (tris[:, :, 1].min(axis=1) <= y1)
        ) if len(tris) else np.zeros(0, dtype=bool)
        self.all = tris[near]
        # Rays start close by: from far away they lose precision.
        self.low = self.all[:, :, 2].min() - 1.0 if len(self.all) else 0.0
        self.high = self.all[:, :, 2].max() + 1.0 if len(self.all) else 0.0
        normal = np.cross(self.all[:, 1] - self.all[:, 0], self.all[:, 2] - self.all[:, 0])
        length = np.linalg.norm(normal, axis=1)
        self.bvh = BVHTree.FromPolygons(
            self.all.reshape(-1, 3).tolist(),
            [(i, i + 1, i + 2) for i in range(0, len(self.all) * 3, 3)],
        ) if len(self.all) else None
        up = (normal[:, 2] > 1e-10) & (normal[:, 2] > _UP * length)
        self.down = self.all[(normal[:, 2] < -1e-10) & (normal[:, 2] < -_UP * length)]
        tris = self.all[up]
        # Only what is seen from above, not the floor under an overhang.
        seen = [self.top_at(*t[:, :2].mean(axis=0)) for t in tris]
        self.tris = tris[[s is None or t[:, 2].mean() > s - 1e-3 for t, s in zip(tris, seen)]] if len(tris) else tris
        self.polys = shapely.polygons(self.tris[:, :, :2]) if len(self.tris) else np.empty(0, dtype=object)
        self.foot = _union(self.polys).intersection(region) if len(self.tris) else _g2d.Polygon()

    def top_at(self, x, y):
        if self.bvh is None:
            return None
        hit = self.bvh.ray_cast(Vector((x, y, self.high)), Vector((0.0, 0.0, -1.0)))[0]
        return None if hit is None else hit.z

    def bottom_at(self, x, y):
        if self.bvh is None:
            return None
        hit = self.bvh.ray_cast(Vector((x, y, self.low)), Vector((0.0, 0.0, 1.0)))[0]
        return None if hit is None else hit.z

    def lowest_in(self, area):
        """The lowest height of the surface inside *area*, or None."""
        low = None
        for i in _hits(self.polys, area):
            part = self.polys[i].intersection(area)
            plane = _plane(self.tris[i])
            for x, y in _corners(part):
                z = plane[0] * x + plane[1] * y + plane[2]
                low = z if low is None else min(low, z)
        return low


def _hits(polys, area):
    """Indices of *polys* that share an area with *area*."""
    import shapely

    if not len(polys) or area.is_empty:
        return []
    shapely.prepare(area)
    return np.flatnonzero(shapely.intersects(area, polys)).tolist()


def _plane(tri):
    """(a, b, c) with z = a x + b y + c on the triangle."""
    normal = np.cross(tri[1] - tri[0], tri[2] - tri[0])
    a, b = -normal[0] / normal[2], -normal[1] / normal[2]
    return a, b, tri[0][2] - a * tri[0][0] - b * tri[0][1]


def _corners(geom):
    return [c[:2] for poly in _g2d.iter_polygons(geom) for c in poly.exterior.coords]


def _where_positive(poly, plane):
    """The part of the convex *poly* where a x + b y + c > 0, or None."""
    ring = list(poly.exterior.coords)[:-1]
    value = [plane[0] * x + plane[1] * y + plane[2] for x, y in ring]
    if min(value) >= 0:
        return poly if max(value) > 0 else None
    if max(value) <= 0:
        return None
    kept = []
    for i, (p, v) in enumerate(zip(ring, value)):
        q, w = ring[(i + 1) % len(ring)], value[(i + 1) % len(ring)]
        if v > 0:
            kept.append(p)
        if (v > 0) != (w > 0):
            t = v / (v - w)
            kept.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
    return _g2d.Polygon(kept) if len(kept) > 2 else None


def _covered(below, above):
    """Where *above* lies over *below*, or None."""
    import shapely

    both = below.foot.intersection(above.foot)
    if not _has_area(both):
        return None
    # Mostly one lies on the other: compare a sample first.
    higher = lower = False
    spots = [t[:, :2].mean(axis=0) for top in (below, above) for t in top.tris]
    for x, y in spots[:: max(1, len(spots) // 2000)]:
        a, b = above.top_at(x, y), below.top_at(x, y)
        if a is None or b is None:
            continue
        higher |= a > b + _LEVEL
        lower |= b > a + _LEVEL
        if higher and lower:
            break
    if higher != lower:
        return both if higher else None
    if not higher:
        return None
    parts = []
    i_above, i_below = shapely.STRtree(below.polys).query(above.polys, predicate="intersects")
    shared = shapely.intersection(above.polys[i_above], below.polys[i_below])
    for a, b, poly in zip(i_above, i_below, shared):
        if poly.geom_type != "Polygon" or poly.area < 1e-9:
            continue
        pa, pb = _plane(above.tris[a]), _plane(below.tris[b])
        part = _where_positive(poly, (pa[0] - pb[0], pa[1] - pb[1], pa[2] - pb[2] - _LEVEL))
        if part is not None:
            parts.append(part)
    over = _union(parts).intersection(both)
    return over if _has_area(over) else None


def _gap_floor(ground, piece):
    """The floor of the printing gap around a *piece* printed apart from the
    map: seen from above, but deep in the map, level with the piece's bottom.
    None when there is none."""
    from shapely.ops import nearest_points

    if _group(piece.obj) != 0 or _stands_on_piece(piece.obj) or piece.foot.is_empty:
        return None
    near = _grow(piece.foot, _MAX_GAP, round_=True).difference(piece.foot).intersection(ground.foot)
    if not _has_area(near):
        return None
    floors = []
    for i in _hits(ground.polys, near):
        part = ground.polys[i].intersection(near)
        if part.is_empty or part.area < 1e-9:
            continue
        at = part.representative_point()
        plane = _plane(ground.tris[i])
        z = plane[0] * at.x + plane[1] * at.y + plane[2]
        edge = nearest_points(piece.foot, at)[0]
        length = math.hypot(edge.x - at.x, edge.y - at.y) or 1.0
        for step in (0.02, 0.1):
            bottom = piece.bottom_at(
                edge.x + (edge.x - at.x) / length * step, edge.y + (edge.y - at.y) / length * step
            )
            if bottom is not None:
                if z < bottom + _FLOOR_LEVEL:
                    floors.append(part)
                break
    return _union(floors) if floors else None


# ── Placing ─────────────────────────────────────────────────────────────


class _Placer:
    """One shape on one map."""

    def __init__(self, context, map_obj, shape, region, what):
        self.context = context
        self.map = map_obj
        self.shape = shape  # the Text / SVG object: becomes the part
        self.what = what
        context.view_layer.update()
        self.origin = map_obj.matrix_world.translation.copy()
        self.region = region
        self.parts = self._parts_on_map()
        self.outline = self._outline()
        self.closed = {}
        self.used = False

    # The scene

    def _parts_on_map(self):
        from ..post_process import find_companions  # deferred: post_process imports the generators' code

        return [
            o for o in find_companions(self.context, [self.map])
            if o is not self.shape and o.type == "MESH" and o.data.polygons
            and o.get("Object type") not in _NOT_ON_MAP
            and (o.get("Object type") != "MAP" or o.get("IsMountainPiece"))
        ]

    def _outline(self):
        from shapely import affinity

        from .outline import get_bottom_outline

        outline = get_bottom_outline(self.map)
        if outline is None or outline.is_empty:
            return None
        m = self.map.matrix_world
        return _g2d.validate(affinity.affine_transform(outline, [m[0][0], m[0][1], m[1][0], m[1][1], 0.0, 0.0]))

    def _is_closed(self, obj):
        from .mesh_ops import is_mesh_manifold

        if obj.name not in self.closed:
            self.closed[obj.name] = is_mesh_manifold(obj)
        return self.closed[obj.name]

    def usable(self):
        """Whether the map is a clean solid these cuts work on."""
        return self.outline is not None and self._is_closed(self.map)

    def _copy(self, obj, name):
        copy = obj.copy()
        copy.data = obj.data.copy()
        copy.name = name
        self.context.collection.objects.link(copy)
        copy.hide_viewport = False
        self.closed[copy.name] = self._is_closed(obj)
        return copy

    def _drop(self, *objs):
        for obj in objs:
            if obj is None:
                continue
            mesh = obj.data
            self.closed.pop(obj.name, None)
            bpy.data.objects.remove(obj, do_unlink=True)
            if mesh is not None and mesh.users == 0:
                bpy.data.meshes.remove(mesh)

    def _column(self, area, low, high, like=None):
        """A prism over *area*, in *like*'s first material. None if empty."""
        from shapely.affinity import translate

        from .mesh_ops import prism_object

        if not _has_area(area, 0.0) or high <= low:
            return None
        world = translate(area, xoff=self.origin.x, yoff=self.origin.y)
        prism = prism_object("TP3D_Placement", world, low, high, (self.origin.x, self.origin.y, self.origin.z))
        if prism is not None and like is not None and like.data.materials:
            prism.data.materials.append(like.data.materials[0])
        return prism

    def _boolean(self, obj, tool, operation):
        """Boolean *obj* with *tool*, each face keeping its own material."""
        if tool is None or not tool.data.polygons:
            if operation == "INTERSECT":
                obj.data.clear_geometry()
            return
        clean = self._is_closed(obj) and self._is_closed(tool)
        hidden = obj.hide_viewport
        obj.hide_viewport = False
        mod = obj.modifiers.new(name="Boolean", type="BOOLEAN")
        mod.object = tool
        mod.operation = operation
        mod.solver = "MANIFOLD" if clean else "EXACT"
        if hasattr(mod, "material_mode"):
            mod.material_mode = "TRANSFER"
        self.context.view_layer.objects.active = obj
        with self.context.temp_override(object=obj, active_object=obj, selected_objects=[obj]):
            bpy.ops.object.modifier_apply(modifier=mod.name)
        obj.hide_viewport = hidden

    def _cut(self, obj, tool):
        """Cut *tool* out of *obj*; what nothing is left of goes. True if it
        changed."""
        before = len(obj.data.vertices), len(obj.data.polygons)
        slots = len(obj.data.materials)
        wall = bpy.data.materials.new("TP3D_CutWall") if slots > 1 and tool is not None else None
        surface = None
        if wall is not None:
            surface = self._surface_materials(obj, tool)
            # The first material is only the prism's own: the lowered map in it brings its own along.
            tool.data.materials[0] = wall
        self._boolean(obj, tool, "DIFFERENCE")
        changed = before != (len(obj.data.vertices), len(obj.data.polygons))
        if not obj.data.polygons:
            if obj is not self.map:
                self.parts.remove(obj)
                self._drop(obj)
            if wall is not None:
                bpy.data.materials.remove(wall)
            return True
        if changed and obj is not self.map:
            _without_specks(obj)
        if wall is not None:
            self._color_walls(obj, wall, surface)
            bpy.data.materials.remove(wall)
        self._tidy_slots(obj, slots)
        return changed

    def _surface_materials(self, obj, tool):
        """(BVH, material per face) of *obj*'s upward faces around *tool*."""
        mesh = obj.data
        tris = _triangles(obj, self.origin)
        index = np.empty(len(mesh.loop_triangles), dtype=np.int32)
        mesh.loop_triangles.foreach_get("material_index", index)
        spots = _triangles(tool, self.origin).reshape(-1, 3)
        low, high = spots.min(axis=0), spots.max(axis=0)
        near = ((tris[:, :, :2].max(axis=1) >= low[:2] - 0.1) & (tris[:, :, :2].min(axis=1) <= high[:2] + 0.1)).all(axis=1)
        near &= np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])[:, 2] > 1e-10
        tris = tris[near]
        bvh = BVHTree.FromPolygons(
            tris.reshape(-1, 3).tolist(), [(i, i + 1, i + 2) for i in range(0, len(tris) * 3, 3)]
        ) if len(tris) else None
        return bvh, index[near].tolist(), high[2] + 1.0

    def _color_walls(self, obj, wall, surface):
        """The walls of a cut take the material of the surface they were cut
        into."""
        materials = obj.data.materials
        at = next((i for i, m in enumerate(materials) if m == wall), -1)
        if at < 0:
            return
        bvh, index, above = surface
        mw = obj.matrix_world
        for poly in obj.data.polygons:
            if poly.material_index != at:
                continue
            spot = mw @ poly.center
            hit = bvh.ray_cast(
                Vector((spot.x - self.origin.x, spot.y - self.origin.y, above)), Vector((0.0, 0.0, -1.0))
            )[2] if bvh is not None else None
            poly.material_index = index[hit] if hit is not None else 0
        if at == len(materials) - 1:
            materials.pop(index=at)

    @staticmethod
    def _tidy_slots(obj, slots):
        """Take empty material slots a boolean added away again."""
        materials = obj.data.materials
        while len(materials) > max(slots, 1) and materials[-1] is None:
            materials.pop(index=len(materials) - 1)

    def _lowered(self, obj, by):
        """A copy of *obj*, *by* mm lower and a little wider."""
        copy = self._copy(obj, "TP3D_Lowered")
        mesh = copy.data
        co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", co)
        points = co.reshape(-1, 3).astype(np.float64)
        low, high = points.min(axis=0), points.max(axis=0)
        middle, size = (low + high) / 2, np.maximum(high - low, 1e-6)
        points[:, :2] = middle[:2] + (points[:, :2] - middle[:2]) * (1 + 2 * _LOWERED_WIDER / size[:2])
        mesh.vertices.foreach_set("co", points.astype(np.float32).ravel())
        mesh.update()
        copy.matrix_world = Matrix.Translation((0.0, 0.0, -by)) @ obj.matrix_world
        self.context.view_layer.update()
        return copy

    # Seen from above

    def _top_areas(self, region, only=lambda obj: True):
        """[(object, area)]: where in *region* nothing lies over each object.
        None when only the map is there."""
        tops = [_Top(o, region, self.origin) for o in self.parts if only(o)]
        tops = [t for t in tops if _has_area(t.foot)]
        if not tops:
            return None
        ground = _Top(self.map, region, self.origin)
        result = []
        for top in [ground, *tops]:
            hidden = [_covered(top, other) for other in [ground, *tops] if other is not top]
            if top is ground:
                hidden += [_gap_floor(ground, other) for other in tops]
            hidden = [h for h in hidden if h is not None]
            area = top.foot
            if hidden:
                rest = area.difference(_grow(_union(hidden), _CLEAR))
                # Without hairlines, such as along the map's edge beside a part that ends there.
                area = rest.intersection(_grow(_grow(rest, -_HAIRLINE), _HAIRLINE))
            area = _areas(area)
            if _has_area(area):
                result.append((top.obj, area))
        return result

    def _ground_areas(self, region, beyond_edge):
        """What is seen of the map and of each part set into it, with
        *beyond_edge* the shape's part past the map's edge, too."""
        areas = self._top_areas(region, _is_ground)
        if areas is None:
            return [(self.map, region)]
        outside = _grow(region.difference(self.outline), _CLEAR) if beyond_edge else None
        home = _group(self.map)
        result = []
        for obj, area in areas:
            # The area stops a hair before what covers the rest: walls would stay there.
            whole = _grow(area, _CLEAR)
            wide = _grow(area, _FILM)
            if _group(obj) == home:
                beside = [_grow(a, 2 * _CLEAR) for o, a in areas if o is not obj and _group(o) == home]
                if beside:
                    wide = wide.difference(_union(beside))
            whole = _union([whole, wide, outside])
            result.append((obj, _areas(whole.intersection(region).simplify(_CLEAR / 2))))
        return [(o, a) for o, a in result if _has_area(a)]

    def _beside_standing(self, gap):
        """The shape without what stands on the map, and without the slivers
        that leaves."""
        tp3d = self.context.scene.tp3d
        feet = []
        for obj in self.parts:
            if _is_ground(obj):
                continue
            margin = gap + _STANDING_CLEAR
            if _group(obj) == 0:  # in a slot of its own: the shape stops at that
                kind = obj.get("Object type")
                if kind == "ROADS":
                    margin += max(0.025, float(tp3d.el_sCutTolerance))
                elif kind == "TRAIL":
                    margin += max(0.025, float(tp3d.tolerance))
            top = _Top(obj, _grow(self.region, margin, round_=True), self.origin)
            if _has_area(top.foot, 0.0):
                feet.append(_grow(top.foot, margin, round_=True))
        if not feet:
            return self.region
        foot = _union(feet)
        kept = []
        for part in _g2d.iter_polygons(self.region):
            rest = part.difference(foot)
            if part.area - rest.area < 1e-6:
                kept.append(part)
            elif not rest.is_empty:
                kept.append(_grow(_grow(rest, -_THIN), _THIN).intersection(rest))
        return _union(kept)

    # Paint

    def paint(self, rgb8, material):
        areas = self._top_areas(self.region)
        if areas is None:
            areas = [(self.map, self.region)]
        painted = False
        for obj, area in areas:
            if obj.data.get("3mf_is_paint_texture"):
                from shapely.affinity import translate

                from .texture import bake_polygon_into_texture

                world = translate(area, xoff=self.origin.x, yoff=self.origin.y)
                if bake_polygon_into_texture(obj, world, rgb8, undo=True):
                    painted = True
                    continue
            painted |= self._paint_column(obj, area, material)
        return None if painted else self._nothing_there()

    def _paint_column(self, obj, area, material):
        """Color *obj*'s upward faces inside *area*; faces on its outline are
        split along it."""
        import shapely

        area = _areas(area)
        slots = obj.data.materials
        if not len(slots):
            slots.append(None)
        index = next((i for i, m in enumerate(slots) if m == material), -1)
        mw = obj.matrix_world.copy()
        turn = mw.to_3x3()
        back = turn.inverted()
        shift = mw.translation - self.origin  # small: world coordinates lose precision

        def spot_of(co):
            co = turn @ co + shift
            return co.x, co.y

        def at(vert):
            return spot_of(vert.co)

        def place(spot, normal, middle):
            # On the face's plane.
            up, on = turn @ normal, turn @ middle + shift
            z = on.z - (up.x * (spot.x - on.x) + up.y * (spot.y - on.y)) / up.z
            return back @ (Vector((spot.x, spot.y, z)) - shift)

        bm = bmesh.new()
        bm.from_mesh(obj.data)
        try:
            bm.normal_update()
            x0, y0, x1, y1 = area.bounds
            faces, rings = [], []
            for face in bm.faces:
                if (turn @ face.normal).z <= _UP:
                    continue
                ring = [at(v) for v in face.verts]
                xs, ys = [p[0] for p in ring], [p[1] for p in ring]
                if max(xs) > x0 and min(xs) < x1 and max(ys) > y0 and min(ys) < y1:
                    faces.append(face)
                    rings.append(_g2d.Polygon(ring))
            if not faces:
                return False
            shapely.prepare(area)
            whole = shapely.contains(area, rings)
            some = shapely.intersects(area, rings) & ~whole
            split = [f for f, s in zip(faces, some) if s]
            inside = [f for f, w in zip(faces, whole) if w]
            across = {}
            if split:
                border = _Border(area)
                _split_edges(bm, split, at, border)
                outlines = np.array([_g2d.Polygon([at(v) for v in face.verts]) for face in split])
                outlines[~shapely.is_valid(outlines)] = _g2d.Polygon()
                across = border.crossing(outlines)
            for i, face in enumerate(split):
                for bit in _split_face(bm, face, at, across.get(i, ()), place) or [face]:
                    if shapely.contains_xy(area, *spot_of(bit.calc_center_median())):
                        inside.append(bit)
            if not inside:
                return False
            if index < 0:
                slots.append(material)
                index = len(slots) - 1
            for face in inside:
                face.material_index = index
            bm.to_mesh(obj.data)
            obj.data.update()
            return True
        finally:
            bm.free()

    # Into the ground

    def cut_or_set(self, operation):
        tp3d = self.context.scene.tp3d
        gap = max(0.025, float(tp3d.toleranceElements)) if operation == SEM else 0.0
        free = self._beside_standing(gap)
        if not _has_area(free) or not _has_area(free.intersection(self.outline)):
            return _rpt(
                "{what} only lies on roads, the trail, buildings or trees, which stay whole."
            ).format(what=self.what)
        if operation == MEM:
            return self._set_layer(free, max(_LAYER_FLOOR, float(tp3d.elementShellThickness)))

        from .keep_edge import AREA_THIN, OuterEdge

        # The outer 1 mm stays whole: the recess ends there, a Single Extruder part a gap earlier.
        holes = self._underside_holes()
        edge = OuterEdge(
            _union([self.outline, *(_grow(h, 0.001) for h, _top in holes)]) if holes else self.outline,
            loose_bit=AREA_THIN * AREA_THIN,
        )
        inner = edge.piece(free, gap, AREA_THIN, "shape")
        if not _has_area(inner):
            return _rpt("{what} is too close to the map's edge.").format(what=self.what)
        # Around and above each hole this much of the map stays.
        kept = [(_grow(hole, _PART_FLOOR, round_=True), top + _PART_FLOOR) for hole, top in holes]
        if operation == NEGATIVE:
            return self._cut_in(inner, kept)
        return self._set_piece(inner, gap, kept)

    def _underside_holes(self):
        """[(area, ceiling z)] of the holes that are only sunk into the map's
        underside, such as magnet holes: they have no edge on top."""
        import shapely

        rings = [
            _g2d.Polygon(ring) for poly in _g2d.iter_polygons(self.outline) for ring in poly.interiors
        ]
        low, _high = _z_range(self.map)
        near = _grow(self.region, 5.0)
        tops = _Top(self.map, near, self.origin)
        found = []
        # The outline may leave them out or not: look for ceilings as well.
        above = tops.down[tops.down[:, :, 2].max(axis=1) > low + 0.05] if len(tops.down) else tops.down
        if len(above):
            ceilings = _union(shapely.polygons(above[:, :, :2]))
            middles = shapely.points(above[:, :, :2].mean(axis=1))
            for hole in _g2d.iter_polygons(_grow(_grow(ceilings, 1e-3), -1e-3)):
                inside = shapely.intersects(hole.buffer(0.01), middles)
                if hole.area > 0.01 and inside.any():
                    found.append((hole, float(above[inside][:, :, 2].max())))
        for ring in rings:
            if not ring.intersects(near):
                continue
            at = ring.representative_point()
            top = tops.top_at(at.x, at.y)
            if top is not None and not any(h.intersects(at) for h, _z in found):
                bottom = tops.bottom_at(at.x, at.y)
                found.append((ring, bottom if bottom is not None else low))
        return found

    def _nothing_there(self):
        return _rpt("{what} covers no part of the map's surface.").format(what=self.what)

    def _ground_objects(self):
        return [self.map, *(o for o in self.parts if _is_ground(o))]

    def _thickness(self, obj, column):
        """The mean thickness of *obj* inside *column*, 0 when it isn't there."""
        bit = self._copy(obj, "TP3D_Bit")
        try:
            self._boolean(bit, column, "INTERSECT")
            if not bit.data.polygons:
                return 0.0
            tris = _triangles(bit, bit.matrix_world.translation)
            volume = abs(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6.0)
            normal = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])[:, 2]
            return volume / max(1e-9, normal[normal > 0].sum() / 2.0)
        finally:
            self._drop(bit)

    def _skim_tool(self, obj, area, depth, floor):
        """What to cut out of *obj* to take its top *depth* mm inside *area*
        off, leaving *floor* mm at its bottom; a part hardly thicker than
        that is taken whole. None when it isn't there."""
        low, high = _z_range(obj)
        if obj is not self.map:
            column = self._column(area, low - 1.0, high + 1.0, like=obj)
            thickness = self._thickness(obj, column) if column is not None else 0.0
            if thickness == 0.0:
                self._drop(column)
                return None
            if thickness < depth + 0.1:
                return column
            self._drop(column)
        tool = self._column(area, low + floor, high + 1.0, like=obj)
        if tool is None:
            return None
        lowered = self._lowered(obj, depth)
        self._boolean(tool, lowered, "DIFFERENCE")
        self._drop(lowered)
        return tool

    def _cut_in(self, region, kept):
        """Cut in: 1 mm deep into whatever is on top."""
        low, _high = _z_range(self.map)
        shells = [self._column(area, low - 1.0, top) for area, top in kept if area.intersects(region)]
        before = self._ground_solid(region)
        areas = self._ground_areas(region, beyond_edge=False)
        done = False
        for obj, area in areas:
            with_map = _group(obj) == _group(self.map)
            tool = self._skim_tool(obj, area, _CUT_DEPTH, _LAYER_FLOOR if obj is self.map else _PART_FLOOR)
            if tool is None:
                continue
            # A piece printed apart has no part in the holes under the map.
            for shell in shells if with_map else ():
                self._boolean(tool, shell, "DIFFERENCE")
            done |= self._cut(obj, tool)
            self._drop(tool)
        self._cut_slivers(areas, before, region, _CUT_DEPTH, shells)
        self._drop(before, *shells)
        return None if done else self._nothing_there()

    def _ground_solid(self, region):
        """The map and the layers set into it as one solid, near the shape.
        None without such layers."""
        home = _group(self.map)
        layers = [o for o in self.parts if _is_ground(o) and _group(o) == home]
        near = _grow(region, 1.0)
        bits = []
        for obj in [self.map, *layers] if layers else ():
            low, high = _z_range(obj)
            column = self._column(near, low - 1.0, high + 1.0)
            bit = self._copy(obj, "TP3D_Before")
            self._boolean(bit, column, "INTERSECT")
            self._drop(column)
            if bit.data.polygons:
                bits.append(bit)
            else:
                self._drop(bit)
        if len(bits) < 2:
            self._drop(*bits)
            return None
        whole = bits[0]
        for bit in bits[1:]:
            self._boolean(whole, bit, "UNION")
            self._drop(bit)
        return whole

    def _cut_slivers(self, areas, before, region, depth, shells):
        """Along the border between the map and a layer set into it, a cut by
        each one's own outline leaves slivers of both standing: cut them off,
        too. *before*: the ground as it was."""
        if before is None:
            return
        home = _group(self.map)
        own = [a for o, a in areas if o.name in bpy.data.objects and _group(o) == home] if areas else []
        inside = _grow(_grow(_union(own), _SLIVER), -_SLIVER).intersection(region) if own else None
        if not _has_area(inside):
            return
        low, _high = _z_range(self.map)
        top = _z_range(before)[1] + 1.0
        tool = self._column(inside, low + _LAYER_FLOOR, top, like=self.map)
        if tool is None:
            return
        self.context.view_layer.update()
        before.location.z -= depth - _SLIVER
        self.context.view_layer.update()
        self._boolean(tool, before, "DIFFERENCE")
        # Only what is open to the top, not a hollow between the map and a layer.
        _drop_islands(tool, lambda _volume, _z0, z1: z1 < top - 0.5)
        if tool.data.polygons and _z_range(tool)[1] > top - 0.5:
            for shell in shells:
                self._boolean(tool, shell, "DIFFERENCE")
            for obj in [o for o in self._ground_objects() if _group(o) == home]:
                self._cut(obj, tool)
        self._drop(tool)

    def _set_layer(self, region, thickness):
        """Multi Extruder Mode: a layer that follows the ground."""
        own = {}
        home_group = _group(self.map)
        for obj, area in self._ground_areas(region, beyond_edge=True):
            tool = self._skim_tool(obj, area, thickness, _LAYER_FLOOR)
            if tool is None:
                continue
            piece = self._copy(obj, "TP3D_Layer")
            self._boolean(piece, tool, "INTERSECT")
            if not piece.data.polygons:
                self._drop(tool, piece)
                continue
            with_map = _group(obj) == home_group
            self._cut(obj, tool)
            self._drop(tool)
            # A piece printed apart from the map keeps its bit of the shape.
            home = self.map if with_map or obj not in self.parts else obj
            own.setdefault(home.name, []).append(piece)
        if not own:
            return self._nothing_there()
        for name, pieces in own.items():
            self._add_part(self._joined(pieces), bpy.data.objects[name], apart=False)
        return None

    def _set_piece(self, region, gap, kept):
        """Single Extruder Mode: a part with a flat bottom in a recess with a
        gap, from 1 mm below the lowest ground under it up to the surface,
        through every part on its way."""
        map_low, _map_high = _z_range(self.map)
        areas = self._ground_areas(region, beyond_edge=False)
        low = math.inf
        for obj, area in areas:
            top = _Top(obj, area, self.origin)
            # Away from the edge, where the floor of a gap can show. All of an area too narrow for that.
            seen = _grow(area, -_EDGE)
            z = top.lowest_in(seen if _has_area(seen) else _grow(area, -2 * _CLEAR))
            low = low if z is None else min(low, z)
        if not math.isfinite(low):
            return self._nothing_there()
        floor = max(map_low + 0.6, low - 1.0)
        wide = _grow(region, gap, round_=True)
        reached = []  # (object, bottom, top) inside the recess
        for obj in self._ground_objects():
            z0, z1 = _z_range(obj)
            bit = self._copy(obj, "TP3D_Bit")
            column = self._column(wide, z0 - 1.0, z1 + 1.0)
            self._boolean(bit, column, "INTERSECT")
            if bit.data.polygons:
                reached.append((obj, *_mesh_z(bit)))
            self._drop(bit, column)
        # A piece printed apart would keep a bottom too thin to print: go through it.
        thin = [b for o, b, _t in reached
                if _group(o) == 0 and b < floor and floor - b < _PART_FLOOR and b >= map_low + _LAYER_FLOOR]
        floor = min([floor, *thin])
        above = max((top for area, top in kept if area.intersects(wide)), default=-math.inf)
        if above > floor:
            floor = above
            # That may leave such a thin bottom: then not so deep into that piece.
            for obj, bottom, _top in sorted(reached, key=lambda r: r[1]):
                if _group(obj) == 0 and bottom < floor and floor - bottom < _PART_FLOOR:
                    floor = bottom + _PART_FLOOR
            if low - floor < _PART_MIN:
                return _rpt(
                    "{what} doesn't fit here: the map is too thin above a hole in its underside, such as a magnet hole."
                ).format(what=self.what)
        top = max(t for _o, _b, t in reached) + 1.0
        own = self._column(region, floor, top)
        slot = self._column(wide, floor, top, like=self.map)
        if own is None or slot is None:
            return self._nothing_there()
        bits = []
        for obj, _bottom, _top in reached:
            bit = self._copy(obj, "TP3D_Bit")
            self._boolean(bit, own, "INTERSECT")
            bits.append(bit)
        bits += self._bridges(region, areas, reached, floor, top)
        empty = [b for b in bits if not b.data.polygons]
        piece = self._joined([b for b in bits if b not in empty])
        self._drop(*empty, own)
        if piece is None:
            self._drop(slot)
            return self._nothing_there()
        for obj, _bottom, _top in reached:
            self._cut(obj, slot)
        self._drop(slot)
        self._add_part(piece, self.map, apart=True)
        return None

    def _bridges(self, region, areas, reached, floor, top):
        """Where the shape crosses the gap around a piece printed apart, it is
        as high as that piece beside it."""
        gaps = region.difference(_union([a for _o, a in areas])).intersection(self.outline)
        gaps = _grow(_grow(gaps, -0.01), 0.02).intersection(region)
        if not _has_area(gaps):
            return []
        bits = []
        bridge = self._column(gaps, floor, top)
        reach = 1.1 * max(0.025, float(self.map.get("toleranceElements", 0.0) or 0.0),
                          float(self.context.scene.tp3d.toleranceElements)) + 0.02
        beside = self._column(_grow(region, 2 * reach, round_=True), floor, top)
        for obj, _bottom, _top in reached:
            if obj is self.map or _group(obj) != 0:
                continue
            near = self._copy(obj, "TP3D_Near")
            self._boolean(near, beside, "INTERSECT")
            if near.data.polygons:
                for k in range(16):
                    turn = k * math.pi / 8
                    bit = self._copy(near, "TP3D_Bridge")
                    bit.location.x += reach * math.cos(turn)
                    bit.location.y += reach * math.sin(turn)
                    self.context.view_layer.update()
                    self._boolean(bit, bridge, "INTERSECT")
                    bits.append(bit)
            self._drop(near)
        self._drop(bridge, beside)
        return bits

    def _joined(self, pieces):
        if not pieces:
            return None
        whole = pieces[0]
        for piece in pieces[1:]:
            self._boolean(whole, piece, "UNION")
            self._drop(piece)
        _without_specks(whole)
        return whole

    def _add_part(self, piece, home, apart):
        """Make *piece* a part of its own, from the shape's object. *home*:
        what it lies in and is printed with -- the map, or a piece printed
        apart from it. *apart*: printed by itself (Single Extruder Mode)."""
        from .trail_strips import PART_OF_KEY

        part = self.shape
        if self.used:
            part = self.shape.copy()
            for collection in self.shape.users_collection:
                collection.objects.link(part)
        self.used = True
        old = part.data
        part.data = piece.data.copy()
        part.data.name = part.name
        part.data.polygons.foreach_set("material_index", [0] * len(part.data.polygons))
        part.data.materials.clear()
        if old is not None and old.users == 0:
            (bpy.data.curves if isinstance(old, bpy.types.Curve) else bpy.data.meshes).remove(old)
        part.matrix_world = piece.matrix_world.copy()
        part["type"] = part["Object type"] = "OTHER"
        part["Addon"], part["Version"] = const.ADDON_NAME, const.ADDON_VERSION
        part["ExportGroup"] = 0 if apart else _group(home)
        part["PARENT"] = self.map
        if "MultitileIndex" in self.map:
            part["MultitileIndex"] = self.map["MultitileIndex"]
        if home is not self.map and not apart:
            # On a part of a piece: printed with that piece.
            part[PART_OF_KEY] = home.get(PART_OF_KEY) or home.name
        elif PART_OF_KEY in part:
            del part[PART_OF_KEY]
        self._drop(piece)


def _mesh_z(obj):
    zs = [(obj.matrix_world @ v.co).z for v in obj.data.vertices]
    return min(zs), max(zs)


def place_on_top(context, map_obj, shape, operation, what, color=None):
    """Put *shape* -- a flat mesh at its place over *map_obj* -- into or onto
    the top of the map. *operation*: PAINT (*color*, sRGB 0..1), NEGATIVE, SEM
    or MEM. The shape's object becomes the part, or is removed. Returns None,
    or a user-facing message when nothing could be done; NotImplemented when
    *map_obj* isn't a map these cuts work on (a plate, a mesh with holes)."""
    import shapely

    if map_obj.get("Object type") != "MAP" or operation not in (PAINT, NEGATIVE, SEM, MEM):
        return NotImplemented
    context.view_layer.update()
    region = _union(shapely.polygons(_triangles(shape, map_obj.matrix_world.translation)[:, :, :2]))
    if region.is_empty:
        return NotImplemented
    placer = _Placer(context, map_obj, shape, region, what)
    if not placer.usable():
        return NotImplemented
    if not _has_area(region.intersection(placer.outline)):
        error = _rpt("{what} is outside the map.").format(what=what)
    elif operation == PAINT:
        from .color import material_to_srgb, paint_material

        if color is not None:
            rgb8 = tuple(round(max(0.0, min(1.0, c)) * 255) for c in color)
        else:
            rgb8 = material_to_srgb(shape.active_material, (255, 255, 255))
        error = placer.paint(rgb8, paint_material(rgb8))
    else:
        error = placer.cut_or_set(operation)
    if not placer.used:
        placer._drop(shape)
    return error
