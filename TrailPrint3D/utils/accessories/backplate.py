#  Copyright (C) 2026  EmGi
"""Backplate -- a standalone Shape Extras "Solid Plate" (no map): the plate
with its map inset pocket, optional text (Outer Edge / Front Face / Curved
layouts) and optional dovetail recesses in its back face.

Built through the same code the map generation's Shape Extras use
(plate.create_generic_plate, text_layouts.apply_text_layout,
terrain.plateInsert), around a stand-in "map" that only carries the map
outline (map_polygon_wkt) -- so a backplate is exactly the plate a map of
that shape/size would get. Those builders read their settings from the
scene (tp3d), so each build swaps the page's values in for its duration
(_scene_overrides) and puts the user's own back afterwards.

Shared by the Backplate Generator's live 3D preview (write_preview_glb) and
its final "Send to Blender" result. Lies flat with its front face up at
z = plateThickness, display "up" = +Y.
"""
import math
import os
from contextlib import contextmanager

import bpy  # type: ignore
from bpy.app.translations import pgettext_rpt as _rpt

from ... import temp
from ..text_objects import MDI_PREFIX, mdi_codepoint
from ..primitives import (
    circle_polygon,
    hexagon_polygon,
    octagon_polygon,
    rectangle_polygon,
)
from ..plate_settings import border_mm
from ..shape_capabilities import valid_layouts
from . import medal_holder

SHAPES = ('HEXAGON', 'OCTAGON', 'CIRCLE', 'SQUARE')
# Text layouts a backplate can take -- ON_MAP needs a real map surface.
LAYOUTS = ('NONE', 'OUTER_EDGE', 'FRONT_FACE', 'CURVED')
HANDLE_STYLES = ('NONE', 'ROUND', 'FLAT')

DEFAULTS = {
    'shape': 'HEXAGON',
    'objSize': 100,
    'plateThickness': 5.0,
    'plateBorder': 10.0,
    'plateInsertValue': 2.0,
    'plateBevel': 0.0,
    'tolerance': 0.2,
    'textLayout': 'OUTER_EDGE',
    'textSize': 5,
    'textSizeTitle': 0,
    'textPlacement': False,
    'handleStyle': 'NONE',
    # Ribbon Slots: the Medal Holder's ribbon slot (Cutout size x Slot
    # height, see medal_holder._slots) cut through the border's top and
    # bottom -- hexagon and octagon only (RIBBON_SLOT_SHAPES).
    'ribbonSlots': False,
    'cutoutWidth': medal_holder.DEFAULTS['cutoutWidth'],
    'slotHeight': medal_holder.DEFAULTS['slotHeight'],
}

RIBBON_SLOT_SHAPES = ('HEXAGON', 'OCTAGON')
# Material kept between a ribbon slot and the plate's edge / the map pocket (mm).
_RIBBON_SLOT_WALL = 1.0
_RIBBON_SLOT_MIN = 0.4

# Every text field the layouts know (text_layouts._FIELD_TO_PROP values), with
# its icon prop and the icons that prop accepts (props.py's _TEXT_ICON_ITEMS --
# every field accepts every icon).
_ICONS = ('cycling', 'hiking', 'running', 'swimming', 'skiing', 'snowboarding', 'kajak',
          'distance', 'elevation', 'time', 'speed', 'date', 'no')
TEXT_FIELDS = {
    'titlefield': ('titleIcon', _ICONS),
    'textfield1': ('iconText1', _ICONS),
    'textfield2': ('iconText2', _ICONS),
    'textfield3': ('iconText3', _ICONS),
    'textfield4': ('iconText4', _ICONS),
    'textfield5': ('iconText5', _ICONS),
    'textfield6': ('iconText6', _ICONS),
    'textfield7': ('iconText7', _ICONS),
}
_TEXT_MAX_CHARS = 60

# On a generated plate: the sanitize_params() it was built from (JSON), so
# the Backplate Generator can open it again for editing (edit_target).
PARAMS_PROP = "tp3d_backplate_params"

_PREVIEW_PLATE_RGBA = (0.05, 0.05, 0.055, 1.0)
_PREVIEW_TEXT_RGBA = (0.9, 0.9, 0.9, 1.0)


