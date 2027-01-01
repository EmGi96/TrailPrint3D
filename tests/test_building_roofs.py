"""Tests (offline) for sloped roofs on any building outline:
utils/osm/skeleton.py and the roofs utils/osm/buildings.py puts on it.

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_building_roofs.py
"""

import math
import os
import sys
import traceback
from collections import Counter

import bpy  # type: ignore
import numpy as np  # type: ignore
from shapely import affinity
from shapely.geometry import Polygon, box

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D.utils import geometry2d as g2d
from TrailPrint3D.utils.osm.buildings import _append_building
from TrailPrint3D.utils.osm.skeleton import clean_rings, straight_skeleton

g2d._require_shapely()

_passed = 0
_failed = 0

_HEIGHT, _ROOF = 4.0, 1.5
_WALL = _HEIGHT - _ROOF
_KINDS = ("gabled", "hipped", "half-hipped", "gambrel", "mansard", "round")

_RECT = box(0, 0, 6, 3)
_SQUARE = box(0, 0, 3, 3)
_L = Polygon([(0, 0), (8, 0), (8, 2), (3, 2), (3, 7), (0, 7)])
_U = Polygon([(0, 0), (7, 0), (7, 6), (5, 6), (5, 2), (2, 2), (2, 6), (0, 6)])
_COURTYARD = box(0, 0, 8, 7).difference(box(2, 2.5, 5.5, 5))
_CROOKED = Polygon([(0, 0), (5, 0.4), (7, 3), (4.2, 3.4), (4.6, 6), (1, 5.2)])
_SHAPES = {
    "rectangle": _RECT, "square": _SQUARE, "L": _L, "U": _U,
    "courtyard": _COURTYARD, "crooked": _CROOKED,
}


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


def _build(poly, shape, height=_HEIGHT, roof=_ROOF, **options):
    verts, faces = [], []
    _append_building(
        poly, height, lambda xs, _ys: np.zeros(len(xs)), verts, faces,
        roof_shape=shape, roof_height=roof, **options,
    )
    return verts, faces


def _assert_closed(verts, faces, what):
    edges = Counter()
    for f in faces:
        edges.update(zip(f, f[1:] + f[:1]))
    assert faces, what
    assert all(n == 1 and edges[b, a] == 1 for (a, b), n in edges.items()), what


