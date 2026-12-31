"""The outlines of ski slopes, lifts and ski areas as Single Extruder pieces:

- fill_ski_gaps: where slopes run close together, bits of the map stick up
  between them that are too thin or small to print. The slope beside such a
  bit grows over it. Wide gaps stay open, and slopes get no wider.
- "Combine ski parts into one object" (el_xSkiUnion): everything ski is one
  piece with a part per color. The colors share their walls; only the piece as
  a whole keeps the gap to the map. The slope lines are planned as one strip,
  then shared out among the colors here."""

from dataclasses import dataclass

from .flat_shapes import EMPTY, common, grown, minus, mitred, opened, parts, simple, union, without_small

# The lifts and slope lines, highest first.
SKI_RUNS = (
    "SKILIFT", "SKIFREERIDE", "SKIADVANCED", "SKIINTERMEDIATE", "SKISLOPE", "SKINOVICE", "SKINORDIC",
)
SLOPE_AREAS = "SKISLOPEAREA"
RESORTS = "SKIAREA"  # whole ski areas
_LIFT = "SKILIFT"

# The map between slopes may be this much narrower than Minimum part width:
# with all of it, slopes that run beside each other became one broad area.
# For the same reason only bits under 3 mm2 count as too small.
_NARROWER, _SMALLEST = 2 / 3, 3.0
# A corner between two slopes only counts as thin where it reaches this far
# beyond a circle of the width (times the width): below about 85 degrees.
_CORNER = 0.25
_FINE = 0.015  # mm outlines may move by
_SEAM = 0.004  # mm what is filled reaches into the slope, so no seam is left
_ROUNDS = 3
# Narrower (mm) or smaller (mm2), what is left of a slope area is no piece.
_LINE, _LEAST = 0.4, 2.0


@dataclass
class _Own:
    kind: str | None  # None: the slope areas
    gap: float
    region: object
    got: list

    @property
    def lift(self):
        return self.kind == _LIFT


def _near(bodies, bounds, by):
    x0, y0, x1, y1 = bounds
    return [
        p for p in bodies
        if p.bounds[0] < x1 + by and p.bounds[2] > x0 - by and p.bounds[1] < y1 + by and p.bounds[3] > y0 - by
    ]


def _thin_ground(own, around, outline, width, patch):
    """The ground between *own* that is too narrow or small, with the room for
    its gap."""
    everything = union([p.region for p in own])
    base = simple(minus(around, union([mitred(p.region, p.gap) for p in own])), _FINE / 2)
    solid = without_small(grown(grown(base, -width / 2), width / 2), patch)
    reach, gap = _CORNER * width, max(p.gap for p in own)
    thin = opened(minus(base, grown(solid, reach)), 0.01)
    # Slits and holes with only room for the gap: no map in them, but just as
    # hard to print.
    slits = opened(minus(minus(around, everything), grown(base, 1.5 * gap)), 0.01)
    if thin.is_empty and slits.is_empty:
        return EMPTY
    # From there to the slopes around it, up to where the map that stays needs
    # its gap.
    spots = minus(union([grown(thin, reach + gap + 0.05), grown(slits, gap / 2 + 0.05)]), everything)
    beside = common(solid, grown(spots, gap))
    return opened(common(minus(spots, grown(beside, gap)), outline), 0.01)


def _share_ground(ground, takers, joined):
    """Give *ground* to those of *takers* beside it, each bit in one color.
    Whether any of it was used."""
    by = max(p.gap for p in takers) + 0.1
    here = grown(ground, by)
    # What shows of each: where two cross, the first one has it.
    over, seen = EMPTY, []
    for p in takers:
        left = minus(common(p.region, here), over if joined else mitred(over, p.gap))
        over = union([over, left])
        seen.append(parts(left))
    used = False
    for bit in parts(ground):
        close = [_near(bodies, bit.bounds, by) for bodies in seen]
        rim = mitred(bit, 0.05)
        edge = [sum(p.intersection(rim).area for p in bodies) for bodies in close]
        # The one with the longest edge along it; a lift, which stays as wide
        # as it is drawn, only when nothing else is there. Slope areas only
        # where they have more of the edge than all lines together, if a slope
        # is there: what is added is no mapped area.
        sloped = any(p.kind and not p.lift and e > 1e-4 for p, e in zip(takers, edge))
        lined = sum(e for p, e in zip(takers, edge) if p.kind) if sloped else 0.0
        to = None
        for lift in (False, True):
            can = [
                i for i, p in enumerate(takers)
                if p.lift == lift and edge[i] > 1e-4 and (p.kind or edge[i] > lined)
            ]
            if can:
                to = max(can, key=lambda i: edge[i])
                break
        if to is None:
            continue
        more = mitred(bit, _SEAM)
        others = [] if joined else [
            mitred(p, max(takers[to].gap, takers[i].gap))
            for i, bodies in enumerate(close) if i != to for p in bodies
        ]
        if others:
            mine = union(close[to])
            # Nothing that the others' gaps cut off from it.
            more = union([p for p in parts(opened(minus(more, union(others)), 0.005)) if p.intersects(mine)])
        if more.is_empty:
            continue
        takers[to].got.append(more)
        used = True
    for p in takers:
        if p.got:
            p.region = union([p.region, *p.got])
    return used


