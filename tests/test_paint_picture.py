"""The painted picture for Compare in Post-processing (utils/paint_picture.py),
offline: what is drawn, that it lies where the pieces are, and what the page
gets.

Run with:
  & "C:\\Program Files\\Blender Foundation\\Blender 5.1\\blender.exe" --background --factory-startup --python-exit-code 1 -P tests/test_paint_picture.py
"""

import json
import os
import struct
import sys
from unittest.mock import patch

import bpy  # type: ignore
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_own_modes as maps  # noqa: E402  its maps and their helpers
from shapely import contains_xy  # noqa: E402
from shapely.geometry import Polygon, box  # noqa: E402
from test_own_modes import MULTI, PAINT, SINGLE  # noqa: E402

from TrailPrint3D import constants as const  # noqa: E402
from TrailPrint3D import picker_server, post_process, temp  # noqa: E402
from TrailPrint3D.utils import paint_picture, satellite  # noqa: E402
from TrailPrint3D.utils.color_styles import scene_colors, srgb_to_hex  # noqa: E402
from TrailPrint3D.utils.geometry2d import footprint_with_holes  # noqa: E402
from TrailPrint3D.utils.texture import bake_trail_into_texture  # noqa: E402

_SPECK = ({"natural": "wood"}, maps._rect(20, 30, 22, 32), True)
_LAKE = ({"natural": "water", "water": "lake"}, maps._rect(20, -44, 40, -42), True)


def _role_at(picture, x, y):
    """The role drawn at x, y mm from the map's center."""
    west, south, east, north = picture["bounds"]
    width, height = picture["size"]
    column = int((x - west) / (east - west) * width)
    row = int((north - y) / (north - south) * height)
    return picture["roles"][paint_picture.pixels_of(picture)[row, column]]


def _palette(png):
    at = png.index(b"PLTE")
    size = struct.unpack(">I", png[at - 4:at])[0]
    data = png[at + 4:at + 4 + size]
    return ["#%02X%02X%02X" % tuple(data[i:i + 3]) for i in range(0, size, 3)]


def test_coverage_is_every_pixel_center_inside():
    shape = Polygon(
        [(0.3, 0.2), (9.1, 1.4), (7.7, 8.9), (4.0, 5.1), (1.2, 9.6)], [[(3, 2), (6, 2.5), (4, 4)]]
    ).union(box(8.6, 7, 14, 9))  # reaches over the picture's edge
    got = paint_picture.coverage(shape, (0, 0, 10, 10), 80, 40)
    x = (np.arange(80) + 0.5) / 8
    y = 10 - (np.arange(40) + 0.5) / 4
    want = contains_xy(shape, *np.meshgrid(x, y))
    assert (got == want).all(), int((got != want).sum())
    assert not paint_picture.coverage(Polygon(), (0, 0, 1, 1), 4, 4).any()


def test_everything_mapped_is_in_it():
    """Also a wood under the Smallest area, in Paint's order, and only the
    strips that are separate."""
    parts = maps._generate(
        SINGLE, [maps._CITY, maps._FOREST, maps._RIVER, maps._ROAD, maps._LIFT, _SPECK, _LAKE],
        el_minArea=100, ownSkiMode=SINGLE,
    )
    picture = paint_picture.read(parts["MAP"])
    assert max(picture["size"]) == 2048
    for x, y, role in (
        (-47, 47, "BASE"), (30, 40, "CITY"), (21, 31, "FOREST"), (30, -20, "FOREST"), (0, -30, "WATER"),
        (30, -43, "WATER"), (20, 20, "ROADS"), (0, 20, "ROADS"), (-30, 10, "SKILIFT"), (-30, 20, "ROADS"),
        (20, 0, "TRAIL"),
    ):
        assert _role_at(picture, x, y) == role, (x, y, role, _role_at(picture, x, y))
    # The small wood is no piece of its own on the map.
    assert not maps._area(parts, "FOREST").intersects(box(20, 30, 22, 32))

    parts = maps._generate(SINGLE, [maps._RIVER, maps._ROAD, maps._LIFT], ownRoadsMode=maps.RAISED)
    picture = paint_picture.read(parts["MAP"])
    assert "ROADS" not in picture["roles"] and _role_at(picture, 0, 20) == "WATER"


def test_it_lies_where_the_pieces_are():
    parts = maps._generate(SINGLE, [maps._RIVER, maps._FOREST], xTerrainOffset=150.0, yTerrainOffset=-40.0)
    bpy.context.scene.tp3d.xTerrainOffset = bpy.context.scene.tp3d.yTerrainOffset = 0
    picture = paint_picture.read(parts["MAP"])
    bounds = paint_picture.world_bounds(parts["MAP"], picture)
    piece = footprint_with_holes(parts["FOREST"])
    covered = paint_picture.coverage(piece, bounds, *picture["size"])
    drawn = paint_picture.pixels_of(picture) == picture["roles"].index("FOREST")
    assert covered.any() and (covered & ~drawn).sum() < 0.01 * covered.sum()
    assert covered.sum() > 0.9 * drawn.sum()  # the rest are the gaps


