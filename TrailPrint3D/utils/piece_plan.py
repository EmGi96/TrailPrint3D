"""What each element covers on a map whose elements are built in different
ways (own_modes.py): some separate pieces, some thin layers, some painted.
Planned in 2D before any of it is cut, highest priority first."""

from dataclasses import dataclass

from . import geometry2d as _g2d
from .keep_edge import AREA_THIN
from .own_modes import MULTI, PAINT, SINGLE

_LOOSE_BIT = 2.0  # mm²: a smaller bit that a cut leaves is no piece of its own
_NO_BIT = 1e-6  # mm²: rounding, not a bit
_ROUND = 6  # segments per quarter of a rounded corner


@dataclass
class Element:
    """One element: its region on the map, and how it is built."""

    key: str
    label: str
    mode: str
    region: object
    gap: float
    final: bool = False  # planned before (part_plan.py): it keeps its gaps already


@dataclass
class Planned:
    """A separate piece or thin layer. No two regions overlap."""

    key: str
    mode: str
    region: object
    slot: object = None  # separate piece: its cutout, gap included


def _parts(geom):
    return [] if geom is None or geom.is_empty else list(_g2d.iter_polygons(geom))


def _union(geoms):
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    return _g2d.validate(_g2d.union(geoms)) if geoms else None


def _minus(geom, other):
    if geom is None or other is None or other.is_empty:
        return geom
    return _g2d.validate(geom.difference(other))


def _grown(geom, by):
    return None if geom is None or geom.is_empty else geom.buffer(by, quad_segs=_ROUND)


def _nothing(geom):
    return geom is None or geom.is_empty


def _as_before(part, small):
    """*part* is one of the *small* ones there were before the cut, and lost
    next to nothing."""
    return any(part.area > 0.95 * p.area and p.buffer(0.01).contains(part) for p in small)


def _opened(geom, by):
    return geom.buffer(-by, join_style="mitre").buffer(by, join_style="mitre")


def loose_bits(whole, cut):
    """What the cutouts of other pieces leave of a piece in bits too small to
    be one: they stay part of the map. Never all of it: the biggest part
    stays. None if there are none."""
    parts = [p for p in _parts(cut) if p.area > _NO_BIT]
    loose = [p for p in parts if p.area < _LOOSE_BIT]
    if not loose:
        return None
    small = [p for p in _parts(whole) if p.area < _LOOSE_BIT]
    loose = [p for p in loose if not _as_before(p, small)]
    if loose and len(loose) == len(parts):
        loose.remove(max(loose, key=lambda p: p.area))
    return _union(loose).buffer(0.003, join_style="mitre") if loose else None


def without_crumbs(before, cut, thin, layer=False):
    """*cut* without anything thinner than *thin* mm and without the bits
    under _LOOSE_BIT. A thin *layer* is printed with the map: it also keeps
    those a nozzle's line fits into."""
    if _nothing(cut):
        return None
    wide = _opened(_g2d.validate(_opened(cut, thin).intersection(cut)), 0.004)  # no hairlines along shared edges
    small = [p for p in _parts(before) if p.area < _LOOSE_BIT]

    def stays(part):
        return (
            part.area >= _LOOSE_BIT
            or _as_before(part, small)
            or (layer and not part.buffer(-AREA_THIN / 2, join_style="mitre").is_empty)
        )

    return _union([p for p in _parts(wide) if stays(p)])


def plan_pieces(elements, painted_strips=None, on_land=None, edge=None):
    """[Planned] of the *elements* (highest priority first) that aren't
    painted. Separate pieces keep their gap from every other piece, and leave
    room for what is on the map there (*on_land*: roads, lines and a trail
    standing on it or painted on it): that ground stays part of the map, or it
    would be printed across a gap. Layers only leave room for what is painted
    (*painted_strips*). *edge*: the kept outer edge (keep_edge.OuterEdge)."""
    out = []
    covered = None  # painted elements and layers so far
    layers = None
    slots = None  # the separate pieces' cutouts so far
    apart = []  # those pieces: (region, gap, slot), before the kept edge
    for e in elements:
        own = _g2d.validate(e.region)
        if _nothing(own):
            continue
        if e.final:
            slot = _grown(own, e.gap)
            slots = _union([slots, slot])
            apart.append((own, e.gap, slot))
            out.append(Planned(e.key, e.mode, own, slot if edge is None else edge.slot(slot)))
            continue
        if e.mode == SINGLE and any(gap < e.gap for _own, gap, _slot in apart):
            # Two separate pieces keep the wider of their two gaps from each
            # other: each has to fit beside the other.
            beside = _union([_grown(o, e.gap) if gap < e.gap else slot for o, gap, slot in apart])
        else:
            beside = slots
        own = _minus(own, beside)
        if e.mode == SINGLE and apart and not _nothing(own):
            bits = loose_bits(_minus(e.region, covered), _minus(own, covered))
            own = _minus(own, bits)
        own = _minus(own, covered)
        if e.mode == SINGLE:
            own = _minus(own, _grown(layers, e.gap))  # its cutout must not reach into a layer
            free = _minus(own, _grown(on_land, e.gap))
            if not _nothing(own) and own.area - (0.0 if _nothing(free) else free.area) > _NO_BIT:
                own = without_crumbs(own, free, 0.1)
        elif e.mode == MULTI:
            free = _minus(own, painted_strips)
            if not _nothing(own) and own.area - (0.0 if _nothing(free) else free.area) > _NO_BIT:
                own = without_crumbs(own, free, 0.05, layer=True)
        if _nothing(own):
            continue
        if e.mode != SINGLE:
            covered = _union([covered, own])
        if e.mode == PAINT:
            continue
        slot = None
        if e.mode == SINGLE:
            slot = _grown(own, e.gap)
            slots = _union([slots, slot])
            apart.append((own, e.gap, slot))
            if edge is not None:
                own = edge.piece(own, e.gap, AREA_THIN, e.label)
                if _nothing(own):
                    continue
                slot = edge.slot(_grown(own, e.gap))
        else:
            layers = _union([layers, own])
        out.append(Planned(e.key, e.mode, own, slot))
    return out