def sanitize_params(raw: dict | None, scene_font: str = '') -> dict:
    """Clamp page-supplied values into buildable ranges (the page is a
    browser form -- never trust it to have done so). *scene_font* (the
    scene's own textFont) is accepted as a font besides the listed ones."""
    raw = dict(raw or {})
    p = dict(DEFAULTS)

    def _num(key, lo, hi, integer=False):
        try:
            val = float(raw.get(key, p[key]))
        except (TypeError, ValueError):
            val = p[key]
        if not math.isfinite(val):
            val = p[key]
        val = max(lo, min(hi, val))
        p[key] = int(round(val)) if integer else val

    shape = str(raw.get('shape', p['shape'])).upper()
    p['shape'] = shape if shape in SHAPES else DEFAULTS['shape']
    _num('objSize', 10, 1000, integer=True)
    _num('plateThickness', 0.6, 50.0)
    # Settings saved before plateBorder: a percentage of the map's size.
    if 'plateBorder' not in raw and 'outerBorderSize' in raw:
        try:
            raw['plateBorder'] = border_mm(raw['outerBorderSize'], p['objSize'])
        except (TypeError, ValueError, OverflowError):
            pass
    _num('plateBorder', 0.5, 500.0)
    # Leaves at least 0.4 mm of floor under the map.
    _num('plateInsertValue', 0.0, max(0.0, p['plateThickness'] - 0.4))
    _num('plateBevel', 0.0, min(50.0, p['plateThickness'] / 2))
    _num('tolerance', 0.0, 2.0)
    _num('textSize', 1, 100, integer=True)
    _num('textSizeTitle', 0, 100, integer=True)
    p['textPlacement'] = raw.get('textPlacement') is True

    layout = str(raw.get('textLayout', p['textLayout'])).upper()
    allowed = [lay for lay in valid_layouts(p['shape'], 'SOLID_PLATE') if lay in LAYOUTS]
    p['textLayout'] = layout if layout in allowed else 'NONE'

    from .. import font_list
    font = str(raw.get('textFont') or '')
    if font and font != scene_font and font not in {f['path'] for f in font_list.list_fonts()}:
        font = ''
    # A font file that's gone (e.g. the scene's, picked on another machine)
    # would make text_objects.create_text fail -- use the default instead.
    if font and not os.path.isfile(bpy.path.abspath(font)):
        font = ''
    p['textFont'] = font

    texts = raw.get('texts') if isinstance(raw.get('texts'), dict) else {}
    p['texts'] = {prop: _sanitize_text(prop, texts.get(prop)) for prop in TEXT_FIELDS}

    n_spots = len(medal_holder._dovetail_angles(_dovetail_shape(p)))
    p['sideShifts'] = _sanitize_shifts(p, raw.get('sideShifts'), n_spots)
    dovetails = raw.get('dovetails')
    p['dovetails'] = sorted({
        int(i) for i in (dovetails if isinstance(dovetails, list) else [])
        if isinstance(i, (int, float)) and 0 <= int(i) < n_spots
    })

    handle = str(raw.get('handleStyle') or 'NONE').upper()
    p['handleStyle'] = handle if handle in HANDLE_STYLES and temp.PREMIUMVERSION else 'NONE'

    # Premium, like the medal handle.
    p['ribbonSlots'] = (raw.get('ribbonSlots') is True and p['shape'] in RIBBON_SLOT_SHAPES
                        and bool(temp.PREMIUMVERSION))
    _num('cutoutWidth', 1.0, 1000.0)
    _num('slotHeight', _RIBBON_SLOT_MIN, 20.0)
    return p


def shift_range(p):
    """(lowest, highest) shift of one side, mm: inward no further than
    leaves the map's pocket a 0.4 mm wall, outward up to another border."""
    border = p['plateBorder']
    return -max(0.0, border - p['tolerance'] - 0.4), max(border, 1.0) * 4


def _sanitize_shifts(p, raw, n_sides):
    """One shift per side (whole mm, + outward, - inward; dovetail edge
    order), or [] for a circle or when every side stays put."""
    if p['shape'] == 'CIRCLE' or not isinstance(raw, list):
        return []
    lo, hi = shift_range(p)
    lo, hi = math.ceil(lo), math.floor(hi)
    shifts = []
    for i in range(n_sides):
        try:
            v = float(raw[i]) if i < len(raw) else 0.0
        except (TypeError, ValueError):
            v = 0.0
        shifts.append(float(max(lo, min(hi, round(v)))) if math.isfinite(v) else 0.0)
    return shifts if any(shifts) else []