def _roof_z(verts, faces, x, y):
    """Highest point of the solid above (x, y)."""
    top = -math.inf
    for f in faces:
        for i in range(1, len(f) - 1):
            a, b, c = (verts[f[k]] for k in (0, i, i + 1))
            det = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
            if abs(det) < 1e-9:
                continue
            u = ((x - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (y - a[1])) / det
            v = ((b[0] - a[0]) * (y - a[1]) - (x - a[0]) * (b[1] - a[1])) / det
            if min(u, v, 1 - u - v) >= -1e-9:
                top = max(top, a[2] + u * (b[2] - a[2]) + v * (c[2] - a[2]))
    return top


def _near(a, b, what=""):
    assert abs(a - b) < 1e-3, (what, a, b)


def test_every_roof_on_every_outline_is_a_closed_solid():
    for name, base in _SHAPES.items():
        for angle, offset in ((0, 0), (31, 15000)):
            poly = affinity.translate(affinity.rotate(base, angle), offset, offset)
            for kind in (*_KINDS, "dome", "pyramidal"):
                what = (name, angle, kind)
                verts, faces = _build(poly, kind)
                _assert_closed(verts, faces, what)
                _near(max(v[2] for v in verts), _HEIGHT, what)
                # A real roof, not the flat cap.
                assert len({round(v[2], 6) for v in verts}) > 2, what


def test_wings_get_lower_ridges_at_the_same_slope():
    for kind in ("gabled", "hipped"):
        solid = _build(_L, kind)
        # The wings are 3 and 2 wide; the widest spot is where they meet.
        t_max = max(v[2] for v in straight_skeleton([list(_L.exterior.coords)[:-1]]).verts)
        slope = _ROOF / t_max
        _near(_roof_z(*solid, 5.5, 1.0), _WALL + slope * 1.0, kind)
        _near(_roof_z(*solid, 5.5, 0.5), _WALL + slope * 0.5, kind)
        _near(_roof_z(*solid, 1.5, 5.0), _WALL + slope * 1.5, kind)


def test_gables_are_vertical_and_hips_are_not():
    # Middle of the short end: the ridge reaches it only with a gable.
    ridge = {kind: _roof_z(*_build(_RECT, kind), 0.001, 1.5) for kind in _KINDS}
    for kind in ("gabled", "gambrel", "round"):
        _near(ridge[kind], _HEIGHT, kind)
    assert ridge["hipped"] < _WALL + 0.01 and ridge["mansard"] < _WALL + 0.01, ridge
    # Half-hipped: the wall ends halfway up, the rest slopes back.
    half = _build(_RECT, "half-hipped")
    assert abs(ridge["half-hipped"] - (_WALL + _ROOF / 2)) < 0.01, ridge
    _near(_roof_z(*half, 0.375, 1.5), _WALL + _ROOF * 0.75, "half-hipped")
    _near(_roof_z(*half, 0.75, 1.5), _HEIGHT, "half-hipped")


def test_profiles():
    # A quarter of the way from the eave to the ridge of a 3 wide house.
    y = 0.375
    for kind, share in (
        ("gabled", 0.25), ("mansard", 0.65 + 0.35 * 0.05 / 0.8), ("gambrel", 0.5),
        # Straight between the arc's points at 0.15 and 0.3.
        ("round", math.sqrt(1 - 0.85**2) / 3 + math.sqrt(1 - 0.7**2) * 2 / 3),
    ):
        _near(_roof_z(*_build(_RECT, kind), 3, y), _WALL + _ROOF * share, kind)


def test_square_gets_a_ridge_and_across_turns_it():
    solid = _build(_SQUARE, "gabled")
    ends = sorted(_roof_z(*solid, x, y) for x, y in ((0.001, 1.5), (1.5, 0.001)))
    assert ends[0] < _WALL + 0.01 and ends[1] > _HEIGHT - 0.01, ends
    across = _build(_RECT, "gabled", roof_orientation="across")
    _assert_closed(*across, "across")
    _near(_roof_z(*across, 3, 0.001), _HEIGHT, "across")
    _near(_roof_z(*across, 1.5, 1.5), _WALL + _ROOF / 2, "across")


def test_spellings():
    for spelling, kind in (
        ("Hip", "hipped"), ("side_hipped", "hipped"), ("saltbox", "gabled"),
        ("half_hipped", "half-hipped"), ("cone", "pyramidal"),
    ):
        assert _build(_RECT, spelling) == _build(_RECT, kind), spelling


def test_a_roof_never_goes_above_the_buildings_height():
    # A part from 3 to 4 with a roof tagged higher than that.
    for kind in _KINDS:
        verts, faces = _build(_L, kind, roof=2.5, z_min_offset=3.0)
        _assert_closed(verts, faces, kind)
        _near(max(v[2] for v in verts), _HEIGHT, kind)


def test_flat_and_hopeless_outlines_stay_flat():
    detailed = Polygon([
        ((5 + i % 2) * math.cos(math.pi * i / 250), (5 + i % 2) * math.sin(math.pi * i / 250))
        for i in range(500)
    ])
    for poly, kind in ((_L, None), (_L, "something_else"), (detailed, "hipped")):
        verts, faces = _build(poly, kind)
        _assert_closed(verts, faces, kind)
        assert {v[2] for v in verts} == {0.0, _HEIGHT}, kind
    verts, _faces = _build(_L, "gabled", roof=0.0)
    assert {v[2] for v in verts} == {0.0, _HEIGHT}


def test_courtyards_touching_in_a_point_stay_closed():
    outer = box(0, 0, 9, 7)
    at_wall = Polygon([(4, 0), (6, 2), (4, 4), (2, 2)])  # its corner is on the outer wall
    at_corner = Polygon([(0, 0), (3, 1), (1, 3)])
    pair = (box(2, 2, 4, 4), box(4, 4, 6, 6))  # two meet at a corner
    for name, holes in (("wall", [at_wall]), ("corner", [at_corner]), ("pair", pair)):
        poly = Polygon(outer.exterior, [h.exterior for h in holes])
        assert poly.is_valid, name
        for kind in (None, *_KINDS, "skillion", "pyramidal", "dome"):
            verts, faces = _build(poly, kind)
            _assert_closed(*_welded(verts, faces), f"{name} {kind}")
            xs, ys = [v[0] for v in verts], [v[1] for v in verts]
            assert (min(xs), min(ys), max(xs), max(ys)) == outer.bounds, name


def test_a_spike_without_width_goes():
    # What cutting a footprint can leave: a courtyard corner twice, a hair apart.
    yard = [(2, 2), (4, 2), (4 + 1e-14, 2), (5, 2.5), (4, 2 + 1e-14), (4, 4), (2, 4)]
    poly = Polygon(box(0, 0, 9, 7).exterior, [yard])
    for kind in (None, *_KINDS):
        _assert_closed(*_welded(*_build(poly, kind)), kind)


def _welded(verts, faces):
    ids = {}
    of = [ids.setdefault(tuple(round(c, 5) for c in v), len(ids)) for v in verts]
    return list(ids), [[of[i] for i in f] for f in faces]


def test_skeleton_covers_the_outline():
    for name, poly in _SHAPES.items():
        poly = g2d.orient(poly)
        rings = [list(r.coords)[:-1] for r in (poly.exterior, *poly.interiors)]
        rings = clean_rings(rings, 1e-4)
        for breaks in ((), (0.3, 0.9)):
            sk = straight_skeleton(rings, breaks)
            area = sum(Polygon([sk.verts[i][:2] for i in ids]).area for _line, ids in sk.pieces)
            _near(area, poly.area, name)
    assert clean_rings([[(0, 0), (1, 0), (2, 0)]], 1e-4) is None


for _name, _test in list(globals().items()):
    if _name.startswith("test_") and callable(_test):
        _run(_name, _test)

print(f"\n{_passed} passed, {_failed} failed")
if _failed:
    raise SystemExit(1)
