"""Offline regressions for tile ocean clipping and trail/road finalization.

Run with Blender --background --factory-startup --python-exit-code 1
-P tests/test_tile_generation.py. Network inputs are replaced with polygons;
the mesh intersections, trail cuts, and road finalization use real Blender.
"""

import math
import os
import sys
import traceback
from types import SimpleNamespace
from unittest.mock import patch

import bmesh
import bpy

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from shapely.affinity import translate
from shapely.geometry import Polygon, box

from TrailPrint3D.utils import mesh_ops, terrain
from TrailPrint3D.utils.dataclasses import (
    ElevationSettings,
    GenerationError,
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

_passed = 0
_failed = 0
_SETTINGS = {
    "elementMode": "SINGLECOLORMODE_REMESH",
    "minThickness": 2,
    "pathThickness": 1.2,
    "tolerance": 0.2,
    "singleColorModeHeight": 0.4,
    "col_osmSmoothing": 0,
}


def _run(name, fn):
    global _passed, _failed
    before = set(bpy.data.objects)
    cursor = bpy.context.scene.cursor.location.copy()
    tp3d = bpy.context.scene.tp3d
    settings_before = {key: getattr(tp3d, key) for key in _SETTINGS}
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:
        traceback.print_exc()
        print(f"  FAIL  {name}")
        _failed += 1
    finally:
        if bpy.context.object and bpy.context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for obj in set(bpy.data.objects) - before:
            data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if data is not None and data.users == 0:
                if isinstance(data, bpy.types.Mesh):
                    bpy.data.meshes.remove(data)
                elif isinstance(data, bpy.types.Curve):
                    bpy.data.curves.remove(data)
        bpy.context.scene.cursor.location = cursor
        for key, value in settings_before.items():
            setattr(tp3d, key, value)


def _tile_context():
    tp3d = bpy.context.scene.tp3d
    for key, value in _SETTINGS.items():
        setattr(tp3d, key, value)
    setupColors()
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=6, radius=125, depth=2.5, location=(-10781.4, 7164.16, 1.25)
    )
    tile = bpy.context.object
    tile.name = "_test_hex_tile"
    bpy.context.scene.cursor.location = (-10781.4, 7164.16, 0)
    outline = Polygon([
        (125 * math.cos(i * math.pi / 3), 125 * math.sin(i * math.pi / 3))
        for i in range(6)
    ])
    return SimpleNamespace(
        settings=SimpleNamespace(
            singleColorMode=True,
            extrudedTrail=False,
            elementMode="SINGLECOLORMODE_REMESH",
            size=250,
        ),
        elevation=ElevationSettings(el_Smoothing=0, el_sHeight=0.4),
        texture=TextureSettings(),
        runtime=RuntimeState(
            mapObject=tile, mapOutline=outline,
            tbMinLat=42.506, tbMaxLat=42.5485,
            tbMinLon=-70.909, tbMaxLon=-70.8424,
        ),
    )


def _ocean_for_tile(gen, polygon, dataset=False):
    if dataset:
        with patch(
            "TrailPrint3D.utils.osm.water_polygons.query_ocean_polygon",
            return_value=polygon,
        ):
            return terrain.createOceanFromWaterPolygons(gen, 1, gen.runtime.mapObject)
    with (
        patch("TrailPrint3D.utils.osm.gen.fetch_coastline_ways", return_value=[[(0, 0), (1, 1)]]),
        patch.object(terrain, "_smoothed_ocean_polys", return_value=[polygon]),
    ):
        return terrain.createOcean(gen, {}, 1, gen.runtime.mapObject)


def _corner_ocean(gen):
    loc = gen.runtime.mapObject.location
    return translate(box(100, 90, 124, 107), xoff=loc.x, yoff=loc.y)


def test_ocean_outside_hex_is_absent():
    for dataset in (False, True):
        gen = _tile_context()
        before = set(bpy.data.objects)
        ocean = _ocean_for_tile(gen, _corner_ocean(gen), dataset)
        assert ocean is None, "Ocean in the bbox corner does not overlap the hex tile"
        assert set(bpy.data.objects) == before, "Empty clipped ocean must be removed"


def test_ocean_overlapping_hex_is_preserved():
    for dataset in (False, True):
        gen = _tile_context()
        polygon = translate(box(-20, -20, 20, 20), xoff=-10781.4, yoff=7164.16)
        ocean = _ocean_for_tile(gen, polygon, dataset)
        assert ocean is not None
        assert len(ocean.data.vertices) > 0
        assert len(ocean.data.polygons) > 0
        assert ocean.data.materials[0].name == "WATER"


