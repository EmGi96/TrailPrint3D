"""Builds the element pieces of a map whose elements are built in different
ways (own_modes.py, piece_plan.py), and gives each building to the separate
piece it stands on."""

import bpy  # type: ignore
from bpy.app.translations import pgettext_rpt as _rpt

from ... import constants as const
from ... import progress as _progress
from .. import geometry2d as _g2d
from .. import own_modes
from ..keep_edge import outer_edge
from ..osm import extras as _extras
from ..piece_plan import Element, plan_pieces


def element_label(key):
    kind = key.upper()
    return _extras.EXTRAS_BY_KIND[kind].label if kind in _extras.EXTRAS_BY_KIND else key.capitalize()


def _clip_to(obj, footprint, region):
    """Leave of the element piece *obj*, which covers *footprint*, only what
    is in *region*. False if nothing is left."""
    from ..mesh_ops import cut_from, prism_object

    gone = _g2d.validate(footprint.difference(region))
    if gone is None or gone.area < 1e-5:
        return True
    # A little past the piece's own outline, so no walls coincide there.
    gone = _g2d.validate(gone.buffer(0.05, join_style="mitre").difference(region))
    zs = [(obj.matrix_world @ v.co).z for v in obj.data.vertices]
    cutter = prism_object(f"{obj.name}_plan", gone, min(zs) - 1.0, max(zs) + 1.0, obj.matrix_world.translation)
    if cutter is None:
        return True
    try:
        cut_from(obj, cutter)
    finally:
        bpy.data.objects.remove(cutter, do_unlink=True)
    return bool(obj.data.vertices)


def _lowest(obj):
    mw = obj.matrix_world
    return min((mw @ v.co).z for v in obj.data.vertices)


def _drop(terrain, key):
    bpy.data.objects.remove(terrain[key], do_unlink=True)
    terrain[key] = None


def build_own_mode_pieces(gen, obj, terrain, order, trail_cutters, painted_strips, on_land, progress):
    """Shape every element piece to what plan_pieces gives it and cut its
    recess into the map *obj*: a full-height slot for a separate piece, a
    terrain-following one for a thin layer. *order*: element keys, highest
    priority first. *progress(done, total, name)* reports each. Returns
    [(key, region, slot)] of the separate pieces."""
    from ..mesh_ops import (
        SURFACE_OFFSET_PROP,
        boolean_operation,
        multi_extruder_shell,
        single_color_mode_mesh_remesh,
    )
    from ..terrain import effective_water_insert, flatten_terrain_water

    tp3d = bpy.context.scene.tp3d
    edge = outer_edge(gen)
    elements, footprints = [], {}
    for key in order:
        kind = key.upper()
        piece = terrain.get(key)
        if piece is not None:
            footprints[key] = region = (
                _g2d.footprint_with_holes(piece, down_only=True) if piece.data.vertices else None
            )
            if region is None or region.is_empty:
                _drop(terrain, key)
                continue
        else:
            region = gen.runtime.paintedRegions.get(kind)
            if region is None or region.is_empty:
                continue
        elements.append(
            Element(key, element_label(key), own_modes.element_mode(tp3d, kind), region, own_modes.gap(tp3d, kind))
        )

    planned = {p.key: p for p in plan_pieces(elements, painted_strips, on_land, edge)}
    # The pieces' bottom before any is cut: all separate ones share the lowest.
    separate = [k for k in footprints if k in planned and planned[k].mode == own_modes.SINGLE]
    if edge is not None and "water" in separate and tp3d.col_wFlattenTop:
        # The water in the edge is level, too, but in the base color.
        if not edge.inset(1.0).contains(footprints["water"]):
            flatten_terrain_water(obj, polygon=footprints["water"])
    for key, footprint in footprints.items():
        if key not in planned or not _clip_to(terrain[key], footprint, planned[key].region):
            _drop(terrain, key)
    keys = [k for k in order if terrain.get(k) is not None]
    separate = [k for k in keys if planned[k].mode == own_modes.SINGLE]
    bottom = min((_lowest(terrain[k]) for k in separate), default=0.0)
    floor = _lowest(obj) + const.INSERT_FLOOR  # sunk water must not open the map's bottom

    for done, key in enumerate(keys):
        progress(done, len(keys), element_label(key))
        piece, plan = terrain[key], planned[key]
        insert = max(0.0, effective_water_insert(tp3d)) if key in ("water", "ocean") else 0.0
        if insert > 0:
            piece.location.z -= insert
            bpy.context.view_layer.update()  # matrix_world is read right away
        if plan.mode == own_modes.SINGLE:
            cutter = single_color_mode_mesh_remesh(
                piece, obj, map_outline=gen.runtime.mapOutline, footprint=plan.slot,
                shared_bottom_z=max(bottom - insert, floor) if insert > 0 else bottom,
            )
        else:
            piece[SURFACE_OFFSET_PROP] = float(insert)
            cutter, recess_ok = multi_extruder_shell(
                piece, obj, own_modes.thickness(tp3d, key), map_outline=gen.runtime.mapOutline
            )
            if not recess_ok:
                _progress.WarningsOverlay.add_warning(
                    _rpt("Could not cut the {} recess into the map.").format(_rpt(element_label(key))), "warn"
                )
        if cutter is not None:
            bpy.data.objects.remove(cutter, do_unlink=True)
        for trail in trail_cutters:
            boolean_operation(piece, trail)
    return [(k, planned[k].region, planned[k].slot) for k in separate]