def _sanitize_text(prop, raw):
    """{'text', 'icon'} or None (no text in that field)."""
    if not isinstance(raw, dict):
        return None
    text = ' '.join(str(raw.get('text') or '').split())[:_TEXT_MAX_CHARS]
    if not text:
        return None
    icon = str(raw.get('icon') or 'no')
    # "mdi:<name>": a Material Design Icon (the page's icon picker).
    is_mdi = icon.startswith(MDI_PREFIX) and mdi_codepoint(icon[len(MDI_PREFIX):]) is not None
    if not (is_mdi or icon in TEXT_FIELDS[prop][1]):
        icon = 'no'
    return {'text': text, 'icon': icon}


# ── Outlines ───────────────────────────────────────────────────────────────


def map_outline(p):
    """The map's outline -- same construction the map generator uses for
    each shape (operators.py's map generator, utils/osm/prefetch.py)."""
    half = p['objSize'] / 2
    if p['shape'] == 'CIRCLE':
        return circle_polygon(half, 64)
    if p['shape'] == 'HEXAGON':
        return hexagon_polygon(half)
    if p['shape'] == 'OCTAGON':
        return octagon_polygon(half)
    return rectangle_polygon(p['objSize'], p['objSize'])


def plate_outline(p):
    """The plate's outline, grown from the map's exactly like
    create_generic_plate does."""
    from ..plate import _expand_outline
    return _expand_outline(map_outline(p), p['plateBorder'], shape=p['shape'])


def shifted_outline(p):
    """plate_outline with every side moved along its outward normal by its
    'sideShifts' (mm) -- the neighbouring corners follow, so the sides stay
    straight. The plain plate_outline when nothing is shifted."""
    from shapely.geometry import Polygon

    outline = plate_outline(p)
    shifts = p.get('sideShifts') or []
    if not shifts:
        return outline
    angles = medal_holder._dovetail_angles(_dovetail_shape(p))
    coords = list(outline.exterior.coords)[:-1]
    if outline.exterior.is_ccw is False:
        coords.reverse()
    minx, miny, maxx, maxy = outline.bounds
    far = 4 * (max(maxx - minx, maxy - miny) + max(abs(s) for s in shifts) + 10)
    result = Polygon([(-far, -far), (far, -far), (far, far), (-far, far)])
    for k, (x0, y0) in enumerate(coords):
        x1, y1 = coords[(k + 1) % len(coords)]
        length = math.hypot(x1 - x0, y1 - y0)
        if length < 1e-9:
            continue
        nx, ny = (y1 - y0) / length, -(x1 - x0) / length  # outward (counter-clockwise ring)
        shift = 0.0
        normal = math.atan2(ny, nx)
        for i, a in enumerate(angles):
            if i < len(shifts) and abs(math.remainder(normal - a, math.tau)) < math.radians(1):
                shift = shifts[i]
                break
        # This side's half plane, its edge moved by *shift*.
        ox, oy = x0 + nx * shift, y0 + ny * shift
        dx, dy = (x1 - x0) / length, (y1 - y0) / length
        result = result.intersection(Polygon([
            (ox - dx * far, oy - dy * far), (ox + dx * far, oy + dy * far),
            (ox + dx * far - nx * far, oy + dy * far - ny * far),
            (ox - dx * far - nx * far, oy - dy * far - ny * far),
        ]))
    return result


def side_spots(p):
    """[{'index', 'x', 'y', 'angle', 'shift'}] -- the middle of every side
    (on the shifted plate), for the page's Shift Sides markers. [] for a
    circle."""
    if p['shape'] == 'CIRCLE':
        return []
    shifts = p.get('sideShifts') or []
    _inner, outer = _ring_radii(p)
    spots = []
    for i, a in enumerate(medal_holder._dovetail_angles(_dovetail_shape(p))):
        shift = shifts[i] if i < len(shifts) else 0.0
        spots.append({'index': i, 'x': math.cos(a) * (outer + shift), 'y': math.sin(a) * (outer + shift),
                      'angle': a, 'shift': shift})
    return spots