def _ocean_warnings(prefetched, elevations, dataset_ready=None):
    """Warnings from building the ocean of a map without any coastline."""
    gen = _tile_context()
    gen.runtime.tileVerts = elevations
    overlay = terrain._progress.WarningsOverlay
    overlay.clear()
    try:
        if dataset_ready is None:
            assert terrain.createOcean(gen, prefetched, 1, gen.runtime.mapObject) is None
        else:
            module = "TrailPrint3D.utils.osm.water_polygons"
            with (
                patch(f"{module}.query_ocean_polygon", return_value=None),
                patch(f"{module}.is_dataset_ready", return_value=dataset_ready),
            ):
                assert _ocean_dataset(gen) is None
        return [message for message, _icon in overlay._messages]
    finally:
        overlay.clear()


def _ocean_dataset(gen):
    return terrain.createOceanFromWaterPolygons(gen, 1, gen.runtime.mapObject)


def test_inland_map_has_no_ocean_warning():
    no_coast = {(42.5, -70.9, 42.6, -70.8): ({"elements": []}, False)}
    assert _ocean_warnings(no_coast, [310.0, 420.0]) == []
    assert _ocean_warnings(None, [310.0, 420.0], dataset_ready=True) == []


def test_missing_ocean_data_still_warns():
    no_coast = {(42.5, -70.9, 42.6, -70.8): ({"elements": []}, False)}
    assert len(_ocean_warnings({}, [310.0, 420.0])) == 1, "failed download"
    assert len(_ocean_warnings(None, [310.0], dataset_ready=False)) == 1, "failed dataset"
    assert len(_ocean_warnings(no_coast, [0.0, -12.0])) == 1, "map entirely at sea"


def _add_trail(gen):
    data = bpy.data.curves.new("_test_long_Trail", "CURVE")
    data.dimensions = "3D"
    spline = data.splines.new("POLY")
    spline.points.add(3556)
    for i, point in enumerate(spline.points):
        point.co = (-11000 + i * 0.125, 7199.16, 2.5, 1)
    trail = bpy.data.objects.new(data.name, data)
    bpy.context.collection.objects.link(trail)
    gen.runtime.curveObjs = [trail]
    return trail


def test_corner_ocean_does_not_abort_trail_and_roads():
    gen = _tile_context()
    tile = gen.runtime.mapObject
    ocean = _ocean_for_tile(gen, _corner_ocean(gen))
    water_polygon = translate(box(-35, -40, -10, -20), xoff=-10781.4, yoff=7164.16)
    water = _ocean_for_tile(gen, water_polygon)
    road_poly = translate(box(-80, -5, 80, 5), xoff=-10781.4, yoff=7164.16)
    verts = list(road_poly.exterior.coords)[:-1]
    roads = _build_extruded_mesh(verts, [(0, 1, 2), (0, 2, 3)], 1, 20)
    tris = _triangulated_terrain_faces(tile)
    gen.runtime.roadObj = roads
    gen.runtime.roadUnion = road_poly
    gen.runtime.elements = {
        "ocean": ocean,
        "water": water,
        "roads": roads,
        "_terrain_tris_cache": tris,
        "_roads_full_depth": True,
        "roads_bottom_z": compute_full_depth_bottom_z(tris, road_poly, 0.4),
    }
    trail = _add_trail(gen)
    _rg_apply_single_color_mode(gen)
    _rg_assign_materials(gen)
    assert roads.data.get("tp3d_roads_finalized"), "Coarse road cutter was not finalized"
    world_z = [(roads.matrix_world @ v.co).z for v in roads.data.vertices]
    assert abs(max(world_z) - 2.9) < 0.01, world_z
    assert abs(min(world_z) - 2.45) < 0.01, world_z
    assert trail.data.materials[0].name == "TRAIL"
    assert water.data.vertices and water.data.polygons
    assert water.data.materials[0].name == "WATER"
    assert not any("_thick" in obj.name for obj in bpy.data.objects)
    assert not any("_dup_for_projection" in obj.name for obj in bpy.data.objects)


