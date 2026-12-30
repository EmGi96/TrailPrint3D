import time
from typing import Any

import bpy  # type: ignore
from bpy.app.translations import pgettext_iface as _
from bpy.app.translations import pgettext_rpt as _rpt
from bpy.types import Object

from ... import progress as _progress
from ..dataclasses import GenerationContext
from ..osm import extras as _extras


def _rg_finalize_metadata(
    gen: GenerationContext, start_time: float, lowestZ=None, highestZ=None
) -> float:
    """Write the run-duration text and bump the persistent generation counter.

    Shared tail step for both runGeneration and createTerrainFromSelected --
    lowestZ/highestZ are optional since runGeneration's own displace step
    already writes them to the scene earlier in its own pipeline.
    Returns the elapsed duration in seconds.
    """
    from ..elevation import load_generation_counter, save_generation_counter

    duration = time.time() - start_time
    tp3d = bpy.context.scene.tp3d
    tp3d["o_time"] = _("Script ran for {:.0f} seconds").format(duration)
    if lowestZ is not None:
        tp3d.lowestZ = lowestZ
    if highestZ is not None:
        tp3d.highestZ = highestZ

    _total_maps = load_generation_counter() + 1
    save_generation_counter(_total_maps)
    tp3d["o_mapsGenerated"] = f"Maps Generated: {_total_maps}"

    return duration


def _rg_apply_texture(gen: GenerationContext):
    from mathutils import Vector  # deferred to avoid circular import at load time

    from ..geometry2d import polylines_to_ribbon
    from ..mesh_ops import (  # deferred to avoid circular import at load time
        merge_with_map,
    )
    from ..scene import (  # deferred to avoid circular import at load time
        remove_objects,
    )
    from ..texture import bake_trail_into_texture, setup_paint_texture

    elements: dict[str, Any] = gen.runtime.elements
    _mmu_palette = setup_paint_texture(gen)
    elements["_mmu_palette"] = _mmu_palette
    # When SCM trail is on, curveObjs hold the converted trail-strip meshes
    # (single_color_mode_curve converts in-place); keep them as 3D geometry.
    # When tex_include_trail is off, keep curveObjs as PAINT-style overlay objects.
    _tex_trail = gen.texture.texTrail
    if gen.runtime.curveObjs and not gen.settings.singleColorMode and _tex_trail:
        tp3d = bpy.context.scene.tp3d
        for tcrv in list(gen.runtime.curveObjs):
            if not (tcrv and tcrv.name in bpy.data.objects):
                continue
            # Rasterize this curve's own footprint into the just-baked terrain
            # texture, using its own material (TRAIL/YELLOW/...) -- setup_paint_texture
            # above has no notion of trail geometry at all (it only knows about
            # _osm_polygons), so without this step the trail's shape and colour
            # would simply vanish the moment its 3D curve is discarded below.
            mw = tcrv.matrix_world
            coords = []
            for sp in tcrv.data.splines:
                pts = sp.points if len(sp.points) > 0 else sp.bezier_points
                if len(pts) >= 2:
                    coords.append([(mw @ Vector((p.co.x, p.co.y, p.co.z)))[:2] for p in pts])
            if coords:
                ribbon = polylines_to_ribbon(
                    coords, tp3d.pathThickness / 2 + tp3d.tolerance, quad_segs=4
                )
                if ribbon is not None and not ribbon.is_empty:
                    mat = tcrv.data.materials[0] if tcrv.data.materials else None
                    bake_trail_into_texture(gen.runtime.mapObject, ribbon, mat)
            bpy.data.objects.remove(tcrv, do_unlink=True)
        gen.runtime.curveObjs.clear()

    if gen.runtime.curveObjs and type == 20:
        for i, crv in enumerate(gen.runtime.curveObjs):
            tmp: Object = merge_with_map(gen.runtime.mapObject, crv)
            remove_objects(crv)
            gen.runtime.curveObjs[i] = tmp


