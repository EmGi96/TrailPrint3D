"""A trail standing on the map is cut at the slots of separate roads and
lines (Single Extruder pieces), so they can be put in from above. The bit over
such a strip becomes a part of its own, printed together with the strip."""

import bpy  # type: ignore
from bpy.app.translations import pgettext_iface as _

from . import geometry2d as _g2d

# Name of the piece an object is a part of: both go into one 3MF object
# (export.export_selected_to_3mf).
PART_OF_KEY = "PartOf"


def _box(obj):
    from mathutils import Vector
    from shapely.geometry import box

    corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs, ys, zs = zip(*corners)
    return box(min(xs), min(ys), max(xs), max(ys)), min(zs), max(zs)


def _apart_strips(trail_box):
    """The separate road and line pieces under *trail_box*."""
    return [
        obj for obj in bpy.context.scene.objects
        if obj.type == "MESH"
        and obj.get("Object type") == "ROADS"
        and "SINGLECOLORMODE" in str(obj.get("elementMode", ""))
        and obj.data.vertices
        and _box(obj)[0].intersects(trail_box)
    ]


def _thin_parts(geom, width):
    """The parts of *geom* that are nowhere wider than *width*."""
    return [p for p in _g2d.iter_polygons(geom) if p.buffer(-width / 2, join_style="mitre").is_empty]


def _take_out(geom, parts):
    if not parts:
        return geom
    return geom.difference(_g2d.union(parts).buffer(0.01, join_style="mitre"))


def _boolean(trail, prism, operation, region):
    """Boolean *trail* with *prism*, a prism of *region*. MANIFOLD takes a
    round trail's overlapping tube, too; EXACT needs minutes for a long one,
    so it only follows where MANIFOLD didn't do it."""
    from .mesh_ops import boolean_operation, is_mesh_manifold

    if is_mesh_manifold(trail) and is_mesh_manifold(prism):
        before = trail.data.copy()
        boolean_operation(trail, prism, operation, solver="MANIFOLD")
        left = _g2d.footprint_with_holes(trail) if trail.data.vertices else None
        inner = region.buffer(-0.02) if operation == "DIFFERENCE" else None
        done = (
            left is None
            or (inner.intersection(left).area < 1e-3 if inner is not None
                else left.difference(region.buffer(0.02)).area < 1e-3)
        )
        if done:
            bpy.data.meshes.remove(before)
            return
        failed, trail.data = trail.data, before
        bpy.data.meshes.remove(failed)
        print(f"[TP3D trail] '{trail.name}': MANIFOLD {operation} at a separate strip failed, using EXACT")
    boolean_operation(trail, prism, operation, solver="EXACT", use_self=True)


def _strip_label(strip):
    from .osm import extras as _extras

    kind = _extras.EXTRAS_BY_KIND.get(str(strip.get("LineKind", "")))
    return _(kind.label) if kind is not None else _("Roads")


def cut_trail_at_strips(map_obj, trail):
    """Cut *trail* (a curve is turned into a mesh) at the slot of every
    separate strip it crosses. Returns the new trail objects: the bits on the
    strips."""
    from .mesh_ops import prism_object

    trail_box, low, high = _box(trail)
    strips = _apart_strips(trail_box)
    if not strips:
        return []
    tp3d = bpy.context.scene.tp3d
    if trail.type == "CURVE":
        bpy.ops.object.select_all(action="DESELECT")
        trail.hide_set(False)
        trail.select_set(True)
        bpy.context.view_layer.objects.active = trail
        bpy.ops.object.convert(target="MESH")
        trail_box, low, high = _box(trail)
    ribbon = _g2d.footprint_with_holes(trail)
    if ribbon is None or ribbon.is_empty:
        return []

    origin = trail.matrix_world.translation
    gap = max(0.025, float(tp3d.el_sCutTolerance))
    narrow = min(0.4, 0.75 * float(tp3d.pathThickness))
    slots, bits = [], []
    for strip in strips:
        footprint = _g2d.footprint_with_holes(strip)
        if footprint is None or not footprint.intersects(ribbon):
            continue
        slots.append(footprint.buffer(gap, join_style="mitre"))
        on_strip = footprint.intersection(ribbon)
        # A bit on a narrow road stays.
        width = min(narrow, 0.75 * 2.0 * footprint.area / max(footprint.length, 1e-6))
        region = _take_out(footprint, _thin_parts(on_strip, width))
        prism = prism_object("TrailOnStrip", region.intersection(trail_box), low - 1.0, high + 1.0, origin)
        if prism is None:
            continue
        bit = trail.copy()
        bit.data = trail.data.copy()
        bpy.context.collection.objects.link(bit)
        _boolean(bit, prism, "INTERSECT", region)
        bpy.data.objects.remove(prism, do_unlink=True)
        if not bit.data.vertices:
            bpy.data.objects.remove(bit, do_unlink=True)
            continue
        bit.name = _("{map} Trail on {name}").format(map=map_obj.name, name=_strip_label(strip))
        bits.append((bit, strip))
    if not slots:
        return []

    cut = _g2d.union(slots)
    leftovers = _thin_parts(ribbon.difference(cut), narrow)
    if leftovers:
        cut = cut.union(_g2d.union(leftovers).buffer(0.01, join_style="mitre"))
    prism = prism_object("TrailSlots", cut.intersection(trail_box.buffer(1.0)), low - 1.0, high + 1.0, origin)
    if prism is not None:
        _boolean(trail, prism, "DIFFERENCE", cut)
        bpy.data.objects.remove(prism, do_unlink=True)
    from .metadata import writeMetadata  # deferred to avoid circular import at load time

    for bit, strip in bits:
        writeMetadata(bit, "TRAIL")
        bit["ExportGroup"] = 0
        bit["elementMode"] = "SINGLECOLORMODE_REMESH"
        bit[PART_OF_KEY] = strip.name
        if "MultitileIndex" in strip:
            bit["MultitileIndex"] = strip["MultitileIndex"]
    return [bit for bit, _strip in bits]
