import math
import time

import bmesh  # type: ignore
import bpy  # type: ignore
from bpy.app.translations import pgettext_iface as _  # type: ignore
from bpy.app.translations import pgettext_rpt as _rpt  # type: ignore
from mathutils import Matrix, Vector  # type: ignore

from .. import constants as const


class TP3D_MeshSelectionError(Exception):
    """Raised when a mesh operation receives an invalid object selection."""


def applyModifier(obj, modifier):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = obj.evaluated_get(depsgraph)

    new_mesh = bpy.data.meshes.new_from_object(eval_obj)

    old_mesh = obj.data
    obj.data = new_mesh
    obj.modifiers.remove(modifier)

    bpy.data.meshes.remove(old_mesh)


def recalculateNormals(obj, ins=False):
    """
    OLD WAY THAT DIDNT WORK FOR COMPLETELY FLIPPED VOLUMES


    mesh = obj.data

    bm = bmesh.new()
    bm.from_mesh(mesh)

    # recalc normals outward
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    """
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.normals_make_consistent(inside=ins)
    bpy.ops.object.mode_set(mode="OBJECT")


def selectBottomFaces(obj):

    if obj is None or obj.type != "MESH":
        raise TP3D_MeshSelectionError(_("Please select a mesh object."))

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

    # Enter Edit Mode
    bpy.ops.object.mode_set(mode="EDIT")
    mesh = bmesh.from_edit_mesh(obj.data)

    # Recalculate normals
    # bmesh.ops.recalc_face_normals(mesh, faces=mesh.faces)

    # Threshold for downward-facing
    threshold = -0.95

    for f in mesh.faces:
        if f.normal.normalized().z < threshold:
            f.select = True  # Optional: visually select in viewport
        else:
            f.select = False

    # Update the mesh
    bmesh.update_edit_mesh(obj.data, loop_triangles=False)


def selectTopFaces(obj):
    if obj is None or obj.type != "MESH":
        raise TP3D_MeshSelectionError(_("Please select a mesh object."))

    # Enter Edit Mode
    bpy.ops.object.mode_set(mode="EDIT")
    mesh = bmesh.from_edit_mesh(obj.data)

    # Recalculate normals
    bmesh.ops.recalc_face_normals(mesh, faces=mesh.faces)

    # Threshold for downward-facing
    threshold = 0.99

    for f in mesh.faces:
        if f.normal.normalized().z > threshold:
            f.select = True  # Optional: visually select in viewport
        else:
            f.select = False

    # Update the mesh
    bmesh.update_edit_mesh(obj.data, loop_triangles=False)


def merge_objects(objects, name="MergedObject"):
    """
    Simple UI-style merge: select objects, make the first one active, and call join.
    This is fast but requires changing selection/context.
    """
    # filter only mesh objects
    # mesh_objs = [o for o in objects if o.type == 'MESH']
    mesh_objs = objects
    if not mesh_objs:
        return None
    if len(mesh_objs) == 1:
        bpy.ops.object.select_all(action="DESELECT")
        mesh_objs[0].select_set(True)
        bpy.context.view_layer.objects.active = mesh_objs[0]
        return mesh_objs[0]

    # ensure in same collection / visible
    bpy.ops.object.select_all(action="DESELECT")
    for o in mesh_objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = mesh_objs[0]

    # join (applies no modifiers by default; if you want modifiers applied, make sure to apply them beforehand)
    bpy.ops.object.join()

    # the joined object is now the active object
    joined = bpy.context.view_layer.objects.active
    joined.name = name

    return joined


def is_mesh_manifold(obj):
    """Return True if every vertex and edge of obj's mesh is manifold.

    Cheap watertightness check used to decide whether the fast MANIFOLD
    boolean solver is safe to use, or whether the slower but non-manifold-
    tolerant EXACT solver is needed instead. MANIFOLD silently no-ops (only
    a console warning, no exception) when fed non-manifold input, so this
    check must run BEFORE the boolean, not after.
    """
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    manifold = all(v.is_manifold for v in bm.verts) and all(
        e.is_manifold for e in bm.edges
    )
    bm.free()
    return manifold


def boolean_operation(
    obj_a, obj_b, operation="DIFFERENCE", solver="MANIFOLD", use_self=False
):
    """
    Performs a Boolean operation on obj_a with obj_b.

    operation: 'UNION', 'INTERSECT', or 'DIFFERENCE'
    solver:    'MANIFOLD' (both inputs must be watertight-manifold) or 'EXACT'
               (tolerates non-manifold input -- use for OSM element meshes).
    use_self:  EXACT only -- resolve obj_a's own self-intersections first.
               Needed when obj_a has overlapping shells (e.g. OSM buildings,
               where every building:part overlaps its parent building);
               without it EXACT can return an empty mesh. Slower, so only
               pass it for such meshes.
    """
    # Ensure both objects exist
    if obj_a is None or obj_b is None:
        print("Error: One of the objects is None")
        return None

    # Add Boolean modifier to obj_a
    mod = obj_a.modifiers.new(name="BooleanManifold", type="BOOLEAN")
    mod.object = obj_b
    mod.operation = operation
    mod.solver = solver
    if solver == "EXACT" and use_self:
        mod.use_self = True

    # Apply the modifier — obj_b must be viewport-visible or Blender refuses to apply
    prev_hide = obj_b.hide_viewport
    obj_b.hide_viewport = False
    bpy.context.view_layer.objects.active = obj_a
    bpy.ops.object.modifier_apply(modifier=mod.name)
    obj_b.hide_viewport = prev_hide

    return obj_a


def world_top_z(obj):
    """Highest world-space Z of mesh object *obj* (0.0 if it has no vertices)."""
    mw = obj.matrix_world
    return max(((mw @ v.co).z for v in obj.data.vertices), default=0.0)


def prism_object(name, polygon, z_low, z_high, origin):
    """A new solid prism of the world-space *polygon* from *z_low* to
    *z_high*, placed at *origin* and built around it: maps sit far from the
    world origin, where world coordinates lose precision. None if there is
    nothing to build. The caller removes it."""
    from shapely.affinity import translate as _shp_translate

    from . import geometry2d as _g2d

    if polygon is None or polygon.is_empty:
        return None
    ox, oy, oz = (float(c) for c in origin)
    polygon = _shp_translate(polygon, xoff=-ox, yoff=-oy)
    verts, faces = [], []
    for poly in _g2d.iter_polygons(polygon):
        for part in _g2d.iter_polygons(_g2d.validate(poly, force=True)):
            _extrude_flat_polygon(_g2d, part, z_low - oz, z_high - oz, verts, faces)
    if not verts:
        return None
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    _clean_solid_mesh(mesh)
    prism = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(prism)
    prism.location = (ox, oy, oz)
    bpy.context.view_layer.update()
    return prism


def strip_cutter(obj, polygon, bottom):
    """A solid that cuts the world-space *polygon* out of everything above
    *bottom*, or None."""
    from . import geometry2d as _g2d
    from .osm.roads import _build_extruded_mesh

    points, tris = [], []
    for part in _g2d.iter_polygons(polygon) if polygon is not None and not polygon.is_empty else ():
        part = _g2d.orient(part)
        exterior = list(part.exterior.coords)[:-1]
        holes = [list(r.coords)[:-1] for r in part.interiors if len(r.coords) >= 4]
        made = _g2d._cdt_triangulate(part, exterior, holes)
        if made:
            base = len(points)
            points.extend(made[0])
            tris += [(a + base, b + base, c + base) for a, b, c in made[1]]
    if not points or not tris:
        return None
    top = max((obj.matrix_world @ Vector(c)).z for c in obj.bound_box) + 20.0
    location = obj.matrix_world.translation
    cutter = _build_extruded_mesh(
        points, tris, bottom, top, origin=(float(location.x), float(location.y))
    )
    recalculateNormals(cutter)
    return cutter


def grown_cutter(obj, tolerance):
    """A new solid prism of *obj*'s footprint grown by *tolerance* mm, over
    *obj*'s own height -- to cut a recess with a gap around *obj* (a
    Single Extruder Mode inlay). Built around *obj*'s origin, not in world
    coordinates: maps sit far from the world origin. None if *obj* has no
    footprint. The caller removes it."""
    from shapely.affinity import translate as _shp_translate

    from . import geometry2d as _g2d

    fp = _g2d.footprint_with_holes(obj)
    if fp is None or fp.is_empty:
        return None
    fp = _g2d.validate(_g2d.union([fp.buffer(tolerance)]) or fp.buffer(tolerance))
    if fp is None or fp.is_empty:
        return None
    mw = obj.matrix_world
    origin = mw.translation.copy()
    fp = _shp_translate(fp, xoff=-origin.x, yoff=-origin.y)
    zs = [(mw @ v.co).z - origin.z for v in obj.data.vertices]
    verts, faces = [], []
    for poly in _g2d.iter_polygons(fp):
        for part in _g2d.iter_polygons(_g2d.validate(poly, force=True)):
            _extrude_flat_polygon(_g2d, part, min(zs), max(zs), verts, faces)
    if not verts:
        return None
    mesh = bpy.data.meshes.new(f"{obj.name}_gap_cutter")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    _clean_solid_mesh(mesh)
    cutter = bpy.data.objects.new(mesh.name, mesh)
    (obj.users_collection[0] if obj.users_collection else bpy.context.collection).objects.link(cutter)
    cutter.location = origin
    bpy.context.view_layer.update()
    return cutter


class keep_target_materials:
    """``with keep_target_materials(target, cutter): <cut cutter from target>``
    -- the faces the cut makes (its floor and walls) keep the material of
    the target surface they were cut into. A boolean gives them the
    cutter's material instead (and adds its slots to the target), so a
    "Cut in" text came out in the text's color, or none at all.

    Each face lying on the cutter's surface takes the material of the
    nearest face the target had before the cut; slots the cut added are
    dropped again. *cutter* must stay where it was cut until the block
    ends."""

    # mm: how close a face centre must be to the cutter's surface to count
    # as made by the cut (target-local coordinates, near its origin).
    _ON_CUTTER = 0.005

    def __init__(self, target, cutter):
        self.target = target
        self.cutter = cutter

    def __enter__(self):
        from mathutils.bvhtree import BVHTree  # type: ignore

        mesh = self.target.data
        bpy.context.view_layer.update()  # current matrices for the cutter
        self.slots = len(mesh.materials)
        self.before = None
        self.cutter_bvh = None
        if not mesh.polygons or self.cutter.type != "MESH" or not self.cutter.data.polygons:
            return self
        self.before = BVHTree.FromPolygons(
            [v.co.copy() for v in mesh.vertices], [tuple(p.vertices) for p in mesh.polygons]
        )
        self.materials = [p.material_index for p in mesh.polygons]
        to_target = self.target.matrix_world.inverted() @ self.cutter.matrix_world
        cutter_verts = [to_target @ v.co for v in self.cutter.data.vertices]
        self.cutter_bvh = BVHTree.FromPolygons(cutter_verts, [tuple(p.vertices) for p in self.cutter.data.polygons])
        pad = self._ON_CUTTER * 10
        self.box = (
            [min(v[i] for v in cutter_verts) - pad for i in range(3)],
            [max(v[i] for v in cutter_verts) + pad for i in range(3)],
        )
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            return False
        mesh = self.target.data
        if self.before is not None:
            import numpy as np

            count = len(mesh.polygons)
            centers = np.empty(count * 3, dtype=np.float64)
            mesh.polygons.foreach_get("center", centers)
            centers = centers.reshape(-1, 3)
            index = np.empty(count, dtype=np.int32)
            mesh.polygons.foreach_get("material_index", index)
            lo, hi = np.array(self.box[0]), np.array(self.box[1])
            # Only faces near the cutter can have come from it.
            near = np.flatnonzero(np.all((centers >= lo) & (centers <= hi), axis=1) | (index >= self.slots))
            changed = False
            for i in near:
                centre = Vector(centers[i])
                if index[i] < self.slots:
                    hit = self.cutter_bvh.find_nearest(centre)
                    if hit[0] is None or hit[3] > self._ON_CUTTER:
                        continue
                hit = self.before.find_nearest(centre)
                if hit[2] is not None:
                    index[i] = self.materials[hit[2]]
                    changed = True
            if changed:
                mesh.polygons.foreach_set("material_index", index)
        # Slots the cut brought along, now unused.
        while len(mesh.materials) > self.slots:
            mesh.materials.pop(index=len(mesh.materials) - 1)
        mesh.update()
        return False


def cut_prism(target, cutter):
    """Cut *cutter*, one of ours made from a flat outline, out of *target*:
    with MANIFOLD, whatever is_mesh_manifold() says of the cutter. Where its
    outline touches itself one edge has four faces, which MANIFOLD can handle,
    while EXACT breaks big meshes (a town's roads). EXACT only where MANIFOLD
    can't do it."""
    if not target.data.vertices or not cutter.data.vertices:
        return

    def counts():
        return (len(target.data.vertices), len(target.data.edges), len(target.data.polygons))

    before = counts()
    if is_mesh_manifold(target):
        boolean_operation(target, cutter)
    if counts() == before:
        boolean_operation(target, cutter, solver="EXACT")


def cut_from(target, cutter):
    """Boolean DIFFERENCE of *cutter* from *target* that doesn't silently do
    nothing: MANIFOLD when both are watertight, else EXACT, and a retry with
    EXACT if MANIFOLD left *target* untouched (it no-ops on non-manifold or
    inconsistently wound input -- e.g. an SVG clipped by intersectWithTile).
    Returns True if *target* changed."""

    def counts():
        return (len(target.data.vertices), len(target.data.edges), len(target.data.polygons))

    before = counts()
    solver = "MANIFOLD" if is_mesh_manifold(target) and is_mesh_manifold(cutter) else "EXACT"
    boolean_operation(target, cutter, "DIFFERENCE", solver=solver)
    if solver == "MANIFOLD" and counts() == before:
        boolean_operation(target, cutter, "DIFFERENCE", solver="EXACT")
    return counts() != before


# A separate piece is no thinner than this (mm) under a slot, or the slot goes
# all the way through it.
_THINNEST = 0.2


def slot_goes_through(slot_floor, floor):
    """Whether a slot with that floor goes all the way through a piece with
    this one: under it the piece would be too thin to print."""
    return round(slot_floor, 4) < round(floor, 4) + _THINNEST


def lowest_z(obj):
    mw = obj.matrix_world
    return min((mw @ v.co).z for v in obj.data.vertices)


def cut_slot(piece, cutter):
    """Cut *cutter*, a prism with a flat floor (a trail groove, a road's slot),
    out of the separate *piece*, which has one, too: all the way through where
    it would leave only a film."""
    if not piece.data.vertices or not cutter.data.vertices:
        return
    floor, bottom = lowest_z(piece), lowest_z(cutter)
    if not slot_goes_through(bottom, floor) or bottom < floor - 0.5:
        cut_prism(piece, cutter)
        return
    deep = cutter.copy()
    deep.data = cutter.data.copy()
    bpy.context.collection.objects.link(deep)
    try:
        inverse = deep.matrix_world.inverted()
        for v in deep.data.vertices:
            at = deep.matrix_world @ v.co
            if at.z < bottom + 1e-3:
                at.z = floor - 1.0
                v.co = inverse @ at
        deep.data.update()
        bpy.context.view_layer.update()
        cut_prism(piece, deep)
    finally:
        mesh = deep.data
        bpy.data.objects.remove(deep, do_unlink=True)
        bpy.data.meshes.remove(mesh)


def splitCurves(obj):
    if not obj or obj.type != "CURVE":
        return []

    original_spline_count = len(obj.data.splines)
    if original_spline_count <= 1:
        return [obj]

    new_objects = []

    # Create a duplicate for every spline
    for i in range(original_spline_count):
        # Create a full copy of the object and its data
        new_obj = obj.copy()
        new_obj.data = obj.data.copy()
        bpy.context.collection.objects.link(new_obj)

        # Remove all splines EXCEPT the one for this index
        # loop backwards to avoid index shifting errors during removal
        splines = new_obj.data.splines
        for j in range(len(splines) - 1, -1, -1):
            if j != i:
                splines.remove(splines[j])

        new_objects.append(new_obj)

    # Clean up the original consolidated object
    bpy.data.objects.remove(obj, do_unlink=True)

    return new_objects


def RaycastPointToMeshZ(point, mesh_obj, offset_z=1000.0):
    """
    Raycast downward from a point onto a mesh and return the hit Z value.

    :param point: Vector or tuple (x, y, z)
    :param mesh_obj: Blender mesh object to raycast against
    :param offset_z: How far up to move the ray start before casting down
    :return: float Z value of hit location in world space, or None if no hit
    """

    point = Vector(point)

    # Move start point up so we can raycast downward
    ray_origin_world = point + Vector((0, 0, offset_z))
    ray_direction_world = Vector((0, 0, -1))

    # Get evaluated mesh (important for modifiers)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_mesh_obj = mesh_obj.evaluated_get(depsgraph)

    # Transform into mesh local space
    mesh_world = eval_mesh_obj.matrix_world
    mesh_world_inv = mesh_world.inverted()

    ray_origin_local = mesh_world_inv @ ray_origin_world
    ray_direction_local = (mesh_world_inv.to_3x3() @ ray_direction_world).normalized()

    # Raycast
    success, hit_loc, *_ = eval_mesh_obj.ray_cast(ray_origin_local, ray_direction_local)

    if not success:
        return None

    # Convert hit back to world space
    hit_world = mesh_world @ hit_loc

    return hit_world.z


from mathutils.bvhtree import BVHTree


def _bboxes_overlap_2d(obj1, obj2) -> bool:
    """Fast $O(1)$ check to see if two objects overlap in 2D world space."""
    bb1 = [obj1.matrix_world @ Vector(c) for c in obj1.bound_box]
    bb2 = [obj2.matrix_world @ Vector(c) for c in obj2.bound_box]

    min_x1, max_x1 = min(v.x for v in bb1), max(v.x for v in bb1)
    min_y1, max_y1 = min(v.y for v in bb1), max(v.y for v in bb1)

    min_x2, max_x2 = min(v.x for v in bb2), max(v.x for v in bb2)
    min_y2, max_y2 = min(v.y for v in bb2), max(v.y for v in bb2)

    return not (
        max_x1 < min_x2 or min_x1 > max_x2 or max_y1 < min_y2 or min_y1 > max_y2
    )


def RaycastCurveToMesh(curve_obj, mesh_obj):
    # 1. EARLY OUT: If bounding boxes don't overlap in 2D, don't touch the curve at all
    if not _bboxes_overlap_2d(curve_obj, mesh_obj):
        print(f"Skipping {curve_obj.name}: Bounding box outside map bounds.")
        return

    offset = Vector((0, 0, 1000))
    for spline in curve_obj.data.splines:
        if spline.type == "BEZIER":
            for p in spline.bezier_points:
                p.co += offset
                p.handle_left += offset
                p.handle_right += offset
        else:  # POLY / NURBS
            for p in spline.points:
                p.co = (p.co.x, p.co.y, p.co.z + offset.z, p.co.w)

    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_mesh_obj = mesh_obj.evaluated_get(depsgraph)

    # Build C-accelerated BVH spatial tree
    bvh = BVHTree.FromObject(eval_mesh_obj, depsgraph)

    curve_world = curve_obj.matrix_world
    curve_world_inv = curve_world.inverted()

    mesh_world = eval_mesh_obj.matrix_world
    mesh_world_inv = mesh_world.inverted()

    direction_world = Vector((0, 0, -1))
    direction_local = (mesh_world_inv.to_3x3() @ direction_world).normalized()

    total_hits_count = 0

    for spline in curve_obj.data.splines:
        points = spline.bezier_points if spline.type == "BEZIER" else spline.points

        hits = []
        originals = []
        for point in points:
            if spline.type == "BEZIER":
                co_world = curve_world @ point.co
                originals.append(point.co.copy())
            else:
                co_world = curve_world @ point.co.xyz
                originals.append(point.co.xyz)

            co_local = mesh_world_inv @ co_world

            hit_loc, normal, face_idx, dist = bvh.ray_cast(co_local, direction_local)

            if hit_loc is not None:
                world_normal = (mesh_world.to_3x3() @ normal).normalized()
                if world_normal.z < 0.1:
                    hit_loc = None

            if hit_loc is not None:
                hits.append(curve_world_inv @ (mesh_world @ hit_loc))
                total_hits_count += 1
            else:
                hits.append(None)

        # Fill gaps from nearest valid Z hit
        filled_z = [h.z if h is not None else None for h in hits]
        last_z = None
        for i, z in enumerate(filled_z):
            if z is not None:
                last_z = z
            elif last_z is not None:
                filled_z[i] = last_z
        next_z = None
        for i in range(len(filled_z) - 1, -1, -1):
            if filled_z[i] is not None:
                next_z = filled_z[i]
            elif next_z is not None:
                filled_z[i] = next_z

        # Apply position updates
        for point, local_hit, orig, z in zip(points, hits, originals, filled_z):
            if local_hit is not None:
                if spline.type == "BEZIER":
                    point.co = local_hit
                    point.handle_left_type = point.handle_right_type = "AUTO"
                else:
                    point.co = (local_hit.x, local_hit.y, local_hit.z, 1.0)
                continue

            if z is None:
                if spline.type == "BEZIER":
                    point.co = orig - offset
                else:
                    point.co = (orig.x, orig.y, orig.z - offset.z, 1.0)
            elif spline.type == "BEZIER":
                point.co = Vector((orig.x, orig.y, z))
                point.handle_left_type = point.handle_right_type = "AUTO"
            else:
                point.co = (orig.x, orig.y, z, 1.0)

    # 2. GUARD: Only trigger UI Mode switches and Operators if terrain hits actually occurred
    if total_hits_count > 0:
        bpy.context.view_layer.objects.active = curve_obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.curve.select_all(action="SELECT")
        bpy.ops.curve.smooth()
        bpy.ops.object.mode_set(mode="OBJECT")
        print("Path Elevation Overwritten")
    else:
        print("No surface hits found for curve; restored original elevations.")


# Custom property on a non-MAP object whose top stands in for the map
# surface (Multi Extruder element shells and roads, which sit in recesses cut
# into the map). Value: mm to add to a hit on it to get the map surface Z.
SURFACE_OFFSET_PROP = "tp3dSurfaceOffset"