def test_trail_cutters_removed_when_later_phase_fails():
    gen = _tile_context()
    _add_trail(gen)
    gen.runtime.elements = {}
    roads = gen.runtime.mapObject.copy()
    roads.data = roads.data.copy()
    roads.location.x += 1000
    bpy.context.collection.objects.link(roads)
    with patch(
        "TrailPrint3D.utils.osm.roads.finalize_roads",
        side_effect=RuntimeError("test finalization failure"),
    ):
        gen.runtime.roadObj = roads
        try:
            _rg_apply_single_color_mode(gen)
        except GenerationError as exc:
            assert "test finalization failure" in str(exc), exc
        else:
            raise AssertionError("Generation failure must propagate")
    assert not any("_thick" in obj.name for obj in bpy.data.objects)
    assert not any("_dup_for_projection" in obj.name for obj in bpy.data.objects)


def test_trail_cutters_removed_when_projection_fails():
    from TrailPrint3D.utils import mesh_ops

    gen = _tile_context()
    first = _add_trail(gen)
    second = _add_trail(gen)
    gen.runtime.curveObjs = [first, second]
    gen.runtime.elements = {}
    project_curve = mesh_ops.single_color_mode_curve

    def _project(curve, *args, **_kwargs):
        if curve is second:
            raise RuntimeError("test projection failure")
        return project_curve(curve, *args)

    with patch.object(mesh_ops, "single_color_mode_curve", side_effect=_project):
        try:
            _rg_apply_single_color_mode(gen)
        except GenerationError as exc:
            assert "test projection failure" in str(exc), exc
        else:
            raise AssertionError("Projection failure must propagate")
    assert not any("_thick" in obj.name for obj in bpy.data.objects)
    assert not any("_dup_for_projection" in obj.name for obj in bpy.data.objects)


def _tall_map(height, half=40.0):
    """A solid cone-like map (flat bottom at 0) peaking at *height* mm."""
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=40, y_subdivisions=40, size=2 * half, location=(0, 0, 0))
    tile = bpy.context.object
    bm = bmesh.new()
    bm.from_mesh(tile.data)
    for v in bm.verts:
        v.co.z = 5.0 + (height - 5.0) * (1.0 - max(abs(v.co.x), abs(v.co.y)) / half)
    ret = bmesh.ops.extrude_face_region(bm, geom=bm.faces[:])
    for v in ret["geom"]:
        if isinstance(v, bmesh.types.BMVert):
            v.co.z = 0.0
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(tile.data)
    bm.free()
    bpy.context.scene.cursor.location = (0, 0, 0)
    bpy.context.view_layer.update()
    return tile


def _top_z(obj):
    return max((obj.matrix_world @ v.co).z for v in obj.data.vertices)


def test_elements_reach_the_top_of_tall_maps():
    # Elements used to end at 199 mm; Multi Extruder Mode then cut every
    # taller mountain down to that height.
    for height in (120.0, 320.0):
        gen = _tile_context()
        tile = _tall_map(height)
        bpy.context.scene.tp3d.elementMode = "MULTI_EXTRUDER"
        gen.settings.elementMode = "MULTI_EXTRUDER"
        gen.runtime.mapObject = tile
        gen.runtime.sScaleHor = 1.0
        gen.runtime.mapOutline = box(-40, -40, 40, 40)
        forest = terrain.coloring_main(
            gen, "FOREST", prebuilt_geom=box(-30, -30, 30, 30), min_area=0.1
        )
        bpy.context.view_layer.update()
        assert abs(_top_z(forest) - height) < 0.5, _top_z(forest)
        _cutter, recess_ok = mesh_ops.multi_extruder_shell(
            forest, tile, 1.0, gen.runtime.mapOutline
        )
        assert recess_ok
        assert abs(_top_z(tile) - (height - 1.0)) < 0.5, _top_z(tile)


def test_merged_shape_reaches_the_top_of_tall_maps():
    tile = _tall_map(320.0)
    bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, 0))
    shape = mesh_ops.merge_with_map(tile, bpy.context.object, True)
    bpy.context.view_layer.update()
    assert abs(_top_z(shape) - 320.0) < 0.5, _top_z(shape)


def _climbing_trail(height):
    data = bpy.data.curves.new("_test_climb_Trail", "CURVE")
    data.dimensions = "3D"
    data.bevel_depth = 0.6
    data.use_fill_caps = True
    spline = data.splines.new("POLY")
    spline.points.add(60)
    for i, point in enumerate(spline.points):
        x = -50.0 + i * 50.0 / 60
        z = 5.0 + (height - 5.0) * max(0.0, 1.0 - abs(x) / 40.0)
        point.co = (x, 0.3, z, 1)
    trail = bpy.data.objects.new(data.name, data)
    bpy.context.collection.objects.link(trail)
    # Like primitives.create_curve_from_coordinates: closes the tube.
    remesh = trail.modifiers.new("Remesh", "REMESH")
    remesh.mode = "VOXEL"
    remesh.voxel_size = 0.3
    bpy.context.view_layer.update()
    return trail


