"""Paint / Multi Extruder roads have a level top across their width, like
the extruded trail, and still sit on the terrain.

  blender --background --factory-startup --python-exit-code 1 -P tests/test_road_level.py
"""
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from TrailPrint3D.utils.osm import roads  # noqa: E402

# Real maps sit hundreds of km from the world origin.
OX, OY = -232837.0, 109865.0
HEIGHT = 0.4
HALF_WIDTH = 0.5


def _terrain(slope_x=0.5, slope_y=0.0, step=0.25, half=4.0):
    """Triangulated plane z = slope_x * x + slope_y * y (x, y relative to
    OX, OY), as _triangulated_terrain_faces returns it."""
    n = int(2 * half / step)
    tris = []

    def p(i, j):
        x, y = -half + i * step, -half + j * step
        return (OX + x, OY + y, slope_x * x + slope_y * y)

    for i in range(n):
        for j in range(n):
            a, b, c, d = p(i, j), p(i + 1, j), p(i + 1, j + 1), p(i, j + 1)
            tris += [(a, b, c), (a, c, d)]
    return tris


def _road():
    """A road along Y, HALF_WIDTH either side of x = 0."""
    from shapely.geometry import box

    return box(OX - HALF_WIDTH, OY - 3.0, OX + HALF_WIDTH, OY + 3.0)


def _ground(x, y, slope_x=0.5, slope_y=0.0):
    return slope_x * (x - OX) + slope_y * (y - OY)


def test_top_is_level_across_a_side_slope():
    tris = _terrain()
    verts, faces = roads.roads_geometry_for_polygon(
        _road(), tris, HEIGHT, 2 * HALF_WIDTH)
    assert verts and faces
    n = len(verts) // 2
    top, bottom = verts[:n], verts[n:]
    # Bottom on the terrain.
    for x, y, z in bottom:
        assert abs(z - _ground(x, y)) < 1e-6, (x, y, z)
    # Top: close to level across the road (the ground rises by 0.5 mm) ...
    zs = [z for _x, y, z in top if abs(y - OY) < 2.0]
    assert max(zs) - min(zs) < 0.15, (min(zs), max(zs))
    # ... and never thinner than HEIGHT.
    for (x, y, zt), (_bx, _by, zb) in zip(top, bottom):
        assert zt - zb >= HEIGHT - 1e-6


def test_top_follows_the_slope_along_the_road():
    tris = _terrain(slope_x=0.0, slope_y=0.3)
    verts, _faces = roads.roads_geometry_for_polygon(
        _road(), tris, HEIGHT, 2 * HALF_WIDTH)
    n = len(verts) // 2
    top = verts[:n]
    lo = min(z for _x, _y, z in top)
    hi = max(z for _x, _y, z in top)
    assert hi - lo > 1.0, (lo, hi)  # still climbs with the road
    for x, y, z in top:
        g = _ground(x, y, 0.0, 0.3)
        # Raised by at most the slope over one road width.
        assert HEIGHT - 1e-6 <= z - g <= HEIGHT + 0.3 * 2 * HALF_WIDTH + 1e-3, (y, z - g)


def test_bumpy_ground_gives_a_smooth_top():
    """Every bump would be a facet of the road. The top never goes below the
    ground + HEIGHT and barely bends between neighboring points."""
    import math

    def z(x, y):
        return 5 + 0.25 * math.sin(4 * x) * math.cos(3.3 * y) + 0.1 * math.sin(9 * x + 7 * y)

    tris = [tuple((x, y, z(x - OX, y - OY)) for x, y, _z in tri) for tri in _terrain(step=0.2)]
    bend = {}
    for radius in (0.0, 2 * HALF_WIDTH):
        verts, faces = roads.roads_geometry_for_polygon(_road(), tris, HEIGHT, radius)
        n = len(verts) // 2
        for (x, y, top), (_x, _y, bottom) in zip(verts[:n], verts[n:]):
            assert top - bottom >= HEIGHT - 1e-6
        slopes = []
        for face in faces:
            if len(face) == 3 and max(face) < n:
                a, b, c = (verts[i] for i in face)
                u, v = [b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]
                nx, ny, nz = u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]
                if abs(nz) > 1e-4:
                    slopes.append((abs(nz), math.hypot(nx, ny) / abs(nz)))
        bend[radius] = sum(a * s for a, s in slopes) / sum(a for a, _s in slopes)
    assert bend[2 * HALF_WIDTH] < 0.25 * bend[0.0], bend


def test_puzzle_pieces_roads_meet_at_the_seam():
    """Two pieces split across the road at y = OY: each piece's road is
    leveled against the whole road, so the tops agree along the seam."""
    from shapely.geometry import box

    tris = _terrain(slope_x=0.5, slope_y=0.3)
    road = _road()
    tops = []
    for piece in (box(OX - 9, OY - 9, OX + 9, OY), box(OX - 9, OY, OX + 9, OY + 9)):
        verts, _faces = roads.roads_geometry_for_polygon(
            road.intersection(piece), tris, HEIGHT, 2 * HALF_WIDTH, road)
        n = len(verts) // 2
        # The seam edge (pinched parts are pulled 1 um apart).
        tops.append({round(x - OX, 2): z for x, y, z in verts[:n] if abs(y - OY) < 3e-3})
    shared = set(tops[0]) & set(tops[1])
    assert shared, tops
    for x in shared:
        # The two seam vertices are 2 um apart: equal within that.
        assert abs(tops[0][x] - tops[1][x]) < 5e-3, (x, tops[0][x], tops[1][x])


def test_no_radius_keeps_the_old_terrain_following_top():
    tris = _terrain()
    verts, _faces = roads.roads_geometry_for_polygon(_road(), tris, HEIGHT)
    n = len(verts) // 2
    for x, y, z in verts[:n]:
        assert abs(z - (_ground(x, y) + HEIGHT)) < 1e-6


failed = 0
for name, fn in list(globals().items()):
    if name.startswith("test_") and callable(fn):
        try:
            fn()
            print("  PASS ", name)
        except Exception:
            failed += 1
            traceback.print_exc()
            print("  FAIL ", name)
sys.exit(1 if failed else 0)
