import json
import math
import os
import platform
import re
from typing import cast

import bmesh  # type: ignore
import bpy  # type: ignore
from mathutils import Vector  # type: ignore

from .mesh_ops import merge_with_map, recalculateNormals


def update_text_object(obj_name, new_text):
    """Updates the text of a Blender text object."""
    text_obj = bpy.data.objects.get(obj_name)
    if text_obj and text_obj.type == "FONT":
        text_obj.data.body = new_text


def default_font_path():
    """The font text objects use when none is chosen (Arial Black where the
    OS ships it). "" means none known -- callers fall back to Blender's own."""
    if platform.system() == "Windows":
        return "C:/WINDOWS/FONTS/ariblk.ttf"
    if platform.system() == "Darwin":
        return "/System/Library/Fonts/Supplemental/Arial Black.ttf"
    return ""


def create_text(
    name,
    text,
    position,
    scale_multiplier,
    rotation=(0, 0, 0),
    extrude=20,
    font_path=None,
):
    txt_data = bpy.data.curves.new(name=name, type="FONT")
    txt_obj = bpy.data.objects.new(name=name, object_data=txt_data)
    bpy.context.collection.objects.link(txt_obj)

    textFont = font_path or bpy.context.scene.tp3d.textFont

    if textFont == "":
        textFont = default_font_path()

    txt_data.body = text
    txt_data.extrude = extrude
    # txt_data.font = bpy.data.fonts.load("C:/Windows/Fonts/ariblk.ttf")  # Adjust path if needed
    txt_data.font = bpy.data.fonts.load(textFont)
    txt_data.align_x = "CENTER"
    txt_data.align_y = "CENTER"

    txt_obj.scale = (scale_multiplier, scale_multiplier, 1)
    txt_obj.location = position
    txt_obj.rotation_euler = rotation

    txt_obj.location.z -= 1

    return txt_obj


# Icon ids with this prefix ("mdi:bike") are glyphs of the bundled Material
# Design Icons font instead of meshes in other.blend.
MDI_PREFIX = "mdi:"
# MDI draws on a 24 px em box with a 20 px live area. This font size puts
# those 20 px at the 4.84 mm the other.blend icons are tall (1 px = 0.0411
# Blender units at size 1, measured), and extrude 0.4 gives their z -0.4..0.4.
_MDI_FONT_SIZE = 4.84 / (20 * 0.0411)
_MDI_EXTRUDE = 0.4
_mdi_codepoints_cache = None


def _mdi_dir():
    return os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "mdi")


def mdi_codepoint(name):
    """Codepoint of the MDI icon *name* (an alias works too), or None.
    Table: assets/mdi/mdi_icons.json (generate_mdi_icons.py)."""
    global _mdi_codepoints_cache
    if _mdi_codepoints_cache is None:
        path = os.path.join(_mdi_dir(), "mdi_icons.json")
        table = {}
        try:
            with open(path, encoding="utf-8") as f:
                rows = json.load(f)["icons"]
            for icon_name, hex_cp, _path, aliases, _tags in rows:
                for alias in aliases.split():
                    table.setdefault(alias, hex_cp)
            # A real name always wins over another icon's alias.
            table.update((row[0], row[1]) for row in rows)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"[TrailPrint3D] MDI icon table unreadable: {exc!r}")
        _mdi_codepoints_cache = table
    hex_cp = _mdi_codepoints_cache.get(name.strip().lower())
    return int(hex_cp, 16) if hex_cp else None


