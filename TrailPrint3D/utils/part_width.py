"""Minimum part width: no Single Extruder area, and no bit of the map between
two of them, is thinner than a width that prints and handles well.

Thin arms of an element go back to the map; gaps, slits and pillars of the map
that are too narrow are filled by the elements beside them, which share them.
Two parts of an element that only a thin neck joins get a wide one. Afterwards
no two regions overlap, and all keep their gap. Water is widened instead: a
river stays on the map, at that width.

The other elements come here from weighted_areas.py, which has already merged
what is dense and dropped what is scattered: this is the strict guarantee."""

import math
from dataclasses import dataclass

from .flat_shapes import (
    EMPTY,
    areas_only,
    common,
    grown,
    minus,
    mitred,
    opened,
    parts,
    simple,
    union,
    without_small,
)

# Smaller patches of an element, or of the map inside elements, are not kept
# (mm2), on a map without the one Smallest area.
SMALLEST_PATCH = 10.0
SMALLEST_WATER = 3.0  # a pond 2 mm across still counts
_WIDER = 0.04  # mm more than needed for widened water, or simplifying makes it too thin again
_WIDTHS = 8  # narrow water is widened in this many groups by its own width
_TURN = 0.2  # mm the elements grow at a time: they meet about in the middle
_ROUNDS = 4
_FINE = 0.015  # mm outlines may move by
_LINE = 0.4  # mm: one line of a 0.4 mm nozzle
_NECK = 2.0  # a joining neck is at most this many times the minimum width long
_SPARE = 0.002  # mm regions end early, so a later cut along the same line finds nothing


@dataclass
class PartElement:
    """One element that is a separate piece."""

    region: object
    gap: float  # to the map; two elements keep the wider of their two gaps
    keep_out: object = None  # map it can't have
    water: bool = False
    rivers: object = None  # water: its rivers' middle lines, river_width() wide
    smallest: float = SMALLEST_PATCH
    raw: object = None  # what it was before anything was done to it


@dataclass
class PartRegion:
    region: object
    no_room: bool  # it had no room at all, whatever its width (Keep outer edge)
    lost: float  # part of its area that was left out, 0 to 1
    lost_patch: float  # the biggest patch left out in one piece (mm2)


def river_width(width):
    """How wide a river mapped as a line has to be to stay (mm)."""
    return width + _WIDER