def _rg_assign_materials(gen: GenerationContext):
    """Write metadata and assign materials to all generated objects."""
    from ..io_gpx import TRAIL_INDEX_KEY, trail_material_name  # deferred, see below
    from ..metadata import (
        writeMetadata,  # deferred to avoid circular import at load time
    )
    from ..trail_strips import PART_OF_KEY

    obj = gen.runtime.mapObject
    curveObjs = gen.runtime.curveObjs

    bpy.ops.object.select_all(action="DESELECT")

    writeMetadata(obj, "MAP")
    if curveObjs:
        for tcrv in curveObjs:
            try:
                if tcrv and tcrv.name in bpy.data.objects and PART_OF_KEY not in tcrv:
                    writeMetadata(tcrv, "TRAIL")
            except ReferenceError:
                pass

    if curveObjs:
        for i, tcrv in enumerate(curveObjs):
            try:
                if tcrv and tcrv.name in bpy.data.objects:
                    # The file's place among the imported trails, not among
                    # the ones left on this map: its color stays the same
                    # when an earlier trail lies outside.
                    mat = bpy.data.materials.get(
                        trail_material_name(tcrv.get(TRAIL_INDEX_KEY, i))
                    )
                    tcrv.data.materials.clear()
                    tcrv.data.materials.append(mat)
            except ReferenceError:
                pass

    _rg_assign_extra_materials(gen)


def _rg_stamp_trail_stats(gen: GenerationContext):
    """The map's own trail stats (metadata.TRAIL_STATS_PROP), from this
    run's GPX -- gen.runtime.gpx_stats, which the scene's copy isn't always
    updated from (input._rg_compute_trail_stats skips a trail without
    timestamps)."""
    from ..metadata import stamp_trail_stats  # deferred to avoid circular import at load time

    if gen.runtime.mapObject is None:
        return
    if "stats" not in gen.settings.flags:
        stamp_trail_stats(gen.runtime.mapObject, gen.settings.modelname)
        return
    stats = gen.runtime.gpx_stats
    stamp_trail_stats(
        gen.runtime.mapObject, gen.settings.modelname,
        length=stats.length, elevation=stats.elevation, hours=stats.time or 0.0, date=stats.date,
    )


def _rg_assign_extra_materials(gen: GenerationContext):
    """Metadata + materials for the shape-extra objects (text, plate, shell).
    Split out of _rg_assign_materials so the map generator, which only adds
    its extras once the tile itself is finished (see
    tile_orchestrator._rtg_add_shape_extras), can run just this part."""
    from ..metadata import (
        writeMetadata,  # deferred to avoid circular import at load time
    )

    textobj = gen.runtime.textObj
    plateobj = gen.runtime.plateObj
    shellobj = gen.runtime.shellObj

    if textobj:
        mat_name = "TRAIL" if gen.settings.textLayout == "ON_MAP" else "WHITE"
        mat = bpy.data.materials.get(mat_name)
        textobj.data.materials.clear()
        textobj.data.materials.append(mat)
        writeMetadata(textobj, type="TEXT")

    if plateobj:
        mat = bpy.data.materials.get("BLACK")
        plateobj.data.materials.clear()
        plateobj.data.materials.append(mat)
        writeMetadata(plateobj, type="PLATE")

    if shellobj:
        mat = bpy.data.materials.get("BLACK")
        shellobj.data.materials.clear()
        if mat:
            shellobj.data.materials.append(mat)
        writeMetadata(shellobj, type="SHELL")


def _rg_set_material_preview():
    # --- Material preview mode ---
    for area in bpy.context.screen.areas:
        if area.type == "VIEW_3D":
            for space in area.spaces:
                if space.type == "VIEW_3D" and space.shading.type != "MATERIAL":
                    space.shading.type = "MATERIAL"