def test_only_with_separate_pieces():
    features = [maps._RIVER, maps._FOREST, maps._ROAD]
    for mode in (PAINT, MULTI):
        assert paint_picture.read(maps._generate(mode, features)["MAP"]) is None, mode
    parts = maps._generate(PAINT, features, ownWaterMode=SINGLE)
    picture = paint_picture.read(parts["MAP"])
    assert _role_at(picture, 30, -20) == "FOREST" and "ROADS" not in picture["roles"]
    # Its element isn't on this map.
    assert paint_picture.read(maps._generate(PAINT, features, ownCityMode=SINGLE)["MAP"]) is None
    # All of it is too small for a piece.
    parts = maps._generate(SINGLE, [_SPECK], el_minArea=100)
    assert "FOREST" not in parts and _role_at(paint_picture.read(parts["MAP"]), 21, 31) == "FOREST"


def test_the_page():
    parts = maps._generate(SINGLE, [maps._RIVER, maps._FOREST, maps._ROAD, maps._house(20, 25, 26, 31)])
    session = post_process.PostProcessSession([parts["MAP"].name])
    info = session.info(bpy.context)
    paint = info["paintPicture"]
    png = picker_server._post_process_paint["png"]
    assert png.startswith(b"\x89PNG") and _palette(png) == paint["colors"]
    assert paint["colors"][0] == info["maps"][0]["baseColor"].upper()
    minx, miny, _z, maxx, maxy, _z = info["maps"][0]["bounds"]
    assert np.allclose(paint["bounds"], (minx, miny, maxx, maxy), atol=0.01)
    json.dumps(info)

    path = os.path.join(maps._TEMP_DIR.name, "paint.glb")
    session.write_glb(bpy.context, path)
    with open(path, "rb") as fh:
        raw = fh.read()
    nodes = json.loads(raw[20:20 + struct.unpack("<I", raw[12:16])[0]])["nodes"]
    paintable = {n["extras"]["role"] for n in nodes if n["extras"]["paintable"]}
    assert paintable == {"map", "water", "forest", "roads", "trail"}, paintable

    # A new palette, and back.
    session.handle(bpy.context, {"kind": "apply", "action": "colors", "params": {
        "colors": {"FOREST": "#112233", "BASE": "#445566"}}})
    new = session.info(bpy.context)["paintPicture"]
    at = paint_picture.read(session.maps(bpy.context)[0])["roles"].index("FOREST")
    assert new["colors"][at] == "#112233" and new["colors"][0] == "#445566" and new["url"] != paint["url"]
    session.handle(bpy.context, {"kind": "undo"})
    assert session.info(bpy.context)["paintPicture"] == paint
    # Not among the settings the map was made with.
    map_obj = session.maps(bpy.context)[0]
    assert paint_picture.PICTURE_PROP in map_obj
    assert paint_picture.PICTURE_PROP not in map_obj[const.GENERATION_SNAPSHOT_PROPERTY]


def test_land_cover():
    """The classes as they are mapped, the first row in the south."""
    from TrailPrint3D.utils.geo import convert_to_blender_coordinates

    tp3d = bpy.context.scene.tp3d
    tp3d.elementSource, tp3d.elementMode = "WORLDCOVER", SINGLE
    maps._reset_modes(tp3d)
    for attr in satellite._LANDCOVER_KIND_TOGGLE.values():
        setattr(tp3d, attr, attr != "col_lcCityActive")
    geo = (50.0, 10.0, 50.1, 10.1)
    x0, y0 = convert_to_blender_coordinates(50.0, 10.0, 0, 0)[:2]
    x1, y1 = convert_to_blender_coordinates(50.1, 10.1, 0, 0)[:2]
    canvas = paint_picture.PaintCanvas(box(x0, y0, x1, y1), (x0, y0), size=400)
    grid = np.full((10, 10), 10)  # forest
    grid[0, 9], grid[9, 0], grid[5, 5] = 80, 60, 50  # water south-east, rock north-west, a town that is off
    canvas.draw_landcover(grid, geo, tp3d)
    assert canvas.has_separate
    holder = {}
    canvas.store(holder, scene_colors(tp3d))
    picture = paint_picture.read(holder)
    pixels = paint_picture.pixels_of(picture)
    height, width = pixels.shape
    role = lambda row, column: picture["roles"][pixels[int(row * height), int(column * width)]]  # noqa: E731
    assert role(0.95, 0.95) == "WATER" and role(0.05, 0.05) == "MOUNTAIN"
    assert role(0.45, 0.55) == "BASE" and role(0.3, 0.3) == "FOREST"
    tp3d.elementSource = "OSM"


def test_a_trail_painted_afterwards():
    with patch.object(temp, "has3mf", True):
        maps._tp3d().disable_3mf_export = False
        parts = maps._generate(PAINT, [maps._RIVER, maps._FOREST], textured=True, ownWaterMode=SINGLE)
    map_obj = parts["MAP"]
    x, y = map_obj.location[:2]
    assert "TRAIL" not in paint_picture.read(map_obj)["roles"]
    assert bake_trail_into_texture(map_obj, box(x - 40, y + 30, x + 40, y + 32), bpy.data.materials["YELLOW"])
    picture = paint_picture.read(map_obj)
    assert _role_at(picture, 0, 31) == "YELLOW" and _role_at(picture, 0, 28) == "WATER"
    assert picture["colors"][-1] == srgb_to_hex(scene_colors()["YELLOW"])


if __name__ == "__main__":
    _only = os.environ.get("TP3D_TESTS", "")
    for _name, _test in list(globals().items()):
        if _name.startswith("test_") and callable(_test) and _only in _name:
            maps._run(_name, _test)
    maps._reset_modes(maps._tp3d())  # run_all_tests.py runs other files in the same scene
    maps._TEMP_DIR.cleanup()
    _passed, _failed = maps._passed, maps._failed
    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)