def create_mdi_icon(name, obj_name):
    """A mesh of the MDI icon *name* in the other.blend icons' own convention
    (origin centered, ~4.84 mm tall, z -0.4..0.4, no transform), linked to
    the scene collection. None if there is no such icon."""
    codepoint = mdi_codepoint(name)
    if codepoint is None:
        print(f"MDI icon '{name}' not found.")
        return None

    font = bpy.data.fonts.load(
        os.path.join(_mdi_dir(), "materialdesignicons-webfont.ttf"), check_existing=True
    )
    curve = bpy.data.curves.new(name=obj_name, type="FONT")
    curve.body = chr(codepoint)
    curve.font = font
    curve.size = _MDI_FONT_SIZE
    curve.extrude = _MDI_EXTRUDE
    # Centers the em box, so every icon sits on the same vertical center.
    curve.align_x = "CENTER"
    curve.align_y = "CENTER"
    obj = bpy.data.objects.new(name=obj_name, object_data=curve)
    bpy.context.scene.collection.objects.link(obj)

    obj = convert_text_to_mesh_obj(obj)
    if not obj.data.vertices:
        # A blank glyph -- nothing to print.
        bpy.data.objects.remove(obj, do_unlink=True)
        return None

    # Horizontally on its own bounds: appendTextIcon spaces icon and text by
    # the icon's width around its origin.
    xs = [v.co.x for v in obj.data.vertices]
    shift = -(min(xs) + max(xs)) / 2
    for v in obj.data.vertices:
        v.co.x += shift
    obj.data.update()
    return obj


def appendTextIcon(textobject, icon, scaleM=1):

    addon_dir = os.path.dirname(os.path.dirname(__file__))
    filepath = os.path.join(addon_dir, "assets", "other.blend")

    object_name = icon
    unique_name = f"{object_name}_{textobject.name}"

    # Remove existing objects with the same unique name (from a previous run)
    # and the base name, to ensure a clean append
    for name_to_remove in [unique_name, object_name]:
        old_obj = bpy.data.objects.get(name_to_remove)
        if old_obj:
            bpy.data.objects.remove(old_obj, do_unlink=True)

    if icon.startswith(MDI_PREFIX):
        obj = create_mdi_icon(icon[len(MDI_PREFIX):], unique_name)
        if obj is None:
            return None
    else:
        # Append the object from the blend file
        with bpy.data.libraries.load(filepath, link=False) as (data_from, data_to): # type: ignore
            if object_name in data_from.objects:
                data_to.objects.append(object_name)
            else:
                print(f"Object '{object_name}' not found in file.")
                return None

        # Get the appended object and rename it to avoid conflicts when
        # multiple slots use the same icon asset
        obj = bpy.data.objects.get(object_name)
        if not obj:
            return None
        obj.name = unique_name

        # Link object to the scene collection
        bpy.context.scene.collection.objects.link(obj)

    # Move object to cursor
    obj.location = textobject.location.copy()
    obj.rotation_euler = textobject.rotation_euler.copy()
    obj.scale.x = scaleM / 5
    obj.scale.y = scaleM / 5

    depsgraph = bpy.context.evaluated_depsgraph_get()
    obj_eval: bpy.types.Object = cast(bpy.types.Object, obj.evaluated_get(depsgraph))
    bbox = [Vector(corner) for corner in obj_eval.bound_box]
    icon_xSize = max(v.x for v in bbox) - min(v.x for v in bbox)

    icon_xSize = icon_xSize * obj.scale.x

    depsgraph = bpy.context.evaluated_depsgraph_get()
    obj_eval = textobject.evaluated_get(depsgraph)
    bbox = [Vector(corner) for corner in obj_eval.bound_box]
    text_xSize = max(v.x for v in bbox) - min(v.x for v in bbox)

    text_xSize = text_xSize / obj.scale.x

    obj.location -= obj.matrix_world.to_3x3() @ Vector((text_xSize / 2 + 0.5, 0, 0))
    textobject.location += textobject.matrix_world.to_3x3() @ Vector(
        (icon_xSize / 2 + 0.5, 0, 0)
    )

    # Make the object active and selected
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    textobject.select_set(True)
    bpy.context.view_layer.objects.active = obj

    return obj


def textIcon(iconString, tobj, MapObject, merge=False, scaleMo=1):
    """The icon *iconString* placed in front of text object *tobj* (None for
    "no"/"" or an unknown icon); *merge* sinks it into *MapObject*."""
    icon = None
    if iconString != "no" and iconString != "":
        icon = appendTextIcon(tobj, iconString, scaleMo)
        # appendTextIcon returns None when the icon isn't in other.blend.
        if merge and icon is not None:
            icon.scale.z = 10
            merge_with_map(MapObject, icon)
            icon.location.z += 0.35
    return icon