def RaycastCurveToAnyMesh(curve_obj, offset_z=1000.0, smooth_after=True):
    """Move curve points up by offset_z then raycast straight down onto any mesh below.
    Uses scene.ray_cast so the nearest mesh hit is used automatically.
    """

    scene = bpy.context.scene
    depsgraph = bpy.context.evaluated_depsgraph_get()

    offset = Vector((0.0, 0.0, offset_z))

    # Move points up by offset so we can raycast downwards
    for spline in curve_obj.data.splines:
        if spline.type == "BEZIER":
            for p in spline.bezier_points:
                p.co += offset
                p.handle_left += offset
                p.handle_right += offset
        else:  # POLY / NURBS
            for p in spline.points:
                # p.co is (x, y, z, w)
                p.co = (p.co.x, p.co.y, p.co.z + offset_z, p.co.w)

    curve_world = curve_obj.matrix_world
    curve_world_inv = curve_world.inverted()

    # ray direction in world space: straight down
    direction_world = Vector((0.0, 0.0, -1.0))

    for spline in curve_obj.data.splines:
        if spline.type == "BEZIER":
            points = spline.bezier_points
        else:
            points = spline.points

        # First pass: raycast every point, recording the local-space hit (or
        # None on a miss) without touching the curve yet. A miss usually
        # means this particular point fell just past the terrain's edge --
        # falling back to the point's own pre-raycast position (the old
        # behaviour, or here simply leaving it untouched) left a sharp step
        # to whatever raw elevation it had there (or stranded it offset_z
        # units up in the air) instead of continuing the terrain's actual
        # surface height.
        hits = []
        originals = []
        ws = []
        for point in points:
            if spline.type == "BEZIER":
                co_world = curve_world @ point.co
                originals.append(point.co.copy())
            else:
                co_world = curve_world @ point.co.xyz
                originals.append(point.co.xyz)
                ws.append(getattr(point.co, "w", 1.0))

            # scene.ray_cast checks the WHOLE scene, not just the terrain --
            # it was landing on OTHER trail objects (leftover/duplicate
            # curves converted to mesh elsewhere) sitting in the scene, which
            # often have some upward-facing surface too and so passed the
            # normal check below while still being completely the wrong
            # object. Only accept a hit on something actually tagged as a
            # MAP/terrain object; everything else (trails, or anything else
            # in the scene) is rejected regardless of its normal -- and cast
            # on through it, since a separate SEM road mesh lying on the
            # terrain otherwise hides the map under every point of a trail
            # that runs entirely along a road (no hit to borrow a Z from).
            #
            # Multi Extruder element shells and roads are the exception: they
            # sit in recesses cut into the map, so casting through them lands
            # on the recess floor. Their top (plus SURFACE_OFFSET_PROP) is the
            # map surface there, so a hit on them counts as a map hit.
            origin = co_world
            surface_offset = 0.0
            for _attempt in range(16):
                hit_result = scene.ray_cast(depsgraph, origin, direction_world)
                hit_obj = hit_result[4] if hit_result[0] else None
                is_map_hit = hit_obj is not None and (
                    hit_obj.get("objType") == "MAP" or hit_obj.get("Object type") == "MAP"
                )
                if hit_obj is not None and not is_map_hit:
                    _offset = hit_obj.get(SURFACE_OFFSET_PROP)
                    if _offset is not None:
                        is_map_hit = True
                        surface_offset = float(_offset)
                if hit_obj is None or is_map_hit:
                    break
                origin = hit_result[1] + direction_world * 1e-4
            # Same reasoning as RaycastCurveToMesh on top of that: only
            # accept a hit whose normal points mostly upward (a true top
            # face) -- near a jigsaw piece's boundary the ray can otherwise
            # graze a near-vertical side wall and report a "successful" hit
            # at the wrong height.
            #
            # Threshold is 0.1, not 0.5, for the same reason RaycastCurveToMesh
            # uses 0.1: jigsaw walls are truly vertical (normal.z ~ 0) so 0.1
            # still catches them, but 0.5 incorrectly rejected steep terrain at
            # high elevation scales, replacing valid hits with a borrowed
            # neighbour Z instead -- flat plateaus followed by sudden vertical
            # steps. This function had drifted out of sync with that fix.
            hit_ok = is_map_hit and hit_result[2].z >= 0.1
            hits.append(
                curve_world_inv
                @ (hit_result[1] + Vector((0.0, 0.0, surface_offset)))
                if hit_ok
                else None
            )

        # Fill gaps from the nearest point along the spline that DID hit --
        # carried forward first, then backward (covers a run of misses at
        # the very start of the spline, before any hit has happened yet).
        # Only the HEIGHT is borrowed from that neighbour, not its full
        # position -- copying the whole hit vector collapsed every point in
        # a miss run onto that one neighbour's x/y (e.g. when a long trail
        # only clips the edge of a much smaller map tile, almost every point
        # misses and they all landed on the same single spot).
        filled_z = [h.z if h is not None else None for h in hits]
        last_z = None
        for i, z in enumerate(filled_z):
            if z is not None:
                last_z = z
            elif last_z is not None:
                filled_z[i] = last_z
        next_z = None
        for i in range(len(filled_z) - 1, -1, -1):
            if filled_z[i] is not None:
                next_z = filled_z[i]
            elif next_z is not None:
                filled_z[i] = next_z

        # Second pass: apply. If literally nothing on this spline ever hit
        # (no terrain below it at all), restore each point to where it
        # started rather than leaving it stranded offset_z units up.
        for i, point in enumerate(points):
            local_hit = hits[i]
            if local_hit is not None:
                if spline.type == "BEZIER":
                    point.co = local_hit
                    # keep handles auto to get a reasonable shape; alternatively compute
                    point.handle_left_type = point.handle_right_type = "AUTO"
                else:
                    point.co = (local_hit.x, local_hit.y, local_hit.z, ws[i])
                continue

            z = filled_z[i]
            if z is None:
                point.co = (
                    originals[i] - offset
                    if spline.type == "BEZIER"
                    else (
                        originals[i].x,
                        originals[i].y,
                        originals[i].z - offset.z,
                        ws[i],
                    )
                )
            elif spline.type == "BEZIER":
                orig = originals[i]
                point.co = Vector((orig.x, orig.y, z))
                point.handle_left_type = point.handle_right_type = "AUTO"
            else:
                orig = originals[i]
                point.co = (orig.x, orig.y, z, ws[i])

    # optional smoothing (go into edit mode, smooth, come back)
    if smooth_after:
        bpy.context.view_layer.objects.active = curve_obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.curve.select_all(action="SELECT")
        bpy.ops.curve.smooth()
        bpy.ops.object.mode_set(mode="OBJECT")


def intersectWithTile(tile, element, extrude_amount=1.0, solver="EXACT"):
    """Intersects Element with Tile in x and y so the element fits on the tile shape.

    *solver*: EXACT (default) tolerates a non-manifold element but its result
    isn't guaranteed watertight; pass MANIFOLD for watertight inputs whose
    result must stay watertight (a later MANIFOLD boolean needs that)."""

    try:
        # Validate input objects

        if tile.type != "MESH":
            raise ValueError(
                _("Tile object '{name}' is not a mesh (type={type}).").format(
                    name=tile.name, type=tile.type
                )
            )

        if element.type != "MESH":
            print("Obj is not a mesh")
            raise ValueError(
                _("Element object '{name}' is not a mesh (type={type}).").format(
                    name=element.name, type=element.type
                )
            )

        # Remember current mode and active object so we can restore later
        prev_mode = bpy.context.mode
        prev_active = bpy.context.view_layer.objects.active

        # Duplicate the tile (object + mesh data copy)
        dup = tile.copy()
        dup.data = tile.data.copy()
        dup.name = f"{tile.name}_dup_for_bool"
        # Link to the same collection(s) as the original (common behaviour)
        # If the original isn't in any collection, link to current collection
        if tile.users_collection:
            for coll in tile.users_collection:
                coll.objects.link(dup)
        else:
            bpy.context.collection.objects.link(dup)

        # Make sure duplicate is selected and active
        bpy.ops.object.select_all(action="DESELECT")
        dup.select_set(True)
        bpy.context.view_layer.objects.active = dup

        # Stretch the duplicate vertically so it clips the element to the tile
        # outline -- upwards from its lowest point, where the bottom-side
        # elements this is for sit. Not about the origin: a backplate's is
        # its top face, and its map recess there, stretched downwards, would
        # swallow the whole bottom and clip the element away.
        if dup.data.vertices:
            zmin = min(v.co.z for v in dup.data.vertices)
            dup.data.transform(
                Matrix.Translation((0.0, 0.0, zmin))
                @ Matrix.Diagonal((1.0, 1.0, 50.0, 1.0))
                @ Matrix.Translation((0.0, 0.0, -zmin))
            )

        # Apply the Solidify modifier (ensure we're in OBJECT mode)
        if bpy.context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        # bpy.ops.object.modifier_apply(modifier=solid_mod.name)

        # Ensure the duplicate has up-to-date transforms applied for Boolean reliability
        # (optional but often useful)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

        # Prepare the Element object for boolean
        bpy.ops.object.select_all(action="DESELECT")
        element.select_set(True)
        bpy.context.view_layer.objects.active = element

        bool_mod = element.modifiers.new(name="__auto_boolean__", type="BOOLEAN")
        bool_mod.operation = "INTERSECT"
        bool_mod.object = dup
        # EXACT tolerates non-manifold cutter meshes and reliably clips them to the map.
        bool_mod.solver = solver

        # Apply the boolean modifier
        if bpy.context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.modifier_apply(modifier=bool_mod.name)

        # Delete the duplicated tile
        bpy.ops.object.select_all(action="DESELECT")
        dup.select_set(True)
        bpy.context.view_layer.objects.active = dup
        bpy.ops.object.delete()

        # Restore previous active object and mode (if possible)
        if prev_active and prev_active.name in bpy.data.objects:
            bpy.context.view_layer.objects.active = prev_active
        try:
            if prev_mode != bpy.context.mode:
                bpy.ops.object.mode_set(mode=prev_mode)
        except RuntimeError:
            # ignoring mode restore errors (some modes cannot be restored trivially)
            pass

        return True, "Boolean INTERSECT applied and duplicate tile removed."

    except Exception as e:  # noqa: BLE001 — broad catch intentional; all errors returned to caller
        print(f"[TP3D intersectWithTile] error: {e}")
        # Attempt to clean up the duplicate if it exists
        dup_obj = bpy.data.objects.get(f"{tile.name}_duplicate_for_bool")
        if dup_obj:
            try:
                bpy.ops.object.select_all(action="DESELECT")
                dup_obj.select_set(True)
                bpy.context.view_layer.objects.active = dup_obj
                bpy.ops.object.delete()
            except RuntimeError:
                pass
        return False, f"Error: {e}"


def intersect_alltrails_with_existing_box(cutobject):
    # cutobject is the object that will be cut to the Map shapes
    cutobject.scale.z = 1000

    robj2 = None

    bpy.ops.object.select_all(action="DESELECT")

    cutobject.select_set(True)
    bpy.context.view_layer.objects.active = cutobject
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    # cube = bpy.data.objects.get(cutobject)
    cube = cutobject
    if not cube:
        print(f"Object named '{cutobject}' not found.")
        return

    # Get cube's bounding box in world coordinates
    cube_bb = [cube.matrix_world @ Vector(corner) for corner in cube.bound_box]

    def is_point_inside_cube(point, bb):
        min_corner = Vector(
            (min(v[0] for v in bb), min(v[1] for v in bb), min(v[2] for v in bb))
        )
        max_corner = Vector(
            (max(v[0] for v in bb), max(v[1] for v in bb), max(v[2] for v in bb))
        )
        return all(min_corner[i] <= point[i] <= max_corner[i] for i in range(3))

    done = False
    boolObjects = []
    trail_mesh = None
    for robj in bpy.data.objects:
        if (
            "_Trail" in robj.name
            and robj.type in {"CURVE", "MESH"}
            and not robj.hide_get()
        ):
            # Convert curve to mesh
            if robj.type == "CURVE":
                bpy.context.view_layer.objects.active = robj
                bpy.ops.object.select_all(action="DESELECT")
                robj2 = robj.copy()
                robj2.data = robj.data.copy()
                bpy.context.collection.objects.link(robj2)
                robj2.select_set(True)
                bpy.ops.object.convert(target="MESH")
                trail_mesh = robj2
            else:
                trail_mesh = robj

            # robj.hide_set(True)

            if trail_mesh:
                if trail_mesh.type == "MESH" and len(trail_mesh.data.vertices) > 0:
                    # Check if any vertex is inside the cube
                    for v in trail_mesh.data.vertices:
                        global_coord = trail_mesh.matrix_world @ v.co
                        if is_point_inside_cube(global_coord, cube_bb):
                            # Apply Boolean modifier
                            # print(f"{trail_mesh.name} is inside the Boundaries")
                            if trail_mesh not in boolObjects:
                                boolObjects.append(trail_mesh)
                            # Set done to True so it doesnt delete the object later
                            done = True
                            # Change Collection
                            continue  # No need to keep checking this object
                        else:
                            pass
                            # print(f"{trail_mesh.name} is NOT inside the Boundaries")
                else:
                    print("No Vertices for Trail Found")
                    bpy.data.objects.remove(trail_mesh, do_unlink=True)

            # bpy.data.objects.remove(robj, do_unlink=True)
            # break
    if done == False:
        bpy.data.objects.remove(cutobject, do_unlink=True)
        if trail_mesh and trail_mesh.name in bpy.data.objects:
            bpy.data.objects.remove(trail_mesh, do_unlink=True)

    # Pfade kopieren, zusammenfügen und die boolean operation mit allen trails kombiniert ausführen
    if done == True:
        copied_objects = []
        # Copy objects
        for obj in boolObjects:
            obj_copy = obj.copy()
            obj_copy.data = obj.data.copy()
            bpy.context.collection.objects.link(obj_copy)
            copied_objects.append(obj_copy)

        # Deselect all
        bpy.ops.object.select_all(action="DESELECT")

        # Select all copied objects and make one active
        for obj in copied_objects:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = copied_objects[0]

        # Join them into a single object
        bpy.ops.object.join()

        merged_object = bpy.context.active_object

        bool_mod = cube.modifiers.new(name="Intersect", type="BOOLEAN")
        bool_mod.operation = "INTERSECT"
        bool_mod.object = merged_object
        bpy.context.view_layer.objects.active = cube
        bpy.ops.object.modifier_apply(modifier=bool_mod.name)

        bpy.data.objects.remove(merged_object, do_unlink=True)
        if robj2 != None:
            bpy.data.objects.remove(robj2, do_unlink=True)

        mat = bpy.data.materials.get("TRAIL")
        cube.data.materials.clear()
        cube.data.materials.append(mat)

        from .metadata import (
            writeMetadata,  # deferred to avoid circular import at load time
        )

        writeMetadata(cube, "TRAIL")


def intersect_trail_with_existing_box(cutobject, trail):
    # cutobject is the object that will be cut to the Map shapes

    # Replace cutobject's own geometry with a CLEAN tall prism built from
    # just its flat 2D footprint, before anything else. The old approach
    # instead scaled cutobject's REAL mesh 1000x in Z to build a "cookie
    # cutter" tall enough to safely envelop the trail tube regardless of
    # terrain height -- harmless for a flat-ish tile, but a puzzle piece has
    # its own terrain-following top AND a small bottom-rim bevel; scaling
    # those tiny Z variations 1000x explodes them into wildly distorted
    # slopes right at the piece's edge, which then leak into the final
    # boolean below as spike artifacts unrelated to the trail itself. The
    # final clipped result still ends up baked into cutobject either way
    # (every caller relies on that), just built from clean geometry now.
    from . import geometry2d as g2d  # deferred to avoid circular import at load time

    prism_span = None  # (bottom, top) of the clean prism, once it's built
    footprint = g2d.footprint_with_holes(cutobject, down_only=True)
    if footprint is not None and not footprint.is_empty:
        mc = [cutobject.matrix_world @ Vector(c) for c in cutobject.bound_box]
        bottom_z = min(v.z for v in mc) - 1000.0
        top_z = max(v.z for v in mc) + 1000.0
        verts, faces = [], []
        for part in g2d.iter_polygons(footprint):
            _extrude_flat_polygon(g2d, part, bottom_z, top_z, verts, faces)
        if verts:
            new_mesh = bpy.data.meshes.new(cutobject.data.name)
            new_mesh.from_pydata(verts, [], faces)
            new_mesh.update()
            _clean_solid_mesh(new_mesh)
            old_mesh = cutobject.data
            # verts above are WORLD-space (footprint_with_holes/bound_box
            # both already account for matrix_world) -- reset the object's
            # own transform so it doesn't get re-applied on top.
            cutobject.matrix_world = Matrix.Identity(4)
            cutobject.data = new_mesh
            bpy.data.meshes.remove(old_mesh)
            prism_span = (bottom_z, top_z)

    print(f"Trail name {trail.name}")

    robj2 = None

    bpy.ops.object.select_all(action="DESELECT")

    cutobject.select_set(True)
    bpy.context.view_layer.objects.active = cutobject

    # cube = bpy.data.objects.get(cutobject)
    cube = cutobject
    if not cube:
        print(f"Object named '{cutobject}' not found.")
        return

    # Get cube's bounding box in world coordinates
    cube_bb = [cube.matrix_world @ Vector(corner) for corner in cube.bound_box]

    def is_point_inside_cube(point, bb):
        min_corner = Vector(
            (min(v[0] for v in bb), min(v[1] for v in bb), min(v[2] for v in bb))
        )
        max_corner = Vector(
            (max(v[0] for v in bb), max(v[1] for v in bb), max(v[2] for v in bb))
        )
        return all(min_corner[i] <= point[i] <= max_corner[i] for i in range(3))

    done = False
    boolObjects = []
    trail_mesh = trail if trail.type == "MESH" else None
    if trail.type == "CURVE":
        bpy.context.view_layer.objects.active = trail
        bpy.ops.object.select_all(action="DESELECT")
        robj2 = trail.copy()
        robj2.data = trail.data.copy()
        bpy.context.collection.objects.link(robj2)
        robj2.select_set(True)
        bpy.ops.object.convert(target="MESH")
        trail_mesh = robj2

    # robj.hide_set(True)

    if trail_mesh:
        if trail_mesh.type == "MESH" and len(trail_mesh.data.vertices) > 0:
            # Check if any vertex is inside the cube
            for v in trail_mesh.data.vertices:
                global_coord = trail_mesh.matrix_world @ v.co
                if is_point_inside_cube(global_coord, cube_bb):
                    # Apply Boolean modifier
                    # print(f"{trail_mesh.name} is inside the Boundaries")
                    if trail_mesh not in boolObjects:
                        boolObjects.append(trail_mesh)
                    # Set done to True so it doesnt delete the object later
                    done = True
                    # Change Collection
                    continue  # No need to keep checking this object
                else:
                    pass
                    # print(f"{trail_mesh.name} is NOT inside the Boundaries")
        else:
            print("No Vertices for Trail Found")
            bpy.data.objects.remove(trail_mesh, do_unlink=True)
            trail_mesh = None

    if done == False:
        bpy.data.objects.remove(cutobject, do_unlink=True)
        if trail_mesh and trail_mesh.name in bpy.data.objects:
            bpy.data.objects.remove(trail_mesh, do_unlink=True)
    # Pfade kopieren, zusammenfügen und die boolean operation mit allen trails kombiniert ausführen
    if done == True:
        copied_objects = []
        # Copy objects
        for obj in boolObjects:
            obj_copy = obj.copy()
            obj_copy.data = obj.data.copy()
            bpy.context.collection.objects.link(obj_copy)
            copied_objects.append(obj_copy)

        # Deselect all
        bpy.ops.object.select_all(action="DESELECT")

        # Select all copied objects and make one active
        for obj in copied_objects:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = copied_objects[0]

        # Join them into a single object
        bpy.ops.object.join()

        merged_object = bpy.context.active_object

        def _still_prism():
            # A boolean that silently did nothing leaves the whole prism: a
            # block in the tile's shape, 1000 mm above and below the map. Real
            # trail geometry never reaches both of its ends.
            if prism_span is None or not cube.data.vertices:
                return False
            zs = [v.co.z for v in cube.data.vertices]
            return min(zs) < prism_span[0] + 1.0 and max(zs) > prism_span[1] - 1.0

        prism_mesh = cube.data.copy()
        clipped = False
        for solver in ("EXACT", "MANIFOLD"):
            boolean_operation(cube, merged_object, "INTERSECT", solver=solver)
            if not _still_prism():
                clipped = True
                break
            print(f"[TP3D trail] '{trail.name}': {solver} INTERSECT did nothing")
            failed_mesh = cube.data
            cube.data = prism_mesh.copy()
            bpy.data.meshes.remove(failed_mesh)
        bpy.data.meshes.remove(prism_mesh)

        bpy.data.objects.remove(merged_object, do_unlink=True)
        if robj2 != None:
            bpy.data.objects.remove(robj2, do_unlink=True)

        if not clipped:
            from .. import progress as _progress  # deferred to avoid circular import at load time

            _progress.WarningsOverlay.add_warning(
                _("Could not cut the trail '{name}' to the map -- it was left out.").format(
                    name=trail.name
                ),
                "warn",
            )
            bpy.data.objects.remove(cube, do_unlink=True)
            return

        if len(cube.data.polygons) == 0:
            # is_point_inside_cube above is only a coarse bbox/point pre-check —
            # a trail vertex can fall just inside the tile's AABB while the
            # actual boolean INTERSECT still yields no geometry (e.g. the trail
            # only grazes a corner). Without this, an empty "_TRAIL_n" object
            # with no mesh data is left behind in the scene.
            bpy.data.objects.remove(cube, do_unlink=True)
            return

        # Keep whatever material the original trail had (e.g. trails
        # generated with alternating TRAIL/YELLOW materials) instead of
        # forcing TRAIL on every merge.
        mat = (
            trail.data.materials[0]
            if trail.data.materials
            else bpy.data.materials.get("TRAIL")
        )
        cube.data.materials.clear()
        cube.data.materials.append(mat)

        from .metadata import (
            writeMetadata,  # deferred to avoid circular import at load time
        )

        writeMetadata(cube, "TRAIL")


def _clean_solid_mesh(mesh, dist=1e-6):
    """Weld near-duplicate verts and dissolve degenerate/zero-area geometry.

    Earcut can leave a few near-coincident vertices that make a solid
    technically non-manifold. Blender's MANIFOLD boolean solver doesn't error
    on that, it silently no-ops (documented failure mode in
    docs/roads-shapely-approach.md and reproduced in terrain.py's
    manifold-check fallback), which looks like "the boolean just didn't
    happen". This is cheap insurance against that.
    """
    mesh.validate(verbose=False)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=dist)
    if bm.edges:
        bmesh.ops.dissolve_degenerate(bm, dist=dist, edges=bm.edges[:])
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def _unfold_shared_edge_runs(mesh):
    """Remove every vertex only two edges meet at, joining those edges.

    A boolean cut can leave a sliver where two faces (say the terrain top
    and a piece's side wall) share two edges in a row around such a vertex.
    Blender calls every edge manifold, but triangulating them gives both
    faces the same sliver triangle, so the exported mesh (STL / 3MF are
    triangles) has an edge used four times -- the slicer's "non-manifold,
    1 open edge". Joining the two edges into one leaves the faces sharing a
    single edge. Returns how many vertices were removed."""
    bm = bmesh.new()
    bm.from_mesh(mesh)
    removed = 0
    for _pass in range(8):
        folded = [
            v for v in bm.verts
            if len(v.link_edges) == 2
            and len(v.link_faces) == 2
            and all(len(f.verts) > 3 for f in v.link_faces)
        ]
        if not folded:
            break
        for v in folded:
            if not v.is_valid or len(v.link_edges) != 2:
                continue
            if not all(len(f.verts) > 3 for f in v.link_faces):
                continue
            bmesh.utils.vert_collapse_edge(v, v.link_edges[0])
            removed += 1
    if removed:
        bm.to_mesh(mesh)
        mesh.update()
    bm.free()
    return removed