def _ring_radii(p):
    """(map, plate) inradius -- what text_layouts._ring_radii measures from
    the built objects, here from the outlines directly."""
    from ..plate import measured_inradius
    return (measured_inradius(map_outline(p), p['shape']),
            measured_inradius(plate_outline(p), p['shape']))


# ── Text ───────────────────────────────────────────────────────────────────
_FIELD_LABELS = {
    'titlefield': 'Title', 'textfield1': 'Text 1', 'textfield2': 'Text 2', 'textfield3': 'Text 3',
    'textfield4': 'Text 4', 'textfield5': 'Text 5', 'textfield6': 'Text 6', 'textfield7': 'Text 7',
}


def text_spots(p):
    """Where every text field of the current layout sits, for the page's
    clickable markers: [{'field', 'label', 'x', 'y', 'z', 'angle', 'face'}].
    face 'top' = flat on the front ring (Outer Edge, Curved), 'side' = on
    the side wall (Front Face). Same angles/radii as text_layouts places
    the text itself (text_angle_preset is always 0 here) -- on the
    unshifted plate, so a field whose spot a shifted side moved off the
    plate (or, for Front Face, away from its wall) is left out."""
    from shapely.geometry import Point

    from .. import text_layouts as tl

    layout = p['textLayout']
    table = {
        'OUTER_EDGE': tl.OUTER_EDGE_FIELDS,
        'FRONT_FACE': tl.FRONT_FACE_FIELDS,
        'CURVED': tl.CURVED_RING_FIELDS,
    }.get(layout, {})
    rows = table.get(p['shape'], [])
    if not rows:
        return []
    inner, outer = _ring_radii(p)
    t = p['plateThickness']
    shifted = shifted_outline(p) if p.get('sideShifts') else None
    spots = []
    for row in rows:
        field = tl._FIELD_TO_PROP[row[0]]
        a = math.radians(row[1])
        if layout == 'FRONT_FACE':
            r, z, face = tl._polygon_radius_at_angle(outer, p['shape'], a), t / 2, 'side'
        elif layout == 'CURVED':
            r, z, face = (inner + outer) / 2, t, 'top'
        else:
            r, z, face = tl._polygon_radius_at_angle((inner + outer) / 2, p['shape'], a), t, 'top'
        if shifted is not None:
            point = Point(math.cos(a) * r, math.sin(a) * r)
            if face == 'side' and shifted.exterior.distance(point) > 0.05:
                continue
            if face == 'top' and not shifted.contains(point.buffer((outer - inner) * 0.3)):
                continue
        spots.append({'field': field, 'label': _FIELD_LABELS[field],
                      'x': math.cos(a) * r, 'y': math.sin(a) * r, 'z': z, 'angle': a, 'face': face,
                      # The top/bottom spot while Ribbon Slots takes it.
                      'locked': bool(p.get('ribbonSlots')) and int(round(row[1])) % 360 in (90, 270)})
    return spots


def text_room(p):
    """How tall text can get (mm): the border ring's width for the flat
    layouts, the plate's height for Front Face."""
    if p['textLayout'] == 'FRONT_FACE':
        return p['plateThickness']
    inner, outer = _ring_radii(p)
    return max(0.0, outer - inner)


# ── Ribbon slots ───────────────────────────────────────────────────────────
# The Medal Holder's ribbon slot, cut through the plate in the middle of
# the border above and below the map. Shrunk (never grown) to keep
# _RIBBON_SLOT_WALL of material to the plate's edge and to the map pocket.


def _stadium(half_seg, height, y):
    from shapely.geometry import LineString, Point

    if half_seg > 0:
        return LineString([(-half_seg, y), (half_seg, y)]).buffer(height / 2, quad_segs=12)
    return Point(0, y).buffer(height / 2, quad_segs=12)


def ribbon_slots(p):
    """[{'y', 'width', 'height', 'shrunk'}] for the top and bottom slot, or
    [] when Ribbon Slots is off or the border leaves no room. 'width'/'height'
    are what's actually cut; 'shrunk' says they're below the asked size."""
    if not p.get('ribbonSlots') or p['shape'] not in RIBBON_SLOT_SHAPES:
        return []
    pocket = map_outline(p).buffer(p['tolerance'], join_style=2)
    keep_out = None
    # Dovetail recesses in the back face on these edges stay whole.
    if p.get('dovetails'):
        keep_out = medal_holder._dovetail_footprint(_dovetail_params(p))
    return fit_ribbon_slots(shifted_outline(p), pocket, p['cutoutWidth'], p['slotHeight'], keep_out)