# The Shape Extras text codes, in the order they're looked for -- only the
# first one found in a field is filled in (replaceShapeText).
SHAPE_TEXT_CODES = ("{length}", "{elevation}", "{duration}", "{date}", "{speed}", "{scale}", "{name}")


def shape_text_value(code):
    """What *code* stands for, from the scene's trail stats (the last
    generated trail; a backplate on an existing map swaps that map's own in,
    see post_process._map_scene_values)."""
    tp3d = bpy.context.scene.tp3d
    if code == "{length}":
        return f"{tp3d.total_length:.2f}km"
    if code == "{elevation}":
        return f"{tp3d.total_elevation:.2f}m"
    if code == "{duration}":
        return f"{tp3d.sTime_str}"
    if code == "{date}":
        return tp3d.trail_date
    if code == "{speed}":
        return f"{tp3d.average_speed:.2f} km/h"
    if code == "{scale}":
        from .geo import map_scale_ratio  # deferred to avoid circular import at load time

        return map_scale_ratio()
    if code == "{name}":
        return f"{tp3d.modelname}"
    raise KeyError(code)


def replaceShapeText(textfield, textobj):
    for code in SHAPE_TEXT_CODES:
        if code in textfield:
            textfield = textfield.replace(code, shape_text_value(code))
            break
    update_text_object(textobj.name, textfield)
    return textfield


def convert_text_to_mesh(text_obj_name, mesh_obj_name, merge=True):
    # Get the text and mesh objects
    text_obj = bpy.data.objects.get(text_obj_name)
    mesh_obj = bpy.data.objects.get(mesh_obj_name)

    if not text_obj or not mesh_obj:
        print("One or both objects not found")
        return

    # Ensure the text object is selected and active
    bpy.ops.object.select_all(action="DESELECT")
    text_obj.select_set(True)
    bpy.context.view_layer.objects.active = text_obj

    # Convert text to mesh
    bpy.ops.object.convert(target="MESH")

    # Enter edit mode
    bpy.ops.object.mode_set(mode="EDIT")

    # Enable auto-merge vertices
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.002)
    # bpy.context.tool_settings.use_mesh_automerge = True

    # Switch back to object mode to move it
    bpy.ops.object.mode_set(mode="OBJECT")

    recalculateNormals(text_obj)

    # Move the text object up by 1
    text_obj.location.z += 1

    # Move the text object down by 1 (merging overlapping vertices)
    text_obj.location.z -= 1

    # Disable auto-merge vertices
    bpy.context.tool_settings.use_mesh_automerge = False

    if merge == True:
        # Add boolean modifier
        bool_mod = text_obj.modifiers.new(name="Boolean", type="BOOLEAN")
        bool_mod.object = mesh_obj
        bool_mod.operation = "INTERSECT"
        bool_mod.solver = "MANIFOLD"

        # Apply the boolean modifier
        bpy.ops.object.select_all(action="DESELECT")
        text_obj.select_set(True)
        bpy.context.view_layer.objects.active = text_obj
        bpy.ops.object.modifier_apply(modifier=bool_mod.name)

        # Move the text object up by 1
        text_obj.location.z += 0.4


def convert_text_to_mesh_obj(text_obj, merge=False):
    """Object-based equivalent of convert_text_to_mesh — no name lookup.

    The name-based version does `bpy.data.objects.get(name)` and breaks
    when Blender has suffixed the actual object (e.g. 't_name.003' after
    a prior run left a 't_name' in the scene): it converts the stale
    object instead, leaving the caller's freshly-created font un-meshed.
    Passing the object directly sidesteps all of that.
    """
    from .mesh_ops import recalculateNormals  # cycle-safe

    if text_obj is None or text_obj.type != 'FONT':
        return text_obj

    bpy.ops.object.select_all(action='DESELECT')
    text_obj.select_set(True)
    bpy.context.view_layer.objects.active = text_obj
    bpy.ops.object.convert(target='MESH')

    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.remove_doubles()
    bpy.ops.object.mode_set(mode='OBJECT')

    recalculateNormals(text_obj)
    return text_obj


