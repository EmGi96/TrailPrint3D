"""Tests for the extruded trail style (utils/mesh_ops.extruded_trail_strip).

Builds a synthetic sloped map solid and checks that the strip:
  - is a closed (manifold) mesh and leaves the map itself uncut
  - is clipped to the map's outline
  - has its bottom on the terrain, EXTRUDED_TRAIL_EMBED mm into it
  - has a top that is level across the trail's width, above the terrain
  - leaves out an `exclude` footprint (crossing trails)

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_extruded_trail.py
"""

import math
import os
import sys
import traceback

import bmesh  # type: ignore
import bpy  # type: ignore
from mathutils import Vector  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D.utils import geometry2d as g2d  # noqa: E402
from TrailPrint3D.utils import mesh_ops  # noqa: E402

_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception as e:  # noqa: BLE001 - keep the runner going
        print(f"  FAIL  {name} - exception occurred: {e}")
        traceback.print_exc()
        _failed += 1


def _assert_all_passed():
    print(f"\n{'=' * 60}")
    print(f"  {_passed} passed, {_failed} failed")
    print(f"{'=' * 60}\n")
    if _failed:
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

HALF = 20.0  # map spans -HALF..HALF in X and Y


def _terrain_z(x, y):
    # Hills plus a steady side slope in X, so a trail running along Y has
    # terrain that clearly isn't level across its width.
    return 4.0 + 1.5 * math.sin(x / 6.0) * math.cos(y / 8.0) + 0.3 * x / HALF * 4.0


def _clear_scene():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    bpy.context.scene.cursor.location = (0.0, 0.0, 0.0)


def _make_map():
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=80, y_segments=80, size=HALF)
    for v in bm.verts:
        v.co.z = _terrain_z(v.co.x, v.co.y)
    ret = bmesh.ops.extrude_face_region(bm, geom=bm.faces[:])
    for v in [g for g in ret["geom"] if isinstance(g, bmesh.types.BMVert)]:
        v.co.z = 0.0
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new("TestMap")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("TestMap", mesh)
    bpy.context.collection.objects.link(obj)
    obj["Object type"] = "MAP"
    return obj


def _make_trail(points, name="Test_Trail"):
    cd = bpy.data.curves.new(name, type="CURVE")
    cd.dimensions = "3D"
    sp = cd.splines.new("POLY")
    sp.points.add(len(points) - 1)
    for i, (x, y) in enumerate(points):
        sp.points[i].co = (x, y, _terrain_z(x, y), 1.0)
    cd.bevel_depth = 0.6
    obj = bpy.data.objects.new(name, cd)
    bpy.context.collection.objects.link(obj)
    return obj


def _straight_trail_points():
    # Along Y at x=3, running past both map edges.
    return [(3.0, -30.0 + i) for i in range(61)]


def _is_manifold(mesh):
    bm = bmesh.new()
    bm.from_mesh(mesh)
    ok = all(len(e.link_faces) == 2 for e in bm.edges)
    bm.free()
    return ok