def _extrude_flat_polygon(g2d_mod, polygon, bottom_z, top_z, verts, faces):
    """Append a flat-bottomed, flat-topped solid prism for one Shapely polygon.

    Same manifold construction as buildings (`osm._append_building`): earcut
    caps with shared, index-referenced vertices plus consistently-wound wall
    quads, so normals come out correct with no `recalculateNormals` call.

    This is a fast (pure 2D) replacement for the old curve bevel+extrude
    tessellation -- the actual terrain-following shape is produced afterward
    by a real 3D boolean against the map, not by this flat prism itself.
    """
    # The floor/roof/wall winding below assumes a CCW exterior ring and CW
    # holes (the standard convention earcut/this function rely on). Shapely
    # buffer()/intersection() output doesn't guarantee that orientation --
    # if it comes back reversed, every triangle and wall quad winds backwards
    # and every normal ends up flipped, which silently breaks the boolean
    # against the map. Normalize it explicitly rather than assume.
    g2d_mod._require_shapely()
    polygon = g2d_mod.orient(polygon)

    ext = list(polygon.exterior.coords)
    if len(ext) > 1 and ext[0] == ext[-1]:
        ext = ext[:-1]
    if len(ext) < 3:
        return
    holes = []
    for interior in polygon.interiors:
        ring = list(interior.coords)
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring = ring[:-1]
        if len(ring) >= 3:
            holes.append(ring)
    triangulate = g2d_mod._cdt_triangulate(polygon, ext, holes)
    if triangulate is None:
        return
    verts2d, cap_tris, ring_idx_lists = triangulate
    n2 = len(verts2d)
    base = len(verts)
    for vx, vy in verts2d:
        verts.append((vx, vy, bottom_z))
    for vx, vy in verts2d:
        verts.append((vx, vy, top_z))
    for ia, ib, ic in cap_tris:
        faces.append((base + ic, base + ib, base + ia))  # floor (down)
        faces.append((base + n2 + ia, base + n2 + ib, base + n2 + ic))  # roof (up)
    for ring_idxs in ring_idx_lists:
        rn = len(ring_idxs)
        for i in range(rn):
            a = base + ring_idxs[i]
            b = base + ring_idxs[(i + 1) % rn]
            c = base + n2 + ring_idxs[(i + 1) % rn]
            d = base + n2 + ring_idxs[i]
            faces.append((a, b, c, d))


def _ensure_outward_normals_per_island(obj):
    """Like the normals fix _bevel_bottom_edges runs inline on the slab
    (bottom-face-by-Z-position, flip-if-facing-up), but judges and (if
    needed) flips each loose/disconnected island of obj's mesh
    independently, using that island's OWN lowest face(s) as the
    down-facing reference.

    A puzzle piece assembled by cut_into_puzzle_pieces can carry several
    unconnected shells at different heights -- the terrain slab, plus a
    raised road mesh and/or building meshes bpy.ops.object.join()ed on top --
    joining never welds them into one manifold. A single whole-object check
    only ever samples the OBJECT's overall lowest point, which is always the
    terrain slab, so a raised shell that came out inverted on its own is
    invisible to that check -- and even if it weren't, flipping every face in
    the object uniformly would just as happily flip an already-correct slab
    along with a genuinely bad shell. Each island needs its own judgment and
    its own flip.
    """
    recalculateNormals(obj)

    mesh = obj.data
    if not mesh.polygons:
        return

    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.faces.ensure_lookup_table()
    bm.normal_update()

    visited = [False] * len(bm.faces)
    islands = []
    for seed in bm.faces:
        if visited[seed.index]:
            continue
        island = []
        stack = [seed]
        visited[seed.index] = True
        while stack:
            f = stack.pop()
            island.append(f)
            for e in f.edges:
                for nf in e.link_faces:
                    if not visited[nf.index]:
                        visited[nf.index] = True
                        stack.append(nf)
        islands.append(island)

    for island in islands:
        verts = {v for f in island for v in f.verts}
        min_z = min(v.co.z for v in verts)
        max_z = max(v.co.z for v in verts)
        z_tol = max(1e-3, (max_z - min_z) * 0.01)
        bottom_normals_z = [
            f.normal.z
            for f in island
            if all(abs(v.co.z - min_z) < z_tol for v in f.verts)
        ]
        if not bottom_normals_z or sum(bottom_normals_z) / len(bottom_normals_z) < 0:
            continue  # already facing down (or no clear bottom) -- leave this island alone
        bmesh.ops.reverse_faces(bm, faces=island)

    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def _bevel_bottom_edges(obj, bevel_width):
    """Chamfer the rim where the bottom face meets the side walls.

    Only the BOTTOM rim -- not the top edge or the vertical tab/blank side
    walls -- so pieces still print flat and the interlocking shape on top
    stays exact; the bevel just eases the bottom corner (helps pieces seat
    into each other without snagging, and softens the first-layer edge).

    Pure bmesh -- one bm.from_mesh()/bm.to_mesh() round trip, no bpy.ops
    calls and no EDIT/OBJECT mode switching. The original version drove this
    through bpy.ops.mesh.bevel/region_to_loop/normals_make_consistent inside
    a real EDIT-mode session (simpler to verify against Blender's own
    operators when this was first written), but at dozens-to-hundreds of
    puzzle pieces the per-call operator/mode-switch overhead adds up. Same
    face/edge selection logic as before (bottom faces by Z position -> the
    boundary edges of that face region -> bevel that edge loop), just done
    directly on the bmesh instead of through the operator/edit-mode layer.

    The bottom faces are identified purely by Z POSITION (every vertex near
    the mesh's minimum Z), never by face-normal direction.
    bmesh.ops.recalc_face_normals() (still run below, since correct normals
    matter for export/printing) can produce a set of normals that's
    internally CONSISTENT but globally INVERTED for some piece shapes -- a
    known limitation on thin/concave solids. Selecting by normal.z direction
    would then grab the TOP face on an affected piece and bevel the wrong
    side, which is exactly what happened. Z position is a plain geometric
    fact, unaffected by which way the normals ended up pointing.
    """
    if bevel_width <= 0 or not obj.data.vertices:
        return

    # TEMP DIAGNOSTIC: fine-grained step-by-step timing, to find out exactly
    # which line is slow at higher resolution (the earlier, coarser buckets
    # weren't enough to tell whether it's mesh loading, normals, boundary
    # detection, or the actual bmesh.ops.bevel call itself). Remove once the
    # real cost is identified and addressed.
    _t_start = time.time()

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    _t_load = time.time()

    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    if not bm.verts:
        bm.free()
        return
    n_verts_in, n_faces_in, n_edges_in = len(bm.verts), len(bm.faces), len(bm.edges)

    # --- outward-normal fix (was _ensure_outward_normals) ---
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.normal_update()
    _t_recalc = time.time()

    z_values = [v.co.z for v in bm.verts]
    min_z, max_z = min(z_values), max(z_values)
    z_tol = max(1e-3, (max_z - min_z) * 0.01)
    bottom_faces = [
        f for f in bm.faces
        if all(abs(v.co.z - min_z) < z_tol for v in f.verts)
    ]
    _t_bottomsel = time.time()

    bottom_normals_z = [f.normal.z for f in bottom_faces]
    _flipped = False
    if bottom_normals_z and sum(bottom_normals_z) / len(bottom_normals_z) >= 0:
        # Bottom face(s) point up instead of down -- the whole mesh is
        # globally inside-out. Reverse every face (never just the bottom
        # ones) so the flip keeps the mesh internally consistent.
        bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
        bm.normal_update()
        _flipped = True
    _t_flip = time.time()

    n_bottom = len(bottom_faces)
    print(
        f"[TP3D puzzle bevel] {obj.name}: {n_bottom} bottom face(s) found (by Z position)"
    )

    if n_bottom == 0:
        bm.to_mesh(obj.data)
        bm.free()
        obj.data.update()
        return

    # --- boundary edges of the bottom-face region (was region_to_loop) ---
    bottom_face_set = set(bottom_faces)
    boundary_edges = set()
    for f in bottom_faces:
        for e in f.edges:
            if sum(1 for lf in e.link_faces if lf in bottom_face_set) < 2:
                boundary_edges.add(e)
    boundary_edges = list(boundary_edges)
    _t_boundary = time.time()

    n_edges = len(boundary_edges)
    print(
        f"[TP3D puzzle bevel] {obj.name}: {n_edges} boundary edge(s) selected, beveling {bevel_width}mm"
    )

    if n_edges > 0:
        # clamp_overlap: without it, a fixed-width bevel is applied
        # unconditionally everywhere, including at sharp/acute corners
        # (common on the radial puzzle shape's hub and ring-split
        # junctions, and on tab-curve corners generally) where a full-width
        # bevel geometrically overlaps itself, producing the self-
        # intersecting sliver faces seen at those corners. With it,
        # Blender's own bevel operator automatically shrinks the offset
        # locally wherever the full width would overlap, instead of always
        # applying the same fixed width.
        bmesh.ops.bevel(
            bm,
            geom=boundary_edges,
            offset=bevel_width,
            offset_type='OFFSET',
            segments=1,
            affect='EDGES',
            clamp_overlap=True,
            profile=0.5,
        )
    _t_bevel = time.time()

    bm.to_mesh(obj.data)
    _t_to_mesh = time.time()
    bm.free()
    obj.data.update()
    _t_end = time.time()

    print(
        f"[TP3D puzzle bevel timing] {obj.name}: "
        f"in(v={n_verts_in},f={n_faces_in},e={n_edges_in}) "
        f"out(v={len(obj.data.vertices)}) "
        f"load={_t_load - _t_start:.3f}s "
        f"recalc_normals={_t_recalc - _t_load:.3f}s "
        f"bottom_select={_t_bottomsel - _t_recalc:.3f}s "
        f"flip[{_flipped}]={_t_flip - _t_bottomsel:.3f}s "
        f"boundary_edges={_t_boundary - _t_flip:.3f}s "
        f"bevel_op(n_edges={n_edges})={_t_bevel - _t_boundary:.3f}s "
        f"to_mesh={_t_to_mesh - _t_bevel:.3f}s "
        f"free+update={_t_end - _t_to_mesh:.3f}s "
        f"TOTAL={_t_end - _t_start:.3f}s"
    )


def _cut_terrain_slab(terrain_obj, poly, bottom_z, top_z, name, matrix_world=None):
    """Cut ONE flat-prism + boolean-INTERSECT terrain slab for a single 2D
    polygon against terrain_obj, preserving terrain_obj's own per-face
    paint-mode element colors (water/forest/city/etc) through the cut.

    Shared by cut_into_puzzle_pieces / build_puzzle_holder here, and by the
    premium sliding-puzzle generator's own equivalent functions
    (cut_into_sliding_puzzle_pieces / build_sliding_puzzle_frame in
    premium/utils_pe.py) -- a holder's own terrain cap used to build this
    same shape by hand with its own separate, slightly different code path,
    which was exactly why it didn't get colors: its cutter object started
    with NO material slots of its own before the boolean ran. Populating the
    result mesh with terrain_obj's OWN material list, in the SAME order,
    BEFORE the INTERSECT is what actually makes Blender's boolean modifier
    carry each source face's material_index through correctly -- an object
    that starts with no material slots at all apparently doesn't reliably
    carry a real material_index attribute through the operation even once
    slots get merged in afterward, so every face silently falls back to slot
    0 regardless of what the merged material list ends up containing.

    *poly*/*bottom_z*/*top_z* are in world space by default. Pass
    *matrix_world* to give them in that object space instead -- the slab
    object then carries that transform, so its vertices stay small, local
    coordinates. Use this when the slab will be unioned onto an object built
    around its own local origin: a map sits at UTM-sized world coordinates
    (~1e5), where float32 vertex positions only resolve ~0.008mm, so a
    world-space slab's walls can't line up exactly with that object's own
    exact local walls and the union leaves slivers along the seam.

    Returns the new object, or None if the polygon produced no geometry, or
    the INTERSECT emptied it out entirely (removed in that case too).
    """
    from . import geometry2d as g2d  # deferred to avoid circular import at load time

    verts, faces = [], []
    for part in g2d.iter_polygons(poly):
        _extrude_flat_polygon(g2d, part, bottom_z, top_z, verts, faces)
    if not verts:
        return None

    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    _clean_solid_mesh(mesh)
    for m in terrain_obj.data.materials:
        mesh.materials.append(m)

    obj = bpy.data.objects.new(mesh.name, mesh)
    bpy.context.collection.objects.link(obj)
    if matrix_world is not None:
        obj.matrix_world = matrix_world
        bpy.context.view_layer.update()

    boolean_operation(obj, terrain_obj, "INTERSECT")
    if len(obj.data.vertices) == 0:
        bpy.data.objects.remove(obj, do_unlink=True)
        return None
    _unfold_shared_edge_runs(obj.data)
    return obj


def piece_grid_label(row, col):
    """Spreadsheet-style piece label for a 0-indexed (row, col) pair: A1, A2,
    ..., Z1, AA1, ... -- row becomes a base-26 letter (A, B, ..., Z, AA, AB,
    ...), col becomes a 1-indexed digit."""
    letters = ""
    n = row + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return f"{letters}{col + 1}"