def _apply_plate_bevel(obj, bevel_amount, thickness):
    """Bevel the top and bottom perimeter edges of a plate object."""
    if bevel_amount <= 0:
        return
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bevel_edges = []
    for edge in bm.edges:
        v0_z = edge.verts[0].co.z
        v1_z = edge.verts[1].co.z
        same_top = abs(v0_z) < 0.01 and abs(v1_z) < 0.01
        same_bottom = abs(v0_z + thickness) < 0.01 and abs(v1_z + thickness) < 0.01
        if same_top or same_bottom:
            for face in edge.link_faces:
                face_z_vals = [v.co.z for v in face.verts]
                if min(face_z_vals) < -0.01 and max(face_z_vals) > -0.01:
                    bevel_edges.append(edge)
                    break
    if bevel_edges:
        bmesh.ops.bevel(
            bm,
            geom=bevel_edges,
            offset=bevel_amount,
            segments=1,
            affect="EDGES",
            profile=0.5,
        )
        bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def wrap_mesh_around_circle(
    obj, radius, base_angle_rad, upper, anchor_x=0.0, anchor_y=0.0
):
    """Bend a flat mesh into an arc of the given radius, centered on base_angle_rad.

    Local X (the flat reading direction) becomes angle around the circle;
    local Y (the flat "up" direction) becomes radial offset from `radius`.
    Local Z (extrusion depth) is left untouched.

    The math treats local (anchor_x, anchor_y) as the piece's own visual
    center, i.e. local coordinates ARE the final world-space position
    (obj.location must be (0, 0, 0) — see caller). Callers with an icon
    joined onto the text should pass the anchor measured from the *text
    alone*, before the icon was joined in: the icon's own bounding box
    rarely matches the text's, so folding it into the center-of-mass would
    drag the text off both its target angle and its target radius by
    however lopsided that particular icon happens to be.

    Upper-half placements keep their "up" pointing outward and read
    clockwise (angle decreases as X increases); lower-half placements read
    counter-clockwise with "up" pointing inward. That split is what makes
    text sitting anywhere on the ring come out right-side up and left-to-
    right readable to a viewer looking straight down at the medal, matching
    how text is conventionally arced on a coin/medal.
    """
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for v in bm.verts:
        x, y, z = v.co.x - anchor_x, v.co.y - anchor_y, v.co.z
        if upper:
            theta = base_angle_rad - x / radius
            r = radius + y
        else:
            theta = base_angle_rad + x / radius
            r = radius - y
        v.co.x = r * math.cos(theta)
        v.co.y = r * math.sin(theta)
        v.co.z = z
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def _fit_jigsaw_mark(obj, rects, cx, cy, size):
    """Largest scale for a text block whose padded per-line boxes all sit
    entirely on obj's flat bottom face.

    rects: one (offset_x, offset_y, half_w, half_h) per text line, in
    unscaled text units relative to the block's center.

    Probes the bottom by ray-casting straight up from below: a point counts
    as usable only when the first hit is the flat bottom itself, so a gap
    left by a neighbor's tab (no hit) and a beveled edge (hit higher up)
    both reject it. Each box is tested along its border (plus its center)
    -- the tabs/blanks intrude from the piece's outline, so a border that
    fits means the whole box does. Candidate centers are tried around the
    cell center (nearest first) so the mark can dodge a tab that pushes in
    from one side, while still preferring the center when it's as good.

    Returns (scale, center_x, center_y), or None if nothing fits.
    """
    from mathutils.bvhtree import BVHTree  # type: ignore

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.transform(obj.matrix_world)
    if not bm.verts:
        bm.free()
        return None
    bottom_z = min(v.co.z for v in bm.verts)
    tree = BVHTree.FromBMesh(bm)
    bm.free()

    up = Vector((0, 0, 1))
    ray_z = bottom_z - 1.0
    tol = 0.05
    pad = size * 0.03
    samples = 24

    def on_flat_bottom(x, y):
        hit, _normal, _index, _dist = tree.ray_cast(Vector((x, y, ray_z)), up)
        return hit is not None and hit.z <= bottom_z + tol

    def box_fits(bx, by, rx, ry):
        if not on_flat_bottom(bx, by):
            return False
        for k in range(samples + 1):
            t = -1 + 2 * k / samples
            if not (on_flat_bottom(bx + t * rx, by - ry)
                    and on_flat_bottom(bx + t * rx, by + ry)
                    and on_flat_bottom(bx - rx, by + t * ry)
                    and on_flat_bottom(bx + rx, by + t * ry)):
                return False
        return True

    def fits(px, py, s):
        return all(
            box_fits(px + ox * s, py + oy * s, hw * s + pad, hh * s + pad)
            for ox, oy, hw, hh in rects
        )

    step = size * 0.04
    offsets = sorted(
        ((i * step, j * step) for i in range(-4, 5) for j in range(-4, 5)),
        key=lambda o: o[0] ** 2 + o[1] ** 2,
    )
    block_half = max(max(abs(ox) + hw, abs(oy) + hh) for ox, oy, hw, hh in rects)
    s_max = (size / 2) / max(block_half, 1e-6)

    best_s, best_x, best_y = 0.0, cx, cy
    for ox, oy in offsets:
        px, py = cx + ox, cy + oy
        # Only move off-center for a clearly bigger mark (>= 5% larger).
        lo = best_s * 1.05
        if lo >= s_max or (lo > 0 and not fits(px, py, lo)):
            continue
        hi = s_max
        for _ in range(12):
            mid = (lo + hi) / 2
            if fits(px, py, mid):
                lo = mid
            else:
                hi = mid
        if lo > best_s:
            best_s, best_x, best_y = lo, px, py

    if best_s <= 0:
        return None
    return best_s, best_x, best_y