def _island_volumes(obj):
    """Signed volume of every connected piece of OBJ (negative = inside-out),
    in double precision relative to each piece, so it holds far from the
    world origin."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.transform(obj.matrix_world)
    seen = set()
    volumes = []
    for start in bm.faces:
        if start in seen:
            continue
        island, stack = [], [start]
        seen.add(start)
        while stack:
            f = stack.pop()
            island.append(f)
            for e in f.edges:
                for g in e.link_faces:
                    if g not in seen:
                        seen.add(g)
                        stack.append(g)
        o = island[0].verts[0].co.copy()
        vol = 0.0
        for f in island:
            co = [tuple(float(c) for c in (v.co - o)) for v in f.verts]
            for i in range(1, len(co) - 1):
                a, b, c = co[0], co[i], co[i + 1]
                vol += (
                    a[0] * (b[1] * c[2] - b[2] * c[1])
                    + a[1] * (b[2] * c[0] - b[0] * c[2])
                    + a[2] * (b[0] * c[1] - b[1] * c[0])
                )
        volumes.append(vol / 6.0)
    bm.free()
    return volumes


def _build(points=None, exclude=None):
    _clear_scene()
    tp3d = bpy.context.scene.tp3d
    tp3d.pathThickness = 1.2
    tp3d.trailHeight = 0.6
    map_obj = _make_map()
    trail = _make_trail(points or _straight_trail_points())
    result = mesh_ops.extruded_trail_strip(trail, map_obj, exclude=exclude)
    return map_obj, result


def _ray_down(obj, x, y):
    mw_inv = obj.matrix_world.inverted()
    ok, loc, _n, _i = obj.ray_cast(mw_inv @ Vector((x, y, 100.0)), Vector((0.0, 0.0, -1.0)))
    return (obj.matrix_world @ loc).z if ok else None


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_builds_closed_mesh_and_leaves_map_uncut():
    map_obj, result = _build()
    n_map = len(map_obj.data.vertices)
    assert result is not None, "no strip built"
    strip, ribbon = result
    assert strip.type == "MESH", strip.type
    assert len(strip.data.polygons) > 0
    assert _is_manifold(strip.data), "strip is not closed"
    assert all(v > 0 for v in _island_volumes(strip)), "strip is inside-out"
    assert not ribbon.is_empty
    assert len(map_obj.data.vertices) == n_map, "map was modified"


def test_clipped_to_map_outline():
    _map, (strip, _r) = _build()
    mw = strip.matrix_world
    ys = [(mw @ v.co).y for v in strip.data.vertices]
    assert max(ys) <= HALF + 1e-3 and min(ys) >= -HALF - 1e-3, (min(ys), max(ys))
    assert max(ys) > HALF - 0.1 and min(ys) < -HALF + 0.1, "strip doesn't reach the edges"


def _single_extruder_piece(own_z, edge=None):
    """The Single Extruder trail piece with Snap Trail to Terrain off, its
    curve at OWN_Z(y); returns (map, piece, groove cutter)."""
    _clear_scene()
    tp3d = bpy.context.scene.tp3d
    tp3d.pathThickness = 1.2
    tp3d.tolerance = 0.2
    tp3d.minThickness = 2.0
    tp3d.singleColorModeHeight = 0.4
    map_obj = _make_map()
    trail = _make_trail([(3.0, -30.0 + 6 * i) for i in range(11)])  # points 6 mm apart
    for p in trail.data.splines[0].points:
        p.co.z = own_z(p.co.y)
    under = map_obj.copy()
    under.data = map_obj.data.copy()
    bpy.context.collection.objects.link(under)
    tp3d.overwritePathElevation = False
    try:
        piece, cutter, _r = mesh_ops.single_color_mode_curve(trail, map_obj, True, 1, under, edge=edge)
    finally:
        tp3d.overwritePathElevation = True
    bpy.data.objects.remove(under, do_unlink=True)
    return map_obj, piece, cutter


def test_single_extruder_piece_at_its_own_elevation():
    """Snap Trail to Terrain off: a wall up to the trail's own elevation plus
    Trail Height, measured between its points; on the ground elsewhere."""
    def own_z(y):
        return 12.0 + y / 2 if y > -6 else 0.0  # a flight from -6 on, buried before

    _map, piece, cutter = _single_extruder_piece(own_z)
    assert _is_manifold(piece.data)
    assert all(v > 0 for v in _island_volumes(piece))
    for y in (3.0, 9.0, 15.0):  # between the points, too
        assert abs(_ray_down(piece, 3.0, y) - (12.0 + y / 2 + 0.4)) < 0.05, y
    for y in (-18.0, -13.0):
        assert abs(_ray_down(piece, 3.0, y) - (_terrain_z(3.0, y) + 0.4)) < 0.1, y
    co = [(piece.matrix_world @ v.co) for v in piece.data.vertices]
    bottom = min(c.z for c in co)
    ground = min(_terrain_z(3.0, y / 4) for y in range(-80, 81))
    assert abs(bottom - (ground - 1.0)) < 0.1, (bottom, ground)  # not from the buried curve
    assert max(c.x for c in co) < 3.0 + 0.65
    assert max((cutter.matrix_world @ v.co).z for v in cutter.data.vertices) > max(c.z for c in co)


def test_single_extruder_piece_without_elevation_follows_the_ground():
    from TrailPrint3D.progress import WarningsOverlay

    WarningsOverlay.clear()
    _map, piece, _c = _single_extruder_piece(lambda y: 0.0)
    for y in (-13.0, 0.0, 13.0):
        assert abs(_ray_down(piece, 3.0, y) - (_terrain_z(3.0, y) + 0.4)) < 0.1, y
    assert any("no elevation data" in m for m, _i in WarningsOverlay._messages)


def test_higher_pass_counts_at_a_crossing():
    _clear_scene()
    trail = _make_trail([(-10, 0), (10, 0), (10, 10), (0, 10), (0, -10)])
    for p, z in zip(trail.data.splines[0].points, (5, 5, 5, 9, 9)):
        p.co.z = z
    z_at = mesh_ops._trail_curve_z_lookup(trail, 0.0, 0.0, 0.0, 1.0)
    assert abs(z_at(0, 0) - 9) < 1e-6 and abs(z_at(-5, 0.2) - 5) < 1e-6
    assert abs(z_at(5, 10) - 7) < 1e-6
    assert z_at(-5, 5) is None


def test_bottom_embedded_and_top_above_terrain():
    map_obj, (strip, _r) = _build()
    mw = strip.matrix_world
    embed = mesh_ops.EXTRUDED_TRAIL_EMBED
    n_bottom = n_top = 0
    for v in strip.data.vertices:
        w = mw @ v.co
        ground = _ray_down(map_obj, w.x, w.y)
        if ground is None:
            continue
        # 0.01: the map's non-planar grid quads may be split along the other
        # diagonal than the strip's triangulation picks.
        if abs(w.z - (ground - embed)) < 0.01:
            n_bottom += 1
        else:
            assert w.z >= ground + 0.6 * 0.5 - 1e-3, f"top too low at {w[:]}: ground {ground}"
            n_top += 1
    assert n_bottom > 0 and n_top > 0, (n_bottom, n_top)


def test_top_level_across_width():
    map_obj, (strip, _r) = _build()
    worst_top = 0.0
    worst_ground = 0.0
    for y in (-15.0, -7.5, 0.0, 6.0, 14.0):
        tops = [_ray_down(strip, 3.0 + dx, y) for dx in (-0.45, 0.0, 0.45)]
        grounds = [_ray_down(map_obj, 3.0 + dx, y) for dx in (-0.45, 0.0, 0.45)]
        assert None not in tops, (y, tops)
        worst_top = max(worst_top, max(tops) - min(tops))
        worst_ground = max(worst_ground, max(grounds) - min(grounds))
        # Height is measured from the highest terrain point across the width.
        assert min(tops) >= max(grounds) + 0.6 - 0.05, (y, tops, grounds)
    assert worst_ground > 0.05, f"fixture terrain is too flat across ({worst_ground})"
    assert worst_top < 0.02, f"top not level across the width: spread {worst_top}"


def _build_flying(follow, igc=False):
    """Straight trail whose own elevation is 5 mm above the terrain for
    |y| < 6 (an unsnapped flight) and below it elsewhere. IGC: tag it as
    built from an IGC file."""
    _clear_scene()
    tp3d = bpy.context.scene.tp3d
    tp3d.pathThickness = 1.2
    tp3d.trailHeight = 0.6
    map_obj = _make_map()
    trail = _make_trail(_straight_trail_points())
    for p in trail.data.splines[0].points:
        x, y = p.co.x, p.co.y
        p.co.z = _terrain_z(x, y) + (5.0 if abs(y) < 6.0 else -2.0)
    if igc:
        from TrailPrint3D.utils import io_gpx

        io_gpx.mark_trail_source(trail, "C:/flights/Flight.IGC")
    result = mesh_ops.extruded_trail_strip(trail, map_obj, follow_curve_z=follow)
    return map_obj, result


def test_unsnapped_trail_stands_on_its_own_elevation():
    map_obj, (strip, _r) = _build_flying(True)
    for y in (-2.0, 0.0, 3.0):
        top = _ray_down(strip, 3.0, y)
        ground = max(_ray_down(map_obj, 3.0 + dx, y) for dx in (-0.45, 0.0, 0.45))
        # Smoothing along the trail rounds the plateau a little.
        assert abs(top - (_terrain_z(3.0, y) + 5.0 + 0.6)) < 0.5, (y, top, ground)
    # Where the trail's own elevation is below the terrain, it stands on that.
    for y in (-15.0, 14.0):
        top = _ray_down(strip, 3.0, y)
        ground = max(_ray_down(map_obj, 3.0 + dx, y) for dx in (-0.45, 0.0, 0.45))
        assert abs(top - (ground + 0.6)) < 0.05, (y, top, ground)
    assert _is_manifold(strip.data), "strip is not closed"
    assert all(v > 0 for v in _island_volumes(strip)), "strip is inside-out"


def test_snapped_trail_ignores_its_own_elevation():
    map_obj, (strip, _r) = _build_flying(False)
    top = _ray_down(strip, 3.0, 0.0)
    ground = max(_ray_down(map_obj, 3.0 + dx, 0.0) for dx in (-0.45, 0.0, 0.45))
    assert abs(top - (ground + 0.6)) < 0.05, (top, ground)


def test_igc_trail_follows_own_elevation_even_when_snapping():
    map_obj, (strip, _r) = _build_flying(False, igc=True)
    top = _ray_down(strip, 3.0, 0.0)
    assert abs(top - (_terrain_z(3.0, 0.0) + 5.0 + 0.6)) < 0.5, top


def test_igc_trail_is_never_snapped():
    from TrailPrint3D.utils import io_gpx

    _clear_scene()
    gpx = _make_trail([(0.0, 0.0), (1.0, 0.0)], "Gpx_Trail")
    igc = _make_trail([(0.0, 0.0), (1.0, 0.0)], "Igc_Trail")
    io_gpx.mark_trail_source(gpx, "/tmp/route.gpx")
    io_gpx.mark_trail_source(igc, "/tmp/flight.igc")
    io_gpx.mark_trail_source(None, "/tmp/flight.igc")  # no curve: no-op
    assert io_gpx.trail_snaps_to_terrain(gpx, True)
    assert not io_gpx.trail_snaps_to_terrain(gpx, False)
    assert not io_gpx.trail_snaps_to_terrain(igc, True)
    assert not io_gpx.trail_snaps_to_terrain(igc, False)
    assert not io_gpx.is_igc_path("") and not io_gpx.is_igc_path(None)


def test_igc_trail_forces_extruded_style():
    from TrailPrint3D import props as tp3d_props
    from TrailPrint3D.utils import io_gpx

    _clear_scene()
    tp3d = bpy.context.scene.tp3d
    tp3d.trailStyle = "ROUND"
    tp3d.singleColorMode = False
    assert not tp3d_props.extruded_trail_active(tp3d)
    with tp3d_props.igc_trail_generation(["a/route.gpx"]):
        assert not tp3d_props.extruded_trail_active(tp3d)
    with tp3d_props.igc_trail_generation(["a/route.gpx", "b/FLIGHT.IGC"]):
        assert tp3d_props.extruded_trail_active(tp3d)
        with tp3d_props.igc_trail_generation(None):  # nested: stays on
            assert tp3d_props.extruded_trail_active(tp3d)
    assert not tp3d_props.extruded_trail_active(tp3d), "override leaked"
    crv = _make_trail([(0.0, 0.0), (1.0, 0.0)], "Igc_Trail")
    io_gpx.mark_trail_source(crv, "flight.igc")
    assert tp3d_props.extruded_trail_active(tp3d, crv)
    # Single Extruder Mode still builds its own trail.
    tp3d.singleColorMode = True
    try:
        assert not tp3d_props.extruded_trail_active(tp3d, crv)
    finally:
        tp3d.singleColorMode = False


def test_exclude_leaves_out_earlier_trail():
    first = g2d.polylines_to_ribbon([[(-30.0, 0.0), (30.0, 0.0)]], 0.6, quad_segs=4)
    _map, (strip, ribbon) = _build(exclude=first)
    assert ribbon.intersection(first).area < 1e-6
    mw = strip.matrix_world
    inner = first.buffer(-0.01)
    from shapely.geometry import Point

    assert not any(inner.contains(Point((mw @ v.co).x, (mw @ v.co).y)) for v in strip.data.vertices)


def test_trail_outside_map_is_dropped():
    _clear_scene()
    map_obj = _make_map()
    trail = _make_trail([(50.0, -5.0), (50.0, 5.0)], "Far_Trail")
    name = trail.name
    assert mesh_ops.extruded_trail_strip(trail, map_obj) is None
    assert name not in bpy.data.objects


def test_mesh_input_is_left_alone():
    _clear_scene()
    map_obj = _make_map()
    assert mesh_ops.extruded_trail_strip(map_obj, map_obj) is None
    assert map_obj.name in bpy.data.objects


def test_winding_trail_far_from_origin_points_outward():
    """Real maps sit ~230 km from the world origin. Long winding strips (with
    an out-and-back stretch and pieces split by the map edge) came out
    inside-out, wholly or per piece: rendered as stray wall slivers."""
    _clear_scene()
    tp3d = bpy.context.scene.tp3d
    tp3d.pathThickness = 1.2
    tp3d.trailHeight = 0.6
    ox, oy = -232837.0, 109865.1
    bpy.context.scene.cursor.location = (ox, oy, 0.0)
    map_obj = _make_map()
    map_obj.location = (ox, oy, 0.0)
    bpy.context.view_layer.update()
    pts = []
    for i in range(400):  # meander that leaves and re-enters the map
        t = i / 399.0
        pts.append((-18.0 + 36.0 * t, 19.0 * math.sin(t * 9.0) + 5.0 * math.sin(t * 31.0)))
    pts += [(x, y + 1.25) for x, y in reversed(pts[150:250])]  # out-and-back
    cd = bpy.data.curves.new("Far_Trail", type="CURVE")
    cd.dimensions = "3D"
    sp = cd.splines.new("POLY")
    sp.points.add(len(pts) - 1)
    for i, (x, y) in enumerate(pts):
        sp.points[i].co = (x + ox, y + oy, _terrain_z(x, y), 1.0)
    trail = bpy.data.objects.new("Far_Trail", cd)
    bpy.context.collection.objects.link(trail)

    result = mesh_ops.extruded_trail_strip(trail, map_obj)
    assert result is not None
    strip, _r = result
    assert _is_manifold(strip.data), "strip is not closed"
    vols = _island_volumes(strip)
    assert len(vols) >= 2, f"expected the map edge to split the strip, got {len(vols)} piece(s)"
    assert all(v > 0 for v in vols), f"inside-out piece(s): {vols}"
    top = max((strip.matrix_world @ v.co).z for v in strip.data.vertices)
    assert top < max(v.co.z for v in map_obj.data.vertices) + 3.0, "strip floats"


def _silent_manifold(real):
    """boolean_operation whose MANIFOLD solver silently does nothing, like
    Blender's on non-manifold input."""

    def fake(obj_a, obj_b, operation="DIFFERENCE", solver="MANIFOLD", use_self=False):
        if solver == "MANIFOLD":
            return obj_a
        return real(obj_a, obj_b, operation, solver, use_self)

    return fake