def cut_into_puzzle_pieces(
    terrain_obj,
    pieces,
    tolerance_mm=0.3,
    roads_data=None,
    buildings_data=None,
    piece_bounds=None,
    keep_terrain_obj=False,
    overlay=None,
    progress_start=0.0,
    progress_end=1.0,
    rotation_deg=0.0,
    puzzle_size=None,
    element_objs=None,
    element_parts_out=None,
):
    """Cut a single finished map tile into separate jigsaw puzzle piece objects.

    `terrain_obj` -- a normal, already-generated (and trail-merged, if
    applicable) map tile object. Cut apart AFTER full generation rather than
    generating each piece independently, so every piece shares one continuous
    terrain/trail layout with no per-piece elevation-fetch seams.

    `pieces` -- list of dicts {'row', 'col', 'points': [[x, y], ...]} where
    (x, y) are normalized [0, 1] coordinates over terrain_obj's own footprint
    (0,0 / 1,1 = opposite corners of its world-space bounding box) -- matches
    how the picker page lays out its rows x columns jigsaw grid over the
    drawn rectangle. Each piece's boundary is expected to already include its
    interlocking tab/blank curves; this function does not generate jigsaw
    geometry itself. An optional 'center': [x, y] (same normalization) sets
    the piece's origin directly -- sent for hex/radial pieces, whose row/col
    don't describe a rectangular grid.

    `tolerance_mm` -- real-world gap to leave between adjacent pieces.
    Applied as a uniform inward `buffer()` on every piece polygon, which
    gives every shared edge -- straight or curved tab/blank alike -- the same
    gap without any jigsaw-specific tolerance math.

    `roads_data` / `buildings_data` -- caches produced by the puzzle blank's
    own generation pass (see `_puzzle_roads_data` in generation.py and
    `_puzzle_buildings_data` in osm/buildings.py). Both elements are built as
    standalone whole-map objects that this function never slices directly;
    instead their footprints are re-clipped to each piece's own polygon and
    joined onto that piece here.

    Reuses the exact same flat-prism-then-INTERSECT technique already proven
    for `single_color_mode_curve`: `_extrude_flat_polygon` for a clean
    manifold solid, `_clean_solid_mesh` to keep MANIFOLD booleans from
    silently no-opping on near-degenerate geometry, `boolean_operation` for
    the cut itself.

    Each piece's bottom rim is also chamfered (`_bevel_bottom_edges`) by
    min(0.5mm, minThickness / 2), so pieces seat into each other more easily
    and the bottom edge isn't perfectly sharp.

    `piece_bounds` -- (x_min, x_max, y_min, y_max) to normalize *pieces*'
    own [0, 1] points against an explicit sub-region instead of terrain_obj's
    own full bounding box, for when terrain_obj is actually LARGER than the
    puzzle itself (e.g. it also covers a frame's outer margin, see
    build_puzzle_holder's own frame_terrain_obj) and the puzzle's own points
    shouldn't be reinterpreted against that bigger extent.

    `keep_terrain_obj` -- if True, terrain_obj is left alone (not removed)
    once every piece has been extracted, for a caller that still needs it
    afterward (e.g. to also cut a holder's own terrain rim from the SAME
    object/paint pass instead of a second, independently-fetched tile).

    `overlay` / `progress_start` / `progress_end` -- optional ProgressOverlay
    and the percent range to spread it over. The cut itself (boolean
    INTERSECT per piece) is fast; per-piece beveling is the actual visible
    work, so progress is reported as "Create Puzzle Piece done/total" once
    each piece's bevel completes, rather than a single static message for
    the whole cutting pass.

    `rotation_deg` / `puzzle_size` -- the puzzle's own shapeRotation (CCW,
    degrees) and its UNROTATED (width, height). The pieces' [0, 1] points
    already describe the rotated layout over the rotated bounding box, but
    each piece's origin is placed at its raster cell center, which has to be
    computed in the unrotated grid and then rotated about the puzzle center
    -- otherwise every origin lands where it would be at rotation 0.

    `element_objs` -- Multi Extruder Mode: the map's element shells (water,
    forest, roads, buildings, ...), each its own object sitting in a recess
    of terrain_obj. Every shell is sliced with the same (tolerance-shrunk)
    outline as each piece, so a piece keeps its own shells, printed in place
    with it; each slice shares its piece's origin and carries the shell's
    metadata plus PARENT = its piece. The slices are appended to
    `element_parts_out`; element_objs themselves are left for the caller.

    Returns `(piece_objs, seam_polys)` -- the list of newly created piece
    objects, and the list of each survivor's own true (pre-tolerance-shrink)
    world-space Shapely polygon in the same order, for callers that want the
    exact jigsaw seam lines (e.g. build_puzzle_holder engraving them onto the
    holder floor). `terrain_obj` itself is removed once every piece has been
    extracted, unless *keep_terrain_obj* is set.
    """
    from shapely.affinity import translate as _shapely_translate

    from . import geometry2d as g2d  # deferred to avoid circular import at load time
    from .scene import (
        set_origin_to_3d_cursor,  # deferred to avoid circular import at load time
    )

    mc = [terrain_obj.matrix_world @ Vector(c) for c in terrain_obj.bound_box]
    if piece_bounds is not None:
        x_min, x_max, y_min, y_max = piece_bounds
    else:
        x_min = min(v.x for v in mc)
        x_max = max(v.x for v in mc)
        y_min = min(v.y for v in mc)
        y_max = max(v.y for v in mc)
    z_min = min(v.z for v in mc)
    z_max = max(v.z for v in mc)
    element_objs = list(element_objs or ())
    # Buildings stand above the terrain: the prisms must cover them too.
    for elem in element_objs:
        ec = [elem.matrix_world @ Vector(c) for c in elem.bound_box]
        z_min = min(z_min, min(v.z for v in ec))
        z_max = max(z_max, max(v.z for v in ec))
    bottom_z = z_min - 10.0
    top_z = z_max + 10.0

    materials = list(terrain_obj.data.materials)
    # terrain_obj already carries the full writeMetadata("MAP") dump (Horizontal
    # Scale, objSize, Shape, edge_south/north/west/east, etc. -- set by
    # createTerrainFromSelected before this function runs) plus whatever the
    # caller tagged it with. Brand-new piece objects don't inherit custom
    # properties through bpy.data.objects.new()/booleans, so copy everything
    # over verbatim rather than re-deriving a subset of fields by hand.
    terrain_metadata = dict(terrain_obj.items())
    bevel_width = min(0.5, bpy.context.scene.tp3d.minThickness / 2)
    piece_objs = []
    seam_polys = []

    # Grid dimensions, inferred from the pieces themselves rather than passed
    # in -- used below to re-home each piece's origin to its own regularly-
    # spaced RASTER cell center (e.g. objSize=100 over 5 rows -> centers 20mm
    # apart), not the actual jigsaw shape's bounding-box center, which is
    # skewed off-center by that piece's own tabs/blanks bulging asymmetrically
    # into its neighbors.
    rows_total = max((p.get("row", 0) for p in pieces), default=0) + 1
    cols_total = max((p.get("col", 0) for p in pieces), default=0) + 1
    grid_cx, grid_cy = (x_min + x_max) / 2, (y_min + y_max) / 2
    grid_w, grid_h = puzzle_size if puzzle_size else (x_max - x_min, y_max - y_min)
    grid_cos = math.cos(math.radians(rotation_deg or 0.0))
    grid_sin = math.sin(math.radians(rotation_deg or 0.0))
    _orig_cursor_loc = bpy.context.scene.cursor.location.copy()

    # DEBUG ONLY: flat (z=0) copies of each piece's actual cutter polygon
    # (the same outline -- post tolerance-buffer -- that gets extruded into
    # the 3D prism below), laid out in a row below the real puzzle so the
    # 2D jigsaw shapes themselves can be inspected independently of the
    # boolean-INTERSECT result. Shifted in -Y by the puzzle's own Y extent
    # plus a fixed gap; X stays untouched so each cutter lines up directly
    # under its real piece for easy comparison.
    debug_y_offset = -(y_max - y_min) - 20.0
    debug_coll = (
        g2d.debug_collection("TP3D_Debug_PuzzleCutters") if bpy.app.debug else None
    )

    total_pieces = len(pieces)

    # Group pieces by row and find each row's true normalized Y extent, from
    # the pieces' own raw points -- these already include however far a
    # tab/blank curve bulges past the nominal cell edge, so this is the
    # exact footprint every piece in the row actually needs, not a guess.
    # Used below to pre-crop terrain_obj down to a thin per-row strip
    # ONCE, instead of running every single piece's boolean against the
    # WHOLE map: Blender's boolean cost scales with total operand
    # complexity, so without this a puzzle with N pieces per row pays the
    # full map's boolean cost N times over -- and a denser (higher
    # resolution) map mesh makes that multiplier much worse, which is
    # exactly the "resolution 3 is fast, resolution 10 takes ~5s/piece"
    # behavior seen in the piece-timing diagnostic below (that 5s was
    # entirely the per-piece INTERSECT against the full terrain mesh).
    _rows = {}
    for _p in pieces:
        _row = _p.get("row", 0)
        _ys = [ny for _, ny in _p["points"]]
        _lo, _hi = min(_ys), max(_ys)
        if _row not in _rows:
            _rows[_row] = [_lo, _hi, [_p]]
        else:
            _entry = _rows[_row]
            _entry[0] = min(_entry[0], _lo)
            _entry[1] = max(_entry[1], _hi)
            _entry[2].append(_p)
    # Fixed-mm pad -- not a design tolerance, just float/edge safety so the
    # crop boundary never sits exactly on a piece's own true edge.
    _row_crop_pad = 2.0

    # _ensure_outward_normals_per_island (after the road/building join,
    # below) still goes through bpy.ops mode_set(EDIT)/mode_set(OBJECT) --
    # each of those pushes a full undo snapshot when global undo is on, and
    # undo isn't meaningful mid-generation anyway (the whole puzzle is one
    # atomic operator call), so it's switched off for the duration of this
    # loop and restored afterward regardless of outcome. (_bevel_bottom_edges
    # itself no longer does this at all -- it's pure bmesh now -- and the
    # actual dominant per-piece cost turned out to be the boolean INTERSECT
    # against the full terrain, which the per-row cropping above addresses.)
    _orig_use_global_undo = bpy.context.preferences.edit.use_global_undo
    bpy.context.preferences.edit.use_global_undo = False
    try:
        _pieces_done = 0
        for _row_key in sorted(_rows):
          _y_lo_norm, _y_hi_norm, _row_pieces = _rows[_row_key]
          row_y_lo = y_min + _y_lo_norm * (y_max - y_min) - _row_crop_pad
          row_y_hi = y_min + _y_hi_norm * (y_max - y_min) + _row_crop_pad
          # _cut_terrain_slab (not a hand-rolled extrude+boolean here) so the
          # row strip picks up terrain_obj's material list BEFORE the
          # INTERSECT the same proven way piece cutting itself relies on --
          # an object with no material slots yet doesn't reliably carry
          # material_index through Blender's boolean modifier (see that
          # function's own docstring), which would otherwise silently lose
          # every piece's paint-mode colors in this row.
          g2d._require_shapely()
          row_box = g2d.box(x_min - _row_crop_pad, row_y_lo, x_max + _row_crop_pad, row_y_hi)
          _row_t0 = time.time()  # TEMP DIAGNOSTIC, see print below
          row_terrain_obj = _cut_terrain_slab(
              terrain_obj, row_box, bottom_z, top_z, f"_row_strip_{_row_key}"
          )
          print(
              f"[TP3D puzzle row timing] row {_row_key}: "
              f"{len(_row_pieces)} piece(s), row_strip_cut={time.time() - _row_t0:.3f}s, "
              f"fell_back_to_full_terrain={row_terrain_obj is None}"
          )
          # Shouldn't happen -- the row strip always covers at least its own
          # pieces' bounds -- but fall back to the full terrain rather than
          # silently dropping this row's pieces if it somehow comes back empty.
          _row_cut_source = row_terrain_obj if row_terrain_obj is not None else terrain_obj

          for piece in _row_pieces:
            _piece_t0 = time.time()  # TEMP DIAGNOSTIC, see summary print below
            world_xy = [
                (x_min + nx * (x_max - x_min), y_min + ny * (y_max - y_min))
                for nx, ny in piece["points"]
            ]
            poly = g2d.xy_ring_to_polygon(world_xy)
            if poly is None or poly.is_empty:
                continue
            # Captured BEFORE the tolerance shrink below -- this is the true,
            # gap-free jigsaw seam (tabs/blanks included) two neighboring pieces
            # actually share, which is what build_puzzle_holder engraves onto the
            # holder floor. The shrunk version used for the cut itself leaves a
            # tiny tolerance gap on every edge that would otherwise double every
            # seam line into two parallel ones.
            seam_poly = poly
            if tolerance_mm > 0:
                # join_style='mitre' (not the default 'round'): a round join adds
                # up to 8 small arc segments at every convex corner it shrinks,
                # and the jigsaw curve is already a polyline with many slightly-
                # angled segments -- every one of those bends would otherwise
                # sprout its own little cluster of extra vertices. Mitre just
                # extends the two adjacent edges to meet at a single sharp point.
                poly = g2d.validate(poly.buffer(-tolerance_mm / 2, join_style="mitre"))
            if poly is None or poly.is_empty:
                continue

            verts, faces = [], []
            for part in g2d.iter_polygons(poly):
                _extrude_flat_polygon(g2d, part, bottom_z, top_z, verts, faces)
            if not verts:
                continue

            row, col = piece.get("row", 0), piece.get("col", 0)
            piece_label = piece_grid_label(row, col)

            if debug_coll is not None:
                for i, part in enumerate(g2d.iter_polygons(poly)):
                    dbg_obj = g2d.polygon_to_mesh(
                        f"{terrain_obj.name}_piece_{piece_label}_cutter_{i}", part
                    )
                    if dbg_obj is None:
                        continue
                    for coll in list(dbg_obj.users_collection):
                        coll.objects.unlink(dbg_obj)
                    debug_coll.objects.link(dbg_obj)
                    dbg_obj.location.y = debug_y_offset

            mesh = bpy.data.meshes.new(piece_label)
            mesh.from_pydata(verts, [], faces)
            mesh.update()
            _clean_solid_mesh(mesh)
            for m in materials:
                mesh.materials.append(m)

            piece_obj = bpy.data.objects.new(mesh.name, mesh)
            bpy.context.collection.objects.link(piece_obj)

            boolean_operation(piece_obj, _row_cut_source, "INTERSECT")
            _piece_t_cut = time.time()
            if len(piece_obj.data.vertices) == 0:
                bpy.data.objects.remove(piece_obj, do_unlink=True)
                continue

            # piece_obj was created via bpy.data.objects.new() with an identity
            # transform, so its mesh still carries the raw WORLD-space
            # coordinates verts/faces were built from above -- origin sitting at
            # world (0,0,0), potentially far from the piece's actual location.
            # _bevel_bottom_edges' clamp_overlap leans on edge-length precision
            # to keep the bevel from self-intersecting on the tab/blank curve, so
            # re-home the origin to this piece's own RASTER cell center now,
            # before beveling, rather than after the whole cut like the caller
            # used to -- the bevel itself needs to run on small, origin-local
            # coordinates instead of whatever large offset the piece happens to
            # sit at in the scene. Using the cell center (not the shared puzzle
            # center, and not this shape's own bounding-box center, which tabs/
            # blanks skew off-center) is also what callers like BottomText rely
            # on obj.location for afterward.
            # Hex/radial pieces carry their own normalized "center" (their
            # row/col are axial hex / ring-segment indices, not a rectangular
            # grid, so the cell math below would put them on a fake square
            # grid). It's normalized against the same rotated bbox as
            # "points", so no rotation is applied here. A heavily boundary-
            # clipped hex can have its nominal center outside what is left
            # of it -- fall back to a point inside the piece then.
            center = piece.get("center")
            if center:
                origin_x = x_min + center[0] * (x_max - x_min)
                origin_y = y_min + center[1] * (y_max - y_min)
                if not seam_poly.contains(g2d.Point(origin_x, origin_y)):
                    inside = seam_poly.centroid
                    if not seam_poly.contains(inside):
                        inside = seam_poly.representative_point()
                    origin_x, origin_y = inside.x, inside.y
            else:
                cell_dx = ((col + 0.5) / cols_total - 0.5) * grid_w
                cell_dy = ((row + 0.5) / rows_total - 0.5) * grid_h
                origin_x = grid_cx + cell_dx * grid_cos - cell_dy * grid_sin
                origin_y = grid_cy + cell_dx * grid_sin + cell_dy * grid_cos
            bpy.context.scene.cursor.location.x = origin_x
            bpy.context.scene.cursor.location.y = origin_y
            set_origin_to_3d_cursor(piece_obj)

            _bevel_bottom_edges(piece_obj, bevel_width)
            _piece_t_bevel = time.time()

            _pieces_done += 1
            if overlay is not None:
                done = _pieces_done
                pct = progress_start + (done / total_pieces) * (progress_end - progress_start)
                overlay.update(pct, f"Create Puzzle Piece {done}/{total_pieces}", piece_label)

            if roads_data is not None:
                from .osm.roads import (
                    roads_geometry_for_polygon,  # deferred to avoid circular import
                )

                road_polygon, terrain_tris, el_sHeight, level_radius = roads_data
                clipped = road_polygon.intersection(poly)
                if not clipped.is_empty:
                    road_verts, road_faces = roads_geometry_for_polygon(
                        clipped, terrain_tris, el_sHeight, level_radius, road_polygon
                    )
                    if road_verts:
                        road_mesh = bpy.data.meshes.new(f"_road_{row}_{col}")
                        road_mesh.from_pydata(road_verts, [], road_faces)
                        road_mesh.update()
                        road_mesh.validate(verbose=False)
                        roads_mat = bpy.data.materials.get("ROADS")
                        if roads_mat:
                            road_mesh.materials.append(roads_mat)
                        road_piece = bpy.data.objects.new(road_mesh.name, road_mesh)
                        bpy.context.collection.objects.link(road_piece)
                        bpy.ops.object.select_all(action="DESELECT")
                        road_piece.select_set(True)
                        piece_obj.select_set(True)
                        bpy.context.view_layer.objects.active = piece_obj
                        bpy.ops.object.join()
            _piece_t_road = time.time()

            if buildings_data is not None:
                from .osm.buildings import (
                    buildings_geometry_for_polygon,  # deferred to avoid circular import
                )

                b_verts, b_faces = buildings_geometry_for_polygon(poly, buildings_data)
                if b_verts:
                    b_mesh = bpy.data.meshes.new(f"_buildings_{row}_{col}")
                    b_mesh.from_pydata(b_verts, [], b_faces)
                    b_mesh.update()
                    b_mesh.validate(verbose=False)
                    buildings_mat = bpy.data.materials.get("BUILDINGS")
                    if buildings_mat:
                        b_mesh.materials.append(buildings_mat)
                    b_piece = bpy.data.objects.new(b_mesh.name, b_mesh)
                    bpy.context.collection.objects.link(b_piece)
                    bpy.ops.object.select_all(action="DESELECT")
                    b_piece.select_set(True)
                    piece_obj.select_set(True)
                    bpy.context.view_layer.objects.active = piece_obj
                    bpy.ops.object.join()
            _piece_t_buildings = time.time()

            # Road/building meshes just joined above are their own unconnected
            # shells sitting at a different height than the terrain slab --
            # _bevel_bottom_edges' own normals fix (earlier, right after the
            # terrain INTERSECT) only ever validates the slab itself, so
            # re-check per island now that every shell this piece will ever
            # have is actually present.
            _ensure_outward_normals_per_island(piece_obj)
            # Last: the slicer sees triangles (see _unfold_shared_edge_runs).
            _unfold_shared_edge_runs(piece_obj.data)
            _piece_t_normals2 = time.time()

            # TEMP DIAGNOSTIC: per-piece breakdown to find where the ~4s/piece
            # the user is seeing actually goes. Remove once the real cost is
            # identified and addressed.
            print(
                f"[TP3D puzzle piece timing] {piece_label}: "
                f"cut={_piece_t_cut - _piece_t0:.3f}s "
                f"bevel={_piece_t_bevel - _piece_t_cut:.3f}s "
                f"road={_piece_t_road - _piece_t_bevel:.3f}s "
                f"buildings={_piece_t_buildings - _piece_t_road:.3f}s "
                f"normals2={_piece_t_normals2 - _piece_t_buildings:.3f}s "
                f"TOTAL={_piece_t_normals2 - _piece_t0:.3f}s"
            )

            # Mesh-level 3MF paint metadata lives on the data block, not the object,
            # so it isn't carried by the bulk terrain_metadata copy below.
            from .texture import copy_paint_metadata

            copy_paint_metadata(terrain_obj.data, piece_obj.data)

            for k, v in terrain_metadata.items():
                piece_obj[k] = v
            # Override/add after the bulk copy so these always win and are never
            # shadowed by a same-named key from terrain_obj.
            piece_obj["objType"] = "MAP"
            piece_obj["Object type"] = "MAP"
            piece_obj["PuzzleRow"] = row
            piece_obj["PuzzleCol"] = col
            # Distinguishes a jigsaw piece from a sliding-puzzle piece (both set
            # PuzzleRow/PuzzleCol identically) -- BottomText reads this to size
            # its mark text differently per puzzle type.
            piece_obj["PuzzleShape"] = "JIGSAW"
            # Own footprint (local frame) -- the bulk copy above handed every
            # piece the WHOLE map's map_polygon_wkt.
            piece_obj["outline_wkt"] = _shapely_translate(
                poly, xoff=-piece_obj.location.x, yoff=-piece_obj.location.y
            ).wkt
            from .osm import trees as _osm_trees  # deferred to avoid circular import

            _osm_trees.to_piece(
                piece_obj,
                terrain_obj.location,
                _shapely_translate(poly, xoff=-piece_obj.location.x, yoff=-piece_obj.location.y),
            )

            # Multi Extruder shells: the same outline, so each slice fills
            # exactly this piece's part of the recess. The 3D cursor still
            # sits on this piece's cell center (set above).
            for elem in element_objs:
                kind = elem.get("Object type") or "ELEMENT"
                part = _cut_terrain_slab(
                    elem, poly, bottom_z, top_z, f"{piece_label}_{kind}"
                )
                if part is None:
                    continue
                set_origin_to_3d_cursor(part)
                for k, v in elem.items():
                    part[k] = v
                # Its piece (post_process.find_companions follows PARENT) --
                # not PuzzleRow/PuzzleCol, which mark the pieces themselves.
                part["PARENT"] = piece_obj
                if element_parts_out is not None:
                    element_parts_out.append(part)

            piece_objs.append(piece_obj)
            seam_polys.append(seam_poly)

          if row_terrain_obj is not None:
              if bpy.app.debug:
                  # Keep each row strip for inspection, shifted two puzzle-
                  # heights below (the kept original map sits one below), so
                  # the strips' own colors/geometry can be checked separately
                  # from the final pieces.
                  row_terrain_obj.name = f"{terrain_obj.name}_DebugRowStrip_{_row_key}"
                  row_terrain_obj.location.y += 2 * debug_y_offset
              else:
                  bpy.data.objects.remove(row_terrain_obj, do_unlink=True)
    finally:
        bpy.context.preferences.edit.use_global_undo = _orig_use_global_undo

    if not keep_terrain_obj:
        if bpy.app.debug:
            # Keep the original, uncut tile around for inspection when
            # debugging -- shifted aside (same offset the debug cutters
            # above use, so it lands next to them rather than overlapping
            # the real pieces) and stripped of its MAP tag so later
            # scene-wide raycasts/map pickers (e.g. RaycastCurveToAnyMesh's
            # "is this a MAP object" check) can't mistake this leftover for
            # a real, currently-active map.
            terrain_obj.name = f"{terrain_obj.name}_DebugOriginal"
            terrain_obj.location.y += debug_y_offset
            terrain_obj.pop("objType", None)
            terrain_obj.pop("Object type", None)
        else:
            bpy.data.objects.remove(terrain_obj, do_unlink=True)
    bpy.context.scene.cursor.location = _orig_cursor_loc
    return piece_objs, seam_polys


def _rounded_rect_polygon(width, height, radius, quad_segs=8):
    """A Shapely Polygon for a width x height rectangle, centered at the
    origin, with its outer corners rounded to *radius* (clamped so the
    rounding never exceeds half the rectangle's own width/height).
    """
    from . import geometry2d as _g2d  # deferred to avoid circular import at load time

    _g2d._require_shapely()
    radius = max(0.0, min(radius, width / 2, height / 2))
    if radius <= 1e-6:
        return _g2d.box(-width / 2, -height / 2, width / 2, height / 2)
    inner = _g2d.box(
        -width / 2 + radius,
        -height / 2 + radius,
        width / 2 - radius,
        height / 2 - radius,
    )
    return inner.buffer(radius, quad_segs=quad_segs, join_style="round")


def _resolve_holder_font(font_filename):
    """Map an HTML <select> font filename (e.g. "ariblk.ttf") to a real path.

    Only Windows is resolved explicitly here -- matches the level of cross-
    platform support `create_text`'s own existing fallback already has (one
    hardcoded Mac path, nothing for Linux). Returns None (meaning "use
    create_text's own default resolution") if there's no usable match.
    """
    if not font_filename:
        return None
    import os
    import sys

    if sys.platform != "win32":
        return None
    candidate = f"C:/WINDOWS/FONTS/{font_filename}"
    return candidate if os.path.isfile(candidate) else None


def _emboss_holder_text(
    holder_obj,
    text,
    available_w,
    outer_h,
    wall_width,
    top_z,
    font="",
    text_size_mm=None,
    y_offset=0.0,
):
    """Emboss *text* centered on the front (south, -Y) rim of holder_obj and
    join it in as one printable part, in the WHITE material.

    The text's natural size is measured at scale 1 (instead of assuming a
    fixed font size) so it's scaled to *text_size_mm* (or, if not given, to
    fit the rim strip's available height) -- and always clamped to
    *available_w* too, for long strings -- regardless of font metrics or
    string length. *available_w* is the caller's job to compute (the outer
    shape's actual width at the text's own Y position -- simply outer_w-ish
    for a rectangle, but a circle's rim is narrower there than its full
    diameter, see build_circular_puzzle_holder).

    *y_offset* nudges the text further from the outer (south) edge, added
    on top of the nominal `-outer_h/2 + wall_width/2` mid-band position --
    0 for a plain flat rim (build_puzzle_holder's own default), but a caller
    whose rim narrows near the top (e.g. build_sliding_puzzle_frame's own
    top_bevel_mm chamfer, which shifts the OUTER edge inward there while the
    inner/pocket edge stays put) can pass half that chamfer so the text stays
    centered on the actual post-chamfer material band instead of the
    pre-chamfer one.
    """
    from . import text_objects as txt  # deferred: text_objects imports from this module
    from .primitives import (
        setupColors,  # deferred to avoid circular import at load time
    )

    text = (text or "").strip()
    if not text:
        return holder_obj

    setupColors()

    name = "PuzzleHolderText"
    old = bpy.data.objects.get(name)
    if old:
        bpy.data.objects.remove(old, do_unlink=True)

    text_obj = txt.create_text(
        name, text, (0, 0, 0), 1.0, font_path=_resolve_holder_font(font)
    )

    depsgraph = bpy.context.evaluated_depsgraph_get()
    obj_eval = text_obj.evaluated_get(depsgraph)
    bbox = [Vector(c) for c in obj_eval.bound_box]
    natural_w = max(c.x for c in bbox) - min(c.x for c in bbox)
    natural_h = max(c.y for c in bbox) - min(c.y for c in bbox)
    if natural_w <= 1e-6 or natural_h <= 1e-6:
        bpy.data.objects.remove(text_obj, do_unlink=True)
        return holder_obj

    target_h = (
        text_size_mm
        if text_size_mm and text_size_mm > 0
        else max(0.5, wall_width - 1.5)
    )
    scale = min(target_h / natural_h, available_w / natural_w)
    text_obj.scale = (scale, scale, 1)

    raised_height = 0.6
    text_obj.data.extrude = 1.0
    # Z is set so the text is embedded well into the wall and only
    # ~raised_height pokes up above its top surface, regardless of whether
    # Curve.extrude turns out to be one- or two-sided.
    text_obj.location = (
        0,
        -outer_h / 2 + wall_width / 2 + y_offset,
        top_z - 1.0 + raised_height,
    )

    bpy.context.view_layer.objects.active = text_obj
    txt.convert_text_to_mesh(text_obj.name, holder_obj.name, False)

    white_mat = bpy.data.materials.get("WHITE")
    text_obj.data.materials.clear()
    if white_mat:
        text_obj.data.materials.append(white_mat)

    bpy.ops.object.select_all(action="DESELECT")
    text_obj.select_set(True)
    holder_obj.select_set(True)
    bpy.context.view_layer.objects.active = holder_obj
    bpy.ops.object.join()

    return holder_obj