def separate_regions(gen, terrain, order):
    """The same list for a map whose elements are all separate pieces."""
    tp3d = bpy.context.scene.tp3d
    edge = outer_edge(gen)
    out = []
    for key in order:
        piece = terrain.get(key)
        if piece is None or not piece.data.vertices:
            continue
        region = _g2d.footprint_with_holes(piece, down_only=True)
        if region is None or region.is_empty:
            continue
        slot = region.buffer(own_modes.gap(tp3d, key))
        out.append((key, region, edge.slot(slot) if edge is not None else slot))
    return out


def share_buildings(gen, obj, terrain, separate):
    """Buildings are printed with what they stand on: those on a separate
    piece become a part of it, and one across its edge is cut there. Else it
    would hold the piece down."""
    from ..metadata import writeMetadata  # deferred to avoid circular import at load time
    from ..osm import buildings as _bld_mod
    from ..scene import set_origin_to_3d_cursor
    from ..trail_strips import PART_OF_KEY

    whole = terrain.get("buildings")
    if whole is None or not separate or not _bld_mod._puzzle_buildings_data:
        return
    recesses = _g2d.union([slot for _key, _region, slot in separate if slot is not None])
    if recesses is None or recesses.is_empty:
        return
    shared = _bld_mod.share_buildings(
        _bld_mod._puzzle_buildings_data,
        [region for _key, region, _slot in separate],
        recesses,
        bpy.context.scene.tp3d.el_bMinPrintMM,
    )
    if shared is None:
        return
    name = whole.name
    _drop(terrain, "buildings")
    for (verts, faces), key in zip(shared, [None, *(key for key, _region, _slot in separate)]):
        if not verts:
            continue
        part = _bld_mod.buildings_object(obj, verts, faces, name if key is None else f"{name}_{key.upper()}")
        set_origin_to_3d_cursor(part)
        writeMetadata(part, type="BUILDINGS")
        if key is None:
            terrain["buildings"] = part
            continue
        terrain[f"buildings_{key}"] = part
        part["elementMode"] = own_modes.SINGLE
        part["ExportGroup"] = 0
        part[PART_OF_KEY] = terrain[key].name


def building_objects(terrain):
    return [
        piece for key, piece in terrain.items()
        if piece is not None and (key == "buildings" or key.startswith("buildings_"))
    ]