def fit_ribbon_slots(outline, pocket, cutout_width, slot_height, keep_out=None):
    """The top and bottom ribbon slot ([{'y', 'width', 'height', 'shrunk'}],
    centred on x = 0) in the border between the plate's *outline* and the
    map *pocket* (Shapely polygons, the map's centre at 0, 0, its top +Y),
    each shrunk to keep _RIBBON_SLOT_WALL of material to both and to
    *keep_out*. Shared with the Post-processing page's Backplate tool
    (plate.cut_ribbon_slots)."""
    from shapely.geometry import LineString

    wall = _RIBBON_SLOT_WALL
    room = outline.buffer(-wall, join_style=2).difference(pocket.buffer(wall, join_style=2))
    if keep_out is not None:
        room = room.difference(keep_out.buffer(wall))
    minx, miny, maxx, maxy = outline.bounds
    slots = []
    for sign in (1, -1):
        # The border's extent straight up (down) from the center: the
        # piece of that line nearest the map, if it's broken up.
        probe = LineString([(0, 0), (0, sign * 4 * max(maxy, -miny, 1.0))])
        band = probe.intersection(room)
        pieces = [g for g in getattr(band, 'geoms', [band]) if g.geom_type == 'LineString' and not g.is_empty]
        if not pieces:
            continue
        piece = min(pieces, key=lambda g: min(abs(c[1]) for c in g.coords))
        ys = [c[1] for c in piece.coords]
        lo, hi = min(ys), max(ys)
        height = min(slot_height, hi - lo)
        if height < _RIBBON_SLOT_MIN:
            continue
        y = (lo + hi) / 2
        # A slot filling the band exactly touches its edges: tested against
        # a hair larger room, so rounding can't reject it.
        fits = room.buffer(1e-4).contains
        # Longest straight part (up to the asked one) that still fits.
        want = max(0.0, (cutout_width - height) / 2)
        if not fits(_stadium(0.0, height, y)):
            continue
        lo_seg, hi_seg = 0.0, want
        if not fits(_stadium(want, height, y)):
            for _ in range(30):
                mid = (lo_seg + hi_seg) / 2
                if fits(_stadium(mid, height, y)):
                    lo_seg = mid
                else:
                    hi_seg = mid
            want = lo_seg
        width = 2 * want + height
        slots.append({'y': y, 'width': width, 'height': height,
                      'shrunk': width < cutout_width - 0.05 or height < slot_height - 0.05})
    return slots


def ribbon_slot_geometry(slots):
    """ribbon_slots / fit_ribbon_slots' slots as one Shapely geometry."""
    from shapely.ops import unary_union

    return unary_union([_stadium((s['width'] - s['height']) / 2, s['height'], s['y']) for s in slots])


def _cut_ribbon_slots(p, plate):
    """Cut ribbon_slots(p) through the whole plate (it lies at z 0..t)."""
    slots = ribbon_slots(p)
    if not slots:
        return
    geom = ribbon_slot_geometry(slots)
    t = p['plateThickness']
    collection = plate.users_collection[0] if plate.users_collection else bpy.context.collection
    # Past both faces so the boolean never meets coplanar faces.
    medal_holder._subtract(plate, geom, -1.0, t + 1.0, collection, "RibbonSlots")


# ── Dovetails ──────────────────────────────────────────────────────────────
# Same recesses as the Medal Holder's (medal_holder._dovetail_cutter_geometry,
# itself matching operators.dovetail_cutout), on the plate's edges.


def _dovetail_shape(p):
    return 'ROUND' if p['shape'] == 'CIRCLE' else p['shape']


def _dovetail_params(p):
    """medal_holder's own params for a plate the size of this backplate:
    its 'objSize' is chosen so medal_holder._inradius lands on the plate's
    real edge."""
    _inner, outer = _ring_radii(p)
    size = 2 * outer / 0.866 if p['shape'] == 'HEXAGON' else 2 * outer
    return {'shape': _dovetail_shape(p), 'objSize': size,
            'thickness': p['plateThickness'], 'dovetails': p['dovetails'],
            # A dovetail moves with its shifted side.
            'shifts': p.get('sideShifts') or []}


