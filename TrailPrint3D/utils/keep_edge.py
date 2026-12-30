"""Keep outer edge: the outer 1 mm of the map stays whole in Single Extruder
Mode. Every separate piece ends that far, and its own gap, before the map's
outline (holes in an imported shape have an outline, too), so no recess, slot
or groove opens the map's side.

Map Generator only: neighboring tiles would get two edges at every seam."""

from dataclasses import dataclass, field

import bpy  # type: ignore
from bpy.app.translations import pgettext_rpt as _rpt

from . import geometry2d as _g2d

KEPT_EDGE = 1.0  # mm of the map's outer edge that stay whole
# Pieces end this much earlier (mm), so a slot's side never runs along the
# limit itself.
_SPARE = 0.002
# The narrowest an area may get at the edge (mm): one line of a 0.4 mm nozzle.
AREA_THIN = 0.4
_LOOSE_BIT = 2.0  # mm²: smaller bits the edge cuts off are left out


def strip_thin(width):
    """AREA_THIN for a strip *width* mm wide, which may itself be thinner."""
    return min(AREA_THIN, 0.75 * width)


def _polygons(geom):
    return [] if geom is None or geom.is_empty else list(_g2d.iter_polygons(geom))


def _shrink(geom, by):
    # Mitred: the straight steps of a rounded corner would come closer.
    return geom.buffer(-by, join_style="mitre")


def _wide_only(geom, width):
    """*geom* only where it is at least *width* wide."""
    return _shrink(_shrink(geom, width / 2), -width / 2)


@dataclass
class OuterEdge:
    """The kept edge of a map with the world-space *outline*."""

    outline: object
    loose_bit: float = _LOOSE_BIT  # mm²
    lost: set = field(default_factory=set)  # names of what had no room at all
    _insets: dict = field(default_factory=dict)

    def inset(self, by):
        """The map without its outer *by* mm."""
        if by not in self._insets:
            self._insets[by] = _shrink(self.outline, by)
        return self._insets[by]

    def slot(self, geom):
        """A cutout, never into the kept edge."""
        return None if geom is None else _g2d.validate(geom.intersection(self.inset(KEPT_EDGE)))

    def piece(self, geom, gap, thin, name):
        """What of a piece with a *gap* around it fits inside the edge,
        without the bits that are thinner than *thin* mm or too small once
        cut there. Parts that don't reach the edge stay as they are. None if
        nothing is left."""
        from shapely.prepared import prep

        parts = _polygons(geom)
        if not parts:
            return geom
        by = KEPT_EDGE + gap + _SPARE
        room = self.inset(by)
        inside = prep(room)
        near = [p for p in parts if not inside.contains(p)]
        if not near:
            return geom
        far = [p for p in parts if inside.contains(p)]
        kept = _g2d.union([*far, *self._cut(near, room, self.inset(by + thin + 0.05), thin)])
        kept = _g2d.validate(kept) if kept is not None else None
        if kept is None or kept.is_empty:
            self.lost.add(name)
            return None
        return kept

    def _cut(self, near, room, deeper, thin):
        whole = _g2d.union(near)
        cut = whole.intersection(room)
        # Too thin now but not before, or thinner than half of that in any
        # case. Only beside the cut: further in, a narrow river stays a river.
        slivers = (
            _wide_only(whole, thin).difference(_wide_only(cut, thin))
            .union(cut.difference(_wide_only(cut, thin / 2)))
            .intersection(room.difference(deeper))
        )
        slivers = _shrink(_shrink(slivers, 0.003), -0.007)  # not the rounding along every outline
        left = cut.difference(slivers)
        rest = _wide_only(left, 0.008).union(left.intersection(deeper))  # no hairlines beside them
        small = [p for p in near if p.area < self.loose_bit]

        def as_before(part):
            # Small from the start, and it lost next to nothing.
            return any(part.area > 0.95 * p.area and p.buffer(0.01).contains(part) for p in small)

        return [p for p in _polygons(rest) if p.area >= self.loose_bit or as_before(p)]


def outer_edge(gen):
    """The OuterEdge this generation keeps, or None: only the Map Generator
    asks for one (gen.runtime.keepEdge), with the setting on."""
    runtime = gen.runtime
    if not runtime.keepEdge or not bpy.context.scene.tp3d.el_keepEdge:
        return None
    if runtime.outerEdge is None:
        from shapely.affinity import translate

        # A rotated shape is cut out of the finished map later on.
        outline = runtime.keepEdge if runtime.keepEdge is not True else None
        if outline is None:
            if runtime.mapOutline is None or runtime.mapOutline.is_empty or runtime.mapObject is None:
                return None
            location = runtime.mapObject.location
            outline = translate(runtime.mapOutline, xoff=location.x, yoff=location.y)
        runtime.outerEdge = OuterEdge(outline)
    return runtime.outerEdge


def warn_left_out(edge):
    """Name what is found only in the kept edge."""
    from .. import progress as _progress  # deferred to avoid circular import at load time

    if edge is None or not edge.lost:
        return
    _progress.WarningsOverlay.add_warning(
        _rpt("Keep outer edge left out {names}: on this map, that is only found at the very edge.").format(
            names=", ".join(_rpt(name) for name in sorted(edge.lost))
        ),
        "warn",
    )


def clip_element(obj, edge, gap, name):
    """Cut the element piece *obj* back from the kept edge. False when nothing
    of it is left (*obj* is unchanged then)."""
    from .mesh_ops import cut_from, prism_object

    footprint = _g2d.footprint_with_holes(obj, down_only=True)
    if footprint is None or footprint.is_empty:
        return True
    kept = edge.piece(footprint, gap, AREA_THIN, name)
    if kept is None:
        return False
    if kept is footprint:
        return True
    # What goes: the ring outside of the room for pieces, whose outer side is
    # well clear of the map's, and the bits left out inside of it.
    room = edge.inset(KEPT_EDGE + gap + _SPARE)
    left_out = _shrink(footprint.intersection(room).difference(kept), 0.003)
    gone = _g2d.validate(
        edge.outline.buffer(5.0).difference(room).union(_shrink(left_out, -0.006))
    )
    zs = [(obj.matrix_world @ v.co).z for v in obj.data.vertices]
    cutter = prism_object(f"{obj.name}_edge", gone, min(zs) - 1.0, max(zs) + 1.0, obj.matrix_world.translation)
    if cutter is None:
        return True
    try:
        cut_from(obj, cutter)
    finally:
        bpy.data.objects.remove(cutter, do_unlink=True)
    return bool(obj.data.vertices)