def test_failed_manifold_falls_back_to_exact_not_floating():
    from unittest.mock import patch

    real = mesh_ops.boolean_operation
    with patch.object(mesh_ops, "boolean_operation", _silent_manifold(real)):
        map_obj, result = _build()
    assert result is not None, "EXACT fallback built nothing"
    strip, _r = result
    top = max((strip.matrix_world @ v.co).z for v in strip.data.vertices)
    map_top = max(v.co.z for v in map_obj.data.vertices)
    assert top < map_top + 0.6 + 1.0, f"strip floats: top {top}, map top {map_top}"
    assert _is_manifold(strip.data)


def test_failed_booleans_drop_trail_instead_of_floating():
    from unittest.mock import patch

    with patch.object(mesh_ops, "boolean_operation", lambda a, *args, **kw: a):
        _map, result = _build()
    assert result is None
    assert not any(o.name.startswith("Test_Trail") for o in bpy.data.objects), "floating leftover"


def test_densify_does_not_stack_faces():
    # A triangle from a real trail's edge: two sides over the limit, one
    # under. Splitting it used to leave faces on top of each other. Only
    # these exact coordinates show it, not the same triangle at the origin.
    sheet = bmesh.new()
    try:
        a = sheet.verts.new((-23.613502502441406, 34.98025894165039, 4.763847827911377))
        b = sheet.verts.new((-23.0468807220459, 35.210289001464844, 4.772782325744629))
        c = sheet.verts.new((-23.0468807220459, 35.546878814697266, 4.783634662628174))
        sheet.faces.new((c, a, b))
        mesh_ops._densify_sheet(sheet, 0.36)
        assert max(e.calc_length() for e in sheet.edges) <= 0.36, "long edge left"
        stacked = [len(e.link_faces) for e in sheet.edges if len(e.link_faces) > 2]
        assert not stacked, f"edges shared by {stacked} faces"
    finally:
        sheet.free()


