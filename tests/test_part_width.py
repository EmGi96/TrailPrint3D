"""Minimum part width and the ski pieces in 2D (utils/part_width.py,
utils/weighted_areas.py, utils/ski_shapes.py), on made-up shapes. What the
finished maps look like: test_part_width_maps.py.

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_part_width.py
"""

import math
import os
import sys
import traceback

import bpy  # type: ignore
from shapely.geometry import MultiPoint, Point, box
from shapely.ops import unary_union

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D.utils.flat_shapes import EMPTY, mitred, opened, parts
from TrailPrint3D.utils.part_width import PartElement, part_regions, river_width
from TrailPrint3D.utils.ski_shapes import (
    fill_ski_gaps,
    fill_slivers,
    share_colors,
    split_areas,
    without_corners,
)
from TrailPrint3D.utils.weighted_areas import weighted_areas

_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:  # noqa: BLE001 - keep the suite running
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


_WIDTH, _GAP = 1.2, 0.12
_MAP = box(0, 0, 60, 60)


def _near(a, b, what, by=0.01):
    assert abs(a - b) < by, (what, a, b)


def _disc(x, y, r):
    return Point(x, y).buffer(r, quad_segs=24)


def _has(region, x, y):
    return region.intersection(box(x - 0.05, y - 0.05, x + 0.05, y + 0.05)).area > 0.005


def _thin_spots(region, width):
    """The patches of *region* thinner than *width*: [(mm2, x, y)]. Rounded
    corners are no thin parts."""
    wide = region.buffer(-width / 2, quad_segs=12).buffer(width / 2, quad_segs=12)
    left = opened(region.difference(wide.buffer(0.25 * width, quad_segs=12)), 0.01)
    return [(p.area, p.centroid.x, p.centroid.y) for p in parts(left) if p.area > 0.02]


def _assert_printable(regions, edge, outline=_MAP, specks=0):
    for region in regions:
        assert not _thin_spots(region, 0.95 * _WIDTH), _thin_spots(region, 0.95 * _WIDTH)
    around = outline.buffer(_WIDTH + 1) if edge else outline
    base = around.difference(unary_union([r.buffer(_GAP, quad_segs=12) for r in regions]))
    if not edge:
        wide = outline.buffer(-_WIDTH / 2).buffer(_WIDTH / 2)
        base = base.difference(outline.difference(wide).buffer(0.05))
    left = _thin_spots(base, 0.95 * _WIDTH)
    assert len(left) <= specks and all(s[0] < 0.15 for s in left), left
    for i, a in enumerate(regions):
        for b in regions[i + 1:]:
            assert a.buffer(_GAP - 0.002, quad_segs=12).intersection(b).area < 1e-3


def _strict(regions, edge=0, water=(), rivers=None, smallest=10.0, keep_out=None, patch=10.0, outline=_MAP):
    return part_regions([
        PartElement(r, _GAP, keep_out=keep_out, water=i in water, rivers=rivers if i in water else None,
                    smallest=3.0 if i in water else smallest)
        for i, r in enumerate(regions)
    ], _WIDTH, outline, edge, patch)


def _winding(half):
    """A band along a winding line, half as wide as half(t) says."""
    def disc(k):
        t = k / 200
        return Point(3 + t * 54, 30 + 6 * math.sin(t * 9)).buffer(half(t), quad_segs=6)

    return unary_union([
        MultiPoint([*disc(k).exterior.coords, *disc(k + 1).exterior.coords]).convex_hull for k in range(200)
    ])


_RIVERS = {
    "even": lambda t: 0.2,
    "getting wider": lambda t: 0.05 + 0.75 * t,
    "up and down": lambda t: 0.35 + 0.3 * math.sin(t * 40),
}


def test_shapes_that_touch_at_a_point_come_apart():
    from TrailPrint3D.utils.flat_shapes import meshable, parts

    # A hole that touches the outline, and two squares at a corner.
    ring = box(0, 0, 10, 10).difference(unary_union([box(2, 2, 5, 5), box(5, 5, 8, 8)]))
    made = meshable(unary_union([ring, box(10, 10, 14, 14)]))
    assert made.is_valid and abs(made.area - 98) < 0.2, made.area
    for one in parts(made):
        for hole in one.interiors:
            for other in one.interiors:
                assert hole is other or hole.distance(other) > 0 or hole.equals(other)
    assert len(parts(made)) == 2 and parts(made)[0].distance(parts(made)[1]) > 0