def build_puzzle_holder(
    piece_objs,
    text="",
    wall_width=4.0,
    wall_height=4.0,
    floor_thickness=2.0,
    clearance=0.1,
    corner_radius=5.0,
    pocket_corner_radius=0.0,
    font="",
    text_size_mm=None,
    piece_seam_polys=None,
    seam_width=0.6,
    seam_depth=0.4,
    frame_terrain_obj=None,
    rotation_deg=0.0,
    frame_element_objs=None,
    frame_element_parts_out=None,
):
    """Build a rounded-rectangle tray sized to hold an already-generated
        jigsaw puzzle (cut_into_puzzle_pieces' output).

        *frame_element_objs* -- with *frame_terrain_obj*, in Multi Extruder
        Mode: the element shells sitting in that terrain's recesses. Each is
        cut to the same annulus as the rim's terrain cap, so the rim's
        recesses stay filled; the slices (ExportGroup 2, printed with the
        holder) are appended to *frame_element_parts_out*. The shells
        themselves are left for the caller.

        *rotation_deg* -- the puzzle's own shapeRotation (CCW, degrees). The
        footprint is measured in the puzzle's UNROTATED frame and the holder
        object is rotated by the same angle, so a rotated puzzle gets a
        matching rotated tray instead of one sized to its (larger) world-axis
        bounding box.

        The combined world-space XY bounding box of every object in *piece_objs*
        reconstructs the puzzle's true assembled footprint -- every outer grid
        edge is always straight, only internal seams have tabs, so the union of
        every piece's own bbox equals the original rectangle's footprint
        regardless of the per-piece tolerance shrink. The inner pocket is that
        footprint plus *clearance*; the outer footprint adds *wall_width* of rim
        on every side, with the OUTSIDE corners rounded to *corner_radius*. The
        pocket's own corners are rounded separately to *pocket_corner_radius* --
        normally passed in matching the puzzle's own corner radius (the puzzle
        itself is rounded client-side, baked directly into each piece's
        polygon), so the pocket visually matches whatever the puzzle's actual
        outer corners look like instead of always being sharp.
        The pocket is recessed `wall_height - floor_thickness` deep into the
        top, leaving a solid floor of *floor_thickness* underneath -- the rim
        outside the pocket keeps the full *wall_height*. The holder's own block
        (rim AND pocket floor) gets the BLACK material -- or, whenever
        *frame_terrain_obj* is given, frame_terrain_obj's own plain BASE material
        instead, so the pocket floor blends with the terrain-colored rim rather
        than showing black underneath it (see that parameter's own paragraph
        below). Embossed text (see `_emboss_holder_text`) gets WHITE.

        If *piece_seam_polys* is given (cut_into_puzzle_pieces' own second return
        value -- each piece's true, pre-tolerance-shrink world-space polygon,
        tabs/blanks included), every one of those polygons' boundary rings gets
        engraved as a shallow groove into the pocket floor, so the jigsaw layout
        is visible even with the pieces lifted out. Clipped to the pocket itself,
        so a seam within `seam_width` of the wall doesn't cut into it.

        If *frame_terrain_obj* is given -- an already-elevation-generated terrain
        tile covering at least the holder's own outer footprint, positioned in
        world space (same shape createTerrainFromSelected produces for a normal
        map tile) -- an annulus (outer_poly minus pocket_poly) terrain slab gets
        cut from it and UNIONed onto the rim's own flat top, the same technique
        (and the same _cut_terrain_slab helper, for the same material-preserving
        reason) the premium sliding-puzzle frame uses. Unlike that frame, no
        Z re-anchoring is needed here: the slab's own natural flat bottom always
        lands at world Z=0 (see createTerrainFromSelected/_ctfs_apply_elevation
        -- the bottom face is always seated there regardless of minThickness).
    *wall_height* is itself overridden to floor_thickness (see that override's
        own comment) whenever *frame_terrain_obj* is given, BEFORE any of the
        rim/pocket geometry above is even built -- otherwise a boolean UNION,
        which can only ADD material, would leave the un-shortened flat
        wall_height top exposed as a flat shelf wherever the real terrain dips
        below it. Built short from the start, the terrain cap becomes the rim's
        ONLY visible top surface almost everywhere, with the (now much shorter)
        rim only showing through as a fallback floor wherever terrain dips below
        floor_thickness itself. The holder's own base material is
        frame_terrain_obj's own plain BASE material (not BLACK) in this case --
        see the docstring paragraph above -- so the pocket floor, untouched by
        this union, blends with the terrain-colored rim instead of showing black
        underneath it. *text* is silently ignored
        whenever *frame_terrain_obj* is given -- same reasoning as the sliding
        puzzle frame's own top_bevel_mm: there's no flat surface left to emboss
        into once the rim is real elevation-following terrain instead.
        Consumes (removes) frame_terrain_obj either way.

        Reuses the same flat-prism + boolean technique as
        `cut_into_puzzle_pieces` / `single_color_mode_curve`.
    """
    from shapely.affinity import rotate as _shapely_rotate
    from shapely.affinity import translate as _shapely_translate

    from . import geometry2d as g2d  # deferred to avoid circular import at load time
    from .primitives import (
        setupColors,  # deferred to avoid circular import at load time
    )

    if frame_terrain_obj is not None:
        # Built AT floor_thickness from the very start, rather than at the
        # full wall_height and trimmed back down with a separate DIFFERENCE
        # cutter afterward -- both produce the same final Z range in the end
        # (floor_thickness is already what the rim gets trimmed BACK TO), but
        # building it right the first time skips an entire boolean pass (and
        # whatever seam artifacts that extra cut could leave behind) instead
        # of building tall and cutting it back down. wall_height is unused
        # for anything else once frame_terrain_obj is given (text -- the only
        # other consumer -- is already skipped in that case).
        wall_height = floor_thickness

    objs = [o for o in (piece_objs or []) if o is not None]
    if not objs:
        return None

    x_min = y_min = float("inf")
    x_max = y_max = float("-inf")
    for obj in objs:
        corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        x_min = min(x_min, min(c.x for c in corners))
        x_max = max(x_max, max(c.x for c in corners))
        y_min = min(y_min, min(c.y for c in corners))
        y_max = max(y_max, max(c.y for c in corners))

    puzzle_w = x_max - x_min
    puzzle_h = y_max - y_min
    center_x, center_y = (x_min + x_max) / 2, (y_min + y_max) / 2

    rotation_rad = math.radians(rotation_deg or 0.0)
    cos_r, sin_r = math.cos(rotation_rad), math.sin(rotation_rad)

    def _world_to_local(x, y):
        # World XY -> the holder's own unrotated, puzzle-centered frame.
        dx, dy = x - center_x, y - center_y
        return dx * cos_r + dy * sin_r, -dx * sin_r + dy * cos_r

    if abs(rotation_rad) > 1e-9:
        # The world-axis bbox above only gives the rotated puzzle's CENTER
        # (a rotated rectangle's bbox stays centered on it); its true
        # width/height come from the pieces' own vertices measured in the
        # unrotated frame instead.
        lx_min = ly_min = float("inf")
        lx_max = ly_max = float("-inf")
        for obj in objs:
            mw = obj.matrix_world
            for v in obj.data.vertices:
                w = mw @ v.co
                lx, ly = _world_to_local(w.x, w.y)
                lx_min, lx_max = min(lx_min, lx), max(lx_max, lx)
                ly_min, ly_max = min(ly_min, ly), max(ly_max, ly)
        puzzle_w = lx_max - lx_min
        puzzle_h = ly_max - ly_min
        lcx, lcy = (lx_min + lx_max) / 2, (ly_min + ly_max) / 2
        center_x += lcx * cos_r - lcy * sin_r
        center_y += lcx * sin_r + lcy * cos_r

    pocket_w = puzzle_w + clearance
    pocket_h = puzzle_h + clearance
    outer_w = pocket_w + 2 * wall_width
    outer_h = pocket_h + 2 * wall_width

    outer_poly = _rounded_rect_polygon(outer_w, outer_h, corner_radius)
    pocket_poly = _rounded_rect_polygon(pocket_w, pocket_h, pocket_corner_radius)

    verts, faces = [], []
    for part in g2d.iter_polygons(outer_poly):
        _extrude_flat_polygon(g2d, part, 0.0, wall_height, verts, faces)
    if not verts:
        return None

    mesh = bpy.data.meshes.new("PuzzleHolder")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    _clean_solid_mesh(mesh)
    setupColors()
    if frame_terrain_obj is not None:
        # frame_terrain_obj's own material_index-0 material (its plain,
        # unpainted BASE) becomes the holder's OWN slot 0 -- not an
        # additional slot appended after BLACK, a REPLACEMENT of it -- so the
        # pocket floor (which keeps referencing slot 0, untouched by the
        # terrain-cap union below since that union only adds new geometry to
        # the rim) blends with the terrain-colored surroundings instead of
        # showing black under real terrain. Same reasoning the premium
        # sliding puzzle frame's own wall material uses. The rest of
        # frame_terrain_obj's materials (water/forest/city/etc) still get
        # appended as additional slots after it -- this also pre-populates
        # the SAME material list the terrain cutter itself gets
        # (_cut_terrain_slab, below) before its own boolean, since both
        # sides of that eventual UNION need to already be multi-material for
        # Blender to carry per-face material_index through correctly (see
        # _cut_terrain_slab's own docstring).
        base_mat = (
            frame_terrain_obj.data.materials[0]
            if frame_terrain_obj.data.materials
            else None
        )
        if base_mat is None:
            base_mat = bpy.data.materials.get("BLACK")
        if base_mat is not None:
            mesh.materials.append(base_mat)
        for m in frame_terrain_obj.data.materials:
            if m is not base_mat:
                mesh.materials.append(m)
    else:
        black_mat = bpy.data.materials.get("BLACK")
        if black_mat:
            mesh.materials.append(black_mat)

    holder_obj = bpy.data.objects.new(mesh.name, mesh)
    bpy.context.collection.objects.link(holder_obj)

    # Small overshoot below the pocket's true floor (proportional to
    # floor_thickness, so it can never undercut the floor entirely even if
    # floor_thickness is set very thin) -- cheap insurance against a
    # perfectly coplanar cut face confusing the boolean solver.
    pocket_bottom_z = floor_thickness - min(0.05, floor_thickness * 0.25)
    pocket_verts, pocket_faces = [], []
    for part in g2d.iter_polygons(pocket_poly):
        _extrude_flat_polygon(
            g2d, part, pocket_bottom_z, wall_height + 5.0, pocket_verts, pocket_faces
        )
    cutter_mesh = bpy.data.meshes.new("PuzzleHolderPocketCutter")
    cutter_mesh.from_pydata(pocket_verts, [], pocket_faces)
    cutter_mesh.update()
    _clean_solid_mesh(cutter_mesh)
    cutter_obj = bpy.data.objects.new(cutter_mesh.name, cutter_mesh)
    bpy.context.collection.objects.link(cutter_obj)

    boolean_operation(holder_obj, cutter_obj, "DIFFERENCE")
    bpy.data.objects.remove(cutter_obj, do_unlink=True)

    if piece_seam_polys:
        # Seam polygons are in the same world space as piece_objs' own bound
        # boxes -- shift (and un-rotate) into the holder's local frame
        # (centered on the puzzle) before building ribbon/pocket geometry
        # from them.
        seam_lines = []
        for poly in piece_seam_polys:
            for part in g2d.iter_polygons(poly):
                for ring in [part.exterior] + list(part.interiors):
                    seam_lines.append(
                        [_world_to_local(x, y) for x, y in ring.coords]
                    )
        seam_ribbon = (
            g2d.polylines_to_ribbon(seam_lines, seam_width / 2, quad_segs=4)
            if seam_lines
            else None
        )
        if seam_ribbon is not None and not seam_ribbon.is_empty:
            seam_ribbon = g2d.validate(seam_ribbon.intersection(pocket_poly))
        if seam_ribbon is not None and not seam_ribbon.is_empty:
            # Leaves at least a quarter of the floor intact underneath even if
            # seam_depth is set larger than the floor itself.
            cut_depth = min(seam_depth, floor_thickness * 0.75)
            seam_bottom_z = floor_thickness - cut_depth
            seam_verts, seam_faces = [], []
            for part in g2d.iter_polygons(seam_ribbon):
                _extrude_flat_polygon(
                    g2d, part, seam_bottom_z, wall_height + 5.0, seam_verts, seam_faces
                )
            if seam_verts:
                seam_mesh = bpy.data.meshes.new("PuzzleHolderSeamCutter")
                seam_mesh.from_pydata(seam_verts, [], seam_faces)
                seam_mesh.update()
                _clean_solid_mesh(seam_mesh)
                seam_cutter_obj = bpy.data.objects.new(seam_mesh.name, seam_mesh)
                bpy.context.collection.objects.link(seam_cutter_obj)
                boolean_operation(holder_obj, seam_cutter_obj, "DIFFERENCE")
                bpy.data.objects.remove(seam_cutter_obj, do_unlink=True)

    if frame_terrain_obj is None and text:
        # Must run BEFORE holder_obj.location is set below -- _emboss_holder_
        # text places the text at a fixed offset from LOCAL (0, 0), matching
        # outer_poly/pocket_poly's own local-origin-centered construction.
        available_w = max(
            1.0, outer_w - 6.0
        )  # margin so text clears the rim's outer/inner edges
        _emboss_holder_text(
            holder_obj,
            text,
            available_w,
            outer_h,
            wall_width,
            wall_height,
            font=font,
            text_size_mm=text_size_mm,
        )

    # Positioned at the puzzle's own XY center; Z so the pocket floor's TOP
    # surface (local Z = floor_thickness, where an assembled puzzle would
    # rest) lands exactly on world Z=0 -- the same plane the puzzle pieces
    # themselves sit on.
    holder_obj.location = (center_x, center_y, -floor_thickness)
    holder_obj.rotation_euler.z = rotation_rad
    bpy.context.view_layer.update()

    if frame_terrain_obj is not None:
        # Must run AFTER holder_obj.location is set above -- the annulus
        # cutter below is built in WORLD coordinates (world_outer/world_pocket,
        # rotated and shifted to the holder's own transform), so it can only
        # UNION correctly against a holder_obj that's already sitting at its
        # own real world position.
        def _to_world(poly):
            rotated = _shapely_rotate(poly, rotation_rad, origin=(0, 0), use_radians=True)
            return _shapely_translate(rotated, xoff=center_x, yoff=center_y)

        world_outer = _to_world(outer_poly)
        world_pocket = _to_world(pocket_poly)
        annulus = g2d.validate(world_outer.difference(world_pocket))

        ft_corners = [
            frame_terrain_obj.matrix_world @ Vector(c)
            for c in frame_terrain_obj.bound_box
        ]
        ft_z_min = min(c.z for c in ft_corners)
        ft_z_max = max(c.z for c in ft_corners)

        cutter_obj = _cut_terrain_slab(
            frame_terrain_obj,
            annulus,
            ft_z_min - 10.0,
            ft_z_max + 10.0,
            "PuzzleHolderTerrainCutter",
        )
        if cutter_obj is not None:
            # No Z re-anchoring needed (unlike the sliding puzzle frame's own
            # equivalent step) -- see this function's own docstring for why
            # the slab's natural bottom (always world Z=0) already sits
            # safely embedded in the rim's own solid Z range (already only
            # floor_thickness tall to begin with -- see wall_height's own
            # override above).
            boolean_operation(holder_obj, cutter_obj, "UNION")
            bpy.data.objects.remove(cutter_obj, do_unlink=True)
            _clean_solid_mesh(holder_obj.data, dist=1e-3)
        for elem in frame_element_objs or ():
            ec = [elem.matrix_world @ Vector(c) for c in elem.bound_box]
            kind = elem.get("Object type") or "ELEMENT"
            part = _cut_terrain_slab(
                elem,
                annulus,
                min(c.z for c in ec) - 10.0,
                max(c.z for c in ec) + 10.0,
                f"PuzzleHolder_{kind}",
            )
            if part is None:
                continue
            from .scene import set_origin_to_3d_cursor  # deferred to avoid circular import at load time

            _cursor = bpy.context.scene.cursor.location.copy()
            bpy.context.scene.cursor.location = holder_obj.location
            set_origin_to_3d_cursor(part)
            bpy.context.scene.cursor.location = _cursor
            for k, v in elem.items():
                part[k] = v
            part["ExportGroup"] = 2  # printed with the holder
            if frame_element_parts_out is not None:
                frame_element_parts_out.append(part)
        if bpy.app.debug:
            frame_terrain_obj.name = f"{frame_terrain_obj.name}_DebugOriginal"
            frame_terrain_obj.pop("objType", None)
            frame_terrain_obj.pop("Object type", None)
        else:
            bpy.data.objects.remove(frame_terrain_obj, do_unlink=True)

    holder_obj["objType"] = "HOLDER"
    holder_obj["Object type"] = "HOLDER"
    # ExportGroup 2 == "Printed with Plate" (utils/metadata.py) -- reused
    # here for the holder so it groups together on export the same way.
    holder_obj["ExportGroup"] = 2

    return holder_obj


def _smooth_polyline_2d(pts, passes=3):
    """Laplacian smoothing on an open 2-D polyline (interior points only)."""
    if len(pts) < 3:
        return pts
    arr = list(pts)
    for _ in range(passes):
        new_arr = [arr[0]]
        for i in range(1, len(arr) - 1):
            new_arr.append(
                (
                    (arr[i - 1][0] + arr[i][0] + arr[i + 1][0]) / 3.0,
                    (arr[i - 1][1] + arr[i][1] + arr[i + 1][1]) / 3.0,
                )
            )
        new_arr.append(arr[-1])
        arr = new_arr
    return arr


def single_color_mode_curve(
    crv, map, keepTolTrail=False, cutDepth=2, projectionObj=None, edge=None
):
    """Build the single-color-mode trail strip + groove cutter for one curve.

    Builds two flat-topped/flat-bottomed prisms from the trail's 2D footprint
    via Shapely (fast -- no curve bevel/extrude tessellation), positioned so
    their bottom sits `trailCutDepth` below the curve and their top is well
    above any terrain. The exact-width prism is then INTERSECTed with the
    real map so it conforms to the terrain surface and stops exactly at the
    map's true edges (no height-sampling approximation, no artificial 2D-clip
    wall); the wider prism is DIFFERENCEd from `map` directly to carve the
    groove, for the same reason.
    """

    if projectionObj == None:
        projectionObj = map

    tol = max(0.025, bpy.context.scene.tp3d.tolerance)
    minThickness = bpy.context.scene.tp3d.minThickness
    pathThickness = bpy.context.scene.tp3d.pathThickness

    trailCutDepth = min(
        cutDepth, minThickness / 2
    )  # How deep the trail will be placed into the map
    # Either 2mm or for flatter maps half of the minThickness

    from . import geometry2d as g2d  # deferred to avoid circular import at load time

    def _dbg_manifold(mesh, label):
        bm_d = bmesh.new()
        bm_d.from_mesh(mesh)
        nm_e = sum(1 for e in bm_d.edges if not e.is_manifold)
        nm_v = sum(1 for v in bm_d.verts if not v.is_manifold)
        print(
            f"[TP3D trail] {label}: verts={len(bm_d.verts)} faces={len(bm_d.faces)} non-manifold edges={nm_e} verts={nm_v}"
        )
        bm_d.free()

    lowest_z = None
    # Snap Trail to Terrain off: the piece reaches up to the trail's own
    # elevation, where that is above the terrain (a flight).
    curve_z = None
    highest_z = -float("inf")

    if crv.type == "CURVE":
        mw = crv.matrix_world
        coords_list = []
        for spline in crv.data.splines:
            pts = spline.points if len(spline.points) > 0 else spline.bezier_points
            if len(pts) < 2:
                continue
            line = []
            for p in pts:
                w = mw @ Vector((p.co.x, p.co.y, p.co.z))
                if lowest_z is None or w.z < lowest_z:
                    lowest_z = w.z
                highest_z = max(highest_z, w.z)
                line.append((w.x, w.y))
            coords_list.append(line)
        if not coords_list:
            bpy.data.objects.remove(crv, do_unlink=True)
            return None

        # Smooth in Python; avoids mutating Blender spline data through
        # operators, which left curves in states that crashed object.convert.
        coords_list = [_smooth_polyline_2d(c, passes=3) for c in coords_list]

        from .io_gpx import trail_snaps_to_terrain  # deferred to avoid circular import at load time

        if not trail_snaps_to_terrain(crv, bpy.context.scene.tp3d.overwritePathElevation):
            if highest_z - lowest_z < 1e-6:
                from .. import progress as _progress  # deferred to avoid circular import at load time

                _progress.WarningsOverlay.add_warning(
                    _rpt("The trail has no elevation data, so it follows the terrain."), "warn"
                )
            else:
                curve_z = _trail_curve_z_lookup(crv, 0.0, 0.0, 0.0, pathThickness / 2 + 0.5)
            # The groove follows the ground, not the curve above or below it.
            lowest_z = _lowest_ground(projectionObj, coords_list)

        print(
            f"[TP3D trail] '{crv.name}': {len(coords_list)} spline(s), pts per spline={[len(s) for s in coords_list]}, lowest_z={lowest_z}"
        )
        print(
            f"[TP3D trail] pathThickness={pathThickness} tol={tol} trailCutDepth={trailCutDepth}"
        )
        ribbon = g2d.polylines_to_ribbon(coords_list, pathThickness / 2, quad_segs=4)
        thick_ribbon = g2d.polylines_to_ribbon(
            coords_list, pathThickness / 2 + tol, quad_segs=4
        )
        print(
            f"[TP3D trail] ribbon: {ribbon.geom_type if ribbon else None} area={(ribbon.area if ribbon else 0):.4f} valid={ribbon.is_valid if ribbon else False}"
        )
        print(
            f"[TP3D trail] thick_ribbon: {thick_ribbon.geom_type if thick_ribbon else None} area={(thick_ribbon.area if thick_ribbon else 0):.4f} valid={thick_ribbon.is_valid if thick_ribbon else False}"
        )

    elif crv.type == "MESH":
        ribbon = g2d.footprint_with_holes(crv)
        # No tolerance growth here -- matches the original behaviour, which
        # duplicated the MESH-type input verbatim for the carving tool
        # (Mesh data has no bevel_depth to widen, unlike CURVE data).
        thick_ribbon = ribbon
        if crv.data.vertices:
            lowest_z = min((crv.matrix_world @ v.co).z for v in crv.data.vertices)
    else:
        bpy.data.objects.remove(crv, do_unlink=True)
        return None

    if lowest_z is not None:
        # On water sunk by Water Insert the groove could open the map's
        # bottom: keep some of the map under it. Never reached without an
        # insert.
        map_bottom = min((map.matrix_world @ Vector(c)).z for c in map.bound_box)
        floor = map_bottom + min(const.INSERT_FLOOR, minThickness / 2)
        lowest_z = max(lowest_z, floor + trailCutDepth)

    if edge is not None and ribbon is not None and not ribbon.is_empty:
        from .keep_edge import strip_thin  # deferred to avoid circular import at load time

        whole = ribbon
        ribbon = edge.piece(ribbon, tol, strip_thin(pathThickness), "Trail")
        if ribbon is not None and ribbon is not whole and thick_ribbon is not None:
            # No groove where the edge left the trail out.
            thick_ribbon = thick_ribbon.intersection(ribbon.buffer(tol + 0.001))
        thick_ribbon = edge.slot(thick_ribbon)

    if ribbon is None or ribbon.is_empty or lowest_z is None:
        bpy.data.objects.remove(crv, do_unlink=True)
        return None

    bottom_z = lowest_z - trailCutDepth
    # Above the map's highest point, or a trail climbing further than this
    # is cut off flat.
    top_z = max(bottom_z + 100.0, world_top_z(projectionObj) + 10.0)
    if curve_z is not None:
        # ... and the trail itself: the groove cutter also cuts buildings.
        top_z = max(top_z, highest_z + 10.0)
    trail_height = bpy.context.scene.tp3d.singleColorModeHeight
    # The trail groove cuts to trailCutDepth below the surface, matching other
    # SCM elements. Roads are excluded from the trail footprint in 2D before
    # finalize_roads builds them, so no need to reach the map floor here.
    thick_bottom_z = bottom_z

    verts, faces = [], []
    for poly in g2d.iter_polygons(ribbon):
        _extrude_flat_polygon(g2d, poly, bottom_z, top_z, verts, faces)

    if not verts:
        bpy.data.objects.remove(crv, do_unlink=True)
        return None

    t_verts, t_faces = [], []
    if thick_ribbon is not None and not thick_ribbon.is_empty:
        for poly in g2d.iter_polygons(thick_ribbon):
            _extrude_flat_polygon(g2d, poly, thick_bottom_z, top_z, t_verts, t_faces)

    print(
        f"[TP3D trail] prism: {len(verts)} verts, {len(faces)} faces  bottom_z={bottom_z:.3f}"
    )
    print(
        f"[TP3D trail] thick prism: {len(t_verts)} verts, {len(t_faces)} faces  thick_bottom_z={thick_bottom_z:.3f}"
    )

    # Convert crv to MESH in place (preserves object identity -- other code
    # holds references to this exact object for later material/metadata
    # assignment), then replace its data with the flat prism above.
    if crv.type == "CURVE":
        # Replace with a trivial two-point spline before converting — the
        # tessellated output is discarded three lines later, but degenerate
        # real spline data crashes Blender's parallelised BM_mesh_bm_from_me.
        for _sp in list(crv.data.splines):
            crv.data.splines.remove(_sp)
        _sp = crv.data.splines.new("POLY")
        _sp.points.add(1)
        _sp.points[0].co = (0.0, 0.0, 0.0, 1.0)
        _sp.points[1].co = (1.0, 0.0, 0.0, 1.0)
    bpy.ops.object.select_all(action="DESELECT")
    crv.select_set(True)
    bpy.context.view_layer.objects.active = crv
    bpy.ops.object.convert(target="MESH")

    new_mesh = bpy.data.meshes.new(crv.data.name)
    new_mesh.from_pydata(verts, [], faces)
    new_mesh.update()
    _clean_solid_mesh(new_mesh)
    old_mesh = crv.data
    crv.data = new_mesh
    bpy.data.meshes.remove(old_mesh)
    crv.matrix_world = Matrix.Identity(4)
    _dbg_manifold(crv.data, "prism after _clean_solid_mesh (pre-INTERSECT)")

    boolean_operation(crv, projectionObj, "INTERSECT")
    _dbg_manifold(crv.data, "trail strip after INTERSECT")

    if len(crv.data.vertices) == 0:
        bpy.data.objects.remove(crv, do_unlink=True)
        return None

    # Raise the top surface above terrain by translating every vertex that is
    # not on the flat bottom face.  Extrude-region on a partial selection
    # creates non-manifold edges at the top/side-wall boundary; vertex
    # translation never changes topology.
    if curve_z is not None and _raise_to_own_elevation(
        crv, curve_z, bottom_z, trail_height, max(0.2, pathThickness * 0.3)
    ):
        _dbg_manifold(crv.data, "trail strip at its own elevation")
    elif trail_height > 0:
        _bm = bmesh.new()
        _bm.from_mesh(crv.data)
        _bottom_threshold = bottom_z + 1e-3
        for _v in _bm.verts:
            if _v.co.z > _bottom_threshold:
                _v.co.z += trail_height
        _bm.to_mesh(crv.data)
        _bm.free()
        crv.data.update()
        _dbg_manifold(crv.data, "trail strip after height translation")

    # crv.matrix_world was reset to identity above (verts/faces are already
    # in world space), which left its origin sitting at world (0,0,0)
    # instead of the map it belongs to. Re-home it to the 3D cursor, which
    # createTerrainFromSelected's per-tile loop already parks at the map's
    # own location before trail processing runs.
    from .scene import (
        set_origin_to_3d_cursor,  # deferred to avoid circular import at load time
    )

    set_origin_to_3d_cursor(crv)

    # Build the wider carving tool and cut the groove directly into `map`
    # with a real 3D boolean -- same reasoning, naturally bounded at the
    # map's true edges.
    set_origin_to_3d_cursor(crv)
    crv_thick = None
    if t_verts:
        thick_mesh = bpy.data.meshes.new(f"{crv.name}_thick")
        thick_mesh.from_pydata(t_verts, [], t_faces)
        thick_mesh.update()
        _clean_solid_mesh(thick_mesh)
        _dbg_manifold(thick_mesh, "crv_thick after _clean_solid_mesh (pre-DIFFERENCE)")
        crv_thick = bpy.data.objects.new(f"{crv.name}_thick", thick_mesh)
        bpy.context.collection.objects.link(crv_thick)
        set_origin_to_3d_cursor(crv_thick)
        bpy.ops.object.select_all(action="DESELECT")
        crv_thick.select_set(True)
        bpy.context.view_layer.objects.active = crv_thick
        # boolean_operation(map, crv_thick, 'DIFFERENCE', solver='EXACT')
        boolean_operation(map, crv_thick, "DIFFERENCE")

    if not keepTolTrail:
        if crv_thick is not None:
            if bpy.app.debug:
                # DEBUG ONLY: keep the groove-carving solid around (parked in
                # its own collection) instead of deleting it, so a map that
                # comes out empty after the DIFFERENCE above can be inspected
                # -- e.g. a non-manifold/pinch-point crv_thick is the known
                # cause (see docs/roads-shapely-approach.md).
                debug_coll = g2d.debug_collection("TP3D_Debug_GrooveCutters")
                for coll in list(crv_thick.users_collection):
                    coll.objects.unlink(crv_thick)
                debug_coll.objects.link(crv_thick)
            else:
                bpy.data.objects.remove(crv_thick, do_unlink=True)
        return (crv, None, thick_ribbon)
    return (crv, crv_thick, thick_ribbon)