def test_phase15_paint_mode_crossing_trails_and_road():
    """The real Phase 15 path: two crossing trails become strips with
    alternating materials that don't overlap, and the road under them is cut
    away in 2D (Paint-mode roads sit on the terrain)."""
    from types import SimpleNamespace

    from shapely.geometry import Point, box

    from TrailPrint3D.utils.dataclasses import (
        ElevationSettings,
        RuntimeState,
        TextureSettings,
    )
    from TrailPrint3D.utils.generation.elements import _rg_apply_single_color_mode
    from TrailPrint3D.utils.generation.output import _rg_assign_materials
    from TrailPrint3D.utils.osm.roads import (
        _build_extruded_mesh,
        _triangulated_terrain_faces,
        compute_full_depth_bottom_z,
    )
    from TrailPrint3D.utils.primitives import setupColors

    _clear_scene()
    tp3d = bpy.context.scene.tp3d
    tp3d.pathThickness = 1.2
    tp3d.trailHeight = 0.6
    setupColors()
    map_obj = _make_map()
    n_map = len(map_obj.data.vertices)
    t1 = _make_trail(_straight_trail_points(), "A_Trail")
    t2 = _make_trail([(-30.0 + i, -4.0) for i in range(61)], "B_Trail")

    road_poly = box(-1.0, -18.0, 1.0, 18.0)
    verts = list(road_poly.exterior.coords)[:-1]
    roads = _build_extruded_mesh(verts, [(0, 1, 2), (0, 2, 3)], 1, 20)
    tris = _triangulated_terrain_faces(map_obj)
    outline = box(-HALF, -HALF, HALF, HALF)
    gen = SimpleNamespace(
        settings=SimpleNamespace(
            singleColorMode=False,
            extrudedTrail=True,
            trailHeight=0.6,
            overwritePathElevation=True,
            elementMode="PAINT",
            size=40,
            pathThickness=1.2,
            tolerance=0.2,
        ),
        elevation=ElevationSettings(el_Smoothing=0, el_sHeight=0.4),
        texture=TextureSettings(),
        runtime=RuntimeState(mapObject=map_obj, mapOutline=outline),
    )
    gen.runtime.curveObjs = [t1, t2]
    gen.runtime.roadObj = roads
    gen.runtime.roadUnion = road_poly
    gen.runtime.elements = {
        "roads": roads,
        "_terrain_tris_cache": tris,
        "roads_bottom_z": compute_full_depth_bottom_z(tris, road_poly, 0.4),
    }

    _rg_apply_single_color_mode(gen)
    _rg_assign_materials(gen)

    strips = gen.runtime.curveObjs
    assert len(strips) == 2, strips
    assert all(s.type == "MESH" and _is_manifold(s.data) for s in strips)
    assert [s.data.materials[0].name for s in strips] == ["TRAIL", "YELLOW"]
    assert len(map_obj.data.vertices) == n_map, "map was cut"
    # B was built after A, so it leaves out A's footprint.
    a_ribbon = g2d.polylines_to_ribbon([[(3.0, -30.0), (3.0, 30.0)]], 0.6, quad_segs=4)
    inner = a_ribbon.buffer(-0.05)
    mw = strips[1].matrix_world
    assert not any(
        inner.contains(Point((mw @ v.co).x, (mw @ v.co).y)) for v in strips[1].data.vertices
    ), "crossing trails overlap"
    # The road under trail B (y = -4) is cut away.
    assert roads.data.get("tp3d_roads_finalized")
    b_inner = g2d.polylines_to_ribbon([[(-30.0, -4.0), (30.0, -4.0)]], 0.55, quad_segs=4)
    rw = roads.matrix_world
    assert not any(
        b_inner.contains(Point((rw @ v.co).x, (rw @ v.co).y)) for v in roads.data.vertices
    ), "road still runs under the trail"


if __name__ == "__main__":
    print("\n=== extruded trail ===")
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _run(_name, _fn)
    _assert_all_passed()