def _alive_object(obj) -> bool:
    """True if obj is a bpy Object that still exists. Element entries can
    outlive their object (e.g. the map generator's rotated-shape cut removes
    an element clipped away entirely), and touching a removed one raises
    ReferenceError."""
    try:
        return isinstance(obj, bpy.types.Object) and obj.name in bpy.data.objects
    except ReferenceError:
        return False


def _rg_export(gen: GenerationContext):
    """Export all geometry, update API counters, and zoom camera."""
    from ...export import (  # deferred to avoid circular import at load time
        export_selected_to_3mf,
        export_to_STL,
        is_3mf_extension_installed,
    )
    from ..elevation import (
        load_counter,  # deferred to avoid circular import at load time
    )
    from ..scene import (
        zoom_camera_to_objects,  # deferred to avoid circular import at load time
    )

    elements = gen.runtime.elements
    curveObjs = gen.runtime.curveObjs
    textobj = gen.runtime.textObj
    shellobj = gen.runtime.shellObj
    plateobj = gen.runtime.plateObj
    exportformat = gen.settings.exportFormat

    # PAINT mode bakes terrain-element colors as per-face materials on a single
    # mesh; STL cannot store material data at all, so PAINT-mode maps must be
    # exported as OBJ to keep the colors. Mirrors the equivalent computation in
    # terrain.coloring_main().
    # When using a texture: 3MF is the primary export; STL serves as no-addon fallback.
    if gen.settings.elementMode == "PAINT":
        exportformat = "OBJ"
    elif gen.texture.useTexture:
        exportformat = "STL"  # fallback only; 3MF addon handles the real export
    else:
        exportformat = "STL"
    if gen.settings.autoExport:
        print("Auto export disabled, skipping export")
        return

    # disable_3mf_export: the sidebar checkbox / generator pages' Export tab.
    if is_3mf_extension_installed() and not bpy.context.scene.tp3d.disable_3mf_export:
        print("Exporting to 3mf")
        if gen.runtime.curveObjs and (
            not gen.texture.useTexture or not gen.texture.texTrail
        ):
            for tcrv in curveObjs:
                try:
                    if tcrv and tcrv.name in bpy.data.objects:
                        tcrv.select_set(True)
                except ReferenceError:
                    pass
        gen.runtime.mapObject.select_set(True)

        if elements and gen.settings.elementMode in ("SINGLECOLORMODE_REMESH", "MULTI_EXTRUDER"):
            for elem_obj in elements.values():
                if _alive_object(elem_obj):
                    elem_obj.select_set(True)
        elif elements and gen.settings.elementMode == "PAINT":
            # Roads, buildings and custom elements' line strips
            # (elements._rg_build_line_roads) sit on the painted map; the
            # Extras in their own Single Extruder Mode are separate pieces.
            for key, elem_obj in elements.items():
                if not _alive_object(elem_obj):
                    continue
                if (
                    key in ("roads", "buildings")
                    or key.endswith("_lines")
                    or _is_separate_piece(elem_obj)
                ):
                    elem_obj.select_set(True)

        if textobj:
            textobj.select_set(True)

        if plateobj:
            plateobj.select_set(True)

        if shellobj:
            shellobj.select_set(True)

        export_selected_to_3mf(is_auto=True)
    else:
        print("exporting as STL/OBJ")
        if curveObjs and (not gen.texture.useTexture or not gen.texture.texTrail):
            for tcrv in curveObjs:
                export_to_STL(tcrv, exportformat)
        export_to_STL(gen.runtime.mapObject, exportformat)

        if elements and gen.settings.elementMode in ("SINGLECOLORMODE", "SINGLECOLORMODE_REMESH", "MULTI_EXTRUDER"):
            for elem_obj in elements.values():
                if _alive_object(elem_obj):
                    export_to_STL(elem_obj, exportformat)
        elif elements:
            # Paint: the Extras in their own Single Extruder Mode.
            for elem_obj in elements.values():
                if _alive_object(elem_obj) and _is_separate_piece(elem_obj):
                    export_to_STL(elem_obj, exportformat)

        if textobj:
            export_to_STL(textobj, exportformat)

        if plateobj:
            export_to_STL(plateobj, exportformat)

        if shellobj:
            export_to_STL(shellobj, exportformat)

    count_openTopoData, _dt1 = load_counter()
    tp3d = bpy.context.scene.tp3d
    tp3d["o_apiCounter_OpenTopoData"] = (
        f"API Limit: {count_openTopoData:.0f}/1000 daily"
        if count_openTopoData < 1000
        else f"API Limit: {count_openTopoData:.0f}/1000 (daily limit reached. might cause problems)"
    )

    if gen.runtime.buggyData != 0:
        _progress.WarningsOverlay.add_warning(
            _rpt("API might have faulty DATA. Maybe try diffrent Resolution or API"), "warn"
        )

    zoom_camera_to_objects([gen.runtime.mapObject])