def test_union_where_geos_gives_up():
    from TrailPrint3D.utils import geometry2d

    calls = []

    def union_all(geoms, **options):
        calls.append(options)
        if not options:
            raise ValueError("found two shells in EdgeRing list")
        return unary_union(geoms)

    made = geometry2d._safe_union(union_all, ValueError)([box(0, 0, 1, 1), box(1, 0, 2, 1)])
    assert made.area == 2 and calls == [{}, {"grid_size": 1e-6}]


def test_thin_arms_go_and_thin_gaps_are_filled():
    left = box(5, 5, 30, 55).union(box(20, 54, 20.8, 58)).difference(
        box(5, 20, 20, 20.5).union(box(10, 40, 11, 41)))
    right = unary_union([box(30.6, 5, 50, 55), box(49, 30, 58, 30.8), box(49, 40, 57, 42)])
    for edge in (0, 1):
        a, b = _strict([left, right], edge)
        _assert_printable([a.region, b.region], edge)
        assert not _has(a.region, 20.4, 57) and not _has(b.region, 55, 30.4), "thin arms"
        assert _has(b.region, 55, 41), "the wide arm stays"
        assert _has(a.region, 12, 20.25) and _has(a.region, 10.5, 40.5), "slit and hole filled"
        spot = box(25, 24, 35, 26)
        ends, begins = a.region.intersection(spot).bounds[2], b.region.intersection(spot).bounds[0]
        assert ends > 30.1 and begins < 30.5, (ends, begins)
        _near(begins - ends, _GAP, "one gap", 0.02)
        assert a.lost < 0.05 and b.lost < 0.05


def test_wide_shapes_stay_small_ones_are_told():
    square = box(10, 10, 30, 30)
    wide, strip, dot = _strict([square, box(5, 40, 55, 41), box(40, 10, 42, 12)])
    assert wide.region.area > 399 and wide.region.difference(square).area < 0.01
    assert wide.lost < 0.01 and wide.lost_patch < 1
    assert strip.region.is_empty and strip.lost == 1 and strip.lost_patch > 45
    assert dot.region.is_empty and dot.lost == 1
    only_edge, = _strict([box(0, 0, 1, 60)], 1)
    assert only_edge.region.is_empty and only_edge.no_room


def test_map_corners_are_no_thin_parts():
    hexagon = MultiPoint([
        (30 + 30 * math.cos(a * math.pi / 3), 30 + 30 * math.sin(a * math.pi / 3)) for a in range(6)
    ]).convex_hull
    whole, = _strict([hexagon], outline=hexagon)
    assert hexagon.difference(whole.region).area < 0.03, hexagon.difference(whole.region).area


def test_rivers_stay_whole():
    for edge in (0, 1):
        for name, half in _RIVERS.items():
            river = _winding(half)
            made, = _strict([river], edge, water=(0,))
            _assert_printable([made.region], edge)
            assert len(parts(made.region)) == 1, name
            assert river.difference(made.region).area < 0.01 * river.area, name
            most = river.buffer(0.5 if name == "even" else 0.65)
            assert made.region.difference(most).area < 0.05, (name, made.region.difference(most).area)
            assert made.lost < 0.01


def test_river_between_forest_and_rock():
    forest, rock = box(2, 2, 58, 58).union(box(58, 10, 60, 10.8)), box(20, 20, 40, 21)
    for edge in (0, 1):
        water, trees, stone = _strict([_winding(_RIVERS["up and down"]), forest, rock], edge, water=(0,))
        _assert_printable([water.region, trees.region, stone.region], edge)
        assert len(parts(water.region)) == 1
        assert trees.region.intersection(box(58.2, 9, 60, 12)).is_empty


def test_lakes_and_rivers_mapped_as_lines():
    lake, stream = _disc(30, 30, 8), box(5, 29.8, 24, 30.2)
    half = river_width(_WIDTH) / 2
    ribbon, elsewhere = box(5, 30 - half, 24, 30 + half), box(5, 50, 50, 51.24)
    made, = _strict([lake.union(stream)], water=(0,), rivers=ribbon.union(elsewhere))
    assert len(parts(made.region)) == 1
    assert made.region.intersection(box(0, 45, 60, 60)).is_empty, "a line without water stays away"
    more = made.region.difference(lake.buffer(0.02)).difference(mitred(ribbon, 0.02))
    assert more.area < 0.15, more.area
    _near(made.region.intersection(box(10, 0, 11, 60)).area, 1.22, "width", 0.05)
    pond, = _strict([box(10, 10, 12, 12)], water=(0,))
    puddle, = _strict([box(10, 10, 11.4, 11.4)], water=(0,))
    assert not pond.region.is_empty and puddle.region.is_empty and puddle.lost == 1