def _cut_dovetails(p, plate):
    dp = _dovetail_params(p)
    if not dp['dovetails'] or medal_holder.dovetail_height(dp) <= 0:
        return
    verts, faces = medal_holder._dovetail_cutter_geometry(dp)
    mesh = bpy.data.meshes.new(f"{plate.name}_Dovetails")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    cutter = bpy.data.objects.new(mesh.name, mesh)
    bpy.context.collection.objects.link(cutter)
    medal_holder._subtract_object(plate, cutter, "DovetailCutout")


# ── Building ───────────────────────────────────────────────────────────────


@contextmanager
def _scene_overrides(p, keep_selection):
    """The scene settings the Shape Extras builders read, swapped for *p*'s
    (and the map centered at the origin with the 3D cursor on it) for the
    duration, then restored. *keep_selection* also restores the user's
    selection/active object -- the builders select things as they go."""
    tp3d = bpy.context.scene.tp3d
    values = {
        'objSize': p['objSize'],
        'tolerance': p['tolerance'],
        'plateInsertValue': p['plateInsertValue'],
        'textFont': p['textFont'],
        'textSize': p['textSize'],
        'textSizeTitle': p['textSizeTitle'],
        'shapeRotation': 0,
        'text_angle_preset': 0,
        'o_centerx': 0.0,
        'o_centery': 0.0,
        'xTerrainOffset': 0.0,
        'yTerrainOffset': 0.0,
    }
    if temp.PREMIUMVERSION:
        values['handleStyle'] = p['handleStyle']
    for prop, (icon_prop, _icons) in TEXT_FIELDS.items():
        spec = p['texts'][prop]
        icon = spec['icon'] if spec else 'no'
        values[prop] = spec['text'] if spec else ''
        if icon.startswith(MDI_PREFIX):
            values[icon_prop] = 'mdi'
            values[icon_prop + 'Mdi'] = icon[len(MDI_PREFIX):]
        else:
            values[icon_prop] = icon
            values[icon_prop + 'Mdi'] = ''

    scene = bpy.context.scene
    view_layer = bpy.context.view_layer
    saved = {k: getattr(tp3d, k) for k in values}
    saved_cursor = scene.cursor.location.copy()
    saved_selection = [o for o in view_layer.objects if o.select_get()] if keep_selection else []
    saved_active = view_layer.objects.active
    try:
        if bpy.context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for k, v in values.items():
            setattr(tp3d, k, v)
        scene.cursor.location = (0.0, 0.0, 0.0)
        yield
    finally:
        for k, v in saved.items():
            try:
                setattr(tp3d, k, v)
            except (TypeError, ValueError) as exc:
                print(f"[TrailPrint3D] backplate: could not restore {k}: {exc!r}")
        scene.cursor.location = saved_cursor
        if keep_selection:
            # Objects removed during the build can linger as None entries
            # until the view layer updates -- skipped, never allowed to
            # replace an exception the build itself raised.
            for o in list(view_layer.objects):
                if o is not None:
                    o.select_set(False)
            for o in saved_selection:
                try:
                    o.select_set(True)
                except (ReferenceError, RuntimeError):
                    pass
            try:
                view_layer.objects.active = saved_active
            except (ReferenceError, RuntimeError):
                pass