class _Planner:
    def __init__(self, elements, width, outline, edge, patch):
        self.elements = elements
        self.width, self.outline, self.patch = width, outline, patch
        self.r = width / 2
        rooms = {}
        for e in elements:
            if e.gap not in rooms:
                rooms[e.gap] = mitred(outline, -(edge + e.gap + _SPARE + 0.001)) if edge > 0 else outline
        self.rooms = rooms
        self.room = [
            minus(rooms[e.gap], e.keep_out) if e.keep_out is not None else rooms[e.gap] for e in elements
        ]
        # The map's own sharp corners are no thin parts. With a whole edge
        # around it, nothing reaches them.
        self.corners = None if edge > 0 else minus(outline, self.open(outline))
        self.around = grown(outline, width + 1) if edge > 0 else outline

    def open(self, geom, by=None):
        """Where it is at least 2 * *by* wide."""
        by = self.r if by is None else by
        if by <= 0:
            return geom
        return common(grown(grown(geom, -by), by), geom)

    def lines(self, geom):
        """Where it is at least one printed line wide."""
        return common(opened(geom, min(_LINE, self.width) / 2), geom)

    def half(self, i):
        # A hair less for water, which must not come apart where it is only
        # just wide enough.
        return 0.97 * self.r if self.elements[i].water else self.r

    def between(self, i, j):
        return max(self.elements[i].gap, self.elements[j].gap)

    def widened(self, water, rivers):
        """Water with its narrow parts as wide as the rest has to be."""
        # Only the lines whose water is on the map: others were too small.
        own = water if rivers is None else union([water, common(rivers, grown(water, self.r + _WIDER))])

        def beyond(geom, wide, by):
            """What of *geom* is not in *wide*, up to it, but only where it
            goes on for more than *by*: a lake's corner is no narrow water."""
            far = opened(minus(geom, grown(wide, by)), 0.01)
            return far if far.is_empty else common(minus(geom, wide), grown(far, by + 0.05))

        rest = beyond(own, self.open(own, 0.97 * self.r), 0.25 * self.width)
        step, made, wider = self.r / _WIDTHS, [own], None
        for k in range(_WIDTHS - 1, -1, -1):
            if rest.is_empty:
                break
            # As wide as this group, but not the next: grown by what's missing.
            wide = self.open(rest, k * step)
            if wide.is_empty:
                continue
            group = wide if wider is None else beyond(wide, wider, 1.5 * step)
            if not group.is_empty:
                made.append(grown(group, self.r - k * step + _WIDER / 2))
            wider = wide
        return common(union(made), self.outline)

    def beside(self, gap, before, spare=0.0):
        """The cutouts of the elements *before* one with this *gap*, as
        [(region, gap, slot)]: two pieces keep the wider of their two gaps."""
        return union([grown(own, gap + spare) if other < gap else slot for own, other, slot in before])

    def settle(self, regions):
        """Without thin arms and small patches, each beside those before it."""
        before, out = [], []
        for i, region in enumerate(regions):
            e = self.elements[i]
            own = minus(common(region, self.room[i]), self.beside(e.gap, before))
            kept = self.open(own, self.half(i))
            if e.water:
                # A short neck between two wide parts of a river stays.
                kept = common(self.lines(own), grown(kept, 0.25 * self.width))
            if self.corners is not None and not kept.is_empty:
                kept = union([kept, common(common(self.corners, own), grown(kept, self.width))])
            kept = simple(without_small(kept, e.smallest), _FINE)
            before.append((kept, e.gap, grown(kept, e.gap)))
            out.append(kept)
        return out

    def fill(self, now, near=None, only=None):
        """(the elements with the map's thin spots filled, how much that added
        to their area), or None for next to nothing. *near*, *only*: only
        there, and only by those elements."""
        gaps = [e.gap for e in self.elements]
        total = sum(e.area for e in now)
        base = simple(minus(self.around, union([grown(e, g) for e, g in zip(now, gaps)])), _FINE / 2)
        solid = self.open(base)
        if self.corners is not None:
            solid = union([solid, common(self.corners, base)])
        solid = without_small(solid, self.patch)
        # A corner only a little sharper than a circle is no thin spot.
        thin = opened(minus(base, grown(solid, 0.1 * self.width)), 0.01)
        if near is not None:
            thin = common(thin, near)
        if thin.is_empty:
            return None
        # Only there does anything grow.
        pieces = union(now)
        free = {}
        for gap in set(gaps):
            spots = minus(grown(thin, gap + 0.05), pieces)
            free[gap] = minus(spots, grown(common(solid, grown(spots, gap)), gap))
        widest = max(gaps)
        here = grown(union(free.values()), max(_TURN, widest) + 0.05)
        # What grows next: first the elements around the spots, then only what
        # they got last.
        front = [common(e, here) for e in now]
        count = len(now)
        left = []  # what each can still get; it only shrinks
        for i in range(count):
            others = [
                grown(front[j], self.between(i, j)) for j in range(count) if j != i and not front[j].is_empty
            ]
            left.append(minus(common(free[gaps[i]], self.room[i]), union(others)))
        if only is not None:
            front = [f if i in only else EMPTY for i, f in enumerate(front)]
        got = [[] for _e in now]
        added = 0.0
        for _turn in range(math.ceil((self.width + 2 * widest + math.sqrt(self.patch)) / _TURN)):
            if all(f.is_empty for f in front):
                break
            for i in range(count):
                if front[i].is_empty:
                    continue
                more = simple(common(grown(front[i], _TURN), left[i]), 0.002)
                front[i] = more
                if more.area < 1e-3:
                    front[i] = EMPTY
                    continue
                added += more.area
                wide = mitred(more, 0.004)  # a hair wider, so no seam is left
                got[i].append(wide)
                left[i] = minus(left[i], wide)
                for j in range(count):
                    if j != i and not left[j].is_empty:
                        left[j] = minus(left[j], grown(more, self.between(i, j)))
        if added < (1e-3 if near is not None else 1e-4 * total):
            return None
        return [union([e, *g]) if g else e for e, g in zip(now, got)], added / total

    def _printable(self, geom, i):
        return common(self.lines(geom), grown(self.open(geom, self.half(i)), 0.25 * self.width))

    def trim(self, regions):
        """What was filled, without what is thin again. Where three meet, each
        would be thin in the corner: such corners are kept, as they are short
        and part of something wide."""
        out = []
        for i, e in enumerate(regions):
            own = common(self._printable(e, i), e)
            if self.corners is not None:
                own = union([own, common(self.corners, e)])
            out.append(simple(without_small(own, self.elements[i].smallest), _FINE / 2))
        return out

    def _necks(self, i, before, now):
        """The wide necks for the parts of element *i* that only a thin neck
        of *before* joins, where they have room. None without any."""
        from shapely import shortest_line
        from shapely.geometry import MultiPoint, Point, box

        wide = self.open(now[i], self.half(i))
        bodies = parts(wide)
        if len(bodies) < 2:
            return None
        from shapely.strtree import STRtree

        tree = STRtree(bodies)
        by, reach = self.r + _WIDER / 2, _NECK * self.width
        necks = []
        for spot in parts(opened(minus(before[i], wide), 0.01)):
            # The parts it touches: most thin spots are corners of one.
            touched = sorted(tree.query(spot, predicate="dwithin", distance=0.04).tolist())
            if len(touched) < 2:
                continue
            x0, y0, x1, y1 = spot.bounds
            area = box(x0 - 0.05, y0 - 0.05, x1 + 0.05, y1 + 0.05)
            sides = {k: bodies[k].intersection(area) for k in touched}
            ways = []
            for a in range(len(touched)):
                for b in range(a + 1, len(touched)):
                    way = shortest_line(sides[touched[a]], sides[touched[b]])
                    if way is not None and way.length <= reach:
                        ways.append((way.length, touched[a], touched[b], way))
            # The shortest first, and none between two that are joined by then.
            group = {k: k for k in touched}
            for far, a, b, way in sorted(ways, key=lambda w: w[:3]):
                one, other = group[a], group[b]
                if one == other:
                    continue
                group = {k: one if g == other else g for k, g in group.items()}
                (fx, fy), (tx, ty) = way.coords[0][:2], way.coords[-1][:2]
                # It begins inside both, or it would be thinner where it meets
                # their round outlines.
                into = self.r / far if far > 1e-6 else 0.0
                dx, dy = (tx - fx) * into, (ty - fy) * into
                dots = [(fx, fy, by), (tx, ty, by), (fx - dx, fy - dy, self.r), (tx + dx, ty + dy, self.r)]
                necks.append(
                    MultiPoint([
                        p for x, y, size in dots for p in Point(x, y).buffer(size, quad_segs=12).exterior.coords
                    ]).convex_hull
                )
        if not necks:
            return None
        joined = union(necks)
        taken = []
        for j, other in enumerate(now):
            if j != i and not other.is_empty:
                gap = self.between(i, j) + 2 * _SPARE
                taken.append(grown(common(other, grown(joined, gap + 0.05)), gap))
        free = minus(self.room[i], union(taken))
        fits = [n for n in necks if n.difference(free).area < 1e-4]
        return union(fits) if fits else None

    def with_necks(self, now, earlier):
        """The elements with a neck wherever a step (*earlier*) had joined two
        parts that trimming then cut again. Only right beside the necks the
        map's thin spots are filled once more. Two elements could want the
        same ground: the first gets it."""
        now, added = list(now), {}
        for before in earlier:
            found = []
            for i, e in enumerate(now):
                necks = None if e.is_empty else self._necks(i, before, now)
                if necks is not None:
                    found.append((i, necks))
            for i, necks in found:
                if any(
                    j != i and grown(necks, self.between(i, j) + _SPARE).intersects(other)
                    for j, other in added.items()
                ):
                    continue
                now[i] = union([now[i], necks])
                added[i] = union([added.get(i), necks])
        filled = self.fill(now, grown(union(added.values()), self.width), added) if added else None
        for i, necks in added.items() if filled else ():
            kept = self._printable(filled[0][i], i)
            now[i] = union([now[i], common(kept, grown(necks, self.width))])
        return now

    def run(self):
        wanted = []
        for e in self.elements:
            region = simple(areas_only(e.region), _FINE)
            wanted.append(self.widened(region, e.rivers) if e.water else region)
        now, earlier = self.settle(wanted), [wanted]
        for _round in range(_ROUNDS):
            filled = self.fill(now)
            if filled is None:
                break
            now = self.trim(filled[0])
            earlier.append(filled[0])
            # What is still filled then is the same few corners every time.
            if filled[1] < 0.005:
                break
        now = self.with_necks(now, earlier)

        # Simplifying moved the outlines by a hair: here the gaps are exact.
        out, done, before = [], [], EMPTY
        for i, geom in enumerate(now):
            e = self.elements[i]
            raw = e.raw if e.raw is not None else e.region
            own = opened(minus(common(geom, self.room[i]), self.beside(e.gap, done, _SPARE)), 0.004)
            done.append((own, e.gap, grown(own, e.gap + _SPARE)))
            # What it would have had without a minimum width, as far as no
            # other element has it.
            inside = common(raw, self.room[i])
            due = minus(inside, before)
            before = union([before, grown(wanted[i] if e.water else inside, e.gap)])
            missing = minus(due, own)
            patches = parts(opened(missing, 0.05))
            out.append(PartRegion(
                own,
                no_room=common(raw, self.rooms[e.gap]).is_empty,
                lost=0.0 if due.is_empty else missing.area / due.area,
                lost_patch=max((p.area for p in patches), default=0.0),
            ))
        return out