# Extruded trail (trailStyle EXTRUDED): how far the strip's bottom reaches
# into the map (mm), so it overlaps the terrain instead of only touching it.
EXTRUDED_TRAIL_EMBED = 0.05
# Where the level top (smoothed along the trail) would come closer to the
# terrain than this fraction of the trail height, it is held up to it.
_EXTRUDED_TRAIL_MIN_CLEAR = 0.5
# Terrain samples across the trail's width per cross-section.
_EXTRUDED_TRAIL_SECTION_SAMPLES = 7
# Smoothing passes over the cross-section heights along the trail.
_EXTRUDED_TRAIL_SMOOTH_PASSES = 2
# Grow/shrink (mm) that merges pinch points in the ribbon before extruding.
_EXTRUDED_TRAIL_PINCH_EPS = 0.002
# Ribbon parts smaller than this (mm^2) are slivers, not trail.
_EXTRUDED_TRAIL_MIN_AREA = 0.01


def _trail_centerlines(crv, ox=0.0, oy=0.0):
    """2D centerlines of a trail CURVE's splines relative to world point
    (OX, OY), smoothed like single_color_mode_curve smooths them. Computed in
    double precision: maps sit hundreds of km from the world origin, where
    float32 (mathutils) world coordinates only resolve ~0.016 mm."""
    m = [[float(c) for c in row] for row in crv.matrix_world]
    tx, ty = m[0][3] - ox, m[1][3] - oy
    lines = []
    for spline in crv.data.splines:
        pts = spline.points if len(spline.points) > 0 else spline.bezier_points
        if len(pts) < 2:
            continue
        line = []
        for p in pts:
            x, y, z = float(p.co.x), float(p.co.y), float(p.co.z)
            line.append(
                (
                    m[0][0] * x + m[0][1] * y + m[0][2] * z + tx,
                    m[1][0] * x + m[1][1] * y + m[1][2] * z + ty,
                )
            )
        line = _smooth_polyline_2d(line, passes=3)
        # Drop sub-0.01 mm jitter (noisy GPX, float32 curve coordinates):
        # it gives the ribbon near-degenerate bits the boolean chokes on.
        from shapely.geometry import LineString  # deferred: shapely is a bundled wheel

        simplified = LineString(line).simplify(0.01)
        if simplified.length > 0:
            line = list(simplified.coords)
        lines.append(line)
    return lines


def _trail_curve_z_lookup(crv, ox, oy, oz, radius):
    """Lookup of trail CURVE CRV's own elevation, relative to world point
    (OX, OY, OZ): returns f(x, y) -> the curve's Z where it comes closest to
    (x, y), measured between its points, or None where it doesn't pass within
    RADIUS. Where it passes more than once, the highest pass counts. Double
    precision, like _trail_centerlines."""
    from shapely import STRtree
    from shapely.geometry import LineString, Point

    m = [[float(c) for c in row] for row in crv.matrix_world]
    segments = []  # (a, b), None between two splines: never one pass
    for spline in crv.data.splines:
        raw = spline.points if len(spline.points) > 0 else spline.bezier_points
        world = []
        for p in raw:
            x, y, z = float(p.co.x), float(p.co.y), float(p.co.z)
            world.append(
                tuple(m[r][0] * x + m[r][1] * y + m[r][2] * z + m[r][3] - o for r, o in ((0, ox), (1, oy), (2, oz)))
            )
        if len(world) == 1:
            world *= 2
        segments += [*zip(world, world[1:]), None]
    owner = [i for i, segment in enumerate(segments) if segment is not None]
    if not owner:
        return None
    tree = STRtree([LineString((segments[i][0][:2], segments[i][1][:2])) for i in owner])

    def lookup(x, y):
        best = pass_z = None
        nearest = previous = float("inf")
        for i in sorted(owner[k] for k in tree.query(Point(x, y), predicate="dwithin", distance=radius)):
            if i != previous + 1:  # another pass
                if pass_z is not None:
                    best = pass_z if best is None else max(best, pass_z)
                nearest, pass_z = float("inf"), None
            previous = i
            (ax, ay, az), (bx, by, bz) = segments[i]
            dx, dy = bx - ax, by - ay
            length2 = dx * dx + dy * dy
            t = 0.0 if length2 < 1e-12 else min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / length2))
            distance = math.hypot(ax + dx * t - x, ay + dy * t - y)
            if distance < nearest:
                nearest, pass_z = distance, az + (bz - az) * t
        if pass_z is not None:
            best = pass_z if best is None else max(best, pass_z)
        return best

    return lookup


def _trail_section_profile(line, half_width, step, bvh, z_probe):
    """Cross-sections along LINE every STEP mm: returns (stations, heights),
    each height the highest terrain Z (hit on BVH, cast down from Z_PROBE)
    across the trail's width there, or None where nothing was hit."""
    stations = []
    for (ax, ay), (bx, by) in zip(line, line[1:]):
        n = max(1, math.ceil(math.hypot(bx - ax, by - ay) / step))
        for k in range(n):
            t = k / n
            stations.append((ax + (bx - ax) * t, ay + (by - ay) * t))
    stations.append(tuple(line[-1]))

    n_samples = _EXTRUDED_TRAIL_SECTION_SAMPLES
    # Stay just inside the ribbon's edge so the outermost rays still land.
    offsets = [
        half_width * 0.98 * (2.0 * j / (n_samples - 1) - 1.0) for j in range(n_samples)
    ]
    down = Vector((0.0, 0.0, -1.0))
    heights = []
    last = len(stations) - 1
    for i, (x, y) in enumerate(stations):
        px, py = stations[max(i - 1, 0)]
        nx, ny = stations[min(i + 1, last)]
        tx, ty = nx - px, ny - py
        tl = math.hypot(tx, ty)
        side = (-ty / tl, tx / tl) if tl > 1e-9 else (0.0, 0.0)
        best = None
        for o in offsets:
            hit = bvh.ray_cast(Vector((x + side[0] * o, y + side[1] * o, z_probe)), down)[0]
            if hit is not None and (best is None or hit.z > best):
                best = hit.z
        heights.append(best)
    return stations, heights


def _fill_and_smooth(heights, passes):
    """Fill None gaps from the nearest known height, then smooth with a
    [1, 2, 1] kernel. Returns None when no height is known at all."""
    known = [h for h in heights if h is not None]
    if not known:
        return None
    out = list(heights)
    prev = None
    for i, h in enumerate(out):
        if h is None:
            out[i] = prev
        else:
            prev = h
    nxt = None
    for i in range(len(out) - 1, -1, -1):
        if heights[i] is not None:
            nxt = heights[i]
        elif out[i] is None:
            out[i] = nxt
    for _ in range(passes):
        if len(out) < 3:
            break
        out = (
            [out[0]]
            + [(out[i - 1] + 2.0 * out[i] + out[i + 1]) * 0.25 for i in range(1, len(out) - 1)]
            + [out[-1]]
        )
    return out


def _clean_trail_sheet(bm):
    """Repair the boolean's terrain sheet before it is refined and extruded:
    weld near-duplicate verts, drop duplicate faces (same verts) and extra
    faces on edges shared by more than two, and give each face fan at a
    pinch vertex its own vertex again."""
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-4)
    seen = set()
    dup = []
    for f in bm.faces:
        # The BMVerts themselves: id() of their Python wrappers is reused
        # (wrappers are made on access), which flagged real faces as dupes.
        key = frozenset(f.verts)
        if key in seen:
            dup.append(f)
        else:
            seen.add(key)
    if dup:
        bmesh.ops.delete(bm, geom=dup, context="FACES_ONLY")
    # Edges still shared by more than two faces can't be extruded into a
    # closed solid: drop the extra faces.
    for e in [e for e in bm.edges if len(e.link_faces) > 2]:
        if e.is_valid and len(e.link_faces) > 2:
            bmesh.ops.delete(bm, geom=list(e.link_faces)[2:], context="FACES_ONLY")
    loose_e = [e for e in bm.edges if not e.link_faces]
    if loose_e:
        bmesh.ops.delete(bm, geom=loose_e, context="EDGES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    for v in [v for v in bm.verts if v.is_valid and not v.is_manifold]:
        boundary = [e for e in v.link_edges if len(e.link_faces) == 1]
        if len(boundary) > 2:
            bmesh.utils.vert_separate(v, boundary)


def _densify_sheet(sheet, max_edge):
    """Split the triangles of terrain sheet SHEET until no edge is longer than
    MAX_EDGE (mm), at most 6 times over."""
    # Triangulate first: the boolean leaves concave n-gons along the
    # trail's edge, and subdivide_edges' fill folds those into overlapping
    # faces that every later pass copies again (edges shared by 4, 8, 16
    # faces -- an open, inside-out strip). Triangles always split cleanly.
    bmesh.ops.triangulate(sheet, faces=sheet.faces[:])
    for _pass in range(6):
        long_edges = [e for e in sheet.edges if e.calc_length() > max_edge]
        if not long_edges:
            break
        # use_single_edge: without it some triangles with a side under the
        # limit come out as faces stacked on each other, doubled every pass.
        bmesh.ops.subdivide_edges(
            sheet, edges=long_edges, cuts=1, use_grid_fill=True, use_single_edge=True
        )
        bmesh.ops.triangulate(sheet, faces=sheet.faces[:])


def _raise_to_own_elevation(obj, curve_z, bottom_z, height, max_edge):
    """Build the top of Single Extruder trail piece OBJ (identity matrix,
    flat bottom at BOTTOM_Z) anew: HEIGHT mm above CURVE_Z(x, y), the trail's
    own elevation, and above the terrain where that is higher. Its outline and
    bottom stay. False (OBJ unchanged) when none of it is above the terrain."""
    sheet = _element_top_sheet(obj)
    try:
        _clean_trail_sheet(sheet)
        if not sheet.faces:
            return False
        _densify_sheet(sheet, max_edge)
        above = False
        bottom = sheet.verts[:]
        ret = bmesh.ops.extrude_face_region(sheet, geom=sheet.faces[:])
        for v in ret["geom"]:
            if isinstance(v, bmesh.types.BMVert):
                own = curve_z(v.co.x, v.co.y)
                if own is not None and own > v.co.z:
                    v.co.z = own
                    above = True
                v.co.z += height
        if not above:
            return False
        for v in bottom:
            v.co.z = bottom_z
        _orient_closed_outward(sheet)
        sheet.to_mesh(obj.data)
        obj.data.update()
        return True
    finally:
        sheet.free()


def _lowest_ground(obj, lines):
    """The lowest Z of map OBJ under the world-space 2D LINES, or None where
    they all miss it."""
    from shapely import segmentize
    from shapely.geometry import LineString

    from .osm.roads import GroundSampler, _triangulated_terrain_faces

    ground = GroundSampler(_triangulated_terrain_faces(obj))
    heights = [
        ground.z(x, y) for line in lines for x, y in segmentize(LineString(line), 0.5).coords
    ]
    return min((z for z in heights if z is not None), default=None)


def _orient_closed_outward(bm):
    """Point every face of closed mesh BM outward, per connected piece.

    recalc_face_normals makes the winding consistent but guesses the
    direction from the face farthest from the piece's centre, which goes
    wrong on long, thin, winding strips (the extruded trail): whole pieces
    came out inside-out. A closed piece's signed volume is exact: negative
    means inside-out, so flip it."""
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    seen = set()
    for start in bm.faces:
        if start in seen:
            continue
        island = []
        stack = [start]
        seen.add(start)
        while stack:
            f = stack.pop()
            island.append(f)
            for e in f.edges:
                for g in e.link_faces:
                    if g not in seen:
                        seen.add(g)
                        stack.append(g)
        # Python floats (double), relative to a point on the piece: maps sit
        # hundreds of km from the world origin, where float32 Vector math
        # would drown the volume in rounding error.
        ox, oy, oz = (float(c) for c in island[0].verts[0].co)
        volume = 0.0
        for f in island:
            co = [(v.co.x - ox, v.co.y - oy, v.co.z - oz) for v in f.verts]
            ax, ay, az = co[0]
            for i in range(1, len(co) - 1):
                bx, by, bz = co[i]
                cx, cy, cz = co[i + 1]
                volume += ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
        if volume < 0.0:
            bmesh.ops.reverse_faces(bm, faces=island)


def _replace_curve_with_mesh(crv, mesh):
    """Turn trail CURVE object CRV into a MESH object holding MESH, keeping
    the object itself (callers hold references to it), with an identity
    transform for the caller to place. The curve's materials (TRAIL/YELLOW) carry over."""
    for mat in crv.data.materials:
        mesh.materials.append(mat)
    if crv.type == "CURVE":
        # Same as single_color_mode_curve: degenerate real spline data
        # crashes Blender's parallelised BM_mesh_bm_from_me in convert.
        for _sp in list(crv.data.splines):
            crv.data.splines.remove(_sp)
        _sp = crv.data.splines.new("POLY")
        _sp.points.add(1)
        _sp.points[0].co = (0.0, 0.0, 0.0, 1.0)
        _sp.points[1].co = (1.0, 0.0, 0.0, 1.0)
        bpy.ops.object.select_all(action="DESELECT")
        crv.select_set(True)
        bpy.context.view_layer.objects.active = crv
        bpy.ops.object.convert(target="MESH")
    crv.modifiers.clear()
    old_mesh = crv.data
    crv.data = mesh
    if old_mesh.users == 0:
        bpy.data.meshes.remove(old_mesh)
    crv.matrix_world = Matrix.Identity(4)


def extruded_trail_strip(
    crv, target, height=None, embed=EXTRUDED_TRAIL_EMBED, exclude=None, follow_curve_z=None
):
    """Build the extruded trail (trailStyle EXTRUDED) from trail CURVE CRV on
    map/tile/piece TARGET, converting CRV into the strip in place.

    The strip covers the trail's ribbon (pathThickness wide) clipped to
    TARGET's true outline. Its bottom is the terrain surface sunk EMBED mm
    into TARGET; its top is level across the trail's width -- every
    cross-section sits HEIGHT mm above the highest terrain point across it --
    and follows the terrain along the trail. No groove is cut into TARGET.

    FOLLOW_CURVE_Z (default: Snap Trail to Terrain off; always for an IGC
    trail, see io_gpx.OWN_ELEVATION_KEY): where the curve's own elevation
    (e.g. a flight's GPS altitude) is above the terrain, the top sits HEIGHT
    mm above that instead.

    EXCLUDE: optional world-space Shapely geometry left out of the ribbon
    (earlier trails, so crossing trails don't overlap).

    Returns (crv, ribbon) with the ribbon actually built, or None -- with CRV
    removed -- when the trail doesn't cover TARGET. Non-CURVE input returns
    None and is left untouched."""
    from mathutils.kdtree import KDTree
    from shapely.affinity import translate as _shp_translate

    from . import geometry2d as g2d  # deferred to avoid circular import at load time

    if crv is None or crv.type != "CURVE":
        return None
    tp3d = bpy.context.scene.tp3d
    if height is None:
        height = tp3d.trailHeight
    if follow_curve_z is None:
        follow_curve_z = not tp3d.overwritePathElevation
    from .io_gpx import OWN_ELEVATION_KEY  # deferred to avoid circular import at load time

    if crv.get(OWN_ELEVATION_KEY):
        follow_curve_z = True  # IGC trail: never snapped, see io_gpx
    half_width = tp3d.pathThickness / 2

    def _drop():
        bpy.data.objects.remove(crv, do_unlink=True)
        return None

    # Everything below is built relative to TARGET's origin, and the strip
    # object is placed there: maps sit hundreds of km from the world origin,
    # where world-space mesh coordinates (float32) only resolve ~0.016 mm --
    # enough to break a 1.2 mm strip into a non-closed, inside-out mesh.
    ox, oy, oz = (float(c) for c in target.matrix_world.translation)

    lines = _trail_centerlines(crv, ox, oy)
    if not lines:
        return _drop()
    ribbon = g2d.polylines_to_ribbon(lines, half_width, quad_segs=4)
    if ribbon is not None and exclude is not None and not exclude.is_empty:
        ribbon = ribbon.difference(_shp_translate(exclude, xoff=-ox, yoff=-oy))
    if ribbon is not None and not ribbon.is_empty:
        # Merge pinch points (an out-and-back ribbon, or one with an earlier
        # trail cut out, touching itself at a single point): their prism
        # isn't manifold and MANIFOLD's INTERSECT then silently does nothing.
        # Then drop the slivers the difference can leave.
        ribbon = ribbon.buffer(_EXTRUDED_TRAIL_PINCH_EPS, quad_segs=1).buffer(
            -_EXTRUDED_TRAIL_PINCH_EPS, quad_segs=1
        )
        ribbon = g2d.union(
            [p for p in g2d.iter_polygons(ribbon) if p.area > _EXTRUDED_TRAIL_MIN_AREA]
        )
    if ribbon is None or ribbon.is_empty:
        return _drop()

    # Tall prism of the ribbon, kept only where it's inside TARGET: its top
    # is then exactly the terrain under the trail, cut at TARGET's real edge.
    t_corners = [target.matrix_world @ Vector(c) for c in target.bound_box]
    t_bottom = min(c.z for c in t_corners) - oz - 1.0
    t_top = max(c.z for c in t_corners) - oz + 10.0
    verts, faces = [], []
    for poly in g2d.iter_polygons(ribbon):
        _extrude_flat_polygon(g2d, poly, t_bottom, t_top, verts, faces)
    if not verts:
        return _drop()

    def _new_prism():
        mesh = bpy.data.meshes.new(f"{crv.name}_strip")
        mesh.from_pydata(verts, [], faces)
        mesh.update()
        _clean_solid_mesh(mesh)
        obj = bpy.data.objects.new(f"{crv.name}_strip", mesh)
        bpy.context.collection.objects.link(obj)
        obj.location = (ox, oy, oz)
        bpy.context.view_layer.update()
        return obj

    def _remove_prism(obj):
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)

    def _intersected(obj):
        # A boolean that silently did nothing leaves the prism's own lid
        # (t_top, far above the map) in place -- the strip then floats.
        return not obj.data.vertices or max(v.co.z for v in obj.data.vertices) < t_top - 1.0

    sheet = None
    for solver in ("MANIFOLD", "EXACT"):
        prism = _new_prism()
        try:
            boolean_operation(prism, target, "INTERSECT", solver=solver)
            if _intersected(prism):
                # Read the result in its own (target-relative) coordinates.
                prism.matrix_world = Matrix.Identity(4)
                sheet = _element_top_sheet(prism)
                break
            print(f"[TP3D trail] '{crv.name}': {solver} INTERSECT did nothing")
        finally:
            _remove_prism(prism)
    if sheet is None:
        from .. import progress as _progress  # deferred to avoid circular import at load time

        _progress.WarningsOverlay.add_warning(
            _("Could not build the extruded trail '{name}' on the map -- it was left out.").format(
                name=crv.name
            ),
            "warn",
        )
        return _drop()
    _clean_trail_sheet(sheet)
    if not sheet.faces:
        sheet.free()
        return _drop()

    # Cross-section heights, sampled on the terrain sheet itself.
    z_probe = max(v.co.z for v in sheet.verts) + 10.0
    bvh = BVHTree.FromBMesh(sheet)
    step = max(0.2, half_width)
    # The curve's own elevation, the base of the top where it's above the terrain
    # (read before CRV is turned into the strip below).
    curve_z = (
        _trail_curve_z_lookup(crv, ox, oy, oz, half_width + step)
        if follow_curve_z
        else None
    )
    profiles = []  # (stations, heights) per centerline
    for line in lines:
        stations, heights = _trail_section_profile(line, half_width, step, bvh, z_probe)
        if curve_z is not None:
            # Heights are the base the top sits HEIGHT above.
            for i, (x, y) in enumerate(stations):
                cz = curve_z(x, y) if heights[i] is not None else None
                if cz is not None:
                    heights[i] = max(heights[i], cz)
        heights = _fill_and_smooth(heights, _EXTRUDED_TRAIL_SMOOTH_PASSES)
        if heights is not None:
            profiles.append((stations, heights))

    # Densify so the level top can follow the cross-sections instead of
    # the terrain's own (possibly coarse) triangles. Splitting a planar
    # triangle keeps the bottom exactly on the terrain.
    max_edge = max(0.2, half_width * 0.6)
    _densify_sheet(sheet, max_edge)

    kd = None
    owners = []
    if profiles:
        n_st = sum(len(s) for s, _h in profiles)
        kd = KDTree(n_st)
        for pi, (stations, _h) in enumerate(profiles):
            for si, (x, y) in enumerate(stations):
                kd.insert((x, y, 0.0), len(owners))
                owners.append((pi, si))
        kd.balance()

    def _level_z(x, y):
        """Interpolated cross-section height at (x, y), or None."""
        if kd is None:
            return None
        _co, idx, _d = kd.find((x, y, 0.0))
        pi, si = owners[idx]
        stations, heights = profiles[pi]
        best = (float("inf"), heights[si])
        for a in (si - 1, si):
            b = a + 1
            if a < 0 or b >= len(stations):
                continue
            ax, ay = stations[a]
            bx, by = stations[b]
            dx, dy = bx - ax, by - ay
            ll = dx * dx + dy * dy
            t = 0.0 if ll < 1e-12 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / ll))
            px, py = ax + dx * t, ay + dy * t
            d = (x - px) ** 2 + (y - py) ** 2
            if d < best[0]:
                best = (d, heights[a] + (heights[b] - heights[a]) * t)
        return best[1]

    min_clear = height * _EXTRUDED_TRAIL_MIN_CLEAR
    bottom_verts = sheet.verts[:]
    ret = bmesh.ops.extrude_face_region(sheet, geom=sheet.faces[:])
    for v in ret["geom"]:
        if isinstance(v, bmesh.types.BMVert):
            level = _level_z(v.co.x, v.co.y)
            top = v.co.z + height if level is None else level + height
            v.co.z = max(top, v.co.z + min_clear)
    for v in bottom_verts:
        v.co.z -= embed
    _orient_closed_outward(sheet)

    strip_mesh = bpy.data.meshes.new(crv.data.name)
    sheet.to_mesh(strip_mesh)
    sheet.free()
    strip_mesh.update()
    _replace_curve_with_mesh(crv, strip_mesh)
    # Origin at TARGET's own, which the mesh above is relative to (the map's
    # location -- where single_color_mode_curve's cursor convention puts it).
    crv.location = (ox, oy, oz)
    return crv, _shp_translate(ribbon, xoff=ox, yoff=oy)