def build_objects(p, name='Backplate', keep_selection=False):
    """Create the plate (and its text, if any) in the active collection.
    Returns (plate, text_obj or None)."""
    from ..plate import create_generic_plate
    from ..terrain import plateInsert
    from ..text_layouts import apply_text_layout

    t = p['plateThickness']
    existing = {o.as_pointer() for o in bpy.data.objects}
    with _scene_overrides(p, keep_selection):
        # Stand-in map: only its outline is ever read (map_polygon_wkt).
        map_stub = bpy.data.objects.new(f"{name}_MapOutline", None)
        map_stub["map_polygon_wkt"] = map_outline(p).wkt
        plate = text = None
        try:
            plate = create_generic_plate(
                map_stub, 'SOLID_PLATE', shape=p['shape'],
                outer_border=p['plateBorder'], thickness=t,
                bevel=p['plateBevel'], name=name,
                outline=shifted_outline(p) if p.get('sideShifts') else None,
            )
            if plate is None:
                raise ValueError(_rpt("Could not build the plate"))
            # Sit it on the ground: local [-t, 0] -> world [0, t].
            plate.location.z += t

            # Only the fields whose spot is still on the (shifted) plate,
            # and not taken by a ribbon slot.
            room = {s['field'] for s in text_spots(p) if not s['locked']}
            fields = {prop for prop, spec in p['texts'].items() if spec and prop in room}
            if p['textLayout'] != 'NONE' and fields:
                inset = p['textPlacement']
                text = apply_text_layout(
                    map_stub, plate, p['textLayout'], p['shape'], inset=inset,
                    inset_depth=p['plateInsertValue'] or 0.8, only_fields=fields,
                )
                # Same lift elements._rg_create_text_and_overlays gives them.
                if text is not None and not inset and p['textLayout'] in {'OUTER_EDGE', 'CURVED'}:
                    text.location.z += t + 0.002

            plateInsert(plate, map_stub)
            _cut_dovetails(p, plate)
            _cut_ribbon_slots(p, plate)
            # The z lifts above only reach matrix_world (read by write_glb)
            # on the next update -- plateInsert skips its own at depth 0.
            bpy.context.view_layer.update()
        except Exception:
            # Everything the build created so far -- the plate, but also
            # half-finished text/icon objects from inside the layout code.
            for obj in [o for o in bpy.data.objects if o.as_pointer() not in existing]:
                if obj is not map_stub:
                    remove_object(obj)
            raise
        finally:
            bpy.data.objects.remove(map_stub, do_unlink=True)

    plate.name = plate.data.name = name
    if text is not None:
        text.name = text.data.name = f"{name}_Text"
    return plate, text


def remove_object(obj):
    try:
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
    except ReferenceError:
        return
    # Meshes, or the text curves of a build that failed mid-way.
    if isinstance(data, bpy.types.Mesh) and data.users == 0:
        bpy.data.meshes.remove(data)
    elif isinstance(data, bpy.types.Curve) and data.users == 0:
        bpy.data.curves.remove(data)


def preview_info(p):
    """What the page needs alongside each preview GLB: where its clickable
    dovetail/text markers go -- computed here so the page never duplicates
    the placement rules."""
    dp = _dovetail_params(p)
    return {
        'dovetailSpots': medal_holder.dovetail_spots(dp),
        'dovetailSize': medal_holder.dovetail_size(dp['objSize']),
        'dovetailsPossible': medal_holder.dovetail_height(dp) > 0,
        'dovetails': p['dovetails'],
        'textSpots': text_spots(p),
        'textRoom': text_room(p),
        'plateSize': _plate_width(p),
        'sideSpots': side_spots(p),
        'sideShifts': p.get('sideShifts') or [],
        'shiftRange': list(shift_range(p)),
        # The page's "Half in" preset: halfway to a neighbour as close as
        # this plate's border (like tiled backplates meet).
        'borderWidth': p['plateBorder'],
        # Ribbon Slots as cut (sizes the border could fit), and the text
        # fields they take (the page locks those).
        'ribbonSlots': ribbon_slots(p),
        'ribbonSlotFields': sorted({s['field'] for s in text_spots(p) if s['locked']}),
    }


def _plate_width(p):
    minx, _miny, maxx, _maxy = shifted_outline(p).bounds
    return maxx - minx


def write_preview_glb(p, path):
    """Build the model, dump it to *path* as GLB, then remove it again --
    the scene (settings, selection) is left exactly as it was."""
    plate, text = build_objects(p, name="TP3D_BackplatePreview", keep_selection=True)
    try:
        parts = [(plate, _PREVIEW_PLATE_RGBA, {'part': 'plate'})]
        if text is not None:
            parts.append((text, _PREVIEW_TEXT_RGBA, {'part': 'text'}))
        medal_holder.write_glb(parts, path)
    finally:
        for obj in (plate, text):
            if obj is not None:
                remove_object(obj)