_ELEMENT_OBJECT_TYPES = frozenset(
    {"CITY", "WATER", "FOREST", "GLACIER", "FARMLAND", "SCREE", "GREENSPACE", "ROADS", "BUILDINGS"}
) | _extras.EXTRA_KIND_NAMES


def _is_separate_piece(obj) -> bool:
    """A Single Extruder piece printed apart from the map -- on a Paint or
    Multi Extruder map, the Extras in their own Single Extruder Mode."""
    try:
        return obj.get("elementMode") == "SINGLECOLORMODE_REMESH"
    except ReferenceError:
        return False


def _rg_export_tiles(gen: GenerationContext, objects):
    """Export a Multi Tile Generator batch -- *objects* is every object
    carrying one of the batch's MultitileIndex values (tiles, trail pieces,
    element meshes, map connectors). Picks from them by the same rules _rg_export uses for a
    single map; the 3MF export then groups each tile with its own pieces
    (export.export_selected_to_3mf groups by MultitileIndex + ExportGroup)."""
    from ...export import (  # deferred to avoid circular import at load time
        export_selected_to_3mf,
        export_to_STL,
        is_3mf_extension_installed,
    )

    if gen.settings.autoExport:
        print("Auto export disabled, skipping export")
        return

    use_3mf = (
        is_3mf_extension_installed()
        and not bpy.context.scene.tp3d.disable_3mf_export
    )
    mode = gen.settings.elementMode
    if use_3mf:
        element_modes = ("SINGLECOLORMODE_REMESH", "MULTI_EXTRUDER")
    else:
        element_modes = ("SINGLECOLORMODE", "SINGLECOLORMODE_REMESH", "MULTI_EXTRUDER")
    trail_in_texture = gen.texture.useTexture and gen.texture.texTrail

    selected = []
    for obj in objects:
        try:
            obj_type = obj.get("Object type")
        except ReferenceError:
            continue
        if obj_type == "TRAIL":
            keep = not trail_in_texture
        elif obj_type in _ELEMENT_OBJECT_TYPES:
            keep = mode in element_modes or (
                use_3mf and mode == "PAINT" and obj_type in {"ROADS", "BUILDINGS"}
            ) or _is_separate_piece(obj)
        else:
            # CONNECTOR: the dovetail map connectors placed beside the batch
            # (premium operators_pe._place_map_connectors).
            keep = obj_type in {"MAP", "TEXT", "PLATE", "SHELL", "CONNECTOR"}
        if keep:
            selected.append(obj)
    if not selected:
        return

    if use_3mf:
        print("Exporting multi-tile map to 3mf")
        bpy.ops.object.select_all(action="DESELECT")
        for obj in selected:
            obj.select_set(True)
        export_selected_to_3mf(is_auto=True)
    else:
        print("exporting multi-tile map as STL/OBJ")
        exportformat = "OBJ" if mode == "PAINT" else "STL"
        for obj in selected:
            export_to_STL(obj, exportformat)