def single_color_mode_mesh_wireframe(original, map, tolerance=None):

    # Original = Element usually
    if tolerance == None:
        tolerance = bpy.context.scene.tp3d.toleranceElements
    tolerance = max(0.025, tolerance)

    obj = original.copy()  # copy the object
    obj.data = obj.data.copy()  # copy the mesh (optional: if you want unique mesh)
    bpy.context.collection.objects.link(obj)  # link to current collection
    obj.name = "Duplicate"

    # Delete all faces except downward-facing ones
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")

    bm = bmesh.from_edit_mesh(obj.data)
    for f in bm.faces:
        f.select = f.normal.normalized().z >= -0.95  # select non-downward faces
    bmesh.update_edit_mesh(obj.data)
    bpy.ops.mesh.delete(type="FACE")

    # The flat bottom shell carries the ocean region's full triangulation
    # (every internal diagonal plus the bridge edges that represent island
    # holes).  The wireframe modifier below turns EVERY remaining edge into an
    # engraved groove, so those internal diagonals would be imprinted all over
    # the land surface.  Dissolving the coplanar bottom faces back into clean
    # n-gons collapses all of that interior geometry, leaving only the true
    # region boundary -- the coastline and each island outline.
    bm = bmesh.from_edit_mesh(obj.data)
    bmesh.ops.dissolve_limit(
        bm,
        angle_limit=math.radians(1.0),
        verts=bm.verts[:],
        edges=bm.edges[:],
    )
    bmesh.update_edit_mesh(obj.data)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Guard: if the face deletion wiped all vertices (can happen when the
    # intersection left only upward-facing faces), bail out gracefully.
    if not obj.data.vertices:
        bpy.data.objects.remove(obj, do_unlink=True)
        return

    # Record the z level of the bottom plane before wireframe
    bottom_z = min(v.co.z for v in obj.data.vertices)

    mw_obj = obj.matrix_world
    bottom_z_world = min((mw_obj @ v.co).z for v in obj.data.vertices)
    if map is not None and map.data.vertices:
        mw_map = map.matrix_world
        map_top_z = max((mw_map @ v.co).z for v in map.data.vertices)
        _extrude_height = max(10.0, map_top_z - bottom_z_world + 2.0)
    else:
        _extrude_height = 50.0

    # Apply Wireframe modifier with -tolerance as thickness
    wire = obj.modifiers.new(name="Wireframe", type="WIREFRAME")
    wire.thickness = -tolerance
    wire.offset = 0
    wire.use_replace = True
    wire.use_even_offset = True
    applyModifier(obj, wire)

    # Remove top and bottom vertices, keep only those coplanar with bottom_z
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    for v in bm.verts:
        v.select = abs(v.co.z - bottom_z) > 0.001
    bmesh.update_edit_mesh(obj.data)
    bpy.ops.mesh.delete(type="VERT")

    # Fill the edge loop to create a face (equivalent of pressing F)
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.edge_face_add()

    # Extrude upward past the top of the map
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.extrude_region_move(
        TRANSFORM_OT_translate={"value": (0, 0, _extrude_height)}
    )
    bpy.ops.object.mode_set(mode="OBJECT")

    # Clear materials from the duplicate before subtracting
    obj.data.materials.clear()

    # Separate obj into loose parts, subtract each individually from map
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")

    loose_parts = list(bpy.context.selected_objects)

    for part in loose_parts:
        boolean = map.modifiers.new(name="Boolean", type="BOOLEAN")
        boolean.operation = "DIFFERENCE"
        boolean.object = part
        boolean.solver = "MANIFOLD"
        applyModifier(map, boolean)
        bpy.data.objects.remove(part, do_unlink=True)

    # Remove empty material slots from map
    for i in reversed(range(len(map.material_slots))):
        if map.material_slots[i].material is None:
            map.active_material_index = i
            bpy.context.view_layer.objects.active = map
            bpy.ops.object.material_slot_remove()


def remeshClearing(obj, voxelSize2, tolerance, map_obj=None):

    # Nothing valid to measure if the element is empty.
    if not obj.data.vertices:
        print("[remeshClearing] object has no vertices on entry -- skipping")
        return

    # Record the z level of the bottom faces
    bottom_z = min(v.co.z for v in obj.data.vertices)

    print(f"Bottom_z: {bottom_z}")

    # Extrude bottom faces upward by 1, then shift all vertices down by 0.5
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value": (0, 0, 4)})

    bpy.ops.object.mode_set(mode="OBJECT")

    if tolerance > 0:
        # Solidify to create the tolerance thickness
        solid = obj.modifiers.new(name="Solidify", type="SOLIDIFY")
        solid.offset = 1.0
        solid.thickness = -tolerance / 2
        applyModifier(obj, solid)

    remesh = obj.modifiers.new(name="Remesh", type="REMESH")
    remesh.mode = "VOXEL"
    remesh.voxel_size = voxelSize2
    remesh.use_smooth_shade = False

    applyModifier(obj, remesh)

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.transform.translate(
        value=(0, 0, -2.025), snap=False
    )  # -0.51, die 0.01 damit es außermittig liegt und später nicht mehr als eine outer edge übrig bleibt
    bpy.ops.object.mode_set(mode="OBJECT")

    # ----------------------
    bpy.ops.object.mode_set(mode="OBJECT")

    # Build a cube that's slightly larger than obj in XY, bottom face at z=0, 50 units tall.
    # Subtracting it from obj keeps only whatever is above z=50 and cuts a clean plane there.
    mw = obj.matrix_world
    xs = [(mw @ v.co).x for v in obj.data.vertices]
    ys = [(mw @ v.co).y for v in obj.data.vertices]
    if not xs:
        print("[remeshClearing] object has no vertices after remesh -- skipping")
        return
    pad = 0.5
    cx = (min(xs) + max(xs)) / 2
    cy = (min(ys) + max(ys)) / 2
    sx = (max(xs) - min(xs)) + pad * 2
    sy = (max(ys) - min(ys)) + pad * 2

    print(f"Cube center: ({cx}, {cy}), size: ({sx}, {sy})")

    bm_c = bmesh.new()
    bmesh.ops.create_cube(bm_c, size=1.0)
    _cube_mesh = bpy.data.meshes.new("_BoolCube")
    bm_c.to_mesh(_cube_mesh)
    bm_c.free()

    cube_obj = bpy.data.objects.new("_BoolCube", _cube_mesh)
    bpy.context.collection.objects.link(cube_obj)
    cube_obj.scale = (sx, sy, 150.0)
    cube_obj.location = (
        cx,
        cy,
        75.0 + bottom_z,
    )  # bottom face lands at z=0, top at z=50

    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bool_mod = obj.modifiers.new(name="BoolCube", type="BOOLEAN")
    bool_mod.operation = "DIFFERENCE"
    bool_mod.object = cube_obj
    bool_mod.solver = "MANIFOLD"

    applyModifier(obj, bool_mod)
    bpy.data.objects.remove(cube_obj, do_unlink=True)

    # The cube DIFFERENCE can remove every face if the element sat entirely
    # inside the cut volume.  Bail out before measuring an empty mesh.
    if not obj.data.vertices:
        print("[remeshClearing] object emptied by cube cut -- skipping")
        return

    # Keep only the topmost vertices (the flat cap left by the cube's top face)
    top_z = max(v.co.z for v in obj.data.vertices)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="VERT")
    bm2 = bmesh.from_edit_mesh(obj.data)
    bm2.verts.ensure_lookup_table()
    for v in bm2.verts:
        v.select = abs(v.co.z - top_z) > 0.001
    bmesh.update_edit_mesh(obj.data)
    # Drop the stale reference BEFORE the operator modifies the mesh.
    # Keeping bm2 alive past mesh.delete causes a dangling C pointer:
    # on the second generation Blender reuses that freed memory and
    # python313.dll crashes when mode_set later finalises the edit mesh.
    del bm2
    bpy.ops.mesh.delete(type="VERT")

    # Flatten remaining verts to exactly z bottom_z
    bm = bmesh.from_edit_mesh(obj.data)
    for v in bm.verts:
        v.co.z = bottom_z
    bmesh.update_edit_mesh(obj.data)
    del bm  # discard before exiting edit mode to avoid the same issue

    if map_obj is not None and map_obj.data.vertices:
        mw = map_obj.matrix_world
        map_top_z = max((mw @ v.co).z for v in map_obj.data.vertices)
        extrude_height = max(10.0, map_top_z - bottom_z + 2.0)
    else:
        extrude_height = 30.0

    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.extrude_region_move(
        TRANSFORM_OT_translate={"value": (0, 0, extrude_height)}
    )
    bpy.ops.object.mode_set(mode="OBJECT")

    recalculateNormals(obj)


def single_color_mode_mesh_remesh(
    original, map, tolerance=None, map_outline=None, shared_bottom_z=None, min_tolerance=0.025,
    edge=None, footprint=None,
):
    """Cut *original*'s footprint (grown by *tolerance*) out of *map* as a
    recess the element then sits in as its own part. *min_tolerance*: the
    smallest gap used -- 0 together with tolerance 0 gives an exact fit
    (the Post-processing page's MEM, Multi Extruder Mode). *edge*: the kept
    outer edge (keep_edge.OuterEdge) the recess stays out of. *footprint*:
    the recess itself, planned beforehand (piece_plan.py), used as it is."""

    # Original = Element usually

    if tolerance == None:
        tolerance = bpy.context.scene.tp3d.toleranceElements
    tolerance = max(min_tolerance, tolerance)
    from . import geometry2d as _g2d  # deferred to avoid circular import at load time
    from .terrain import _count_non_manifold

    # ── Build the cutter from the element's 2D footprint (interior holes kept) ──
    # The old path isolated the bottom cap and voxel-remeshed it into a solid.
    # That voxel remesh filled every interior hole narrower than the voxel
    # (river-loop islands, lake islets, courtyards), so the map DIFFERENCE
    # carved the enclosed land into a void. Instead we union the element's
    # downward faces into a Shapely footprint -- which preserves those holes as
    # interior rings by construction -- dilate it by the tolerance gap, earcut
    # it into a flat manifold cap (holes intact), and extrude that into a prism.
    planned = footprint is not None
    fp = footprint if planned else _g2d.footprint_with_holes(original, down_only=True)
    if fp is None or fp.is_empty:
        print("[single_color_mode_mesh_remesh] empty footprint -- skipping element")
        return None

    if planned:
        pass
    elif tolerance > 0:
        # Dilate the footprint OUTWARD by tolerance (mm) so the recess is
        # slightly larger than the element, leaving a clean printed gap around
        # it. Growing (not insetting) also: thickens thin rivers so they still
        # cut instead of collapsing; shrinks island holes by the same amount,
        # giving a matching gap around enclosed land; and extends the cutter
        # past the map edge so terrain side walls are cut away too.
        fp = fp.buffer(tolerance)
        # unary_union merges self-overlapping regions produced when a
        # curling-back peninsula's two expanded sides cross each other.
        fp = _g2d.union([fp]) or fp
        fp = _g2d.validate(fp)
        if fp is None or fp.is_empty:
            print(
                "[single_color_mode_mesh_remesh] footprint empty after tolerance buffer -- skipping"
            )
            return None
    elif map_outline is not None:
        # tolerance == 0: fix coplanar-edge Boolean artifacts at the map
        # boundary without introducing a visible interior gap. Buffer only the
        # parts of the footprint that lie on the map outline by a sub-printable
        # epsilon so the cutter always extends past the map's side wall there.
        #
        # map_outline is stored in the map's LOCAL space (pre-transform); the
        # element footprint is in WORLD space.  Translate by map.location so
        # both polygons share the same coordinate space before intersecting.
        _EDGE_EPS = 0.02
        from shapely.affinity import translate as _shp_translate

        map_outline_ws = _shp_translate(
            map_outline, xoff=map.location.x, yoff=map.location.y
        )
        map_edge_zone = map_outline_ws.boundary.buffer(_EDGE_EPS)
        boundary_part = fp.intersection(map_edge_zone)
        if not boundary_part.is_empty:
            fp = fp.union(boundary_part.buffer(_EDGE_EPS))
            fp = _g2d.union([fp]) or fp
            fp = _g2d.validate(fp)
            if fp is None or fp.is_empty:
                print(
                    "[single_color_mode_mesh_remesh] footprint empty after boundary epsilon -- skipping"
                )
                return None

    # simplify removes near-coincident boundary vertices left by buffer at concave
    # pinch points -- the same tolerance coloring_main uses after smoothing.
    fp = fp.simplify(0.01 if planned else 0.1)
    fp = _g2d.validate(fp)
    if fp is None or fp.is_empty:
        print(
            "[single_color_mode_mesh_remesh] footprint empty after simplify -- skipping"
        )
        return None
    if edge is not None:
        fp = edge.slot(fp)
        if fp is None or fp.is_empty:
            return None

    mw = original.matrix_world
    if map is not None and map.data.vertices:
        mw_map = map.matrix_world
        map_top_z = max((mw_map @ v.co).z for v in map.data.vertices)
        bottom_z = (
            shared_bottom_z
            if shared_bottom_z is not None
            else min((mw @ v.co).z for v in original.data.vertices)
        )
        PRISM_HEIGHT = max(10.0, map_top_z - bottom_z + 2.0)
    else:
        bottom_z = (
            shared_bottom_z
            if shared_bottom_z is not None
            else min((mw @ v.co).z for v in original.data.vertices)
        )
        PRISM_HEIGHT = 30.0

    # Build each polygon part as its own mesh so _clean_solid_mesh only welds
    # earcut slivers within that part -- not across adjacent parts that share a
    # boundary vertex (which would create non-manifold multiple-face edges).
    # force-validate each part first: figure-8 self-touching rings from buffer
    # are OGC-valid so validate() skips them, but earcut mishandles them.
    part_objs = []
    for poly in _g2d.iter_polygons(fp):
        for sub_poly in _g2d.iter_polygons(_g2d.validate(poly, force=True)):
            sub_poly = sub_poly.simplify(0.005 if planned else 0.075)
            if sub_poly is None or sub_poly.is_empty:
                continue
            p_verts, p_faces = [], []
            _extrude_flat_polygon(
                _g2d, sub_poly, bottom_z, bottom_z + PRISM_HEIGHT, p_verts, p_faces
            )
            if not p_verts:
                continue
            m = bpy.data.meshes.new(f"{original.name}_cutter_part")
            m.from_pydata(p_verts, [], p_faces)
            m.update()
            _clean_solid_mesh(m)
            part_obj = bpy.data.objects.new(m.name, m)
            bpy.context.collection.objects.link(part_obj)
            part_objs.append(part_obj)
    if not part_objs:
        print("[single_color_mode_mesh_remesh] no cutter geometry -- skipping")
        return None
    obj = part_objs[0] if len(part_objs) == 1 else merge_objects(part_objs)
    if obj is None:
        return None
    obj.name = f"{original.name}_cutter"
    cutter_nm_v, cutter_nm_e = _count_non_manifold(obj)
    if cutter_nm_v or cutter_nm_e > 0:
        # clean up internal faces across whole object
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bpy.ops.mesh.select_interior_faces()
        bpy.ops.mesh.delete(type="FACE")
        bpy.ops.object.mode_set(mode="OBJECT")

    # Boolean subtract from map
    boolean = map.modifiers.new(name="Boolean", type="BOOLEAN")
    boolean.operation = "DIFFERENCE"
    boolean.object = obj
    boolean.solver = "MANIFOLD"
    applyModifier(map, boolean)

    # Move the element's bottom to the shared recess depth: its lowest
    # vertices down to it, or (sunk water, kept off the map's bottom) all
    # those below it up.
    if shared_bottom_z is not None:
        mw = original.matrix_world
        elem_bottom_z = min((mw @ v.co).z for v in original.data.vertices)
        if abs(shared_bottom_z - elem_bottom_z) > 1e-4:
            # Scale z only: world_z = mw[2][0]*x + mw[2][1]*y + mw[2][2]*z + mw[2][3]
            # For bottom verts x/y don't change, so solve: shared_bottom_z = mw[2][2]*v.co.z + offset
            mw_inv = mw.inverted()
            bm = bmesh.new()
            bm.from_mesh(original.data)
            threshold = max(elem_bottom_z, shared_bottom_z) + 1e-4
            for v in bm.verts:
                if (mw @ v.co).z <= threshold:
                    world_co = mw @ v.co
                    world_co.z = shared_bottom_z
                    v.co = mw_inv @ world_co
            bm.to_mesh(original.data)
            bm.free()
            original.data.update()

    if "type" in original and original["type"] == "OTHER":
        print("Setting ExportGroup to 0 for OTHER type")
        original["ExportGroup"] = 0

    return obj


# Multi Extruder Mode: how far the recess cutters reach past the element's own
# outline (mm) where that outline runs along the map's outer edge. Keeps the
# cutter's side walls off the map's outer side walls (coplanar faces make the
# boolean unreliable). Everywhere else the recess matches the element exactly.
_MULTI_EXTRUDER_EDGE_EPS = 0.02
# How close (mm) a boundary vertex must be to the map outline to count as on it.
_MULTI_EXTRUDER_ON_EDGE_TOL = 0.01
# Extra depth (mm) of the cutter that removes a higher-priority element's area
# from lower-priority elements, so its floor never lands exactly on theirs.
_MULTI_EXTRUDER_DEEP_EXTRA = 1.0
# Thinnest a shell may get where it is clamped above the map's bottom (mm).
_MULTI_EXTRUDER_MIN_SHELL = 0.2


