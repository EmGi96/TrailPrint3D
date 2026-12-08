"""Tests for the scene's projection origin (utils/geo.py, "Projection origin"):
a scene's first map is centred on the world origin, later maps keep that
origin, and every projection -- the shared functions and the bpy-free copies
used by the ocean/elevation code -- applies it the same way.

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_projection_origin.py
  or as part of tests/run_all_tests.py.
"""

import math
import os
import sys
import traceback

import bpy  # type: ignore

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import operators, utils
from TrailPrint3D.utils import geo

_passed = 0
_failed = 0

# A mid-latitude frame: ~230 km from the world origin without an offset.
FRAME = (47.30, 8.40, 47.45, 8.62)  # south, west, north, east


def _run(name, fn):
    global _passed, _failed
    _clear_scene()
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception as e:  # noqa: BLE001 - keep the runner going
        print(f"  FAIL  {name} - exception occurred: {e}")
        traceback.print_exc()
        _failed += 1
    finally:
        _clear_scene()


def _assert_all_passed():
    print(f"\n{'='*60}")
    print(f"  {_passed} passed, {_failed} failed")
    print(f"{'='*60}\n")
    if _failed:
        raise SystemExit(1)


def _clear_scene():
    """Remove TrailPrint3D-tagged objects (they keep the origin) and this
    file's own untagged mesh, and unset the origin."""
    scene = bpy.context.scene
    for obj in list(scene.objects):
        if "Object type" in obj or "objType" in obj or obj.name.startswith("ElevTile"):
            bpy.data.objects.remove(obj, do_unlink=True)
    if geo.PROJECTION_ORIGIN_PROP in scene:
        del scene[geo.PROJECTION_ORIGIN_PROP]


def _set_scale_for(south, west, north, east, size_mm=100.0):
    nx1, ny1, _e = utils.convert_to_neutral_coordinates(south, west, 0, 0)
    nx2, ny2, _e = utils.convert_to_neutral_coordinates(north, east, 0, 0)
    bpy.context.scene.tp3d["sScaleHor"] = size_mm / max(abs(nx2 - nx1), abs(ny2 - ny1))


def _tagged_map(name="Map"):
    obj = bpy.data.objects.new(name, bpy.data.meshes.new(name))
    bpy.context.collection.objects.link(obj)
    obj["Object type"] = "MAP"
    return obj


def _close(a, b, tol=1e-6):
    return abs(a - b) <= tol


def test_unset_origin_is_the_old_absolute_projection():
    south, west, north, east = FRAME
    _set_scale_for(*FRAME)
    scale = bpy.context.scene.tp3d.sScaleHor
    assert geo.projection_origin() == (0.0, 0.0)
    x, y, _z = utils.convert_to_blender_coordinates(south, west, 0, 0)
    expected_x = 6371.0 * math.radians(west) * scale
    expected_y = 6371.0 * math.log(math.tan(math.pi / 4 + math.radians(south) / 2)) * scale
    assert _close(x, expected_x, 1e-6) and _close(y, expected_y, 1e-6), (x, y)
    assert abs(x) > 1000, "frame should be far from the origin without an offset"


def test_first_map_is_centred_on_the_world_origin():
    south, west, north, east = FRAME
    _set_scale_for(*FRAME)
    assert utils.ensure_projection_origin(south, west, north, east) is True
    x1, y1, _z = utils.convert_to_blender_coordinates(south, west, 0, 0)
    x2, y2, _z = utils.convert_to_blender_coordinates(north, east, 0, 0)
    assert _close((x1 + x2) / 2, 0.0, 1e-9) and _close((y1 + y2) / 2, 0.0, 1e-9), (x1, x2, y1, y2)
    # The frame keeps its size: the offset is a pure translation (sScaleHor
    # itself is a float32 property).
    assert _close(max(abs(x2 - x1), abs(y2 - y1)), 100.0, 1e-3)


def test_origin_is_kept_while_the_scene_has_maps():
    south, west, north, east = FRAME
    utils.ensure_projection_origin(south, west, north, east)
    origin = geo.projection_origin()
    _tagged_map()
    # A second map 300 km away keeps the first map's origin...
    assert utils.ensure_projection_origin(south + 3, west + 1, north + 3, east + 1) is False
    assert geo.projection_origin() == origin
    # ...so it is placed where it belongs relative to the first one.
    _set_scale_for(*FRAME)
    x, y, _z = utils.convert_to_blender_coordinates(south + 3, west + 1, 0, 0)
    assert y > 0 and x > 0, (x, y)


def test_origin_resets_once_the_scene_is_empty():
    south, west, north, east = FRAME
    utils.ensure_projection_origin(south, west, north, east)
    first = geo.projection_origin()
    assert utils.ensure_projection_origin(10.0, 20.0, 10.1, 20.1) is True
    assert geo.projection_origin() != first


def test_legacy_objtype_tag_counts_as_a_map():
    obj = bpy.data.objects.new("Legacy", bpy.data.meshes.new("Legacy"))
    bpy.context.collection.objects.link(obj)
    obj["objType"] = "MAP"
    assert utils.ensure_projection_origin(*FRAME) is False
    assert geo.projection_origin() == (0.0, 0.0)