def part_regions(elements, width, outline, edge=0.0, patch=SMALLEST_PATCH):
    """[PartRegion] of the *elements*, highest priority first. *edge*: the
    map's outer edge that stays whole (mm, 0 for none). *patch*: the smallest
    patch of the map between and inside elements (mm2)."""
    return _Planner(elements, width, outline, edge, patch).run() if elements else []


# ---------------------------------------------------------------------------
# Scenes from before the setting
# ---------------------------------------------------------------------------


def has_stored_settings(tp3d):
    """Whether any setting was ever changed in this scene. Not with
    is_property_set(): that is always true for settings with a getter."""
    stored = tp3d.bl_system_properties_get()
    return stored is not None and bool(stored.keys())


def upgrade_scene(tp3d, saved):
    """Turn the setting off in a scene of a *saved* file made before it.
    Blender only stores what was changed, so keep_scene_value() writes it out
    when a file is saved: without it, and with any other setting, the scene is
    from before it. Before anything else is set in the scene."""
    if saved and not tp3d.is_property_set("el_minPartWidth") and has_stored_settings(tp3d):
        tp3d.el_minPartWidth = 0.0


def keep_scene_value(tp3d):
    if not tp3d.is_property_set("el_minPartWidth"):
        tp3d.el_minPartWidth = tp3d.el_minPartWidth