# A one-line bottom mark is at most this share of the object's size wide,
# so a long name stays on the underside instead of running past its edge.
BOTTOM_MARK_MAX_WIDTH = 0.8


def BottomText(obj, text=None):
    """The mirrored name mark for *obj*'s underside: *text* (e.g. the
    Post-processing page's file name), else the object's own name."""

    from . import transform_MapObject  # deferred to avoid circular import at load time

    # Drop Blender's duplicate-name suffix (".001", ".002", ...) so a piece
    # renamed "A1.001" on collision is still marked "A1".
    name = re.sub(r"\.\d{3,}$", "", obj.name)
    if "objSize" not in obj:
        return

    # "objSize" is only reliable as a MAP-object validity gate here, not as
    # this object's own real size: normal generation always re-stamps it with
    # the sidebar's global Object Size (see dovetail_cutout's own obj_size
    # override for the multitile picker, which hits the exact same staleness),
    # so a puzzle/multitile piece's "objSize" describes the whole map/puzzle
    # setting, not that piece's own much smaller footprint. Deriving size from
    # the object's own world-space bounding box is correct regardless of which
    # generation flow produced it.
    world_bbox = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [v.x for v in world_bbox]
    ys = [v.y for v in world_bbox]
    size = max(max(xs) - min(xs), max(ys) - min(ys))

    # Jigsaw puzzle pieces (cut_into_puzzle_pieces, tagged "PuzzleShape" ==
    # "JIGSAW") get a two-line mark ("AA" over "17") sized to the largest
    # clean area of their own bottom face (see _fit_jigsaw_mark) -- their
    # tabs/blanks cut into the cell unpredictably, so no fixed fraction of
    # the piece size fits every piece. Everything else (regular maps,
    # multitile tiles, sliding-puzzle pieces) keeps a fixed one-line size.
    is_jigsaw = obj.get("PuzzleShape") == "JIGSAW"
    if is_jigsaw:
        label_match = re.match(r"^([A-Za-z]+)(\d+)$", name)
        mark_text = f"{label_match.group(1)}\n{label_match.group(2)}" if label_match else name
        text_size = 1.0
    else:
        mark_text = " ".join(str(text).split()) if text and str(text).strip() else name
        text_size = size / 10

    # Always Arial Black, regardless of the user's selected font (not available on Linux -> scene font)
    if platform.system() == "Windows":
        markFont = "C:/WINDOWS/FONTS/ariblk.ttf"
    elif platform.system() == "Darwin":
        markFont = "/System/Library/Fonts/Supplemental/Arial Black.ttf"
    else:
        markFont = None

    tName = create_text("t_name", "Name", (0, 0, 1.1), text_size, font_path=markFont)


    # obj.location -- for puzzle/sliding-puzzle pieces this is each piece's
    # own regularly-spaced RASTER cell center (cut_into_puzzle_pieces /
    # cut_into_sliding_puzzle_pieces re-home the origin there via
    # set_origin_to_3d_cursor), not that piece's own bounding-box center --
    # a jigsaw piece's actual shape is skewed off-center by its own tabs/
    # blanks bulging asymmetrically into its neighbors, so the bbox center
    # would place the mark off to one side instead of centered on the cell.
    cx = obj.location.x
    cy = obj.location.y

    transform_MapObject(tName, cx, cy)

    tName.location.z = obj.location.z + 0.1
    tName.data.extrude = 0.1

    tName.scale.x *= -1


    update_text_object("t_name", mark_text)
    if is_jigsaw:
        # Labels are caps + digits (no descenders), so the default line
        # spacing leaves a gap the fit would have to work around for nothing.
        tName.data.space_line = 0.65

    convert_text_to_mesh("t_name", obj.name, False)

    if not is_jigsaw and tName.data.vertices:
        # Shrink a long one to fit (the text is centred on its origin).
        vxs = [v.co.x for v in tName.data.vertices]
        width = (max(vxs) - min(vxs)) * abs(tName.scale.x)
        limit = size * BOTTOM_MARK_MAX_WIDTH
        if width > limit > 0:
            tName.scale.x *= limit / width
            tName.scale.y *= limit / width

    if is_jigsaw:
        verts = [(v.co.x, v.co.y) for v in tName.data.vertices]
        vxs = [x for x, _y in verts]
        vys = [y for _x, y in verts]
        local_cx = (max(vxs) + min(vxs)) / 2
        local_cy = (max(vys) + min(vys)) / 2

        # One box per text line, relative to the block's own center, so a
        # narrow line isn't held to a wider line's width. Lines are split at
        # the widest Y band no edge crosses -- vertex heights alone aren't
        # enough, a straight stem (e.g. "1") has none along its length.
        line_groups = [verts]
        if "\n" in mark_text:
            spans = sorted(
                (min(verts[a][1], verts[b][1]), max(verts[a][1], verts[b][1]))
                for a, b in (e.vertices for e in tName.data.edges)
            )
            best_gap, split_y = 0.0, None
            reach = spans[0][1] if spans else 0.0
            for lo_y, hi_y in spans[1:]:
                if lo_y - reach > best_gap:
                    best_gap, split_y = lo_y - reach, (lo_y + reach) / 2
                reach = max(reach, hi_y)
            if split_y is not None:
                line_groups = [[p for p in verts if p[1] > split_y],
                               [p for p in verts if p[1] <= split_y]]
        rects = []
        for group in line_groups:
            gxs = [x for x, _y in group]
            gys = [y for _x, y in group]
            rects.append((
                -((max(gxs) + min(gxs)) / 2 - local_cx),  # X mirrored in world
                (max(gys) + min(gys)) / 2 - local_cy,
                (max(gxs) - min(gxs)) / 2,
                (max(gys) - min(gys)) / 2,
            ))

        fit = _fit_jigsaw_mark(obj, rects, cx, cy, size)
        if fit is None:
            # No clean spot found (degenerate piece) -- fall back to a fixed
            # size at the cell center.
            fit = (size / 8, cx, cy)
        s, px, py = fit
        # Scale is (-s, s, 1) -- X stays mirrored, so a local X offset lands
        # at -s * local_cx in world space; shift the location to put the
        # text's own bbox center exactly on (px, py).
        tName.scale = (-s, s, 1)
        tName.location.x = px + s * local_cx
        tName.location.y = py - s * local_cy

    tName.name = name + "_Mark"

    bpy.ops.object.select_all(action='DESELECT')

    tName.select_set(True)

    bpy.context.view_layer.objects.active = tName

    mat = bpy.data.materials.get("TRAIL")
    tName.data.materials.clear()
    tName.data.materials.append(mat)

    # Bake the mirrored X scale into the mesh; a negative scale flips normals.
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    recalculateNormals(tName)

    return tName