def test_round_trip_and_batch_match_with_an_origin():
    south, west, north, east = FRAME
    _set_scale_for(*FRAME)
    utils.ensure_projection_origin(south, west, north, east)
    points = [(south, west, 400.0, 0), (north, east, 900.0, 0), (47.37, 8.51, 0.0, 0)]
    batch = utils.convert_to_blender_coordinates_batch(points)
    for (lat, lon, ele, ts), (bx, by, bz) in zip(points, batch):
        x, y, z = utils.convert_to_blender_coordinates(lat, lon, ele, ts)
        assert _close(x, bx, 1e-9) and _close(y, by, 1e-9) and _close(z, bz, 1e-9)
        rlat, rlon = utils.convert_to_geo(x, y)
        assert _close(rlat, lat, 1e-9) and _close(rlon, lon, 1e-9), (rlat, rlon)


def test_bpy_free_helpers_match_the_scene_functions():
    south, west, north, east = FRAME
    _set_scale_for(*FRAME)
    utils.ensure_projection_origin(south, west, north, east)
    scale = bpy.context.scene.tp3d.sScaleHor
    origin = geo.projection_origin()
    x, y, _z = utils.convert_to_blender_coordinates(north, west, 0, 0)
    px, py = geo.project_xy(north, west, scale, origin)
    assert _close(x, px, 1e-9) and _close(y, py, 1e-9)
    lat, lon = geo.unproject_xy(px, py, scale, origin)
    assert _close(lat, north, 1e-9) and _close(lon, west, 1e-9)
    import numpy as np

    lat_rad = geo.latitude_radians_np(np.array([py]), scale, origin[1])[0]
    assert _close(math.degrees(lat_rad), north, 1e-9)


def test_coastline_ways_use_the_origin():
    from TrailPrint3D.utils.osm.gen import fetch_coastline_ways

    origin = (650.0, 5900.0)
    prefetched = {
        (0, 0, 1, 1): (
            {
                "elements": [
                    {"type": "node", "id": 1, "lat": 47.3, "lon": 8.4},
                    {"type": "node", "id": 2, "lat": 47.4, "lon": 8.5},
                    {"type": "way", "id": 10, "nodes": [1, 2], "tags": {"natural": "coastline"}},
                ]
            },
            False,
        )
    }
    chains = fetch_coastline_ways(prefetched, 2.0, origin)
    assert len(chains) == 1
    expected = geo.project_xy(47.3, 8.4, 2.0, origin)
    assert _close(chains[0][0][0], expected[0], 1e-9) and _close(chains[0][0][1], expected[1], 1e-9)


def test_elevation_correction_reads_the_true_latitude():
    from TrailPrint3D.utils.elevation import get_tile_elevation_ranges

    south, west, north, east = FRAME
    _set_scale_for(*FRAME)
    utils.ensure_projection_origin(south, west, north, east)
    scale = bpy.context.scene.tp3d.sScaleHor
    # A one-vertex "tile" at the frame's center, i.e. near world Y = 0.
    _x, y, _z = utils.convert_to_blender_coordinates((south + north) / 2, (west + east) / 2, 0, 0)
    mesh = bpy.data.meshes.new("ElevTile")
    mesh.from_pydata([(0.0, y, 0.0)], [], [])
    obj = bpy.data.objects.new("ElevTile", mesh)
    bpy.context.collection.objects.link(obj)
    _raw, corrected = get_tile_elevation_ranges(obj, [1000.0], scale)
    expected = 1000.0 / math.cos(math.radians((south + north) / 2))
    # Without the origin this would read ~lat 0 and give ~1000.
    assert _close(corrected[0], expected, 0.05), (corrected, expected)


def test_existing_map_fallback_bounds_use_the_origin():
    south, west, north, east = FRAME
    _set_scale_for(*FRAME)
    utils.ensure_projection_origin(south, west, north, east)
    scale = bpy.context.scene.tp3d.sScaleHor
    x1, y1, _z = utils.convert_to_blender_coordinates(south, west, 0, 0)
    x2, y2, _z = utils.convert_to_blender_coordinates(north, east, 0, 0)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    hw, hh = (x2 - x1) / 2, (y2 - y1) / 2
    mesh = bpy.data.meshes.new("FallbackMap")
    mesh.from_pydata([(-hw, -hh, 0), (hw, -hh, 0), (hw, hh, 0), (-hw, hh, 0)], [], [(0, 1, 2, 3)])
    obj = bpy.data.objects.new("FallbackMap", mesh)
    bpy.context.collection.objects.link(obj)
    obj.location = (cx, cy, 0)
    obj["Object type"] = "MAP"
    obj["Shape"] = "SQUARE"
    obj["Horizontal Scale"] = scale
    bpy.context.view_layer.update()

    maps = operators._collect_existing_maps()
    assert len(maps) == 1, maps
    b = maps[0]["bounds"]
    for got, want in ((b["south"], south), (b["west"], west), (b["north"], north), (b["east"], east)):
        assert _close(got, want, 1e-5), (b, FRAME)


for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        _run(_name, _fn)

_assert_all_passed()