def edit_target(context):
    """(plate, text or None, params, own) of the backplate selected in
    Blender -- the active object first, its text counts too -- or None.
    *own*: made by the Backplate Generator (its stored PARAMS_PROP), which
    the page's Generate then replaces; otherwise a map's Solid Plate (Shape
    Extras, Post-processing's Backplate), read from its metadata
    (_plate_params) as a starting point only."""
    import json

    candidates = [context.view_layer.objects.active] + list(context.selected_objects)
    for obj in candidates:
        if obj is None:
            continue
        plate = obj
        if PARAMS_PROP not in plate and obj.name.endswith("_Text"):
            plate = bpy.data.objects.get(obj.name[:-len("_Text")]) or obj
        raw = plate.get(PARAMS_PROP)
        if raw:
            try:
                params = json.loads(raw)
            except (TypeError, ValueError):
                params = None
            if isinstance(params, dict):
                return plate, bpy.data.objects.get(f"{plate.name}_Text"), params, True
        params = _plate_params(plate)
        if params is not None:
            return plate, None, params, False
    return None


def _plate_params(plate):
    """Backplate Generator params for a map's Solid Plate, from the
    metadata the Shape Extras builders stamp on it -- its shape, sizes,
    text settings, the texts of its map's Post-processing backplate, and a
    tiled plate's cut sides as side shifts. None for anything else."""
    from shapely import wkt
    from shapely.affinity import rotate as shp_rotate
    from shapely.errors import ShapelyError

    if plate.get("Object type") != "PLATE" or plate.get("plateMode") != "SOLID_PLATE":
        return None
    shape = str(plate.get("Shape") or "")
    if shape not in SHAPES:
        return None
    params = {"shape": shape}
    for key in ("objSize", "plateThickness", "plateBorder", "outerBorderSize", "plateInsertValue", "plateBevel",
                "textSize", "textSizeTitle"):
        try:
            if key in plate:
                params[key] = float(plate[key])
        except (TypeError, ValueError):
            pass
    # The plate's own objSize is the map's plus the border on both sides.
    if "objSize" in params:
        if "plateBorder" in params:
            params["objSize"] -= 2 * params["plateBorder"]
        elif "outerBorderSize" in params:
            params["objSize"] /= 1 + params["outerBorderSize"] / 100
    for key in ("textLayout", "textFont"):
        if isinstance(plate.get(key), str):
            params[key] = plate[key]
    if "textPlacement" in plate:
        params["textPlacement"] = bool(plate["textPlacement"])

    # The map it's under: its Post-processing backplate's texts.
    map_obj = bpy.data.objects.get(plate.name[:-len("_Plate")]) if plate.name.endswith("_Plate") else None
    if map_obj is not None and map_obj.get("Object type") == "MAP":
        from ...post_process import backplate_settings, edge_texts

        data = backplate_settings(map_obj) or {}
        settings = data.get("settings") or {}
        for key in ("textSize", "textSizeTitle", "textFont", "textPlacement", "handleStyle"):
            if key in settings:
                params[key] = settings[key]
        texts = edge_texts(map_obj)
        if texts:
            params["texts"] = texts
            params["textLayout"] = data.get("textLayout") or params.get("textLayout")

    # A tiled plate's cut sides: how much closer each side is than on the
    # uncut plate, in the map's own (unrotated) frame.
    try:
        if plate.get("plate_full_wkt") and plate.get("plate_wkt"):
            rotation = float(plate.get("shapeRotation", 0) or 0)
            full = wkt.loads(plate["plate_full_wkt"])
            cut = wkt.loads(plate["plate_wkt"])
            if rotation:
                full = shp_rotate(full, -rotation, origin=(0, 0))
                cut = shp_rotate(cut, -rotation, origin=(0, 0))

            def reach(geom, a):
                import shapely

                xy = shapely.get_coordinates(geom)
                return float((xy[:, 0] * math.cos(a) + xy[:, 1] * math.sin(a)).max())

            angles = medal_holder._dovetail_angles(_dovetail_shape({"shape": shape}))
            params["sideShifts"] = [round(reach(cut, a) - reach(full, a)) for a in angles]
    except (ShapelyError, TypeError, ValueError):
        pass
    return params


def place_at(objs, location):
    """Move the built objects (built around the origin) to *location*."""
    for obj in objs:
        obj.location += location