def test_taken_ground_stays_free():
    road = box(29.5, 0, 30.5, 60)
    made, = _strict([box(5, 5, 55, 55)], keep_out=road)
    assert made.region.intersection(road).area < 1e-6 and len(parts(made.region)) == 2


def _joined(region):
    return len(parts(region)) == 1 and len(parts(region.buffer(-0.94 * _WIDTH / 2, quad_segs=24))) == 1


def test_short_necks_are_widened():
    def two(apart):
        return unary_union([_disc(20, 30, 4), _disc(28 + apart, 30, 4), box(20, 29.7, 28 + apart, 30.3)])

    for apart in (0.3, 0.8, 1.5, 2.2):
        made, = _strict([two(apart)], smallest=1, patch=1)
        assert _joined(made.region), apart
    far, = _strict([two(3.5)], smallest=1, patch=1)
    assert len(parts(far.region)) == 2 and far.region.intersection(box(24.3, 25, 27.2, 35)).is_empty
    apart, = _strict([_disc(15, 30, 4).union(_disc(40, 30, 4))], smallest=1, patch=1)
    assert len(parts(apart.region)) == 2
    ring = _disc(30, 30, 15).difference(_disc(30, 30, 10)).union(_disc(30, 30, 6))
    assert len(parts(_strict([ring], smallest=1, patch=1)[0].region)) == 2


def test_necks_keep_out_of_the_way():
    two, rock = _disc(20, 30, 4).union(_disc(28.8, 30, 4)), box(12, 30.3, 36, 40)
    assert len(parts(_strict([two], smallest=1, patch=1)[0].region)) == 1
    alone = _strict([rock], smallest=1, patch=1)[0].region
    for order, at in (([rock, two], 0), ([two.difference(rock.buffer(0.2)), rock], 1)):
        made = [p.region for p in _strict(order, smallest=1, patch=1)]
        assert made[0].buffer(_GAP - 0.002).intersection(made[1]).area < 1e-3
        assert alone.difference(made[at].buffer(0.3)).area < 0.05
    taken = box(24.3, 0, 24.5, 60)
    beside = _strict([two], keep_out=taken, smallest=1, patch=1)[0].region
    assert len(parts(beside)) == 2 and beside.intersection(taken).area < 1e-6
    at_edge = _strict([_disc(20, 0.2, 4).union(_disc(28.8, 0.2, 4))], 1, smallest=1, patch=1)[0].region
    assert at_edge.difference(box(1 + _GAP, 1 + _GAP, 59 - _GAP, 59 - _GAP)).area < 1e-6
    assert len(parts(at_edge)) == 2


# ---------------------------------------------------------------------------
# The weighted step
# ---------------------------------------------------------------------------


def _vote(regions, least=10, fixed=EMPTY):
    return weighted_areas(regions, _MAP, _WIDTH, [least] * len(regions), fixed)


def _both(regions, edge=0, least=10, fixed=None, patch=10.0):
    voted = _vote(regions, least, fixed or EMPTY)
    return part_regions([
        PartElement(v, _GAP, keep_out=fixed, smallest=least, raw=raw) for v, raw in zip(voted, regions)
    ], _WIDTH, _MAP, edge, patch)


def _comb(wide, gap, n=20, x=10, y=10):
    return unary_union([box(x + i * (wide + gap), y, x + i * (wide + gap) + wide, y + 15) for i in range(n)])


def test_dense_strips_become_one_piece():
    dense, around = _comb(0.6, 0.4), box(10, 10, 29.6, 25)
    voted, = _vote([dense])
    assert len(parts(voted)) == 1 and 0.8 * around.area < voted.area < around.area
    assert voted.difference(mitred(around, 0.3)).is_empty
    even = _comb(0.5, 0.5)
    made, = _both([even])
    assert len(parts(made.region)) == 1 and even.area < made.region.area < 293 and made.lost < 0.4
    assert _vote([_comb(0.3, 0.9)])[0].is_empty
    assert _vote([box(10, 30, 40, 30.5)])[0].is_empty
    lone, = _both([box(10, 30, 40, 31)])
    assert lone.region.is_empty and lone.lost == 1