def fill_ski_gaps(lines, areas, outline, part_width, smallest_area, gap, area_gap, joined):
    """What each line, and the slope areas, get of the map between them:
    ({kind: polygon}, polygon). *lines*: [(kind, polygon)], highest first, as
    mapped. *areas*: the slope areas when they are a separate piece as well,
    else None. *gap*, *area_gap*: around lines and slope areas. *joined*: all
    are one piece, with no gap between its colors."""
    width, patch = part_width * _NARROWER, min(_SMALLEST, smallest_area)
    around = grown(outline, width + 1)  # nothing is thin for being beside the map's edge
    own = [_Own(kind, gap, region, []) for kind, region in lines]
    runs = list(own)
    slope = None
    if areas is not None and not areas.is_empty:
        slope = _Own(None, area_gap, areas, [])
        own.append(slope)
    # First between the lines alone: a bit of slope area too thin for a piece
    # goes to them as well. Then beside the areas.
    for with_areas in (False, True) if slope else (False,):
        if joined and slope and not with_areas:
            continue  # no gap between them: such a bit is no piece of its own
        if with_areas and not joined:
            # What the lines leave of the slope areas in bits too small for a
            # piece ends up as map, so it is no neighbour.
            left = opened(minus(slope.region, union([mitred(p.region, p.gap) for p in runs])), _LINE / 2)
            slope.region = union([p for p in parts(left) if p.area >= _LEAST])
        takers = own if with_areas else runs
        for _round in range(_ROUNDS):
            ground = _thin_ground(takers, around, outline, width, patch)
            if ground.is_empty or not _share_ground(ground, takers, joined):
                break
    return (
        {p.kind: union(p.got) for p in runs if p.got},
        union(slope.got) if slope else EMPTY,
    )


def without_corners(region, mapped, lines):
    """Slope areas without what planning them together with the *lines* added
    at the lines: every corner between two of them was rounded, and that would
    be gray where no slope area is *mapped*. An added bit stays where it lies
    more along mapped area than along a line."""
    kept = common(region, mapped)
    seen = minus(kept, lines)  # some of it is below the lines
    added = opened(minus(minus(region, mitred(mapped, 0.02)), lines), 0.01)
    gone = []
    for bit in parts(added):
        rim = mitred(bit, 0.05)
        if rim.intersection(lines).area > rim.intersection(seen).area:
            gone.append(bit)
    return union([minus(region, mitred(union(gone), 0.03)), kept]) if gone else region


# ---------------------------------------------------------------------------
# One piece with a part per color
# ---------------------------------------------------------------------------

# Areas narrower (mm) or smaller (mm2) beside a slope line are too little for
# a color of their own.
_SLIVER, _SPECK = 0.2, 0.2
_HAIRLINE = 0.004  # mm: what sharing the piece out leaves between two colors


def _touching(bits, other):
    """The separate bits of *bits* that *other* reaches, as one region."""
    from shapely.prepared import prep

    if bits.is_empty or other.is_empty:
        return EMPTY
    reached = prep(common(other, mitred(bits, 0.05)))
    return union([p for p in parts(bits) if reached.intersects(p)])


def _wide(geom):
    """What of it is wide and large enough for a color of its own."""
    bodies = parts(grown(grown(geom, -_SLIVER / 2), _SLIVER / 2 + 0.005))
    return union([p for p in bodies if p.area >= _SPECK])


def fill_slivers(own, left, runs):
    """What the lines leave of the slope areas (*left*) too narrow or small to
    print goes to the slope beside it, so the piece has no hairlines of gray
    between its lines. *own*: the lines as one piece; *runs*: [(kind,
    polygon)], highest first. Returns both with what they got."""
    gain = minus(left, _wide(left))
    runs = dict(runs)
    got = []
    # The nearest slope gets it, a little further each time. What is not
    # beside a slope stays gray. Lifts only get what no slope is beside.
    steps = [_SLIVER / 4 * n for n in range(1, 9)]
    for lifts in (False, True):
        for reach in steps:
            for kind in [k for k in runs if (k == _LIFT) == lifts]:
                if gain.is_empty:
                    break
                mine = common(runs[kind], own)
                # Only what touches it: nothing across another color or a gap.
                near = _touching(common(grown(mine, reach), gain), mitred(runs[kind], 0.01))
                if near.is_empty:
                    continue
                got.append(near)
                gain = minus(gain, near)
                runs[kind] = union([runs[kind], near])
    return union([own, *got]), list(runs.items())


def share_colors(region, runs):
    """*region* shared out among the *runs* in it: where they cross, the first
    has it. [(kind, polygon)]; no two overlap, together they are all of it."""
    left, out = region, []
    for i, (kind, own) in enumerate(runs):
        # The last one gets what is left, so not even a hairline belongs to none.
        part = left if i == len(runs) - 1 else common(left, own)
        left = minus(left, own)
        # Those hairlines go: thousands on a large resort, and a prism made of
        # them has a floor with triangles across the whole map.
        part = opened(part, _HAIRLINE / 2)
        if not part.is_empty:
            out.append((kind, part))
    return out


def split_areas(region, slopes, lines):
    """Slope areas and ski areas, planned as one *region*, shared out between
    the two: (slope areas, ski areas). *slopes*: where slope areas are mapped;
    *lines*: the slope lines above them. What would be too narrow or small for
    a color of its own goes to the other."""
    seen = minus(region, lines)
    own = common(region, slopes)
    gray, rest = common(seen, own), minus(seen, own)
    gray_wide, rest_wide = _wide(gray), _wide(rest)

    def against(bits, other):
        return _touching(bits, mitred(other, 0.01))

    own = minus(own, against(minus(gray, gray_wide), rest_wide))
    own = union([own, against(minus(rest, rest_wide), gray_wide)])
    return common(region, own), minus(region, own)