def test_single_extruder_trail_climbs_tall_maps():
    _tile_context()
    tile = _tall_map(320.0)
    trail = _climbing_trail(320.0)
    result = mesh_ops.single_color_mode_curve(trail, tile)
    assert result is not None
    bpy.context.view_layer.update()
    assert _top_z(result[0]) > 310.0, _top_z(result[0])


def _cut_trail(failing_solvers):
    """Run the round trail's cut with a boolean that does nothing for
    *failing_solvers*. Returns (result object or None, warnings)."""
    tile = _tall_map(60.0)
    trail = _climbing_trail(60.0)
    dup = tile.copy()
    dup.data = tile.data.copy()
    dup.name = "_test_trail_cut"
    bpy.context.collection.objects.link(dup)
    real = mesh_ops.boolean_operation

    def _boolean(a, b, operation="DIFFERENCE", solver="MANIFOLD", use_self=False):
        if solver in failing_solvers:
            return a
        return real(a, b, operation, solver=solver, use_self=use_self)

    with (
        patch.object(mesh_ops, "boolean_operation", _boolean),
        patch("TrailPrint3D.progress.WarningsOverlay.add_warning") as warn,
    ):
        mesh_ops.intersect_trail_with_existing_box(dup, trail)
    bpy.context.view_layer.update()
    return bpy.data.objects.get("_test_trail_cut"), warn.call_count


def test_trail_cut_retries_and_never_leaves_a_block():
    for failing, survives in ((), True), (("EXACT",), True), (("EXACT", "MANIFOLD"), False):
        result, warnings = _cut_trail(failing)
        if survives:
            assert result is not None and warnings == 0, failing
            assert 50.0 < _top_z(result) < 65.0, _top_z(result)
            bpy.data.objects.remove(result, do_unlink=True)
        else:
            assert result is None, "The uncut block must not stay in the scene"
            assert warnings == 1


def test_empty_element_mesh_does_not_abort_booleans():
    gen = _tile_context()
    water_polygon = translate(box(-35, -40, -10, -20), xoff=-10781.4, yoff=7164.16)
    water = _ocean_for_tile(gen, water_polygon)
    empty = bpy.data.objects.new("_test_empty_ocean", bpy.data.meshes.new("_test_empty_ocean"))
    bpy.context.collection.objects.link(empty)
    gen.runtime.elements = {"ocean": empty, "water": water}
    trail = _add_trail(gen)
    _rg_apply_single_color_mode(gen)
    _rg_assign_materials(gen)
    assert "_test_empty_ocean" not in bpy.data.objects
    assert gen.runtime.elements.get("ocean") is None
    assert water.data.vertices and water.data.polygons
    assert trail.data.materials[0].name == "TRAIL"
    assert not any("_thick" in obj.name for obj in bpy.data.objects)


if __name__ == "__main__":
    _run("ocean outside hex is absent for both sources", test_ocean_outside_hex_is_absent)
    _run("ocean overlapping hex is preserved for both sources", test_ocean_overlapping_hex_is_preserved)
    _run("inland map has no ocean warning", test_inland_map_has_no_ocean_warning)
    _run("missing ocean data still warns", test_missing_ocean_data_still_warns)
    _run("bbox-corner ocean does not abort trail and roads", test_corner_ocean_does_not_abort_trail_and_roads)
    _run("trail cutters are removed on later failure", test_trail_cutters_removed_when_later_phase_fails)
    _run("trail cutters are removed on projection failure", test_trail_cutters_removed_when_projection_fails)
    _run("empty element mesh does not abort booleans", test_empty_element_mesh_does_not_abort_booleans)
    _run("elements reach the top of tall maps", test_elements_reach_the_top_of_tall_maps)
    _run("merged shape reaches the top of tall maps", test_merged_shape_reaches_the_top_of_tall_maps)
    _run("single extruder trail climbs tall maps", test_single_extruder_trail_climbs_tall_maps)
    _run("trail cut retries and never leaves a block", test_trail_cut_retries_and_never_leaves_a_block)
    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)