def test_big_square_stays():
    square = box(10, 10, 40, 40)
    for region in (_vote([square])[0], _both([square])[0].region):
        assert abs(region.area / 900 - 1) < 0.03, region.area


def test_small_pieces_and_holes():
    shape = unary_union([
        box(5, 5, 8, 8), box(5, 20, 10, 24),
        box(20, 20, 40, 40).difference(box(23, 23, 26, 26)).difference(box(30, 30, 36, 36)),
    ])
    for region in (_vote([shape])[0], _both([shape])[0].region):
        assert not _has(region, 6.5, 6.5) and _has(region, 7.5, 22)
        assert _has(region, 24.5, 24.5) and not _has(region, 33, 33)
    for region in (_vote([shape], 25)[0], _both([shape], least=25)[0].region):
        assert not _has(region, 7.5, 22) and _has(region, 22, 22)
    fine = box(5, 5, 7.65, 7.65).union(box(20, 20, 40, 40).difference(box(28, 28, 31, 31)))
    at5, at10 = _both([fine], least=5, patch=5)[0].region, _both([fine])[0].region
    assert _has(at5, 6.3, 6.3) and not _has(at5, 29.5, 29.5)
    assert not _has(at10, 6.3, 6.3) and _has(at10, 29.5, 29.5)
    assert _has(_both([box(5, 5, 6.6, 6.6)], least=0, patch=0)[0].region, 5.8, 5.8)


def test_water_takes_no_part():
    river = box(0, 29.5, 60, 30.5)
    rock = box(10, 20, 30, 40).union(_comb(0.6, 0.4, 20, 35, 22)).difference(river)
    voted, = _vote([rock], fixed=river)
    assert voted.intersection(river).area < 1e-6
    assert all(_has(voted, x, y) for x, y in ((20, 25), (20, 35), (45, 26), (45, 34)))
    assert _both([rock], fixed=river)[0].region.intersection(river).area < 1e-6


def test_two_elements_share_what_is_between():
    forest = box(5, 10, 25, 50).union(_comb(0.5, 1.5, 8, 25, 20))
    rock = box(41, 10, 55, 50).union(_comb(0.5, 1.5, 8, 26, 20))
    a, b = _vote([forest, rock])
    assert a.intersection(b).area < 0.01 and _has(a, 15, 30) and _has(b, 48, 30)
    made = [p.region for p in _both([forest, rock])]
    assert made[0].buffer(_GAP - 0.002).intersection(made[1]).area < 1e-3
    assert all(len(parts(r)) == 1 and not _thin_spots(r, 0.95 * _WIDTH) for r in made)


def test_nothing_to_do():
    square = box(10, 10, 40, 40)
    a, b = _vote([EMPTY, square])
    assert a.is_empty and abs(b.area - 900) < 27
    assert _vote([EMPTY])[0].is_empty
    assert weighted_areas([square], _MAP, 0, [0])[0].equals(square)


# ---------------------------------------------------------------------------
# Ski slopes
# ---------------------------------------------------------------------------

_SKI_GAP = 0.2
_SKI_MAP = box(-50, -50, 50, 50)


def _fill(lines, areas=None, smallest=10, joined=True):
    return fill_ski_gaps(lines, areas, _SKI_MAP, _WIDTH, smallest, _SKI_GAP, 0.12, joined)


def _ladder(apart):
    """Two upright slopes *apart* mm apart, with a third across each end."""
    other = unary_union([
        box(1.2 + apart, 0, 2.4 + apart, 20), box(0, 20, 2.4 + apart, 21.2), box(0, -1.2, 2.4 + apart, 0)])
    return [("SKIADVANCED", box(0, 0, 1.2, 20)), ("SKISLOPE", other)]


def test_narrow_ski_gaps_are_filled():
    for apart in (0.15, 0.5, 1.1):
        _near(sum(r.area for r in _fill(_ladder(apart))[0].values()), apart * 20, apart, 0.3)
    assert not _fill(_ladder(1.3))[0] and not _fill(_ladder(3))[0]