def _element_top_sheet(obj, min_normal_z=1e-3, bottom_tol=0.1):
    """World-space bmesh holding only OBJ's top (terrain) surface.

    The coloring elements are INTERSECT results of a tall prism with the
    terrain, with every bottom vertex flattened to one Z (coloring_main /
    merge_with_map). Like merge_with_map's terrain-following path, any face
    touching that bottom plane is dropped -- which removes the bottom cap
    and every side wall. Normals alone can't do this: the boolean leaves
    sliver triangles on the walls whose normals tilt slightly up, and an
    extruded wall face hangs below the shell as a fin. The normal test only
    catches leftover wall pieces that don't reach the bottom."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.transform(obj.matrix_world)
    if not bm.verts:
        return bm
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.normal_update()
    bottom_z = min(v.co.z for v in bm.verts) + bottom_tol
    drop = [
        f
        for f in bm.faces
        if any(v.co.z < bottom_z for v in f.verts)
        or (f.normal.z <= min_normal_z and f.calc_area() > 1e-6)
    ]
    if drop:
        bmesh.ops.delete(bm, geom=drop, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    # A "bowtie" vertex (two parts of the outline touching at one point)
    # extrudes into a vertical edge shared by four faces -- non-manifold, which
    # the MANIFOLD boolean solver rejects. Give each face fan its own vertex.
    for v in [v for v in bm.verts if v.is_valid and not v.is_manifold]:
        boundary = [e for e in v.link_edges if len(e.link_faces) == 1]
        if len(boundary) > 2:
            bmesh.utils.vert_separate(v, boundary)
    return bm


def _push_sheet_boundary(bm, distance, only_near=None, near_tol=0.0):
    """Move the open boundary of a sheet outward in XY by DISTANCE (mm).

    ONLY_NEAR: optional world-space Shapely geometry; when given, only boundary
    vertices within NEAR_TOL of it move."""
    acc = {}
    for e in bm.edges:
        if len(e.link_faces) != 1:
            continue
        a, b = e.verts
        d = Vector((b.co.x - a.co.x, b.co.y - a.co.y))
        if d.length < 1e-9:
            continue
        n = Vector((d.y, -d.x)).normalized()
        mid = Vector(((a.co.x + b.co.x) * 0.5, (a.co.y + b.co.y) * 0.5))
        c = e.link_faces[0].calc_center_median()
        if n.dot(Vector((c.x, c.y)) - mid) > 0:
            n = -n
        for v in (a, b):
            acc[v] = acc.get(v, Vector((0.0, 0.0))) + n
    if only_near is not None and acc:
        import numpy as np
        import shapely

        verts = list(acc)
        pts = shapely.points(np.array([(v.co.x, v.co.y) for v in verts], dtype=np.float64))
        near = shapely.distance(only_near, pts) <= near_tol
        acc = {v: acc[v] for v, keep in zip(verts, near) if keep}
    for v, n in acc.items():
        if n.length > 1e-9:
            n.normalize()
            v.co.x += n.x * distance
            v.co.y += n.y * distance


def _sheet_to_solid(sheet, orig_z, new_z):
    """Extrude a height-field sheet into a closed solid.

    Returns a new bmesh; the sheet itself is left untouched. ORIG_Z/NEW_Z map
    each vertex's current Z to the Z of the original layer and of the
    extruded copy, so either layer can follow the surface or be flattened."""
    bm = sheet.copy()
    orig_verts = bm.verts[:]
    ret = bmesh.ops.extrude_face_region(bm, geom=bm.faces[:])
    new_verts = [g for g in ret["geom"] if isinstance(g, bmesh.types.BMVert)]
    for v in new_verts:
        v.co.z = new_z(v.co.z)
    for v in orig_verts:
        v.co.z = orig_z(v.co.z)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return bm


def _bm_to_object(bm, name):
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def multi_extruder_shell(original, map, thickness, map_outline=None):
    """Multi Extruder Mode: turn ORIGINAL (a full-depth coloring element) into
    a THICKNESS-mm shell whose bottom follows the terrain, and cut a matching
    terrain-following recess into MAP.

    Thickness is measured vertically, so every printed layer under the element
    gets the same amount of element color, regardless of slope. Where the shell
    would reach through the map's bottom it is clamped just above it.

    The recess matches the element exactly (0 tolerance), except where the
    element runs along the map's outer edge: there the cutter reaches
    _MULTI_EXTRUDER_EDGE_EPS past it so it doesn't share the map's side wall.
    MAP_OUTLINE is the map's 2D outline in MAP's local XY (gen.runtime.mapOutline);
    without it the outline is derived from the map mesh.

    Returns (cutter, recess_ok). The cutter covers the element's footprint from
    below the shell's floor to above the map; subtract it from lower-priority
    elements so overlapping elements don't occupy the same space. recess_ok is
    False when the terrain cut failed, in which case MAP is left unchanged.
    Returns (None, True), leaving both objects untouched, when the element has
    no top surface."""
    from .terrain import _count_non_manifold  # deferred to avoid circular import at load time

    sheet = _element_top_sheet(original)
    if not sheet.faces:
        sheet.free()
        print(f"[multi_extruder_shell] {original.name}: no top surface -- skipping")
        return None, True

    mw_map = map.matrix_world
    map_zs = [(mw_map @ v.co).z for v in map.data.vertices]
    floor_z = min(map_zs) + _MULTI_EXTRUDER_MIN_SHELL
    top_z = max(max(map_zs), max(v.co.z for v in sheet.verts)) + 2.0

    def _shell_bottom(z):
        return max(z - thickness, min(floor_z, z - _MULTI_EXTRUDER_MIN_SHELL))

    # ── The element itself: top stays on the surface, bottom follows it down ──
    shell = _sheet_to_solid(sheet, lambda z: z, _shell_bottom)
    shell.transform(original.matrix_world.inverted())
    shell.to_mesh(original.data)
    shell.free()
    original.data.update()

    # ── Cutters: same surface, flat lid above the map; nudged out at map edge ──
    if map_outline is not None:
        from shapely.affinity import translate as _shp_translate

        outline_ws = _shp_translate(map_outline, xoff=map.location.x, yoff=map.location.y)
    else:
        from . import geometry2d as _g2d  # deferred to avoid circular import at load time

        outline_ws = _g2d.map_footprint_polygon(map)
    if outline_ws is not None and not outline_ws.is_empty:
        _push_sheet_boundary(
            sheet,
            _MULTI_EXTRUDER_EDGE_EPS,
            only_near=outline_ws.boundary,
            near_tol=_MULTI_EXTRUDER_ON_EDGE_TOL,
        )
    else:
        # No outline to go by: nudge the whole boundary (tiny uniform gap).
        _push_sheet_boundary(sheet, _MULTI_EXTRUDER_EDGE_EPS)
    recess = _bm_to_object(
        _sheet_to_solid(sheet, _shell_bottom, lambda z: top_z),
        f"{original.name}_recess",
    )
    deep = _bm_to_object(
        _sheet_to_solid(
            sheet,
            lambda z: _shell_bottom(z) - _MULTI_EXTRUDER_DEEP_EXTRA,
            lambda z: top_z,
        ),
        f"{original.name}_cutter",
    )
    sheet.free()

    nm_v, nm_e = _count_non_manifold(recess)
    if nm_v or nm_e:
        print(
            f"[multi_extruder_shell] {original.name}: recess cutter non-manifold "
            f"({nm_v}v/{nm_e}e) -- trying MANIFOLD anyway"
        )
    # Never fall back to EXACT here: on a large terrain with this kind of
    # cutter it can return the cutter's shape instead of the difference,
    # destroying the map. MANIFOLD at worst leaves the map uncut, which the
    # sanity check below catches.
    old_mesh = map.data.copy()
    old_top = max(map_zs)
    boolean = map.modifiers.new(name="Boolean", type="BOOLEAN")
    boolean.operation = "DIFFERENCE"
    boolean.object = recess
    boolean.solver = "MANIFOLD"
    applyModifier(map, boolean)
    bpy.data.objects.remove(recess, do_unlink=True)

    new_zs = [(mw_map @ v.co).z for v in map.data.vertices]
    if not new_zs or max(new_zs) > old_top + 1e-3:
        print(f"[multi_extruder_shell] {original.name}: recess cut failed -- map restored")
        broken = map.data
        map.data = old_mesh
        bpy.data.meshes.remove(broken)
        return deep, False
    bpy.data.meshes.remove(old_mesh)
    return deep, True


def separate_mode_recess_cutter(original, map, tolerance=None):
    """Build a terrain recess cutter from ORIGINAL's own bottom-face footprint
    and subtract it from `map` -- for SEPARATE mode, which always wants an
    exact, zero-tolerance recess.

    Unlike single_color_mode_mesh_remesh, this does NOT reconstruct the 2D
    footprint via Shapely. It reuses ORIGINAL's own boundary vertices
    verbatim -- they were produced by a real MANIFOLD boolean-intersect with
    the terrain in coloring_main, so they are already bit-exact with the
    terrain's own edge. Reconstructing the footprint independently (even
    with a tiny buffer) risks a hairline sliver of un-cut terrain wall at the
    map's outer edge, from the mismatch between two independently
    tessellated boundaries. `tolerance` is accepted only so this drops into
    the same call signature as single_color_mode_mesh_remesh /
    single_color_mode_mesh_wireframe; it is ignored.
    """
    if not original.data.vertices:
        return None

    mw = original.matrix_world.copy()
    mw_inv = mw.inverted()

    cutter = original.copy()
    cutter.data = original.data.copy()
    bpy.context.collection.objects.link(cutter)
    cutter.name = f"{original.name}_cutter"

    bm = bmesh.new()
    bm.from_mesh(cutter.data)
    bm.normal_update()
    bottom_faces = [f for f in bm.faces if f.normal.z < -0.5]
    if not bottom_faces:
        bm.free()
        bpy.data.objects.remove(cutter, do_unlink=True)
        return None
    keep = set(bottom_faces)
    to_delete = [f for f in bm.faces if f not in keep]
    bmesh.ops.delete(bm, geom=to_delete, context="FACES")
    if not bm.verts:
        bm.free()
        bpy.data.objects.remove(cutter, do_unlink=True)
        return None

    # Flatten the cap onto its own lowest point (world space), then write
    # back through the inverse matrix -- cheap in the plain-translation case
    # these element objects actually use, and still correct if a future
    # caller adds rotation/scale.
    floor_z = min((mw @ v.co).z for v in bm.verts)
    for v in bm.verts:
        world_co = mw @ v.co
        world_co.z = floor_z
        v.co = mw_inv @ world_co

    if map is not None and map.data.vertices:
        mw_map = map.matrix_world
        map_top_z = max((mw_map @ v.co).z for v in map.data.vertices)
        prism_height = max(10.0, map_top_z - floor_z + 2.0)
    else:
        prism_height = 30.0

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    ret = bmesh.ops.extrude_face_region(bm, geom=bm.faces[:])
    new_verts = [v for v in ret["geom"] if isinstance(v, bmesh.types.BMVert)]
    local_up = mw_inv.to_3x3() @ Vector((0, 0, prism_height))
    bmesh.ops.translate(bm, verts=new_verts, vec=local_up)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(cutter.data)
    bm.free()
    cutter.data.update()

    boolean = map.modifiers.new(name="Boolean", type="BOOLEAN")
    boolean.operation = "DIFFERENCE"
    boolean.object = cutter
    boolean.solver = "MANIFOLD"
    applyModifier(map, boolean)

    if "type" in original and original["type"] == "OTHER":
        original["ExportGroup"] = 0

    return cutter


def separate_mode_recess_cutter_from_prism(prism, original, map):
    """Build a terrain recess cutter by reusing PRISM -- the same tall cutter
    that produced ORIGINAL via a boolean INTERSECT with `map` in
    coloring_main -- instead of re-deriving a boundary from ORIGINAL itself
    (that's what separate_mode_recess_cutter does, for callers that don't
    have PRISM available, e.g. ocean).

    INTERSECT(map, prism) and DIFFERENCE(map, prism) are complementary
    halves of the identical boolean computation against the identical two
    meshes, so reusing `prism` here keeps ORIGINAL's own shape and the
    terrain recess bit-consistent at the map's outer edge -- no second-
    generation boundary, no coincident-face drift, no hairline uncut sliver.

    PRISM spans the model's full height (it's built to comfortably cut clean
    through the terrain in coloring_main), so it can't be subtracted as-is --
    that would punch a hole through the whole terrain slab down to the base
    plate instead of a shallow recess. Only its flat bottom cap is raised up
    to ORIGINAL's own current floor depth (so Insert-style Z shifts on
    ORIGINAL are respected); PRISM is a straight vertical extrusion with a
    constant cross-section, so raising the bottom leaves the remaining XY
    boundary/side walls untouched and bit-identical to PRISM's own.
    """
    if prism is None or original is None or not original.data.vertices:
        return None

    floor_z = min((original.matrix_world @ v.co).z for v in original.data.vertices)

    cutter = prism.copy()
    cutter.data = prism.data.copy()
    bpy.context.collection.objects.link(cutter)
    cutter.name = f"{original.name}_cutter"

    mw = prism.matrix_world.copy()
    mw_inv = mw.inverted()

    bm = bmesh.new()
    bm.from_mesh(cutter.data)
    bm.verts.ensure_lookup_table()
    world_zs = [(mw @ v.co).z for v in bm.verts]
    bottom_world_z = min(world_zs)
    for v, wz in zip(bm.verts, world_zs):
        if abs(wz - bottom_world_z) < 1e-4:
            world_co = mw @ v.co
            world_co.z = floor_z
            v.co = mw_inv @ world_co
    bm.to_mesh(cutter.data)
    bm.free()
    cutter.data.update()

    boolean = map.modifiers.new(name="Boolean", type="BOOLEAN")
    boolean.operation = "DIFFERENCE"
    boolean.object = cutter
    boolean.solver = "MANIFOLD"
    applyModifier(map, boolean)

    return cutter


def _cut_floor_below_terrain(bm, base_z, depth=1.0):
    """Turn *bm* (a shape clipped to the map, from its base up to its
    surface) into a cutter reaching *depth* below the deepest terrain point
    under it: slice it flat there and drop everything below.

    The deepest terrain point is the lowest vertex of an upward-facing face.
    Not just any vertex above the base -- where the shape covers a recess in
    the map's underside (bottom text, magnet holes, dovetails) or reaches its
    edge, those are in the shape too, and a cutter down to them went
    straight through the map. Returns False (bm untouched) if there's no
    room for a floor."""
    bm.normal_update()
    terrain_z = min(
        (v.co.z for f in bm.faces if f.normal.z > 0.1 for v in f.verts if v.co.z > base_z + 1e-4),
        default=None,
    )
    if terrain_z is None:
        return False
    floor_z = terrain_z - depth
    if floor_z <= base_z + 1e-4:
        return False
    result = bmesh.ops.bisect_plane(
        bm,
        geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
        plane_co=Vector((0.0, 0.0, floor_z)),
        plane_no=Vector((0.0, 0.0, 1.0)),
        clear_inner=True,
    )
    cut_edges = [g for g in result["geom_cut"] if isinstance(g, bmesh.types.BMEdge)]
    if cut_edges:
        bmesh.ops.holes_fill(bm, edges=cut_edges, sides=0)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return True


CUT_IN_WALL_MM = 0.5


def _keep_wall_at_map_edge(cutter, map_obj, wall=CUT_IN_WALL_MM):
    """Trim *cutter* (a "Cut in" solid) so it stays *wall* mm inside the
    map's outline: a cut reaching the edge would otherwise open up the outer
    wall and leave thin slivers standing. Returns False (cutter untouched)
    if the outline can't be worked out or the trim fails."""
    from . import geometry2d as g2d
    from .outline import get_bottom_outline

    try:
        from shapely import affinity

        outline = get_bottom_outline(map_obj)
        if outline is None:
            return False
        m = map_obj.matrix_world
        inset = affinity.affine_transform(
            outline, [m[0][0], m[0][1], m[1][0], m[1][1], m[0][3], m[1][3]]
        ).buffer(-wall, join_style="mitre")
    except Exception as exc:  # noqa: BLE001 - a broken outline only skips the trim
        print(f"[TP3D] cut-in wall: outline failed for {map_obj.name}: {exc}")
        return False
    polygons = list(g2d.iter_polygons(inset))
    if not polygons:
        return False

    corners = [map_obj.matrix_world @ Vector(c) for c in map_obj.bound_box]
    z_low = min(c.z for c in corners) - 10.0
    z_high = max(c.z for c in corners) + 10.0

    bm = bmesh.new()
    for i, poly in enumerate(polygons):
        part = g2d.polygon_to_mesh(f"TP3D_CutInWall_{i}", poly)
        if part is None:
            continue
        part_mesh = part.data
        bm.from_mesh(part_mesh)
        bpy.data.objects.remove(part, do_unlink=True)
        bpy.data.meshes.remove(part_mesh)
    if not bm.faces:
        bm.free()
        return False
    for v in bm.verts:
        v.co.z = z_low
    extruded = bmesh.ops.extrude_face_region(bm, geom=bm.faces[:])
    for v in (g for g in extruded["geom"] if isinstance(g, bmesh.types.BMVert)):
        v.co.z = z_high
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new("TP3D_CutInWall")
    bm.to_mesh(mesh)
    bm.free()
    keep = bpy.data.objects.new("TP3D_CutInWall", mesh)
    bpy.context.collection.objects.link(keep)
    try:
        boolean_operation(cutter, keep, "INTERSECT")
    finally:
        bpy.data.objects.remove(keep, do_unlink=True)
        bpy.data.meshes.remove(mesh)
    return True


def merge_with_map(
    mapobject,
    mergeobject,
    flatBottom=False,
    singleColorMode=False,
    floor_below_terrain=False,
):
    """Clip *mergeobject* (a flat shape) to the map below it, extruded from
    the map's base up to its surface.

    floor_below_terrain -- with flatBottom: the shape is a cutter ("Cut in"
    text/SVG); its bottom ends 1 mm below the terrain under it everywhere,
    see _cut_floor_below_terrain."""

    if mergeobject == None:
        print("func merge_with_map: No Object to merge with Map")
        return None

    if mergeobject.type == "CURVE":
        print("MERGE CURVE WITH MAP")

        duplicate = mapobject.copy()
        duplicate.data = mapobject.data.copy()
        bpy.context.collection.objects.link(duplicate)
        # intersect_alltrails_with_existing_box(duplicate)
        intersect_trail_with_existing_box(duplicate, mergeobject)
        return duplicate

    bpy.ops.object.select_all(action="DESELECT")

    # if the mergeobject is a Text object -> Convert it into a mesh
    if mergeobject.type == "FONT":
        mergeobject.select_set(True)
        bpy.context.view_layer.objects.active = mergeobject
        bpy.ops.object.convert(target="MESH")

    if mergeobject.type == "CURVE":
        mergeobject.select_set(True)
        bpy.context.view_layer.objects.active = mergeobject
        bpy.ops.object.convert(target="MESH")

    bpy.context.view_layer.objects.active = mergeobject
    mergeobject.select_set(True)
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

    # The ocean object is tagged in _build_ocean_mesh; identify it so its flat
    # bottom can be kept flush with the terrain base (water must never dip
    # below the print's base plane).
    is_ocean = mergeobject.get("_tp3d_is_ocean", False)

    # Above the map's highest point, or the shape is cut off flat there.
    base_z = min((v.co.z for v in mergeobject.data.vertices), default=0.0)
    height = max(200.0, world_top_z(mapobject) - base_z + 10.0)

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.extrude_region_move()
    bpy.ops.transform.translate(value=(0, 0, height))
    bpy.ops.object.mode_set(mode="OBJECT")
    mergeobject.location.z = -1

    recalculateNormals(mergeobject)

    # Add boolean modifier
    bool_mod = mergeobject.modifiers.new(name="Boolean", type="BOOLEAN")
    bool_mod.object = mapobject
    bool_mod.operation = "INTERSECT"
    bool_mod.solver = "MANIFOLD"

    # apply boolean modifier
    bpy.ops.object.modifier_apply(modifier=bool_mod.name)

    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(mergeobject.data)

    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    try:
        min_z = min(v.co.z for v in bm.verts)
    except ValueError:
        bm.free()
        bpy.ops.object.mode_set(mode="OBJECT")
        return

    tol = 0.1

    lowestVert = 100

    for v in bm.verts:
        if abs(v.co.z - min_z) < tol:
            v.select = True
        else:
            v.select = False
            lowestVert = min(lowestVert, v.co.z)

    if flatBottom == False:  # Extrudes terrain shape down 1mm
        bpy.context.tool_settings.mesh_select_mode = (True, False, False)
        # bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.select], context="FACES")
        # bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context='VERTS')
        bmesh.ops.delete(
            bm,
            geom=[
                elem for elem in bm.verts[:] + bm.edges[:] + bm.faces[:] if elem.select
            ],
            context="VERTS",
        )

        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.extrude_region_move()
        bpy.ops.transform.translate(
            value=(0, 0, -1)
        )  # bpy.ops.mesh.select_all(action='DESELECT')
    elif flatBottom == True:  # Extrudes and sets new faces flat to set value
        # bpy.ops.transform.translate(value=(0, 0, 1))#bpy.ops.mesh.select_all(action='DESELECT')

        lowestprojection = 100
        secondlowestprojection = 200

        bm = bmesh.from_edit_mesh(mergeobject.data)

        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        # Lowest height, then the lowest one above it (the deepest point of
        # the terrain surface). Two passes: a single pass lost the second
        # height whenever a lower vertex came later in the list.
        for v in bm.verts:
            lowestprojection = min(lowestprojection, v.co.z)
        for v in bm.verts:
            if lowestprojection + 1e-4 < v.co.z < secondlowestprojection:
                secondlowestprojection = v.co.z

        if floor_below_terrain and _cut_floor_below_terrain(bm, lowestprojection):
            pass
        else:
            bottom_drop = secondlowestprojection - lowestprojection - 1
            if is_ocean:
                # Water must never sit below the terrain base.  The selected bottom
                # face is already flush with the map base (z = lowestprojection);
                # clamp the skirt so it is never pushed below that plane.
                bottom_drop = max(bottom_drop, 0.0)
            bpy.ops.transform.translate(value=(0, 0, bottom_drop), orient_type="LOCAL")

    bmesh.update_edit_mesh(mergeobject.data)
    bpy.ops.object.mode_set(mode="OBJECT")

    if not singleColorMode:
        mergeobject.location.z += 0.05

    return mergeobject


def merge_active_with_map(map_obj, active_obj):
    """Merge `active_obj` onto `map_obj`, dispatching by type.

    MESH/FONT objects go through the interactive `tp3d.popup_merge` operator;
    CURVE objects (trails) go through `merge_with_map` or, in Single Color
    Mode, a duplicated `single_color_mode_curve` pass with the TRAIL material
    applied. Shared by TP3D_OT_merge_with_map so the same logic can be reused
    from other operators/scripts without going through that operator's UI.

    Returns False if `map_obj` failed validation (caller should abort the
    whole batch, matching the original operator's early-return behaviour),
    True otherwise -- including the "invalid active type" case, which only
    warns and lets the caller continue on to the next object.
    """
    from ..props import (  # deferred to avoid circular import at load time
        extruded_trail_active,
        single_extruder_active,
    )
    from .scene import (
        show_message_box,  # deferred to avoid circular import at load time
    )
    from .trail_strips import cut_trail_at_strips

    if map_obj is None:
        show_message_box("No Map Selected")
        return False

    if "objSize" not in map_obj:
        show_message_box("Selected object is not a Map")
        return False

    if active_obj.type in ("MESH", "FONT"):
        bpy.context.scene.tp3d.currentMap = map_obj
        active_obj.select_set(True)
        bpy.context.view_layer.objects.active = active_obj
        bpy.ops.object.select_all(action="DESELECT")
        bpy.ops.tp3d.popup_merge("INVOKE_DEFAULT")

    elif active_obj.type == "CURVE" and extruded_trail_active(bpy.context.scene.tp3d, active_obj):
        # Extruded trail: a strip on this map built from a copy of the curve,
        # which stays as the source for other maps/pieces (hidden, like the
        # round branch below hides it).
        dup = active_obj.copy()
        dup.data = active_obj.data.copy()
        bpy.context.collection.objects.link(dup)
        result = extruded_trail_strip(dup, map_obj)
        active_obj.hide_set(True)
        if result is None:
            print("Trail does not intersect the Map")
        else:
            if not dup.data.materials:
                dup.data.materials.append(bpy.data.materials.get("TRAIL"))
            from .metadata import (
                writeMetadata,  # deferred to avoid circular import at load time
            )

            writeMetadata(dup, "TRAIL")
            cut_trail_at_strips(map_obj, dup)

    elif active_obj.type == "CURVE":
        if not single_extruder_active(bpy.context.scene.tp3d):
            # merge_with_map's CURVE branch builds `duplicate` as a straight
            # mapobject.copy() (map_obj.copy() inherits whatever transform
            # map_obj currently has -- identity/world-origin for a freshly cut
            # puzzle piece that hasn't had its own origin fixed up yet) and
            # returns it without ever touching its origin. Re-home it to the
            # 3D cursor here, same convention single_color_mode_curve's own
            # per-piece decal already uses below (and which the puzzle
            # generator's trail-merge loop primes with this piece's own
            # location before calling in here) -- otherwise this decal is
            # left sitting at world (0,0,0) forever.
            duplicate = merge_with_map(map_obj, active_obj, True, False)
            active_obj.hide_set(True)
            if duplicate is not None:
                # intersect_trail_with_existing_box (called from inside
                # merge_with_map) silently deletes `duplicate` itself when no
                # trail vertex actually lands inside its box -- a real case
                # here, since the caller's overlap check is a coarser 2D bbox
                # test. merge_with_map still returns that now-dangling
                # reference either way, so `duplicate is not None` alone
                # doesn't mean the object is still alive.
                try:
                    from .scene import (
                        set_origin_to_3d_cursor,  # deferred to avoid circular import at load time
                    )

                    set_origin_to_3d_cursor(duplicate)
                    cut_trail_at_strips(map_obj, duplicate)
                except ReferenceError:
                    pass
        else:
            dup = active_obj.copy()
            dup.data = active_obj.data.copy()
            bpy.context.collection.objects.link(dup)
            result = single_color_mode_curve(dup, map_obj, False)
            if result is None:
                # No intersection with the map -- single_color_mode_curve
                # already deleted `dup` itself, so there's nothing left to
                # assign a material to.
                print("Trail does not intersect the Map")
            else:
                # Keep whatever material the original trail had (e.g. trails
                # generated with alternating TRAIL/YELLOW materials) instead
                # of forcing TRAIL on every merge.
                mat = (
                    active_obj.data.materials[0]
                    if active_obj.data.materials
                    else bpy.data.materials.get("TRAIL")
                )
                dup.data.materials.clear()
                dup.data.materials.append(mat)

                from .metadata import (
                    writeMetadata,  # deferred to avoid circular import at load time
                )

                # Same as merge_with_map's piece in the branch above --
                # without it the export skips this trail entirely.
                writeMetadata(dup, "TRAIL")

    else:
        show_message_box("Selected object has a invalid type")

    return True


def projection(operation, Mapobject, obj, color=None):
    """Merge obj (an Add Text / Add SVG mesh) into Mapobject.

    color -- optional sRGB 0..1 (R, G, B) for operation "paint". On a map with
    a paint texture the footprint is baked straight into that texture (the
    3MF exporter ignores per-face materials there); otherwise the painted
    faces get a material of this colour.
    """
    from .scene import remove_objects  # deferred to avoid circular import at load time
    from .terrain import (
        color_map_faces_by_terrain,  # deferred to avoid circular import at load time
    )

    for label, o in (("Mapobject", Mapobject), ("obj", obj)):
        if o is None:
            raise ValueError(_("projection: '%s' is None") % label)
        try:
            name = o.name  # raises ReferenceError if the Blender object was removed
        except ReferenceError:
            raise ValueError(
                _("projection: '%s' refers to a removed Blender object") % label
            )
        if name not in bpy.data.objects:
            raise ValueError(
                _(
                    "projection: '{label}' ('{name}') is not in the current scene"
                ).format(label=label, name=name)
            )
        if o.type not in ("MESH", "FONT") or o.data is None:
            raise ValueError(
                _(
                    "projection: '{label}' ('{name}') is not a valid mesh object (type={type!r})"
                ).format(label=label, name=name, type=o.type)
            )

    if operation == "paint":
        if color is not None:
            rgb8 = tuple(round(max(0.0, min(1.0, c)) * 255) for c in color)
        else:
            # "Merge Object with Map" passes no colour -- keep the object's own.
            from .color import material_to_srgb

            rgb8 = material_to_srgb(obj.active_material, (255, 255, 255))

        if Mapobject.data.get("3mf_is_paint_texture"):
            from . import geometry2d as _g2d
            from .texture import bake_polygon_into_texture

            if bake_polygon_into_texture(
                Mapobject, _g2d.footprint_with_holes(obj), rgb8, undo=True
            ):
                mesh_data = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                bpy.data.meshes.remove(mesh_data)
                return
            # No usable paint image -- fall through to the per-face material path.

        if color is not None:
            from .color import paint_material

            obj.data.materials.clear()
            obj.data.materials.append(paint_material(rgb8))
        merge_with_map(Mapobject, obj)

        # obj.location.z += 1

        bpy.ops.object.origin_set(type="ORIGIN_CURSOR", center="MEDIAN")
        color_map_faces_by_terrain(Mapobject, obj)
        mesh_data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh_data)

    if operation == "separate":
        merge_with_map(Mapobject, obj, False)

        obj.data.materials.clear()

        obj.location.z += 0.2
        if "TYPE" in obj and obj["TYPE"] == "OTHER":
            obj["ExportGroup"] = 1

    if operation == "singleColorMode":
        merge_with_map(Mapobject, obj, True)

        obj.data.materials.clear()

        single_color_mode_mesh_wireframe(obj, Mapobject)

    if operation == "singleColorMode_remesh":
        merge_with_map(Mapobject, obj, True)

        obj.data.materials.clear()

        thicker = single_color_mode_mesh_remesh(obj, Mapobject)

        remove_objects(thicker)

    if operation == "multiExtruder":
        # Multi Extruder Mode: the same separate part in its recess, but an
        # exact fit -- no tolerance gap (printed in one go with the map).
        merge_with_map(Mapobject, obj, True)

        obj.data.materials.clear()

        thicker = single_color_mode_mesh_remesh(obj, Mapobject, tolerance=0.0, min_tolerance=0.0)

        remove_objects(thicker)

    if operation == "negative":
        merge_with_map(Mapobject, obj, True, floor_below_terrain=True)
        _keep_wall_at_map_edge(obj, Mapobject)
        with keep_target_materials(Mapobject, obj):
            boolean_operation(Mapobject, obj, "DIFFERENCE")
        remove_objects(obj)