def test_longer_edge_gets_the_ski_gap():
    long, short = box(0, 0, 1.2, 20), box(1.8, 0, 3, 20)
    ends = box(0, 20, 3, 21.2).union(box(0, -1.2, 3, 0))
    assert list(_fill([("SKIADVANCED", long), ("SKISLOPE", short.union(ends))])[0]) == ["SKISLOPE"]
    assert list(_fill([("SKILIFT", short.union(ends)), ("SKISLOPE", long)])[0]) == ["SKISLOPE"]
    assert list(_fill([("SKILIFT", unary_union([short, ends, long]))])[0]) == ["SKILIFT"]
    lines, areas = _fill([("SKILIFT", long.union(ends))], short)
    assert not lines
    _near(areas.area, 12, "beside slope areas", 0.3)
    lines, areas = _fill([("SKISLOPE", long), ("SKIADVANCED", ends)], short)
    assert list(lines) == ["SKISLOPE"] and areas.is_empty


def test_small_ski_holes():
    def hole(side):
        return [("SKISLOPE", box(0, 0, 10, 10).difference(box(4, 4, 4 + side, 4 + side)))]

    assert _fill(hole(2))[0] and not _fill(hole(2.4))[0] and not _fill(hole(2), smallest=1)[0]
    _near(_fill(hole(0.3))[0]["SKISLOPE"].area, 0.09, "only room for the gap", 0.02)


def test_separate_ski_pieces_keep_their_gap():
    for apart in (0.5, 1.1):
        lines = _ladder(apart)
        got = _fill(lines, joined=False)[0]
        left = box(1.2, 1, 1.2 + apart, 19)
        for kind, region in lines:
            left = left.difference(region.union(got.get(kind, EMPTY)))
        _near(left.area, _SKI_GAP * 18, apart, 0.2)
        assert got["SKISLOPE"].intersection(mitred(lines[0][1], _SKI_GAP - 0.01)).area < 0.01


def test_ski_crossing_and_map_edge_change_nothing():
    across = ("SKISLOPE", box(-10, 0, 10, 1.2))
    assert not _fill([across])[0]
    assert not _fill([across, ("SKIADVANCED", box(0, -10, 1.2, 10))])[0]
    assert not _fill([("SKISLOPE", box(48.3, -20, 49.5, 20))])[0]


def test_no_gray_in_the_corners():
    lines, mapped = box(0, 0, 20, 1.2).union(box(0, 0, 1.2, 20)), box(10, 1.2, 14, 4)
    corner = box(1.2, 1.2, 3, 3)
    beside = unary_union([box(9.7, 1.2, 10, 4), box(14, 1.2, 14.3, 4), box(9.7, 4, 14.3, 4.3)])
    out = without_corners(unary_union([mapped, corner, beside]), mapped, lines)
    _near(out.intersection(box(1, 1, 5, 5)).area, 0, "corner")
    _near(out.area, mapped.area + beside.area, "the rest", 0.1)
    _near(without_corners(mapped, mapped, lines).area, mapped.area, "nothing added")
    _near(without_corners(corner, box(40, 40, 41, 41), lines).area, 0, "all added")


def test_one_ski_piece_is_shared_among_its_colors():
    a, b = box(0, 0, 20, 1.2), box(10, -10, 11.2, 10)
    whole = a.union(b)
    shared = dict(share_colors(whole, [("SKILIFT", a), ("SKISLOPE", b)]))
    _near(shared["SKILIFT"].area, a.area, "the first has the crossing")
    _near(sum(p.area for p in shared.values()), whole.area, "all of it")
    # 0.1 mm of slope area between two slopes goes to one of them; 3 mm stay.
    left = box(0, 1.2, 20, 1.3).union(box(0, 1.3, 20, 4.3)).difference(box(0, 1.3, 20, 1.32))
    own, runs = fill_slivers(a, left, [("SKISLOPE", a)])
    _near(own.area, a.area + 2, "the sliver", 0.2)
    _near(runs[0][1].area, own.area, "in its color", 0.2)


def test_slope_areas_and_resorts_share_a_region():
    region, slopes, line = box(0, 0, 20, 10), box(-1, -1, 10, 11), box(9, -1, 9.9, 11)
    gray, resort = split_areas(region, slopes, line)
    _near(gray.area + resort.area, 200, "all of it")
    assert gray.intersection(resort).area < 1e-6
    # The 0.1 mm of slope area right of the line are too narrow for a color.
    assert not gray.intersects(box(9.95, 1, 10.2, 9)), gray.bounds


for _name, _test in list(globals().items()):
    if _name.startswith("test_") and callable(_test):
        _run(_name, _test)

print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    raise SystemExit(1)
