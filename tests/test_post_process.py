"""Post-processing page backend tests (TrailPrint3D/post_process.py).

Run with:
  blender --background --factory-startup --python-exit-code 1 -P tests/test_post_process.py
"""

import json
import math
import os
import struct
import sys
import tempfile
import traceback

import bmesh
import bpy
import mathutils

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if "TrailPrint3D" not in bpy.context.preferences.addons:
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")

from TrailPrint3D import picker_server, post_process, temp  # noqa: E402

_SAMPLES = os.path.join(_REPO_ROOT, "TrailPrint3D", "sample_files")
_TMP = tempfile.TemporaryDirectory()
# Generations save into the map library -- keep that out of the user's own
# Documents/TrailPrint3D/Maps.
_LIBRARY = os.path.join(_TMP.name, "library")
bpy.context.preferences.addons["TrailPrint3D"].preferences.library_folder = _LIBRARY
# Trees remember their hand-placed / switched-off spots (utils/tree_memory.py)
# -- keep that out of the user's own file too.
from TrailPrint3D import constants as _constants  # noqa: E402

_constants.tree_memory_path = os.path.join(_TMP.name, "tree_positions.json")
# Saving / opening a map in My Maps reads / writes the Post-processing page's
# saved state -- never the user's own.
_PAGE_STATE = os.path.join(_TMP.name, "post_process_page_state.json")
post_process.page_state_path = lambda: _PAGE_STATE
_passed = 0
_failed = 0


def _run(name, fn):
    global _passed, _failed
    _clear_scene()
    try:
        fn()
        print(f"  PASS  {name}")
        _passed += 1
    except Exception:
        print(f"  FAIL  {name}")
        traceback.print_exc()
        _failed += 1


def _clear_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for mesh in list(bpy.data.meshes):
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    bpy.context.scene.tp3d.currentMap = None


def _material(name, rgb):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    return mat


def _terrain_map(name="PPMap", size=100.0, offset=(0.0, 0.0), shape="SQUARE"):
    """A manifold block: a 24x24 grid with a hill on top, extruded down to a
    flat bottom at z=0 -- enough like a generated map for every tool."""
    half = size / 2
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=24, y_segments=24, size=half)
    for v in bm.verts:
        r2 = (v.co.x ** 2 + v.co.y ** 2) / (size * 0.3) ** 2
        v.co.z = 3.0 + 12.0 * math.exp(-r2)
    ret = bmesh.ops.extrude_face_region(bm, geom=list(bm.faces))
    for v in [e for e in ret["geom"] if isinstance(e, bmesh.types.BMVert)]:
        v.co.z = 0.0
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(_material("BASE", (0.1, 0.5, 0.1)))
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = (offset[0], offset[1], 0.0)
    obj["Object type"] = "MAP"
    obj["objType"] = "MAP"
    obj["Shape"] = shape
    obj["shapeRotation"] = 0
    obj["objSize"] = size
    obj["minThickness"] = 3.0
    obj["elementMode"] = "PAINT"
    obj["BottomMark"] = False
    obj["outline_wkt"] = (
        f"POLYGON (({-half} {-half}, {half} {-half}, {half} {half}, {-half} {half}, {-half} {-half}))"
    )
    bpy.context.view_layer.update()
    return obj


def _element(name, map_obj):
    bpy.ops.mesh.primitive_cube_add(size=4, location=(map_obj.location.x + 5, map_obj.location.y, 16))
    obj = bpy.context.object
    obj.name = name
    obj["Object type"] = "TRAIL"
    obj.data.materials.append(_material("TRAIL", (0.8, 0.1, 0.1)))
    return obj


def _select(objs):
    for o in bpy.context.selected_objects:
        o.select_set(False)
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0] if objs else None


def _session(maps):
    return post_process.PostProcessSession([m.name for m in maps])


def _messages_text(result):
    return " | ".join(m["text"] for m in result.get("messages", []))


# ── Targets ──────────────────────────────────────────────────────────────


def test_find_page_maps_selection_and_fallback():
    a = _terrain_map("TileA")
    b = _terrain_map("TileB", offset=(120, 0))
    piece = _terrain_map("Piece", offset=(400, 0))
    piece["PuzzleRow"] = 0
    piece["PuzzleCol"] = 0
    cube = bpy.data.objects.new("Plain", bpy.data.meshes.new("Plain"))
    bpy.context.scene.collection.objects.link(cube)

    _select([a, b, piece])
    assert [o.name for o in post_process.find_page_maps(bpy.context)] == ["TileA", "TileB"]

    _select([piece])  # puzzle pieces aren't maps...
    assert post_process.find_page_maps(bpy.context) == []
    # ...but they open the page in puzzle mode (Text and SVG only) -- the
    # puzzle generators' hand-off goes through this poll.
    assert bpy.ops.tp3d.post_process_generator.poll()

    bpy.context.scene.tp3d.currentMap = a  # ...but the last generated map does
    assert [o.name for o in post_process.find_page_maps(bpy.context)] == ["TileA"]
    assert bpy.ops.tp3d.post_process_generator.poll()

    bpy.context.scene.tp3d.currentMap = piece  # a puzzle as last generation
    assert post_process.find_page_maps(bpy.context) == []


def test_find_page_maps_when_last_map_pointer_is_empty():
    from TrailPrint3D.props import LAST_MAP_STAMP_PROP

    tp3d = bpy.context.scene.tp3d
    a = _terrain_map("TileA")
    _select([])
    tp3d.currentMap = None
    # The only map in the scene is the target.
    assert [o.name for o in post_process.find_page_maps(bpy.context)] == ["TileA"]
    assert bpy.ops.tp3d.post_process_generator.poll()

    b = _terrain_map("TileB", offset=(120, 0))
    tp3d.currentMap = a
    tp3d.currentMap = b  # generated last
    assert LAST_MAP_STAMP_PROP in a and LAST_MAP_STAMP_PROP in b
    tp3d.currentMap = None
    assert [o.name for o in post_process.find_page_maps(bpy.context)] == ["TileB"]

    # Last map deleted: the newest one left takes over.
    bpy.data.objects.remove(b, do_unlink=True)
    assert [o.name for o in post_process.find_page_maps(bpy.context)] == ["TileA"]

    # Several unstamped maps (older files): no guessing.
    _terrain_map("TileC", offset=(240, 0))
    del a[LAST_MAP_STAMP_PROP]
    assert post_process.find_page_maps(bpy.context) == []


def test_companions_by_footprint():
    a = _terrain_map("TileA")
    trail = _element("TrailA", a)
    other = _terrain_map("TileB", offset=(300, 0))
    _element("TrailB", other)
    plain = bpy.data.objects.new("NotOurs", bpy.data.meshes.new("NotOurs"))
    bpy.context.scene.collection.objects.link(plain)
    names = {o.name for o in post_process.find_companions(bpy.context, [a])}
    assert names == {trail.name}, names


def test_companions_text_on_plate_edge():
    """A lone title on a shell's outer edge lies beyond the map's footprint
    -- it still belongs by the shell's."""
    a = _terrain_map("TileA")
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 2))
    shell = bpy.context.object
    shell.name = "Terrain_Plate"
    shell.scale = (103, 103, 4)
    shell["Object type"] = "SHELL"
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 52.3, 4))
    title = bpy.context.object
    title.name = "Terrain_Text"
    title.scale = (20, 0.8, 4)
    title["Object type"] = "TEXT"
    other = _terrain_map("TileB", offset=(300, 0))
    bpy.context.view_layer.update()
    companions = post_process.find_companions(bpy.context, [a])
    assert {o.name for o in companions} == {shell.name, title.name}, companions
    assert post_process.tile_of(title, [a, other], companions) == "TileA"


def test_info_and_glb():
    a = _terrain_map("TileA")
    _element("TrailA", a)
    _select([a])
    session = _session([a])
    info = session.info(bpy.context)
    assert len(info["maps"]) == 1
    m = info["maps"][0]
    assert m["shape"] == "SQUARE" and m["dovetailReason"] is None
    assert len(m["dovetailSpots"]) == 4, m["dovetailSpots"]
    # Spots sit on the square's edges (|x| or |y| == 50).
    for s in m["dovetailSpots"]:
        assert abs(max(abs(s["x"]), abs(s["y"])) - 50) < 1e-3, s
    assert m["colorRange"][1] > m["colorRange"][0]
    assert m["bottomMark"] is False
    assert info["premium"] == bool(temp.PREMIUMVERSION)
    json.dumps(info)  # must be JSON-serialisable for the status endpoint

    path = os.path.join(_TMP.name, "pp.glb")
    tris = session.write_glb(bpy.context, path)
    assert tris > 0
    with open(path, "rb") as f:
        magic, version, total = struct.unpack("<III", f.read(12))
        jlen, jtype = struct.unpack("<II", f.read(8))
        gltf = json.loads(f.read(jlen))
    assert magic == 0x46546C67 and version == 2 and total == os.path.getsize(path)
    roles = sorted(n["extras"]["role"] for n in gltf["nodes"])
    assert roles == ["map", "trail"], roles
    prim = gltf["meshes"][0]["primitives"][0]
    assert set(prim["attributes"]) == {"POSITION", "COLOR_0"}
    pos = gltf["accessors"][prim["attributes"]["POSITION"]]
    assert pos["count"] % 3 == 0 and pos["max"][2] > 14


def test_page_opens_without_a_map():
    # No map in the scene: the page still opens (tools greyed out, empty
    # grid) so a map can be loaded from My Maps.
    _select([])
    bpy.context.scene.tp3d.currentMap = None
    assert post_process.find_page_maps(bpy.context) == []
    assert bpy.ops.tp3d.post_process_generator.poll()
    session = _session([])
    info = session.info(bpy.context)
    assert info["maps"] == [] and info["mapName"] == "" and info["exportName"] == ""
    json.dumps(info)
    path = os.path.join(_TMP.name, "pp_empty.glb")
    assert session.write_glb(bpy.context, path) == 0
    assert os.path.getsize(path) > 0


def test_satellite_references_are_debug_viewer_only_and_side_by_side():
    from TrailPrint3D.utils.satellite import DEBUG_RAW_PLANE_NAME, SATELLITE_PLANE_NAME

    map_obj = _terrain_map("TileA", size=100)
    bpy.ops.mesh.primitive_plane_add(size=100, location=(0, 0, 20))
    landcover = bpy.context.object
    landcover.name = SATELLITE_PLANE_NAME
    bpy.ops.mesh.primitive_plane_add(size=100, location=(105, 0, 20))
    photo = bpy.context.object
    photo.name = DEBUG_RAW_PLANE_NAME

    assert post_process._satellite_preview_parts(bpy.context, [map_obj], False) == []
    parts = post_process._satellite_preview_parts(bpy.context, [map_obj], True)
    assert {obj.name for obj, _extras in parts} == {landcover.name, photo.name}
    offsets = {obj.name: extras["_previewOffsetX"] for obj, extras in parts}
    assert offsets[landcover.name] == 105.0
    assert offsets[photo.name] == -210.0
    for _obj, extras in parts:
        assert extras["role"] == "satellite_reference"
    assert landcover.location.x == 0 and photo.location.x == 105


def test_glb_embeds_emission_texture_and_preview_offset():
    import numpy as np

    bpy.ops.mesh.primitive_plane_add(size=10)
    obj = bpy.context.object
    image = bpy.data.images.new("SatellitePreview", width=2, height=2)
    image.pixels.foreach_set(np.array([1.0, 0.0, 0.0, 1.0] * 4, dtype=np.float32))
    uv = obj.data.uv_layers.new(name="UVMap")
    for loop in uv.data:
        loop.uv = (0.25, 0.25)
    material = bpy.data.materials.new("SatelliteEmission")
    material.use_nodes = True
    material.node_tree.nodes.clear()
    output = material.node_tree.nodes.new("ShaderNodeOutputMaterial")
    emission = material.node_tree.nodes.new("ShaderNodeEmission")
    texture = material.node_tree.nodes.new("ShaderNodeTexImage")
    texture.image = image
    material.node_tree.links.new(texture.outputs["Color"], emission.inputs["Color"])
    material.node_tree.links.new(emission.outputs["Emission"], output.inputs["Surface"])
    obj.data.materials.append(material)

    path = os.path.join(_TMP.name, "satellite-preview.glb")
    post_process.write_scene_glb(
        path, [(obj, {"role": "satellite_reference", "_previewOffsetX": 25.0})],
        bpy.context.evaluated_depsgraph_get(),
    )
    gltf, _binary = _read_glb(path)
    assert len(gltf["images"]) == 1
    node = gltf["nodes"][0]
    assert node["extras"]["role"] == "satellite_reference"
    assert "_previewOffsetX" not in node["extras"]
    position = gltf["accessors"][gltf["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    assert position["min"][0] == 20.0 and position["max"][0] == 30.0


def _paint_textured_map(pixels, width, uv_of_loop):
    """TileA with a width x 1 paint texture of *pixels* (RGBA floats) and
    each loop's UV from *uv_of_loop(i)*."""
    a = _terrain_map("TileA")
    mesh = a.data
    old = bpy.data.images.get(f"{mesh.name}_MMU_Paint")
    if old is not None:
        bpy.data.images.remove(old)
    uv = mesh.uv_layers.new(name="UVMap")
    for i, loop in enumerate(uv.data):
        loop.uv = uv_of_loop(i)
    image = bpy.data.images.new(f"{mesh.name}_MMU_Paint", width=width, height=1)
    image.pixels.foreach_set(pixels)
    mat = bpy.data.materials.new("PaintTex")
    mat.use_nodes = True
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    mesh.materials.clear()
    mesh.materials.append(mat)
    return a


def _read_glb(path):
    with open(path, "rb") as f:
        f.read(12)
        jlen, _t = struct.unpack("<II", f.read(8))
        gltf = json.loads(f.read(jlen))
        f.read(8)
        binary = f.read()
    return gltf, binary


def _glb_png_pixels(gltf, binary):
    """The first embedded texture's pixels (H x W x 4, sRGB floats), as
    Blender reads that PNG -- top row last, like Blender's own images."""
    import numpy as np

    view = gltf["bufferViews"][gltf["images"][0]["bufferView"]]
    png = binary[view["byteOffset"]:view["byteOffset"] + view["byteLength"]]
    path = os.path.join(_TMP.name, "viewer_tex.png")
    with open(path, "wb") as f:
        f.write(png)
    img = bpy.data.images.load(path, check_existing=False)
    try:
        px = np.empty(len(img.pixels), dtype=np.float32)
        img.pixels.foreach_get(px)
        return px.reshape(img.size[1], img.size[0], 4)
    finally:
        bpy.data.images.remove(img)


def test_glb_embeds_paint_texture():
    """A paint-textured map: its texture goes into the GLB (UVs, a
    material), its textured corners are white -- the viewer shows the
    texture's own pixels, sharp like in Blender."""
    import numpy as np

    a = _paint_textured_map([1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 1.0], 2,   # red | blue
                            lambda i: (0.75, 0.25))                        # the blue half
    path = os.path.join(_TMP.name, "tex.glb")
    post_process.write_scene_glb(path, [(a, {"role": "map"})], bpy.context.evaluated_depsgraph_get())
    gltf, binary = _read_glb(path)
    prim = gltf["meshes"][0]["primitives"][0]
    assert set(prim["attributes"]) == {"POSITION", "COLOR_0", "TEXCOORD_0"}, prim
    assert len(gltf["meshes"]) == 1   # every face textured: no second node
    material = gltf["materials"][prim["material"]]
    assert material["pbrMetallicRoughness"]["baseColorTexture"]["index"] == 0
    # Nearest pixel: never blended.
    assert gltf["samplers"][0]["magFilter"] == 9728 and gltf["samplers"][0]["minFilter"] == 9728
    col = gltf["bufferViews"][gltf["accessors"][prim["attributes"]["COLOR_0"]]["bufferView"]]
    assert struct.unpack_from("<4H", binary, col["byteOffset"]) == (65535, 65535, 65535, 65535)
    uv = gltf["bufferViews"][gltf["accessors"][prim["attributes"]["TEXCOORD_0"]]["bufferView"]]
    u, v = struct.unpack_from("<2f", binary, uv["byteOffset"])
    assert abs(u - 0.75) < 1e-6 and abs(v - 0.75) < 1e-6, (u, v)   # glTF's v runs down
    px = _glb_png_pixels(gltf, binary)
    assert px.shape[:2] == (1, 2), px.shape
    assert np.allclose(px[0, 0, :3], (1, 0, 0)) and np.allclose(px[0, 1, :3], (0, 0, 1)), px


def test_glb_viewer_texture_keeps_paint_colors():
    """The viewer's copy of a big texture is every n-th pixel -- never a
    blend, so its colors are the paint's own (the Color by Height preview
    matches the base color exactly)."""
    import numpy as np

    width = post_process.VIEWER_TEXTURE_SIZE * 2
    stripes = np.zeros((width, 4), dtype=np.float32)
    stripes[:, 3] = 1.0
    stripes[0::2, 0] = 1.0      # red, blue, red, blue ... every other pixel
    stripes[1::2, 2] = 1.0
    a = _paint_textured_map(stripes.ravel().tolist(), width, lambda i: (0.5, 0.5))
    path = os.path.join(_TMP.name, "big.glb")
    post_process.write_scene_glb(path, [(a, {"role": "map"})], bpy.context.evaluated_depsgraph_get())
    gltf, binary = _read_glb(path)
    px = _glb_png_pixels(gltf, binary)
    assert px.shape[1] == post_process.VIEWER_TEXTURE_SIZE, px.shape
    colors = {tuple(np.round(c, 3)) for c in px.reshape(-1, 4)[:, :3]}
    assert colors <= {(1.0, 0.0, 0.0), (0.0, 0.0, 1.0)}, colors


def test_extruder_modes_greyed_out_on_textured_map_with_colors():
    from TrailPrint3D import operators

    a = _terrain_map("TileA")
    mesh = a.data
    # _clear_scene keeps images: drop an earlier test's TileA texture.
    old = bpy.data.images.get(f"{mesh.name}_MMU_Paint")
    if old is not None:
        bpy.data.images.remove(old)
    image = bpy.data.images.new(f"{mesh.name}_MMU_Paint", width=4, height=4)
    image.pixels.foreach_set([0.2, 0.6, 0.1, 1.0] * 16)  # base only
    mat = bpy.data.materials.new("PaintTex")
    mat.use_nodes = True
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    mesh.materials.clear()
    mesh.materials.append(mat)
    mesh["3mf_is_paint_texture"] = True

    assert not operators._paint_texture_has_colors(mesh)
    assert operators._mountain_split_ineligible_reason(
        a, bpy.context.scene.tp3d, check_paint=False) is None
    info = post_process.map_info(bpy.context, a, [], 0)
    assert info["splitReasonSEM"] is None and info["splitReasonMEM"] is None, info
    assert info["hasColors"] is False

    px = [0.2, 0.6, 0.1, 1.0] * 16
    px[-4:] = [0.1, 0.3, 0.1, 1.0]  # a forest pixel
    image.pixels.foreach_set(px)
    info = post_process.map_info(bpy.context, a, [], 0)
    assert info["splitReasonSEM"] and info["splitReasonMEM"], info
    assert info["hasColors"] is True
    # The operator refuses it too (its check reads the image as well).
    reason = operators._mountain_split_ineligible_reason(
        a, bpy.context.scene.tp3d, check_topology=True, mode=operators.SPLIT_MULTI_EXTRUDER)
    assert reason, reason


def test_map_info_reports_base_color_not_the_most_common_one():
    # Forest covering most of the map must not become the Color by Height
    # preview's "base" -- the page recolors info's baseColor only.
    a = _terrain_map("TileA")
    mesh = a.data
    forest = _material("FOREST", (0.02, 0.13, 0.02))
    mesh.materials.clear()
    mesh.materials.append(forest)
    mesh.materials.append(_material("BASE", (0.1, 0.5, 0.1)))
    for poly in mesh.polygons:
        poly.material_index = 0 if poly.index % 4 else 1
    expected = post_process.map_base_color(a)
    from TrailPrint3D.utils.color import material_to_srgb
    from TrailPrint3D.utils.color_styles import srgb_to_hex

    assert expected == srgb_to_hex(material_to_srgb(bpy.data.materials["BASE"])), expected
    info = post_process.map_info(bpy.context, a, [], 0)
    assert info["baseColor"] == expected, info["baseColor"]

    # A textured map: the BASE role recorded on its mesh.
    mesh["3mf_is_paint_texture"] = True
    bpy.data.images.new(f"{mesh.name}_MMU_Paint", width=2, height=2)
    mesh["tp3d_color_roles"] = json.dumps({"BASE": "#55B222", "FOREST": "#266623"})
    assert post_process.map_base_color(a) == "#55B222"
    del mesh["tp3d_color_roles"]
    assert post_process.map_base_color(a) is None  # page falls back to its guess


def test_operator_proxy_collects_reports():
    from TrailPrint3D import operators

    a = _terrain_map("TileA")
    a["MagnetHoles"] = True
    _select([a])
    proxy = post_process.OperatorProxy(operators.TP3D_OT_magnet_holes)
    result = proxy.execute(bpy.context)
    assert result == {"CANCELLED"}
    assert any("already has magnet holes" in r["text"] for r in proxy.reports), proxy.reports


# ── Apply + undo ─────────────────────────────────────────────────────────


def test_magnets_apply_and_undo():
    a = _terrain_map("TileA")
    trail_name = _element("TrailA", a).name
    bpy.context.scene.tp3d.currentMap = a
    _select([a])
    n_verts = len(a.data.vertices)
    session = _session([a])

    result = session.apply(bpy.context, "magnets", {"diameter": 6, "depth": 2, "margin": 3, "count": 3})
    assert result["rebuild"] and result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["TileA"]
    assert a.get("MagnetHoles") and len(a.data.vertices) > n_verts
    assert bpy.context.scene.tp3d.magnetDiameter == 6
    assert session.info(bpy.context)["undo"] == ["Magnet Holes"]

    # Something the user adds in Blender meanwhile must survive the undo.
    extra = bpy.data.objects.new("UserAdded", bpy.data.meshes.new("UserAdded"))
    bpy.context.scene.collection.objects.link(extra)

    result = session.undo(bpy.context)
    assert result["rebuild"], _messages_text(result)
    a = bpy.data.objects["TileA"]
    assert not a.get("MagnetHoles")
    assert len(a.data.vertices) == n_verts
    assert a.name in bpy.context.scene.collection.objects
    assert bpy.context.scene.tp3d.currentMap == a  # followed the swap
    assert a.data.name == "TileA"
    assert bpy.data.objects.get("UserAdded") is not None
    # Page companions are swapped back too (same name, restored copy).
    assert bpy.data.objects.get(trail_name) in list(bpy.context.scene.objects)
    assert session.info(bpy.context)["undo"] == []
    session.dispose()


def test_contour_lines_apply_and_undo():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    n_verts = len(a.data.vertices)
    result = session.apply(bpy.context, "contour_lines",
                           {"realMeters": False, "distance": 3, "offset": 1, "thickness": 0.5})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    lines = [o for o in bpy.context.scene.objects if o.get("Object type") == "LINES"]
    assert len(lines) == 1 and lines[0]["PARENT"] == bpy.data.objects["TileA"]
    # The lines are part of the page now (shown in the viewer, part of undo).
    assert lines[0] in post_process.find_companions(bpy.context, [bpy.data.objects["TileA"]])
    assert session.info(bpy.context)["maps"][0]["contourLines"]  # page badge "Applied"

    session.undo(bpy.context)
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") == "LINES"]
    assert not session.info(bpy.context)["maps"][0]["contourLines"]
    assert len(bpy.data.objects["TileA"].data.vertices) == n_verts

    bad = session.apply(bpy.context, "contour_lines",
                        {"realMeters": False, "distance": 0.2, "offset": 0, "thickness": 0.5})
    assert bad["messages"][0]["level"] == "WARNING", _messages_text(bad)
    assert session.info(bpy.context)["undo"] == []
    session.dispose()


def test_color_height_paint_and_undo():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    result = session.apply(bpy.context, "color_height",
                           {"threshold": 50, "color": [0.9, 0.9, 0.9], "mode": "paint"})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["TileA"]
    assert len(a.data.materials) == 2
    used = {p.material_index for p in a.data.polygons}
    assert used == {0, 1}, used
    assert session.info(bpy.context)["maps"][0]["colorHeight"]  # page badge "Applied"
    session.undo(bpy.context)
    a = bpy.data.objects["TileA"]
    assert len(a.data.materials) == 1
    assert not session.info(bpy.context)["maps"][0]["colorHeight"]
    session.dispose()


def test_color_height_bands_each_use_their_own_noise():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    runs = []
    original = post_process.OperatorProxy

    class Recording(original):
        def __init__(self, op_class, **props):
            super().__init__(op_class, **props)
            runs.append(props)

    post_process.OperatorProxy = Recording
    try:
        result = session.apply(bpy.context, "color_height", {
            "mode": "paint",
            # Request-wide values: only the band without its own uses them.
            "noise": True, "noiseAmplitude": 9.0, "noiseScale": 1.5,
            "bands": [
                {"threshold": 70, "color": [0.9, 0.9, 0.9],
                 "noise": True, "noiseAmplitude": 2.0, "noiseScale": 0.2},
                {"threshold": 30, "color": [0.5, 0.3, 0.1],
                 "noise": False, "noiseAmplitude": 0.5, "noiseScale": 0.8},
                {"threshold": 50, "color": [0.4, 0.4, 0.4]},
            ],
        })
    finally:
        post_process.OperatorProxy = original
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    got = [(r["mountain_treshold"], r["mountain_noise"], r["mountain_noise_amplitude"],
            r["mountain_noise_scale"]) for r in runs]
    assert got == [(30, False, 0.5, 0.8), (50, True, 9.0, 1.5), (70, True, 2.0, 0.2)], got
    session.dispose()


def test_color_height_multiple_bands():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    # Given highest first: the backend still applies lowest first, so the
    # higher band isn't painted over.
    result = session.apply(bpy.context, "color_height", {"mode": "paint", "bands": [
        {"threshold": 70, "color": [0.95, 0.95, 0.95]},
        {"threshold": 30, "color": [0.9, 0.1, 0.1]},
    ]})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["TileA"]
    assert len(a.data.materials) == 3, [m.name for m in a.data.materials]
    used = {p.material_index for p in a.data.polygons}
    assert used == {0, 1, 2}, used
    assert session.info(bpy.context)["undo"] == ["Color by Height"]
    session.undo(bpy.context)
    assert len(bpy.data.objects["TileA"].data.materials) == 1
    session.dispose()


def test_color_height_bands_on_textured_map_use_page_colors():
    import numpy as np

    a = _terrain_map("TileA")
    mesh = a.data
    uv = mesh.uv_layers.new(name="UVMap")
    for poly in mesh.polygons:
        for li in poly.loop_indices:
            v = mesh.vertices[mesh.loops[li].vertex_index].co
            uv.data[li].uv = ((v.x + 50) / 100, (v.y + 50) / 100)
    res = 64
    stale = bpy.data.images.get(f"{mesh.name}_MMU_Paint")  # left by an earlier test
    if stale is not None:
        bpy.data.images.remove(stale)
    image = bpy.data.images.new(f"{mesh.name}_MMU_Paint", width=res, height=res)
    image.pixels.foreach_set([0.1, 0.5, 0.1, 1.0] * (res * res))
    mesh["3mf_is_paint_texture"] = True
    mesh["3mf_paint_extruder_colors"] = "{}"
    # The sidebar holds other values -- the page's bands must win.
    tp3d = bpy.context.scene.tp3d
    tp3d.mountain_treshold = 69
    tp3d.mountain_color = (0.8, 0.4, 0.4)
    _select([a])
    session = _session([a])
    result = session.apply(bpy.context, "color_height", {"mode": "paint", "bands": [
        {"threshold": 20, "color": [0.0, 0.0, 1.0]},
        {"threshold": 70, "color": [1.0, 1.0, 1.0]},
    ]})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    px = np.empty(res * res * 4, dtype=np.float32)
    bpy.data.images[f"{mesh.name}_MMU_Paint"].pixels.foreach_get(px)
    colors = {tuple(np.round(c[:3], 2)) for c in px.reshape(-1, 4)}
    assert (0.0, 0.0, 1.0) in colors and (1.0, 1.0, 1.0) in colors, colors
    assert (0.8, 0.4, 0.4) not in colors, colors
    session.dispose()


def test_dovetails_and_bottom_mark():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    n_verts = len(a.data.vertices)
    result = session.apply(bpy.context, "dovetails", {"sides": {"TileA": [0, 2]}})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["TileA"]
    assert a.get("Dovetail") and len(a.data.vertices) != n_verts
    info = session.info(bpy.context)["maps"][0]
    assert info["dovetail"] and info["dovetailSpots"] == []
    # One connector per cut edge, beside the map and on its page.
    connectors = [o for o in bpy.context.scene.objects if o.get("Object type") == "CONNECTOR"]
    assert len(connectors) == 2, [o.name for o in connectors]
    assert all(o.name.startswith("MapConnector0mm") for o in connectors)
    assert all(o.get("PARENT") == a and o.get("ExportGroup") == 0 for o in connectors)
    map_max_x = max((a.matrix_world @ mathutils.Vector(c)).x for c in a.bound_box)
    for o in connectors:
        assert min((o.matrix_world @ mathutils.Vector(c)).x for c in o.bound_box) > map_max_x
        assert abs(min((o.matrix_world @ mathutils.Vector(c)).z for c in o.bound_box)) < 1e-4
    page_names = {o.name for o in session.page_objects(bpy.context)[1]}
    assert {o.name for o in connectors} <= page_names, page_names

    nothing = session.apply(bpy.context, "dovetails", {"sides": {"TileA": [1]}})
    assert nothing["messages"][-1]["level"] == "WARNING"

    result = session.apply(bpy.context, "bottom_mark", {"cutout": True})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert bpy.data.objects["TileA"]["BottomMark"]
    assert session.info(bpy.context)["undo"] == ["Dovetails", "Bottom Mark"]
    session.undo(bpy.context)
    assert not bpy.data.objects["TileA"]["BottomMark"]
    assert bpy.data.objects["TileA"].get("Dovetail")
    session.undo(bpy.context)
    assert not bpy.data.objects["TileA"].get("Dovetail")
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") == "CONNECTOR"]
    session.dispose()


def test_bottom_mark_texts_use_the_file_name():
    """The page's file name goes on the underside -- numbered 001, 002 ...
    with several maps (in page order), the map's own name without one."""
    a = _terrain_map("Tile001")
    b = _terrain_map("Tile002", offset=(120.0, 0.0))
    single = _session([a])
    assert single.bottom_mark_texts(bpy.context, "  Saint  Tammany Parish ") == {"Tile001": "Saint Tammany Parish"}
    assert single.bottom_mark_texts(bpy.context, "") == {}
    # The page's order is the session's (find_page_maps sorts by name).
    tiles = _session([a, b])
    assert tiles.bottom_mark_texts(bpy.context, "Parish") == {"Tile001": "Parish 001", "Tile002": "Parish 002"}
    puzzle = post_process.PostProcessSession(["Tile001"], puzzle=True)
    assert puzzle.bottom_mark_texts(bpy.context, "Parish") == {}
    single.dispose()
    tiles.dispose()
    puzzle.dispose()


def test_bottom_mark_long_name_stays_on_the_map():
    a = _terrain_map("NameMap", size=100.0)
    _select([a])
    session = _session([a])
    _material("TRAIL", (0.8, 0.1, 0.1))
    result = session.apply(bpy.context, "bottom_mark", {
        "cutout": False, "name": "Saint Tammany Parish Long Long Name"})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    # The inlay is joined into the map, in the TRAIL material.
    a = bpy.data.objects["NameMap"]
    slot = next(i for i, m in enumerate(a.data.materials) if m and m.name == "TRAIL")
    verts = {v for p in a.data.polygons if p.material_index == slot for v in p.vertices}
    assert verts
    xs = [(a.matrix_world @ a.data.vertices[v].co).x for v in verts]
    assert max(xs) - min(xs) <= 80.0 + 1e-3, max(xs) - min(xs)
    assert max(xs) - min(xs) > 40.0, "shrunk to fit, not to nothing"
    session.dispose()


def test_dovetails_reach_every_edge_of_a_rectangle():
    """On a 100 x 40 map the cuts for the long sides sit at the long sides,
    not 50 mm from the center."""
    from TrailPrint3D.operators import dovetail_cutout, dovetail_reaches
    from TrailPrint3D.utils.magnet_layout import dovetail_footprints
    from TrailPrint3D.utils.primitives import create_rectangle

    _clear_scene()
    m = create_rectangle(100.0, 40.0, 3)
    m["Shape"] = "SQUARE"
    m["objSize"] = 100.0
    m["shapeRotation"] = 0
    m["map_polygon_wkt"] = "POLYGON ((-50 -20, 50 -20, 50 20, -50 20, -50 -20))"
    m.location = (30.0, 10.0, 0.0)
    bpy.context.view_layer.update()
    assert [round(r, 3) for r in dovetail_reaches(m)] == [50, 20, 50, 20]
    mesh = bmesh.new()
    mesh.from_mesh(m.data)
    top = bmesh.ops.extrude_face_region(mesh, geom=mesh.faces[:])
    bmesh.ops.translate(mesh, vec=(0, 0, 8), verts=[v for v in top["geom"] if isinstance(v, bmesh.types.BMVert)])
    bmesh.ops.recalc_face_normals(mesh, faces=mesh.faces[:])
    mesh.to_mesh(m.data)
    mesh.free()
    bpy.context.view_layer.update()
    assert dovetail_cutout(m, sides={1}, obj_size=50)
    cut = [v.co for v in m.data.vertices if 2.5 < v.co.z < 3.1]
    assert cut and min(c.y for c in cut) > 10, sorted(round(c.y, 1) for c in cut)[:4]
    area = dovetail_footprints(50, "SQUARE", 0.0, [50, 20, 50, 20])
    assert area.bounds[3] < 25


def test_dovetails_small_maps_get_connectors_that_fit():
    """Maps up to 50 mm get 5 mm dovetails, up to 75 mm 10 mm ones, bigger
    ones 15 mm: each map gets the connectors of its own size, side by side
    in one block."""
    a = _terrain_map("SmallTile", size=50.0)
    b = _terrain_map("MediumTile", size=75.0, offset=(80.0, 0.0))
    c = _terrain_map("LargeTile", size=100.0, offset=(180.0, 0.0))
    _select([a, b, c])
    session = _session([a, b, c])
    result = session.apply(bpy.context, "dovetails", {
        "sides": {"SmallTile": [0, 1], "MediumTile": [2], "LargeTile": [0]}})
    assert [m["level"] for m in result["messages"]] == ["INFO"], _messages_text(result)
    connectors = [o for o in bpy.context.scene.objects if o.get("Object type") == "CONNECTOR"]
    got = sorted((o["PARENT"].name, o.name.split(".")[0], round(o.dimensions.x)) for o in connectors)
    assert got == [
        ("LargeTile", "MapConnector0mm", 27),
        ("MediumTile", "MapConnectorMedium0mm", 18),
        ("SmallTile", "MapConnectorSmall0mm", 9),
        ("SmallTile", "MapConnectorSmall0mm", 9),
    ], got
    boxes = [_world_box(o) for o in connectors]
    assert all(abs(box[2]) < 1e-4 for box in boxes), boxes
    for i, p in enumerate(boxes):
        for q in boxes[:i]:
            assert p[3] < q[0] or q[3] < p[0] or p[4] < q[1] or q[4] < p[1], (p, q)
    session.dispose()


def test_every_map_connector_is_in_the_library():
    from TrailPrint3D.operators import CONNECTOR_PREFIXES, add_map_connectors

    a = _terrain_map("TileA")
    for size, prefix in CONNECTOR_PREFIXES.items():
        for spacing in range(11 if size == 15 else 6):
            made = add_map_connectors([a], 1, spacing, sizes=[size])
            assert [o.name for o in made] == [f"{prefix}{spacing}mm"], (size, spacing, made)
    # Without sizes: the 15 mm ones, as the Multi Tile Generator calls it.
    assert [o.name.split(".")[0] for o in add_map_connectors([a], 2, 3)] == ["MapConnector3mm"] * 2


def _world_box(obj):
    corners = [obj.matrix_world @ mathutils.Vector(c) for c in obj.bound_box]
    return (min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners),
            max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners))


def test_holder_added_beside_the_map_and_undone():
    """The stand from holder.blend for the map's shape, scaled from the
    100 mm one to the map's width, beside it (+X) on its underside, on
    the page with it -- and only once."""
    a = _terrain_map("HolderMap", size=150.0)
    _select([a])
    session = _session([a])
    info = session.info(bpy.context)["maps"][0]
    assert info["holderReason"] is None and not info["holder"], info["holderReason"]
    result = session.apply(bpy.context, "holder", {})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["HolderMap"]
    holders = _objects_of("HOLDER")
    assert len(holders) == 1, [o.name for o in holders]
    h = holders[0]
    assert h.get("PARENT") == a and h.get("ExportGroup") == 0 and "objSize" not in h
    hx0, hy0, hz0, hx1, hy1, _hz1 = _world_box(h)
    mx0, my0, mz0, mx1, my1, _mz1 = _world_box(a)
    # holder.blend's Square Stand is 105 mm wide for a 100 mm map.
    assert abs((hx1 - hx0) - 105.0 * 1.5) < 1.0, hx1 - hx0
    assert hx0 > mx1 and abs(hz0 - mz0) < 1e-4
    assert abs((hy0 + hy1) / 2 - (my0 + my1) / 2) < 1e-3
    assert h.name in {o.name for o in session.page_objects(bpy.context)[1]}
    info = session.info(bpy.context)["maps"][0]
    assert info["holder"] and info["holderReason"], info
    again = session.apply(bpy.context, "holder", {})
    assert again["messages"][-1]["level"] == "WARNING", _messages_text(again)
    assert len(_objects_of("HOLDER")) == 1
    session.undo(bpy.context)
    assert not _objects_of("HOLDER")
    session.dispose()


def test_holders_for_several_maps_do_not_overlap():
    a = _terrain_map("HolderHex", shape="HEXAGON")
    b = _terrain_map("HolderCircle", offset=(120.0, 0.0), shape="CIRCLE")
    _select([a, b])
    session = _session([a, b])
    result = session.apply(bpy.context, "holder", {})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    holders = _objects_of("HOLDER")
    assert len(holders) == 2, [o.name for o in holders]
    boxes = [_world_box(h) for h in holders]
    (ax0, ay0, _a, ax1, ay1, _b), (bx0, by0, _c, bx1, by1, _d) = boxes
    assert ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0, boxes
    assert {h["PARENT"].name for h in holders} == {"HolderHex", "HolderCircle"}
    session.dispose()


def test_holder_greyed_out_where_none_fits():
    ellipse = _terrain_map("HolderEllipse", shape="ELLIPSE")
    hexagon = _terrain_map("HolderTurned", offset=(150.0, 0.0), shape="HEXAGON")
    hexagon["shapeRotation"] = 30
    upright = _terrain_map("HolderUpright", offset=(300.0, 0.0), shape="HEXAGON")
    upright["shapeRotation"] = -120
    _select([ellipse, hexagon, upright])
    session = _session([ellipse, hexagon, upright])
    reasons = {m["name"]: m["holderReason"] for m in session.info(bpy.context)["maps"]}
    assert reasons["HolderEllipse"] and reasons["HolderTurned"], reasons
    assert reasons["HolderUpright"] is None, reasons
    result = session.apply(bpy.context, "holder", {"map": "x"}, disabled={"HolderUpright"})
    assert not _objects_of("HOLDER")
    assert all(m["level"] == "WARNING" for m in result["messages"]), _messages_text(result)
    session.dispose()


def _backplate_map(name="PlateMap", offset=(30.0, 20.0), shape="SQUARE"):
    m = _terrain_map(name, offset=offset, shape=shape)
    m["map_polygon_wkt"] = m["outline_wkt"]
    m["Resolution"] = 6
    return m


_BACKPLATE_SETTINGS = {
    "plateThickness": 4.0, "plateBorder": 10, "plateInsertValue": 1.5, "plateBevel": 0.0,
    "textFont": "", "textSize": 5, "textSizeTitle": 0, "textPlacement": False,
    "titlefield": "Hello", "titleIcon": "no",
    "textfield1": "", "textfield2": "", "textfield3": "",
}


def _box_piece(name, kind, x0, x1, y0, y1, top, **props):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co.x = x0 if v.co.x < 0 else x1
        v.co.y = y0 if v.co.y < 0 else y1
        v.co.z = 0.5 if v.co.z < 0 else top
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj["Object type"] = kind
    for key, value in props.items():
        obj[key] = value
    return obj


def test_shell_wall_follows_element_pieces_not_their_recesses():
    if not temp.PREMIUMVERSION:
        return  # the Shell is a Premium backplate
    m = _backplate_map()   # x -20..80, y -30..70; terrain about 3 mm high at the edges
    # A Single Extruder element piece at the +X edge, standing in for one
    # filling a recess there; its top is the printed surface. A building at
    # the -X edge stands on the map and must not raise the wall.
    _box_piece("EdgeForest", "FOREST", 72.0, 80.0, 15.0, 25.0, 9.0, elementMode="SINGLECOLORMODE_REMESH")
    _box_piece("EdgeHouse", "BUILDINGS", -20.0, -12.0, 15.0, 25.0, 9.0, elementMode="SINGLECOLORMODE_REMESH")
    # Its neighbour, with the tolerance gap two pieces leave between them
    # (2 x 0.12 mm): the wall must not dip into it.
    _box_piece("EdgeScree", "SCREE", 72.0, 80.0, 25.24, 35.0, 9.0, elementMode="SINGLECOLORMODE_REMESH")
    m["toleranceElements"] = 0.12
    assert post_process._fills_map_recess(bpy.data.objects["EdgeForest"])
    assert not post_process._fills_map_recess(bpy.data.objects["EdgeHouse"])
    session = _session([m])
    result = session.apply(bpy.context, "backplate", {
        "plateMode": "SHELL", "textLayout": "NONE", "settings": _BACKPLATE_SETTINGS})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    shell = next(o for o in bpy.context.scene.objects if o.get("Object type") == "SHELL")
    pts = [shell.matrix_world @ v.co for v in shell.data.vertices]

    def wall_top(on_side):
        return max(p.z for p in pts if on_side(p.x) and 17.0 < p.y < 23.0)

    forest_side = wall_top(lambda x: x > 80.0)
    house_side = wall_top(lambda x: x < -20.0)
    # The whole shell sits `tolerance` higher than the map it holds.
    map_lift = bpy.data.objects["PlateMap"].location.z + bpy.context.scene.tp3d.tolerance
    assert abs(forest_side - (9.0 + map_lift)) < 0.05, (forest_side, map_lift)
    assert forest_side - house_side > 5.0, (forest_side, house_side)
    # (the wall's top ring: the floor and underside lie below the map)
    gap_points = [p for p in pts if p.x > 80.0 and 24.5 < p.y < 26.0 and p.z > map_lift + 1.0]
    assert any(25.0 < p.y < 25.24 for p in gap_points), "no wall point over the gap"
    assert min(p.z for p in gap_points) > 9.0 + map_lift - 0.05, sorted((round(p.y, 2), round(p.z, 2)) for p in gap_points)
    session.dispose()


def test_backplate_solid_plate_apply_and_undo():
    m = _backplate_map()
    trail_name = _element("PlateTrail", m).name
    trail_z = bpy.data.objects[trail_name].location.z
    session = _session([m])
    info = session.info(bpy.context)["maps"][0]
    assert info["backplateReason"] is None, info["backplateReason"]
    assert info["outlineSize"] == [100.0, 100.0], info["outlineSize"]
    assert not info["backplate"]

    result = session.apply(bpy.context, "backplate", {
        "plateMode": "SOLID_PLATE", "textLayout": "OUTER_EDGE", "settings": _BACKPLATE_SETTINGS})
    assert result["rebuild"] and result["messages"][0]["level"] == "INFO", _messages_text(result)
    m = bpy.data.objects["PlateMap"]
    plates = [o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE"]
    texts = [o for o in bpy.context.scene.objects if o.get("Object type") == "TEXT"]
    assert len(plates) == 1 and len(texts) == 1, (plates, texts)
    plate = plates[0]
    assert plate["Shape"] == "SQUARE" and plate["plateMode"] == "SOLID_PLATE"
    # Centered on the map, wider than it by the border, on the ground.
    minx, miny, minz, maxx, maxy, _maxz = post_process._world_bounds(plate)
    assert abs((minx + maxx) / 2 - 30.0) < 0.5 and abs((miny + maxy) / 2 - 20.0) < 0.5, (minx, maxx, miny, maxy)
    assert maxx - minx > 110.0, maxx - minx
    assert abs(minz) < 1e-3, minz
    # The map (and what's on it) sits in the plate's pocket.
    lift = 4.0 - 1.5
    assert abs(m.location.z - lift) < 1e-4, m.location.z
    assert abs(bpy.data.objects[trail_name].location.z - (trail_z + lift)) < 1e-4
    assert bpy.context.scene.tp3d.plateThickness == 4.0  # the page's values became the scene's
    info = session.info(bpy.context)["maps"][0]
    assert info["backplate"] and info["backplateReason"] is None, info
    assert info["backplateSettings"]["plateMode"] == "SOLID_PLATE", info["backplateSettings"]
    assert info["backplateSettings"]["settings"]["titlefield"] == "Hello"
    assert info["base"] == plate.name  # magnets / dovetails now go into the plate

    # Applying again replaces it: new height, no text this time.
    thicker = dict(_BACKPLATE_SETTINGS, plateThickness=6.0)
    again = session.apply(bpy.context, "backplate", {"plateMode": "SOLID_PLATE", "textLayout": "NONE",
                                                      "settings": thicker})
    assert again["messages"][0]["level"] == "INFO", _messages_text(again)
    m = bpy.data.objects["PlateMap"]
    plates = [o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE"]
    assert len(plates) == 1 and not [o for o in bpy.context.scene.objects if o.get("Object type") == "TEXT"]
    assert abs(post_process._world_bounds(plates[0])[2]) < 1e-3
    assert abs(m.location.z - (6.0 - 1.5)) < 1e-4, m.location.z
    assert abs(bpy.data.objects[trail_name].location.z - (trail_z + 6.0 - 1.5)) < 1e-4

    # Nothing chosen removes it.
    removed = session.apply(bpy.context, "backplate", {"plateMode": "NONE", "textLayout": "NONE"})
    assert removed["messages"][0]["level"] == "INFO", _messages_text(removed)
    m = bpy.data.objects["PlateMap"]
    assert abs(m.location.z) < 1e-6 and not session.info(bpy.context)["maps"][0]["backplate"]
    assert abs(bpy.data.objects[trail_name].location.z - trail_z) < 1e-6
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE"]

    session.undo(bpy.context)  # the removal
    session.undo(bpy.context)  # the replacement
    m = bpy.data.objects["PlateMap"]
    assert abs(m.location.z - (4.0 - 1.5)) < 1e-4, m.location.z
    assert len([o for o in bpy.context.scene.objects if o.get("Object type") == "TEXT"]) == 1

    result = session.undo(bpy.context)
    assert result["rebuild"], _messages_text(result)
    m = bpy.data.objects["PlateMap"]
    assert abs(m.location.z) < 1e-6 and not m.get(post_process.BACKPLATE_PROP)
    assert abs(bpy.data.objects[trail_name].location.z - trail_z) < 1e-6
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") in {"PLATE", "TEXT"}]
    session.dispose()


def _plate_hit(plate, x, y):
    """Whether a ray straight down at world (x, y) hits *plate*."""
    inv = plate.matrix_world.inverted()
    origin = inv @ mathutils.Vector((x, y, 50.0))
    direction = (inv.to_3x3() @ mathutils.Vector((0.0, 0.0, -1.0))).normalized()
    return plate.ray_cast(origin, direction)[0]


def test_backplate_ribbon_slots_on_a_hexagon_plate():
    if not temp.PREMIUMVERSION:
        return  # Ribbon Slots are Premium (test_backplate_ribbon_slots_need_premium)
    m = _backplate_map("RibbonHex", offset=(0.0, 0.0), shape="HEXAGON")
    # Flat top/bottom hexagon, 100 mm corner to corner (86.6 mm tall).
    pts = [(50.0 * math.cos(math.radians(60 * i)), 50.0 * math.sin(math.radians(60 * i))) for i in range(6)]
    m["outline_wkt"] = m["map_polygon_wkt"] = "POLYGON ((" + ", ".join(
        f"{x:.6f} {y:.6f}" for x, y in pts + pts[:1]) + "))"
    session = _session([m])
    settings = dict(_BACKPLATE_SETTINGS, plateInsertValue=0.0, textfield1="Side", textfield3="Bottom",
                    ribbonSlots=True, ribbonCutoutWidth=35.0, ribbonSlotHeight=3.0)
    result = session.apply(bpy.context, "backplate", {
        "plateMode": "SOLID_PLATE", "textLayout": "OUTER_EDGE", "settings": settings})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    m = bpy.data.objects["RibbonHex"]
    plate = next(o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE")
    assert plate.get("ribbonSlots"), dict(plate)
    # The border runs from the map's flat top (43.3) to the plate's (53.3):
    # each slot sits in its middle, 35 mm long.
    for y in (48.3, -48.3):
        assert not _plate_hit(plate, 0.0, y), y
        assert not _plate_hit(plate, 16.0, y), y
        assert _plate_hit(plate, 20.0, y), y
        assert _plate_hit(plate, 0.0, y + 3.0) and _plate_hit(plate, 0.0, y - 3.0), y
    # Title and Text 3 (top and bottom) aren't built; Text 1 is.
    text = next(o for o in bpy.context.scene.objects if o.get("Object type") == "TEXT")
    verts = [text.matrix_world @ v.co for v in text.data.vertices]
    assert verts and not [v for v in verts if abs(v.x) < 8 and abs(v.y) > 40], "text in a slot spot"
    assert [v for v in verts if v.x < -20 and v.y > 20], "Text 1 missing"
    saved = session.info(bpy.context)["maps"][0]["backplateSettings"]["settings"]
    assert saved["ribbonSlots"] is True and saved["titlefield"] == "Hello", saved
    # The Backplate Text tool offers no balls on the slots' spots.
    fields = {s["field"] for s in post_process.edge_text_spots(m, post_process.find_companions(bpy.context, [m]))}
    assert "titlefield" not in fields and "textfield3" not in fields and "textfield1" in fields, fields

    # Off again: a plain plate, the title back.
    again = session.apply(bpy.context, "backplate", {"plateMode": "SOLID_PLATE", "textLayout": "OUTER_EDGE",
                                                      "settings": dict(settings, ribbonSlots=False)})
    assert again["messages"][0]["level"] == "INFO", _messages_text(again)
    plate = next(o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE")
    assert not plate.get("ribbonSlots") and _plate_hit(plate, 0.0, 48.3)
    text = next(o for o in bpy.context.scene.objects if o.get("Object type") == "TEXT")
    assert [v for v in (text.matrix_world @ v.co for v in text.data.vertices) if abs(v.x) < 8 and v.y > 40]
    session.dispose()


def test_backplate_ribbon_slots_need_premium():
    saved = temp.PREMIUMVERSION
    try:
        temp.PREMIUMVERSION = False
        m = _backplate_map("RibbonFree", offset=(0.0, 0.0), shape="HEXAGON")
        session = _session([m])
        result = session.apply(bpy.context, "backplate", {
            "plateMode": "SOLID_PLATE", "textLayout": "NONE",
            "settings": dict(_BACKPLATE_SETTINGS, plateInsertValue=0.0, ribbonSlots=True)})
        assert result["messages"][0]["level"] == "INFO", _messages_text(result)
        plate = next(o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE")
        assert not plate.get("ribbonSlots") and not bpy.context.scene.tp3d.ribbonSlots
        session.dispose()
    finally:
        temp.PREMIUMVERSION = saved


def test_underside_goes_into_the_backplate_unless_hidden():
    """Underside Text and Bottom Mark go into the backplate the map stands
    on -- or into the map itself while the page hides the backplate
    (plateHidden)."""
    m = _backplate_map()
    session = _session([m])
    result = session.apply(bpy.context, "backplate", {
        "plateMode": "SOLID_PLATE", "textLayout": "NONE", "settings": _BACKPLATE_SETTINGS})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    plate = next(o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE")
    plate_name = plate.name
    info = session.info(bpy.context)["maps"][0]
    assert info["mapBottomZ"] > info["bottomZ"] + 1.0, info  # the map sits up in the plate
    # The page's Hide Backplate button hides the parts flagged in the 3D view.
    path = os.path.join(_TMP.name, "backplate.glb")
    session.write_glb(bpy.context, path)
    gltf, _binary = _read_glb(path)
    flags = {n["name"]: n["extras"].get("backplate") for n in gltf["nodes"]}
    assert flags[plate_name] is True and flags["PlateMap"] is False, flags

    def counts():
        return (len(bpy.data.objects["PlateMap"].data.vertices),
                len(bpy.data.objects[plate_name].data.vertices))

    text = {"map": "PlateMap", "text": "Lo", "size": 8, "x": 30, "y": 20, "rotation": 0,
            "bottom": True, "operation": "negative"}
    for hidden in (False, True):
        before_map, before_plate = counts()
        result = session.apply(bpy.context, "text", dict(text, plateHidden=hidden))
        assert result["messages"][0]["level"] == "INFO", _messages_text(result)
        after_map, after_plate = counts()
        if hidden:
            assert after_map != before_map and after_plate == before_plate, (hidden, counts())
        else:
            assert after_plate != before_plate and after_map == before_map, (hidden, counts())
        session.undo(bpy.context)
        assert counts() == (before_map, before_plate)

        result = session.apply(bpy.context, "bottom_mark", {"cutout": False, "plateHidden": hidden})
        assert result["messages"][0]["level"] == "INFO", _messages_text(result)
        assert bpy.data.objects["PlateMap"]["BottomMark"]
        after_map, after_plate = counts()
        if hidden:
            assert after_map != before_map and after_plate == before_plate, (hidden, counts())
        else:
            assert after_plate != before_plate and after_map == before_map, (hidden, counts())
            # The mark sits in the plate's underside, not up at the map's.
            plate = bpy.data.objects[plate_name]
            assert abs(post_process._world_bounds(plate)[2]) < 1e-3
        session.undo(bpy.context)
        assert counts() == (before_map, before_plate)
        assert not bpy.data.objects["PlateMap"]["BottomMark"]
    session.dispose()


def test_backplate_codes_use_the_maps_own_trail():
    from TrailPrint3D.utils.metadata import stamp_trail_stats
    from TrailPrint3D.utils.text_objects import SHAPE_TEXT_CODES

    tp3d = bpy.context.scene.tp3d
    tp3d.total_length, tp3d.modelname, tp3d.sTime_str = 99.0, "Scene Trail", "9h 9m"
    m = _backplate_map("CodeMap")
    m["Horizontal Scale"] = 1.0
    stamp_trail_stats(m, "Lake Loop", length=12.3456, elevation=420.0, hours=2.5, date="2026-05-01")
    session = _session([m])
    codes = session.info(bpy.context)["maps"][0]["textCodes"]
    assert set(codes) == set(SHAPE_TEXT_CODES), codes
    assert codes["{length}"] == "12.35km", codes
    assert codes["{elevation}"] == "420.00m", codes
    assert codes["{duration}"] == "2h 30m", codes
    assert codes["{speed}"] == "4.94 km/h", codes
    assert codes["{date}"] == "2026-05-01" and codes["{name}"] == "Lake Loop", codes
    # The scene keeps the last generation's.
    assert tp3d.total_length == 99.0 and tp3d.modelname == "Scene Trail" and tp3d.sTime_str == "9h 9m"

    # A map generated without a trail: only its name, no stale trail values.
    _clear_scene()
    bare = _backplate_map("BareMap")
    stamp_trail_stats(bare, "Somewhere")
    codes = _session([bare]).info(bpy.context)["maps"][0]["textCodes"]
    assert codes["{length}"] == "0.00km" and codes["{duration}"] == "" and codes["{name}"] == "Somewhere", codes

    # An older map without stats: the scene's, as before.
    _clear_scene()
    old = _backplate_map("OldMap")
    codes = _session([old]).info(bpy.context)["maps"][0]["textCodes"]
    assert codes["{length}"] == "99.00km" and codes["{name}"] == "Scene Trail", codes
    session.dispose()


def test_backplate_refused_where_it_cannot_go():
    svg = _backplate_map("SvgMap", shape="SVG")
    session = _session([svg])
    assert session.info(bpy.context)["maps"][0]["backplateReason"]
    result = session.apply(bpy.context, "backplate", {"plateMode": "SOLID_PLATE", "textLayout": "NONE"})
    assert result["messages"][0]["level"] == "WARNING", _messages_text(result)
    session.dispose()

    _clear_scene()
    a = _backplate_map("TileA", offset=(0.0, 0.0))
    b = _backplate_map("TileB", offset=(100.0, 0.0))
    session = _session([a, b])
    # Several tiles: a tiled Solid Plate or nothing.
    result = session.apply(bpy.context, "backplate", {"plateMode": "NONE", "textLayout": "ON_MAP"})
    assert result["messages"][0]["level"] == "WARNING", _messages_text(result)
    assert "Solid Plate" in _messages_text(result), _messages_text(result)
    # Nothing chosen.
    result = session.apply(bpy.context, "backplate", {"plateMode": "NONE", "textLayout": "NONE"}, disabled=["TileB"])
    assert result["messages"][0]["level"] == "WARNING", _messages_text(result)
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE"]
    # Outer Edge text needs a plate -- without one it's dropped, and with
    # nothing else chosen there's nothing to build.
    result = session.apply(bpy.context, "backplate", {"plateMode": "NONE", "textLayout": "OUTER_EDGE"},
                           disabled=["TileB"])
    assert result["messages"][0]["level"] == "WARNING", _messages_text(result)
    session.dispose()


def test_backplate_tiled_across_tiles():
    """Several tiles: one plate per tile, the full border outside, and
    halfway across the gap where two tiles face each other."""
    # 100 mm squares, 10 mm apart in X; 20 % border of 100 mm = 10 mm.
    a = _backplate_map("TileA", offset=(0.0, 0.0))
    b = _backplate_map("TileB", offset=(110.0, 0.0))
    trail_name = _element("TileATrail", a).name
    trail_z = bpy.data.objects[trail_name].location.z
    session = _session([a, b])
    settings = dict(_BACKPLATE_SETTINGS, plateBevel=0.5)
    result = session.apply(bpy.context, "backplate", {
        "plateMode": "SOLID_PLATE", "textLayout": "OUTER_EDGE", "settings": settings})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    plates = sorted((o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE"),
                    key=lambda o: post_process._world_bounds(o)[0])
    assert len(plates) == 2, plates
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") == "TEXT"]
    (a0x, a0y, a0z, a1x, a1y, _), (b0x, _b0y, _bz, b1x, _b1y, _) = (
        post_process._world_bounds(p) for p in plates)
    # Outer sides: the full 10 mm border (bevel only rounds the edge).
    assert abs(a0x - -60.0) < 0.1 and abs(b1x - 170.0) < 0.1, (a0x, b1x)
    assert abs(a0y - -60.0) < 0.1 and abs(a1y - 60.0) < 0.1, (a0y, a1y)
    # Facing sides: both meet in the middle of the 10 mm gap.
    assert abs(a1x - 55.0) < 0.1 and abs(b0x - 55.0) < 0.1, (a1x, b0x)
    assert abs(a0z) < 1e-3
    # The seam is sharp on top (flush) but bevelled on the bottom: there
    # the plate stops the bevel's width short of the seam.
    verts = [plates[0].matrix_world @ v.co for v in plates[0].data.vertices]
    top_z = max(v.z for v in verts)
    bottom_z = min(v.z for v in verts)
    top_seam = max(v.x for v in verts if abs(v.z - top_z) < 1e-4)
    bottom_seam = max(v.x for v in verts if abs(v.z - bottom_z) < 1e-4)
    assert abs(top_seam - 55.0) < 0.05, top_seam
    assert abs(bottom_seam - 54.5) < 0.05, bottom_seam
    # Every tile (and what's on it) is lifted into its own plate's pocket.
    lift = 4.0 - 1.5
    for name in ("TileA", "TileB"):
        m = bpy.data.objects[name]
        assert abs(m.location.z - lift) < 1e-4, (name, m.location.z)
        assert m.get(post_process.BACKPLATE_PROP)
    assert abs(bpy.data.objects[trail_name].location.z - (trail_z + lift)) < 1e-4
    infos = session.info(bpy.context)["maps"]
    assert all(i["backplate"] for i in infos), infos
    assert {i["base"] for i in infos} == {p.name for p in plates}

    # Again: replaced, not stacked.
    again = session.apply(bpy.context, "backplate", {"plateMode": "SOLID_PLATE", "textLayout": "NONE",
                                                      "settings": dict(settings, plateThickness=6.0)})
    assert again["messages"][0]["level"] == "INFO", _messages_text(again)
    assert len([o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE"]) == 2
    assert abs(bpy.data.objects["TileB"].location.z - (6.0 - 1.5)) < 1e-4
    assert abs(bpy.data.objects[trail_name].location.z - (trail_z + 6.0 - 1.5)) < 1e-4

    # Nothing chosen removes them all.
    removed = session.apply(bpy.context, "backplate", {"plateMode": "NONE", "textLayout": "NONE"})
    assert removed["messages"][0]["level"] == "INFO", _messages_text(removed)
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") == "PLATE"]
    for name in ("TileA", "TileB"):
        assert abs(bpy.data.objects[name].location.z) < 1e-6
    assert abs(bpy.data.objects[trail_name].location.z - trail_z) < 1e-6
    session.dispose()


def _objects_of(kind):
    return [o for o in bpy.context.scene.objects if o.get("Object type") == kind]


def test_backplate_text_on_a_single_backplate():
    m = _backplate_map()
    session = _session([m])
    info = session.info(bpy.context)["maps"][0]
    assert info["edgeTextReason"] and not info["edgeTextSpots"], info["edgeTextReason"]
    result = session.apply(bpy.context, "backplate", {"plateMode": "SOLID_PLATE", "textLayout": "NONE",
                                                      "settings": _BACKPLATE_SETTINGS})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    info = session.info(bpy.context)["maps"][0]
    assert info["edgeTextReason"] is None, info["edgeTextReason"]
    spots = {s["field"]: s for s in info["edgeTextSpots"]}
    assert set(spots) == {"titlefield", "textfield1", "textfield2", "textfield3"}, spots
    # Square map centred at (30, 20), 50 mm to its edge, 10 mm border: the
    # middle of the border is 55 mm out, on the plate's top.
    assert abs(spots["titlefield"]["x"] - 30.0) < 0.1 and abs(spots["titlefield"]["y"] - 75.0) < 0.1, spots
    assert abs(spots["textfield3"]["x"] - 85.0) < 0.1, spots
    assert abs(spots["titlefield"]["z"] - 4.0) < 0.1, spots
    assert info["edgeTexts"] == {}

    result = session.apply(bpy.context, "backplate_text", {"texts": {"PlateMap": {
        "titlefield": "Top", "textfield2": "Bottom", "textfield1": "  "}}})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert len(_objects_of("PLATE")) == 1 and len(_objects_of("TEXT")) == 1
    info = session.info(bpy.context)["maps"][0]
    assert info["edgeTexts"] == {"titlefield": "Top", "textfield2": "Bottom"}, info["edgeTexts"]
    assert info["backplateSettings"]["settings"]["plateThickness"] == 4.0  # the plate kept its settings
    m = bpy.data.objects["PlateMap"]
    assert abs(m.location.z - (4.0 - 1.5)) < 1e-4, m.location.z

    # Every text taken away.
    result = session.apply(bpy.context, "backplate_text", {"texts": {}})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert len(_objects_of("PLATE")) == 1 and not _objects_of("TEXT")
    session.dispose()


def test_backplate_text_on_tiled_backplates():
    a = _backplate_map("TileA", offset=(0.0, 0.0))
    b = _backplate_map("TileB", offset=(110.0, 0.0))
    session = _session([a, b])
    result = session.apply(bpy.context, "backplate", {"plateMode": "SOLID_PLATE", "textLayout": "NONE",
                                                      "settings": _BACKPLATE_SETTINGS})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    infos = {i["name"]: i for i in session.info(bpy.context)["maps"]}
    # No spot on the edges the two tiles share (A's east, B's west).
    fields_a = {s["field"] for s in infos["TileA"]["edgeTextSpots"]}
    fields_b = {s["field"] for s in infos["TileB"]["edgeTextSpots"]}
    assert fields_a == {"titlefield", "textfield1", "textfield2"}, fields_a
    assert fields_b == {"titlefield", "textfield2", "textfield3"}, fields_b

    # Text on both tiles; one aimed at A's shared edge is left out.
    result = session.apply(bpy.context, "backplate_text", {"texts": {
        "TileA": {"titlefield": "Alpha", "textfield3": "Hidden"}, "TileB": {"textfield3": "East"}}})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert len(_objects_of("PLATE")) == 2 and len(_objects_of("TEXT")) == 2
    infos = {i["name"]: i for i in session.info(bpy.context)["maps"]}
    assert infos["TileA"]["edgeTexts"] == {"titlefield": "Alpha"}, infos["TileA"]["edgeTexts"]
    assert infos["TileB"]["edgeTexts"] == {"textfield3": "East"}, infos["TileB"]["edgeTexts"]

    def plate_bounds():
        return sorted((post_process._world_bounds(p) for p in _objects_of("PLATE")), key=lambda b: b[0])

    # The plates are still cut halfway, also after changing one tile alone.
    result = session.apply(bpy.context, "backplate_text", {"texts": {"TileA": {"textfield2": "South"}}},
                           disabled=["TileB"])
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    (_a0x, _, _, a1x, _, _), (b0x, _, _, b1x, _, _) = plate_bounds()
    assert abs(a1x - 55.0) < 0.1 and abs(b0x - 55.0) < 0.1 and abs(b1x - 170.0) < 0.1, (a1x, b0x, b1x)
    infos = {i["name"]: i for i in session.info(bpy.context)["maps"]}
    assert infos["TileA"]["edgeTexts"] == {"textfield2": "South"}, infos["TileA"]["edgeTexts"]
    assert infos["TileB"]["edgeTexts"] == {"textfield3": "East"}, infos["TileB"]["edgeTexts"]
    assert len(_objects_of("TEXT")) == 2

    # The Backplate popup's Apply again (a new height) keeps every tile's texts.
    again = session.apply(bpy.context, "backplate", {"plateMode": "SOLID_PLATE", "textLayout": "NONE",
                                                      "settings": dict(_BACKPLATE_SETTINGS, plateThickness=6.0)})
    assert again["messages"][0]["level"] == "INFO", _messages_text(again)
    infos = {i["name"]: i for i in session.info(bpy.context)["maps"]}
    assert infos["TileA"]["edgeTexts"] == {"textfield2": "South"}, infos["TileA"]["edgeTexts"]
    assert len(_objects_of("TEXT")) == 2 and len(_objects_of("PLATE")) == 2
    session.dispose()


def test_backplate_tiled_3x3_every_plate_bevelled():
    """3 x 3 tiles: corners where four tiles meet must not leave tiny edges
    that shrink a plate's bevel to nothing -- every plate keeps its full
    bottom bevel on every side (top: only its outer sides)."""
    _check_tiled_plates_bevelled(110.0)


def test_backplate_tiled_without_tile_spacing_bevelled():
    """The same with no tile spacing: tiles touching each other leave no
    step where a seam leaves a tile's corner, so the bevel isn't clamped."""
    _check_tiled_plates_bevelled(100.0)


def _check_tiled_plates_bevelled(pitch):
    maps = [_backplate_map(f"T{r}{c}", offset=(c * pitch, r * pitch)) for r in range(3) for c in range(3)]
    session = _session(maps)
    result = session.apply(bpy.context, "backplate", {
        "plateMode": "SOLID_PLATE", "textLayout": "NONE",
        "settings": dict(_BACKPLATE_SETTINGS, plateBevel=1.0, titlefield="")})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    plates = _objects_of("PLATE")
    assert len(plates) == 9, plates
    for p in plates:
        verts = [p.matrix_world @ v.co for v in p.data.vertices]
        bottom_z = min(v.z for v in verts)
        bottom =[v for v in verts if abs(v.z - bottom_z) < 1e-4]
        for axis in ("x", "y"):
            # Measured against the whole plate, not its top: with no tile
            # spacing a tile's top can be only its outer border, the map's
            # pocket being the rest.
            lo_a, hi_a = min(getattr(v, axis) for v in verts), max(getattr(v, axis) for v in verts)
            lo_b, hi_b = min(getattr(v, axis) for v in bottom), max(getattr(v, axis) for v in bottom)
            assert abs((lo_b - lo_a) - 1.0) < 0.05 or abs(lo_b - lo_a) < 0.05, (p.name, axis, lo_a, lo_b)
            # The bottom outline is the full outline less the bevel.
            assert hi_b - lo_b < hi_a - lo_a - 1.5, (p.name, axis, lo_a, hi_a, lo_b, hi_b)
        # The bottom's shortest edge is a real one, not a leftover sliver.
        me = p.data
        bz = min(v.co.z for v in me.vertices)
        lens = [(me.vertices[e.vertices[0]].co - me.vertices[e.vertices[1]].co).length for e in me.edges
                if all(abs(me.vertices[i].co.z - bz) < 1e-4 for i in e.vertices)]
        assert min(lens) > 0.4, (p.name, sorted(lens)[:3])
    session.dispose()


def test_tile_plate_cells_split_hexagons_halfway():
    """Hexagon tiles in a honeycomb: neighbouring cells meet on the middle
    line of the gap and never overlap."""
    from shapely.geometry import Polygon

    from TrailPrint3D.utils.plate import tile_plate_cells

    def hexagon(cx, cy, r=50.0):
        return Polygon([(cx + r * math.cos(math.radians(60 * k)), cy + r * math.sin(math.radians(60 * k)))
                        for k in range(6)])

    gap = 6.0
    pitch = 2 * 50.0 * math.cos(math.radians(30)) + gap  # flat side to flat side
    centres = [(0.0, 0.0), (0.0, pitch),
               (pitch * math.cos(math.radians(30)), pitch / 2)]
    outlines = [hexagon(*c) for c in centres]
    cells = tile_plate_cells(outlines)
    assert len(cells) == 3
    for i, cell in enumerate(cells):
        assert cell.contains(outlines[i]), i
        for j, other in enumerate(cells):
            if j > i:
                assert cell.intersection(other).area < 1.0, (i, j, cell.intersection(other).area)
    # The seam between the stacked pair runs along y = pitch / 2.
    import shapely

    ys = shapely.get_coordinates(cells[0].intersection(cells[1]))[:, 1]
    assert len(ys) and all(abs(y - pitch / 2) < 0.05 for y in ys), ys


def test_tile_plate_cells_without_tile_spacing():
    """Tiles with no gap share their edges: each cell still holds its whole
    tile (no triangular hole in its plate) and none reaches into another."""
    from shapely.geometry import Polygon

    from TrailPrint3D.utils.plate import tile_plate_cells

    def hexagon(cx, cy, r=50.0):
        return Polygon([(cx + r * math.cos(math.radians(60 * k)), cy + r * math.sin(math.radians(60 * k)))
                        for k in range(6)])

    def square(cx, cy, s=100.0):
        return Polygon([(cx - s / 2, cy - s / 2), (cx + s / 2, cy - s / 2),
                        (cx + s / 2, cy + s / 2), (cx - s / 2, cy + s / 2)])

    pitch = 2 * 50.0 * math.cos(math.radians(30))
    honeycomb = [hexagon(0.0, 0.0), hexagon(0.0, pitch),
                 hexagon(pitch * math.cos(math.radians(30)), pitch / 2)]
    grid = [square(0.0, 0.0), square(100.0, 0.0), square(0.0, 100.0), square(100.0, 100.0)]
    for outlines in (honeycomb, grid):
        cells = tile_plate_cells(outlines)
        for i, cell in enumerate(cells):
            assert outlines[i].difference(cell).area < 1e-3, (i, outlines[i].difference(cell).area)
            for j, other in enumerate(outlines):
                if j != i:
                    assert cell.intersection(other).area < 1e-3, (i, j, cell.intersection(other).area)
            for j, other in enumerate(cells):
                if j > i:
                    assert cell.intersection(other).area < 1.0, (i, j, cell.intersection(other).area)


def test_tile_plate_cells_nearly_touching_tiles():
    """Tiles generated with no tile spacing overlap or miss each other by a
    few thousandths of a mm: their plates still meet on one straight seam --
    no overlap, and no tiny edges (kinks) that would clamp the bevel."""
    import shapely
    from shapely.geometry import Polygon

    from TrailPrint3D.utils.plate import tile_plate_cells

    def hexagon(cx, cy, r=50.0):
        return Polygon([(cx + r * math.cos(math.radians(60 * k)), cy + r * math.sin(math.radians(60 * k)))
                        for k in range(6)])

    pitch = 2 * 50.0 * math.cos(math.radians(30))
    outlines = [hexagon(0.0, 0.0), hexagon(0.0, pitch - 0.005),  # overlapping
                hexagon(pitch * math.cos(math.radians(30)) + 0.004, pitch / 2)]  # just apart
    cells = tile_plate_cells(outlines)
    for i, cell in enumerate(cells):
        assert outlines[i].difference(cell).area < 0.5, (i, outlines[i].difference(cell).area)
        plate = outlines[i].buffer(10.0, join_style=2).intersection(cell).simplify(0.02, preserve_topology=True)
        assert plate.geom_type == "Polygon", plate.geom_type
        cs = shapely.get_coordinates(plate)
        shortest = min(math.dist(a, b) for a, b in zip(cs[:-1], cs[1:]))
        assert shortest > 1.0, (i, shortest)
        for j in range(i + 1, len(cells)):
            assert cell.intersection(cells[j]).area < 1e-3, (i, j, cell.intersection(cells[j]).area)


def test_color_by_height_sem_piece_explodes_apart():
    """A Single Extruder Color by Height piece is a copy of the map (same
    Object type, so the page's role 'map') but printed apart: the preview
    must tell it from the map itself, or the Explode button stays hidden."""
    a = _terrain_map("ExplodeMap")
    _select([a])
    session = _session([a])
    result = session.apply(bpy.context, "color_height",
                           {"threshold": 50, "color": [0.9, 0.9, 0.9], "mode": "SEM"})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    pieces = [o for o in bpy.context.scene.objects if o.get("IsMountainPiece")
              and o.name.startswith("ExplodeMap")]
    assert pieces, "no piece split off"
    path = os.path.join(_TMP.name, "explode.glb")
    session.write_glb(bpy.context, path)
    gltf, _binary = _read_glb(path)
    extras = {n["name"]: n["extras"] for n in gltf["nodes"] if "extras" in n}

    # The page's explodeUnit (postProcessGenerator.html).
    def unit(d):
        if d.get("exportGroup") == 1 or (d.get("role") == "map" and d.get("map")):
            return "with-map"
        return d.get("name")

    assert unit(extras["ExplodeMap"]) == "with-map", extras["ExplodeMap"]
    for piece in pieces:
        assert unit(extras[piece.name]) == piece.name, extras[piece.name]
    assert len({unit(d) for d in extras.values()}) >= 2  # the button shows
    session.undo(bpy.context)
    session.dispose()


def test_undo_stack_is_bounded():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    for _i in range(post_process.MAX_UNDO_STEPS + 2):
        result = session.apply(bpy.context, "color_height",
                               {"threshold": 20 + _i * 5, "color": [0.9, 0.9, 0.9], "mode": "paint"})
        assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert len(session.info(bpy.context)["undo"]) == post_process.MAX_UNDO_STEPS
    session.dispose()
    # Disposing frees every snapshot copy -- nothing named TileA.00x is left.
    assert [o.name for o in bpy.data.objects if o.name.startswith("TileA")] == ["TileA"]


def test_text_preview_and_apply():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    before = set(bpy.data.objects.keys())
    preview = session.preview(bpy.context, "text", {"text": "Hi", "size": 10})
    tris = preview["triangles"]
    assert len(tris) > 12 and len(tris) % 6 == 0
    xs = tris[0::2]
    assert -15 < min(xs) < 0 < max(xs) < 15  # centred
    assert set(bpy.data.objects.keys()) == before  # preview leaves nothing behind

    result = session.apply(bpy.context, "text", {
        "map": "TileA", "text": "Hi", "size": 10, "x": 20, "y": -20, "rotation": 30,
        "bottom": False, "operation": "negative",
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    result = session.apply(bpy.context, "text", {
        "map": "TileA", "text": "Lo", "size": 8, "x": 0, "y": 0, "rotation": 0, "bottom": True,
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    session.undo(bpy.context)
    session.undo(bpy.context)
    assert set(bpy.data.objects.keys()) == before
    session.dispose()


def test_pin_apply_cutout_and_undo():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    before = set(bpy.data.objects.keys())
    n_verts = len(a.data.vertices)
    tp3d = bpy.context.scene.tp3d

    result = session.apply(bpy.context, "pin", {"map": "TileA", "x": 20, "y": -20, "height": 8, "diameter": 3,
                                                "cutout": False})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    # (The undo snapshot keeps its own backup of the map outside the scene.)
    pins = [o for o in bpy.context.scene.objects if o.name.startswith("Pin_")]
    assert len(pins) == 1, pins
    pin = pins[0]
    assert abs(pin.location.x - 20) < 1e-4 and abs(pin.location.y + 20) < 1e-4
    assert tuple(pin.scale) == (1.0, 1.0, 1.0)
    # 8 mm tall, 3 mm across the top, its tip 1 mm under the surface it stands on.
    surface = post_process_surface_z(a, 20, -20)
    corners = [pin.matrix_world @ mathutils.Vector(c) for c in pin.bound_box]
    assert abs(min(c.z for c in corners) - (surface - 1)) < 1e-3, (corners, surface)
    assert abs(max(c.z for c in corners) - min(c.z for c in corners) - 8) < 1e-3
    assert abs(max(c.x for c in corners) - min(c.x for c in corners) - 3) < 1e-3
    assert len(bpy.data.objects["TileA"].data.vertices) == n_verts  # no socket
    assert pin in post_process.find_companions(bpy.context, [bpy.data.objects["TileA"]])
    assert tp3d.pinCutout is False

    result = session.apply(bpy.context, "pin", {"map": "TileA", "x": -20, "y": 20,
                                                "cutout": True, "clearance": 0.3})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert len(bpy.data.objects["TileA"].data.vertices) > n_verts  # socket cut
    assert tp3d.pinCutout is True and abs(tp3d.pinCutoutClearance - 0.3) < 1e-6
    assert not any(n.endswith("_socket_cutter") for n in bpy.data.objects.keys())

    # Printed with the map without a socket, on its own with one -- in the
    # export groups and in what the page's exploded view gets.
    tile = bpy.data.objects["TileA"]
    pins = sorted((o for o in bpy.context.scene.objects if o.name.startswith("Pin_")), key=lambda o: o.location.x)
    with_socket, without = pins  # x -20, x 20
    assert without["ExportGroup"] == 1 and with_socket["ExportGroup"] == 0
    assert without["Object type"] == "PIN" and without["PARENT"] == tile
    path = os.path.join(_TMP.name, "pins.glb")
    session.write_glb(bpy.context, path)
    gltf, _binary = _read_glb(path)
    groups = {n["name"]: n["extras"].get("exportGroup") for n in gltf["nodes"]}
    assert groups[without.name] == 1 and groups[with_socket.name] == 0, groups

    # Sizes that can't be built are kept buildable: 1 mm of height goes
    # into the map, the flag fits on its pole and reaches out past it.
    assert post_process.pin_sizes("cone", {}) == {"height": 4.0, "diameter": 1.6}
    assert post_process.pin_sizes("cone", {"height": 0.5, "diameter": -1}) == {"height": 2.0, "diameter": 1.6}
    flag = post_process.pin_sizes("flag", {"height": 5, "flagHeight": 9, "flagLength": 0.2, "poleDiameter": "x"})
    assert flag == {"height": 5.0, "flagLength": 1.2, "flagHeight": 4.0, "poleDiameter": 1.2}, flag

    session.undo(bpy.context)
    session.undo(bpy.context)
    assert set(bpy.data.objects.keys()) == before
    assert len(bpy.data.objects["TileA"].data.vertices) == n_verts
    session.dispose()


def test_flag_pin_apply_cutout_and_undo():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    before = set(bpy.data.objects.keys())
    n_verts = len(a.data.vertices)
    old_verts = {(round(v.co.x, 3), round(v.co.y, 3), round(v.co.z, 3)) for v in a.data.vertices}
    surface = post_process_surface_z(a, 15, 10)

    result = session.apply(bpy.context, "pin", {"map": "TileA", "style": "flag", "x": 15, "y": 10,
                                                "rotation": 90, "height": 18, "flagLength": 9, "flagHeight": 6,
                                                "poleDiameter": 1.8, "cutout": True, "clearance": 0.2})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    flags = [o for o in bpy.context.scene.objects if o.name.startswith("Pin_")]
    assert len(flags) == 1 and flags[0].name.startswith("Pin_Flag"), flags
    flag = flags[0]
    assert abs(math.degrees(flag.rotation_euler.z) - 90) < 1e-4
    # Pole bottom 1 mm under the surface; the pennant points along +Y (turned 90°).
    # (surface: measured before the socket was cut)
    corners = [flag.matrix_world @ mathutils.Vector(c) for c in flag.bound_box]
    assert abs(min(c.z for c in corners) - (surface - 1)) < 1e-3
    assert abs(max(c.z for c in corners) - min(c.z for c in corners) - 18) < 1e-3
    assert abs(max(c.y for c in corners) - 10 - 9) < 1e-3
    # Flag as thick as the pole, flush with it on both sides (prints lying flat).
    pole_d = 1.8
    assert abs((max(c.x for c in corners) - 15) - pole_d / 2) < 1e-3
    assert abs((15 - min(c.x for c in corners)) - pole_d / 2) < 1e-3
    # Socket cut from the pole only: the temporary pole cutter is gone, and
    # the map grew only near the pole (not out to the pennant's tip).
    tile = bpy.data.objects["TileA"]
    assert len(tile.data.vertices) > n_verts
    assert not any(n.endswith("_pole") or n.endswith("_socket_cutter") for n in bpy.data.objects.keys())
    new_far = [v.co for v in tile.data.vertices
               if (round(v.co.x, 3), round(v.co.y, 3), round(v.co.z, 3)) not in old_verts
               and math.hypot(v.co.x - 15, v.co.y - 10) > 0.9 + 0.2 + 0.05]
    assert not new_far, new_far[:5]

    session.undo(bpy.context)
    assert set(bpy.data.objects.keys()) == before
    assert len(bpy.data.objects["TileA"].data.vertices) == n_verts
    session.dispose()


def post_process_surface_z(map_obj, x, y):
    from TrailPrint3D.utils.mesh_ops import RaycastPointToMeshZ

    return RaycastPointToMeshZ((x, y, 0.0), map_obj)


def test_svg_and_heightmap_previews():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    before = set(bpy.data.objects.keys())
    preview = session.preview(bpy.context, "svg", {"svgPath": os.path.join(_SAMPLES, "star.svg")})
    assert len(preview["triangles"]) > 6, preview
    assert set(bpy.data.objects.keys()) == before
    assert bpy.context.view_layer.objects.active == a  # selection put back

    hm = session.preview(bpy.context, "heightmap", {
        "gpxPath": os.path.join(_SAMPLES, "BetweenLakes.gpx"), "length": 60, "height": 12})
    xs = [p[0] for p in hm["outline"]]
    ys = [p[1] for p in hm["outline"]]
    assert abs(min(xs) + 30) < 1e-6 and abs(max(xs) - 30) < 1e-6
    assert min(ys) == 0 and abs(max(ys) - 12) < 1e-6
    missing = session.preview(bpy.context, "heightmap", {"gpxPath": os.path.join(_TMP.name, "nope.gpx")})
    assert missing["outline"] == [] and missing["error"]

    mags = session.preview(bpy.context, "magnets", {"diameter": 6, "count": 3, "margin": 3})["magnets"]
    assert mags[0]["placed"] == 3 and len(mags[0]["centers"]) == 3
    session.dispose()


def test_svg_apply():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    result = session.apply(bpy.context, "svg", {
        "map": "TileA", "svgPath": os.path.join(_SAMPLES, "star.svg"), "scale": 0.5,
        "x": 10, "y": 10, "rotation": 0, "bottom": False, "operation": "negative",
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    session.undo(bpy.context)
    session.dispose()


def test_text_and_svg_across_tiles():
    """A shape over the seam of two tiles goes onto both, not just the one
    its center is on -- and one well inside a tile leaves the other alone."""
    a = _terrain_map("TileA")
    b = _terrain_map("TileB", offset=(101.0, 0.0))
    session = _session([a, b])

    def counts():
        return len(a.data.polygons), len(b.data.polygons)

    start = counts()
    result = session.apply(bpy.context, "text", {
        "map": "TileA", "text": "HELLO", "size": 12, "x": 48, "y": 0, "rotation": 0,
        "bottom": False, "operation": "negative",
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    after_text = counts()
    assert after_text[0] != start[0] and after_text[1] != start[1], (start, after_text)

    result = session.apply(bpy.context, "svg", {
        # star.svg is ~15 mm across at scale 1 -- this one spans x 30..60.
        "map": "TileA", "svgPath": os.path.join(_SAMPLES, "star.svg"), "scale": 2.0,
        "x": 45, "y": 25, "rotation": 0, "bottom": True,
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    after_svg = counts()
    assert after_svg[0] != after_text[0] and after_svg[1] != after_text[1], (after_text, after_svg)

    result = session.apply(bpy.context, "text", {
        "map": "TileA", "text": "A", "size": 8, "x": -20, "y": 0, "rotation": 0,
        "bottom": False, "operation": "negative",
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert counts()[1] == after_svg[1]
    session.dispose()


def test_switched_off_tiles_are_left_alone():
    """Tiles switched off on the page (request "disabled") get nothing from
    Apply or the magnet preview -- a shape over the seam only goes onto the
    tile that's still on, and one only on a switched-off tile changes nothing."""
    a = _terrain_map("TileA")
    b = _terrain_map("TileB", offset=(101.0, 0.0))
    session = _session([a, b])

    def counts():
        # By name: a refused Apply puts the scene back with fresh objects.
        objs = bpy.data.objects
        return len(objs["TileA"].data.polygons), len(objs["TileB"].data.polygons)

    start = counts()
    result = session.handle(bpy.context, {
        "kind": "apply", "action": "text", "disabled": ["TileB"],
        "params": {"map": "TileA", "text": "HELLO", "size": 12, "x": 48, "y": 0, "rotation": 0,
                   "bottom": False, "operation": "negative"},
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    after = counts()
    assert after[0] != start[0] and after[1] == start[1], (start, after)

    # Placed on the switched-off tile, reaching nothing else.
    result = session.handle(bpy.context, {
        "kind": "apply", "action": "text", "disabled": ["TileB"],
        "params": {"map": "TileB", "text": "A", "size": 8, "x": 121, "y": 0, "rotation": 0,
                   "bottom": False, "operation": "negative"},
    })
    assert result["messages"][0]["level"] == "WARNING", _messages_text(result)
    assert counts() == after
    assert len(session._undo_stack) == 1

    result = session.handle(bpy.context, {
        "kind": "apply", "action": "text", "disabled": ["TileA", "TileB"],
        "params": {"map": "TileA", "text": "A", "size": 8, "x": 0, "y": 0, "rotation": 0},
    })
    assert result["messages"][0]["level"] == "WARNING", _messages_text(result)
    assert counts() == after

    preview = session.handle(bpy.context, {
        "kind": "preview", "action": "magnets", "disabled": ["TileB"],
        "params": {"diameter": 6, "count": 3, "margin": 3},
    })["preview"]
    assert [e["map"] for e in preview["magnets"]] == ["TileA"], preview
    session.dispose()




def test_map_connectors_beside_the_tiles_are_part_of_the_page():
    """The Multi Tile Generator's map connectors lie in a block beside the
    tiles, not on one -- they still belong to the page (viewer, export) by
    the batch's MultitileIndex; another batch's don't."""
    a = _terrain_map("TileA")
    b = _terrain_map("TileB", offset=(101.0, 0.0))
    a["MultitileIndex"] = 5
    b["MultitileIndex"] = 6

    def connector(name, index):
        bpy.ops.mesh.primitive_cube_add(size=4, location=(170.0, 0.0, 2.0))
        obj = bpy.context.object
        obj.name = name
        obj["Object type"] = "CONNECTOR"
        obj["ExportGroup"] = 0
        obj["MultitileIndex"] = index
        return obj

    ours = connector("MapConnector2mm", 5)
    other = connector("MapConnector2mm.other", 9)
    session = _session([a, b])
    _maps, companions = session.page_objects(bpy.context)
    assert ours in companions and other not in companions, [o.name for o in companions]
    session.dispose()


def test_puzzle_mode_paints_text_and_marks_every_piece():
    """The puzzle generators hand off to the page in puzzle mode: it works
    on the selected puzzle pieces (never on them otherwise). Text over a
    seam goes onto both pieces, always painted on top -- even when asked
    to cut in from below, which would change the pieces' shape. Bottom
    Mark marks every piece; every other tool is refused."""
    a = _terrain_map("PieceA")
    b = _terrain_map("PieceB", offset=(101.0, 0.0))
    for piece, col in ((a, 0), (b, 1)):
        piece["PuzzleRow"] = 0
        piece["PuzzleCol"] = col
    _select([a, b])
    assert post_process.find_page_maps(bpy.context) == []
    assert [o.name for o in post_process.find_page_maps(bpy.context, puzzle=True)] == ["PieceA", "PieceB"]

    session = post_process.PostProcessSession(["PieceA", "PieceB"], puzzle=True)
    assert session.info(bpy.context)["puzzle"] is True
    result = session.apply(bpy.context, "magnets", {"count": 2})
    assert result["messages"][0]["level"] == "ERROR", _messages_text(result)

    def shapes():
        objs = bpy.data.objects
        return [tuple(round(v, 3) for c in objs[n].bound_box for v in c) for n in ("PieceA", "PieceB")]

    start = shapes()
    result = session.apply(bpy.context, "text", {
        "map": "PieceA", "text": "HELLO", "size": 12, "x": 48, "y": 0, "rotation": 0,
        "bottom": True, "operation": "negative", "color": [1.0, 0.0, 0.0],
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert shapes() == start
    for name in ("PieceA", "PieceB"):
        mats = [m.name for m in bpy.data.objects[name].data.materials if m]
        assert any(m.startswith("PAINT_") for m in mats), (name, mats)

    result = session.apply(bpy.context, "bottom_mark", {"cutout": False})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert all(bpy.data.objects[n]["BottomMark"] for n in ("PieceA", "PieceB"))
    session.dispose()


def test_painted_text_on_puzzle_pieces_goes_into_their_shared_texture():
    """Puzzle pieces keep the paint texture of the map they were cut from
    (one image, each piece's UVs on its own part). Painted text is baked
    into it at the right spot -- not left as per-face materials, which
    broke pieces -- and the page's Undo takes it back out."""
    import numpy as np

    res = 128
    stale = bpy.data.images.get("Whole_MMU_Paint")
    if stale is not None:
        bpy.data.images.remove(stale)
    image = bpy.data.images.new("Whole_MMU_Paint", width=res, height=res)
    image.pixels.foreach_set([0.1, 0.5, 0.1, 1.0] * (res * res))
    mat = bpy.data.materials.new("Whole_MMU_Paint")
    mat.use_nodes = True
    node = mat.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = image
    # The whole puzzle spans world x -50..151, y -50..50.
    pieces = []
    for name, offset, col in (("PieceA", 0.0, 0), ("PieceB", 101.0, 1)):
        piece = _terrain_map(name, offset=(offset, 0.0))
        piece["PuzzleRow"] = 0
        piece["PuzzleCol"] = col
        mesh = piece.data
        mesh.materials.clear()
        mesh.materials.append(mat)
        uv = mesh.uv_layers.new(name="UVMap")
        for li, loop in enumerate(mesh.loops):
            v = mesh.vertices[loop.vertex_index].co
            uv.data[li].uv = ((v.x + offset + 50) / 201, (v.y + 50) / 100)
        mesh["3mf_is_paint_texture"] = True
        mesh["3mf_paint_extruder_colors"] = "{}"
        pieces.append(piece)
    _select(pieces)
    session = post_process.PostProcessSession(["PieceA", "PieceB"], puzzle=True)
    result = session.apply(bpy.context, "text", {
        "map": "PieceA", "text": "HELLO", "size": 12, "x": 50, "y": 0, "rotation": 0,
        "bottom": False, "operation": "paint", "color": [1.0, 0.0, 0.0],
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    for name in ("PieceA", "PieceB"):
        mats = [m.name for m in bpy.data.objects[name].data.materials if m]
        assert mats == ["Whole_MMU_Paint"], (name, mats)

    def red_columns():
        px = np.empty(res * res * 4, dtype=np.float32)
        bpy.data.images["Whole_MMU_Paint"].pixels.foreach_get(px)
        px = px.reshape(res, res, 4)
        red = (px[:, :, 0] > 0.9) & (px[:, :, 1] < 0.1)
        return np.nonzero(red.any(axis=0))[0]

    cols = red_columns()
    # Text centered at world x 50 (u ~0.5), a few cm wide, on both pieces.
    assert len(cols) and cols.min() < res * 0.5 < cols.max(), cols
    assert cols.min() > res * 0.25 and cols.max() < res * 0.75, cols

    result = session.undo(bpy.context)
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert not len(red_columns())
    session.dispose()


def test_snow_on_puzzle_pieces_shares_one_snowline_and_their_texture():
    """Snow works in puzzle mode, over the pieces as one map: one height
    range and one Coverage % for all of them -- a flat, low piece next to
    a hill gets no snow (measured alone, its own top would be its 100 %)
    -- and it is painted into the texture the pieces share, at each
    piece's own spot on it."""
    import numpy as np

    res = 128
    for stale in ("Whole_MMU_Paint",):
        if bpy.data.images.get(stale) is not None:
            bpy.data.images.remove(bpy.data.images[stale])
    image = bpy.data.images.new("Whole_MMU_Paint", width=res, height=res)
    image.pixels.foreach_set([0.1, 0.5, 0.1, 1.0] * (res * res))
    mat = bpy.data.materials.new("Whole_MMU_Paint")
    mat.use_nodes = True
    mat.node_tree.nodes.new("ShaderNodeTexImage").image = image
    # The whole puzzle spans world x -50..151, y -50..50.
    pieces = []
    for name, offset, col in (("SnowPieceA", 0.0, 0), ("SnowPieceB", 101.0, 1)):
        piece = _terrain_map(name, offset=(offset, 0.0))
        piece["PuzzleRow"] = 0
        piece["PuzzleCol"] = col
        mesh = piece.data
        if col == 1:
            # Flat and low: the hill's foot, 3 mm.
            for v in mesh.vertices:
                if v.co.z > 0.0:
                    v.co.z = 3.0
            mesh.update()
        mesh.materials.clear()
        mesh.materials.append(mat)
        uv = mesh.uv_layers.new(name="UVMap")
        for li, loop in enumerate(mesh.loops):
            v = mesh.vertices[loop.vertex_index].co
            uv.data[li].uv = ((v.x + offset + 50) / 201, (v.y + 50) / 100)
        mesh["3mf_is_paint_texture"] = True
        mesh["3mf_paint_extruder_colors"] = "{}"
        pieces.append(piece)
    bpy.context.view_layer.update()
    _select(pieces)
    before = np.array(image.pixels[:]).reshape(res, res, 4)
    session = post_process.PostProcessSession(["SnowPieceA", "SnowPieceB"], puzzle=True)

    preview = session.handle(bpy.context, {"kind": "preview", "action": "snow", "params": _SNOW_PAGE})["preview"]
    faces = {e["map"]: e["faces"] for e in preview["snow"]}
    assert faces["SnowPieceA"] > 0 and faces["SnowPieceB"] == 0, faces

    result = session.handle(bpy.context, {"kind": "apply", "action": "snow", "params": _SNOW_PAGE})
    assert "Snow applied" in _messages_text(result), _messages_text(result)
    assert bpy.data.objects["SnowPieceA"].get("Snow") is True
    assert not bpy.data.objects["SnowPieceB"].get("Snow")

    after = np.array(image.pixels[:]).reshape(res, res, 4)
    white = (np.rint(after[..., :3] * 255) == 255).all(axis=-1)
    rows, cols = np.nonzero(white)
    assert len(cols) > 20, len(cols)
    # On piece A's part of the texture (u < 101/201), around its hill's
    # top at world x 0 -> u 50/201 -- not stretched over the whole image.
    assert cols.max() < res * 101 / 201, cols.max()
    assert abs(cols.mean() - res * 50 / 201) < res * 0.08, cols.mean()
    assert abs(rows.mean() - res * 0.5) < res * 0.1, rows.mean()

    session.undo(bpy.context)
    assert np.allclose(np.array(image.pixels[:]).reshape(res, res, 4), before)
    session.dispose()


def test_generation_goes_into_its_own_collection():
    """Everything a generator run adds to the scene lands in one new
    collection, tagged with the generator's kind; a failed run moves
    nothing, and debug output keeps its own collection."""
    from TrailPrint3D.utils import scene as scene_utils

    keep = _terrain_map("Existing")
    debug = bpy.data.collections.get("TP3D_Debug") or bpy.data.collections.new("TP3D_Debug")
    if debug.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(debug)
    with scene_utils.generation_collection(bpy.context, "map", "Map") as gen:
        new_map = _terrain_map("NewMap")
        trail = _element("NewTrail", new_map)
        dbg = bpy.data.objects.new("DebugThing", None)
        debug.objects.link(dbg)
    col = gen.collection
    assert col is not None and col.get(scene_utils.GENERATION_COLLECTION_PROP) == "map", col
    assert {o.name for o in col.objects} == {"NewMap", "NewTrail"}, [o.name for o in col.objects]
    assert [c.name for c in new_map.users_collection] == [col.name]
    assert col not in keep.users_collection and col not in dbg.users_collection

    try:
        with scene_utils.generation_collection(bpy.context, "map", "Broken") as failed:
            _terrain_map("HalfDone")
            raise RuntimeError("generation failed")
    except RuntimeError:
        pass
    assert failed.collection is None and bpy.data.collections.get("Broken") is None


def test_save_puts_the_map_into_my_maps():
    """Nothing goes into My Maps on its own: the page's Save does it (file,
    thumbnail, gallery entry), and saves later changes over the same entry
    -- the page knows whether there's anything to save. Once it's gone from
    the scene, opening it brings the map back, paint texture included;
    deleting removes its files."""
    import time as _time

    import numpy as np

    from TrailPrint3D import library
    from TrailPrint3D.utils import scene as scene_utils

    # A library of its own: earlier tests' generations are saved too.
    folder = os.path.join(_TMP.name, "library_test")
    prefs = bpy.context.preferences.addons["TrailPrint3D"].preferences
    prefs.library_folder = folder
    try:
        _check_library(library, scene_utils, folder, np, _time)
    finally:
        prefs.library_folder = _LIBRARY


def test_save_uses_the_file_name_as_the_map_name():
    from TrailPrint3D import library
    from TrailPrint3D.utils import scene as scene_utils

    folder = os.path.join(_TMP.name, "library_names")
    prefs = bpy.context.preferences.addons["TrailPrint3D"].preferences
    prefs.library_folder = folder
    try:
        with scene_utils.generation_collection(bpy.context, "map", "Map") as gen:
            m = _terrain_map("NamedMap")
        collection = gen.collection
        session = _session([m])
        # The File name starts as the map's own name (one name for export
        # and My Maps).
        own = collection.name
        assert session.info(bpy.context)["exportName"] == own
        # No name typed: the map keeps its own.
        result = session.handle(bpy.context, {"kind": "save", "params": {"name": ""}})
        assert "Saved" in _messages_text(result), _messages_text(result)
        assert collection.name == own
        first_id = collection[library.LIBRARY_ID_PROP]
        # A typed File name becomes the map's name in My Maps -- as a new
        # entry: the one saved under the old name stays as it was.
        session.handle(bpy.context, {"kind": "save", "params": {"name": "  Zugspitze  "}})
        assert collection.name == "Zugspitze"
        assert collection[library.LIBRARY_ID_PROP] != first_id, "a new name saves a new entry"
        entry = [e for e in library.list_maps(folder) if e["id"] == collection[library.LIBRARY_ID_PROP]]
        assert entry and entry[0]["name"] == "Zugspitze", entry
        old = [e for e in library.list_maps(folder) if e["id"] == first_id]
        assert old and old[0]["name"] == own, old
        assert session.info(bpy.context)["mapName"] == "Zugspitze"
        assert session.info(bpy.context)["exportName"] == "Zugspitze"
        assert len(library.list_maps(folder)) == 2
        # Saving again under the same name goes over its own entry.
        session.handle(bpy.context, {"kind": "save", "params": {"name": "Zugspitze"}})
        assert len(library.list_maps(folder)) == 2, "same name saves over the same entry"
        # A name another saved map has gets a number.
        with scene_utils.generation_collection(bpy.context, "map", "Map") as gen2:
            other = _terrain_map("OtherMap", offset=(300, 0))
        other_session = _session([other])
        other_session.handle(bpy.context, {"kind": "save", "params": {"name": "Zugspitze"}})
        assert gen2.collection.name == "Zugspitze 2", gen2.collection.name
    finally:
        prefs.library_folder = _LIBRARY


def test_save_again_after_its_my_maps_entry_was_deleted():
    from TrailPrint3D import library
    from TrailPrint3D.utils import scene as scene_utils

    folder = os.path.join(_TMP.name, "library_resave")
    prefs = bpy.context.preferences.addons["TrailPrint3D"].preferences
    prefs.library_folder = folder
    try:
        with scene_utils.generation_collection(bpy.context, "map", "Map") as gen:
            m = _terrain_map("ResaveMap")
        session = _session([m])
        session.handle(bpy.context, {"kind": "save", "params": {}})
        map_id = gen.collection[library.LIBRARY_ID_PROP]
        assert session.info(bpy.context)["saved"] is True
        assert library.delete_map(folder, map_id)
        # The page's refresh (after a delete in My Maps) hears it's gone.
        result = session.handle(bpy.context, {"kind": "refresh"})
        assert result == {"refresh_info": True}
        info = session.info(bpy.context)
        assert info["saved"] is False and info["changed"] is True, info
        session.handle(bpy.context, {"kind": "save", "params": {}})
        assert [e["id"] for e in library.list_maps(folder)] == [gen.collection[library.LIBRARY_ID_PROP]]
        assert session.info(bpy.context)["saved"] is True
    finally:
        prefs.library_folder = _LIBRARY


def _check_library(library, scene_utils, _LIBRARY, np, _time):
    with scene_utils.generation_collection(bpy.context, "map", "Map") as gen:
        m = _terrain_map("LibMap")
        image = bpy.data.images.new("LibMap_MMU_Paint", width=8, height=8)  # in memory, not packed
        image.pixels.foreach_set([0.2, 0.6, 0.2, 1.0] * 64)
        mat = bpy.data.materials.new("LibMap_MMU_Paint")
        mat.use_nodes = True
        mat.node_tree.nodes.new("ShaderNodeTexImage").image = image
        m.data.materials.append(mat)
    col = gen.collection
    assert library.list_maps(_LIBRARY) == []          # not saved by itself
    session = _session([m])
    info = session.info(bpy.context)
    assert info["saved"] is False and info["changed"] is True and info["mapName"] == col.name

    result = session.handle(bpy.context, {"kind": "save"})
    assert result["messages"][0]["level"] == "INFO" and result.get("refresh_info"), _messages_text(result)
    map_id = col.get(library.LIBRARY_ID_PROP)
    entries = library.list_maps(_LIBRARY)
    assert [e["id"] for e in entries] == [map_id], entries
    assert entries[0]["thumb"] and entries[0]["maps"] == 1 and entries[0]["kind"] == "map", entries[0]
    info = session.info(bpy.context)
    assert info["saved"] is True and info["changed"] is False and info["mapId"] == map_id
    first_saved = entries[0]["modified"]

    # A change makes it "changed" until saved again -- over the same entry.
    result = session.apply(bpy.context, "bottom_mark", {"cutout": False})
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert session.info(bpy.context)["changed"] is True
    _time.sleep(0.05)
    session.handle(bpy.context, {"kind": "save"})
    entries = library.list_maps(_LIBRARY)
    assert len(entries) == 1 and entries[0]["modified"] > first_saved
    assert session.info(bpy.context)["changed"] is False

    session.dispose()

    # Gone from the scene (a fresh Blender session) -- still in the library.
    for obj in list(col.all_objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.collections.remove(col)
    bpy.data.images.remove(bpy.data.images["LibMap_MMU_Paint"])

    loaded = library.load_map(bpy.context.scene, map_id)
    assert loaded is not None and "LibMap" in [o.name for o in loaded.objects]
    assert bpy.data.objects["LibMap"]["BottomMark"]
    img = bpy.data.images.get("LibMap_MMU_Paint")
    assert img is not None and img.packed_file is not None  # self-contained file
    px = np.empty(8 * 8 * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    assert abs(px[1] - 0.6) < 0.01, px[:4]
    # Opening it again finds the copy that's already there.
    assert library.load_map(bpy.context.scene, map_id) is loaded

    assert library.delete_map(_LIBRARY, map_id)
    assert library.list_maps(_LIBRARY) == []
    assert library.load_map(bpy.context.scene, "no-such-map") is None
    assert not library.valid_id("../escape")


def test_opening_a_saved_map_overwrites_a_collection_of_the_same_name():
    """Opening a map from My Maps while another collection already has its
    name replaces that collection (and its objects) -- the map comes in
    under its own names, not as "Name.001" next to the old one."""
    from TrailPrint3D import library
    from TrailPrint3D.utils import scene as scene_utils

    folder = os.path.join(_TMP.name, "library_clash")
    prefs = bpy.context.preferences.addons["TrailPrint3D"].preferences
    prefs.library_folder = folder
    try:
        with scene_utils.generation_collection(bpy.context, "map", "Map") as gen:
            _terrain_map("ClashMap")
        col = gen.collection
        col.name = "Clash Map"
        map_id = library.save_collection(col)
        for obj in list(col.all_objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.collections.remove(col)

        other = bpy.data.collections.new("Clash Map")   # not a generation's
        bpy.context.scene.collection.children.link(other)
        stale = bpy.data.objects.new("ClashMap", bpy.data.meshes.new("ClashStale"))
        other.objects.link(stale)

        loaded = library.load_map(bpy.context.scene, map_id)
        assert loaded is not None and loaded.name == "Clash Map", loaded and loaded.name
        assert loaded[library.LIBRARY_ID_PROP] == map_id
        assert [o.name for o in loaded.objects] == ["ClashMap"], [o.name for o in loaded.objects]
        assert "ClashStale" not in bpy.data.meshes and "Clash Map.001" not in bpy.data.collections
    finally:
        prefs.library_folder = _LIBRARY


def test_a_saved_map_keeps_its_post_processing_settings():
    """Saving a map to My Maps keeps the Post-processing settings in use --
    the scene's (contour lines, magnets...) and the page's own (trees,
    snow...) -- and opening it again puts them back."""
    import json

    from TrailPrint3D import library, post_process
    from TrailPrint3D.utils import scene as scene_utils

    folder = os.path.join(_TMP.name, "library_settings")
    prefs = bpy.context.preferences.addons["TrailPrint3D"].preferences
    prefs.library_folder = folder
    state = post_process.page_state_path()
    tp3d = bpy.context.scene.tp3d
    attrs = ("cl_distance", "cl_offset", "magnetDiameter", "mountain_color", "cl_useRealMeters", "plateMode")
    before = {a: getattr(tp3d, a) for a in attrs}
    before["mountain_color"] = tuple(before["mountain_color"])
    try:
        trees = {"shape": "round", "size": 6.5, "spacing": 17, "seed": 4}
        with open(state, "w", encoding="utf-8") as f:
            json.dump({"trees": trees, "snow": {"height": 1.2}}, f)
        tp3d.cl_distance = 123.0
        tp3d.magnetDiameter = 7.5
        tp3d.mountain_color = (0.1, 0.2, 0.3, 1.0)[:len(tp3d.mountain_color)]
        tp3d.cl_useRealMeters = not before["cl_useRealMeters"]
        with scene_utils.generation_collection(bpy.context, "map", "Map") as gen:
            _terrain_map("SettingsMap")
        col = gen.collection
        map_id = library.save_collection(col)
        assert map_id

        # Other settings in use, and the map gone from the scene.
        tp3d.cl_distance = 50.0
        tp3d.magnetDiameter = 3.0
        tp3d.mountain_color = (0.9, 0.9, 0.9, 1.0)[:len(tp3d.mountain_color)]
        tp3d.cl_useRealMeters = before["cl_useRealMeters"]
        with open(state, "w", encoding="utf-8") as f:
            json.dump({"trees": {"shape": "pine", "size": 9, "spacing": 30, "seed": 0}}, f)
        for obj in list(col.all_objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.collections.remove(col)

        loaded = library.load_map(bpy.context.scene, map_id)
        assert loaded is not None
        assert abs(tp3d.cl_distance - 123.0) < 1e-4, tp3d.cl_distance
        assert abs(tp3d.magnetDiameter - 7.5) < 1e-4, tp3d.magnetDiameter
        assert abs(tp3d.mountain_color[2] - 0.3) < 1e-4, tuple(tp3d.mountain_color)
        assert tp3d.cl_useRealMeters is (not before["cl_useRealMeters"])
        with open(state, encoding="utf-8") as f:
            page = json.load(f)
        assert page["trees"] == trees and page["snow"] == {"height": 1.2}, page

        # A copy already in the scene keeps the settings in use.
        tp3d.cl_distance = 77.0
        assert library.load_map(bpy.context.scene, map_id) is loaded
        assert abs(tp3d.cl_distance - 77.0) < 1e-4

        # Unknown or broken values are skipped, not fatal.
        post_process.restore_settings(bpy.context.scene, {
            "scene": {"no_such_prop": 1, "magnetDiameter": "x", "cl_offset": 2.0}, "page": None})
        assert abs(tp3d.magnetDiameter - 7.5) < 1e-4 and abs(tp3d.cl_offset - 2.0) < 1e-4
    finally:
        prefs.library_folder = _LIBRARY
        for a, v in before.items():
            setattr(tp3d, a, v)


def test_new_generation_clears_the_previous_ones():
    """A new generation takes the earlier ones out of the scene -- the saved
    ones come back from My Maps, unsaved ones are gone. Maps that aren't a
    generation's (older files) stay, and a Multi Tile Extend run
    (clear_previous=False) keeps what it builds on."""
    from TrailPrint3D import library
    from TrailPrint3D.utils import scene as scene_utils

    legacy = _terrain_map("OldMap", offset=(500.0, 0.0))
    with scene_utils.generation_collection(bpy.context, "map", "Map") as first:
        _terrain_map("FirstMap")
    first_id = library.save_collection(first.collection)
    with scene_utils.generation_collection(bpy.context, "map", "Map") as unsaved:
        _terrain_map("UnsavedMap")
    assert "FirstMap" not in bpy.data.objects
    with scene_utils.generation_collection(bpy.context, "map", "Map"):
        _terrain_map("SecondMap")
    assert "UnsavedMap" not in bpy.data.objects
    assert "OldMap" in bpy.data.objects and legacy.name == "OldMap"
    assert "SecondMap" in bpy.data.objects

    with scene_utils.generation_collection(bpy.context, "multitile", "Multi-tile", clear_previous=False):
        _terrain_map("ExtendTile", offset=(101.0, 0.0))
    assert "SecondMap" in bpy.data.objects and "ExtendTile" in bpy.data.objects

    assert library.load_map(bpy.context.scene, first_id) is not None
    assert "FirstMap" in bpy.data.objects


def test_remove_previous_models_off_keeps_them():
    """The Settings popup's "Remove Previous Models" (Other tab), on by
    default: off, a new generation leaves the earlier ones in the scene;
    back on, it clears them again. Set through the page's /update_setting."""
    from TrailPrint3D.utils import scene as scene_utils
    from TrailPrint3D.utils import ui_state

    tp3d = bpy.context.scene.tp3d
    assert tp3d.removePreviousModels is True
    try:
        ui_state.apply_setting_update(tp3d, "removePreviousModels", False)
        assert tp3d.removePreviousModels is False
        with scene_utils.generation_collection(bpy.context, "map", "Map"):
            _terrain_map("KeptA")
        with scene_utils.generation_collection(bpy.context, "map", "Map"):
            _terrain_map("KeptB", offset=(200.0, 0.0))
        assert "KeptA" in bpy.data.objects and "KeptB" in bpy.data.objects

        ui_state.apply_setting_update(tp3d, "removePreviousModels", True)
        with scene_utils.generation_collection(bpy.context, "map", "Map"):
            _terrain_map("KeptC", offset=(400.0, 0.0))
        assert "KeptA" not in bpy.data.objects and "KeptB" not in bpy.data.objects
        assert "KeptC" in bpy.data.objects
    finally:
        tp3d.removePreviousModels = True


def test_generations_get_telling_names_and_can_be_renamed():
    """A new generation is named after what the user gave (typed or the GPX
    track's name), else the place it shows, else its coordinates; puzzles
    and the like get their kind in front, repeats a number. Renaming in My
    Maps renames the entry and its collection -- also one that's reopened
    later."""
    from unittest.mock import patch

    from TrailPrint3D import library
    from TrailPrint3D.utils import scene as scene_utils

    folder = os.path.join(_TMP.name, "library_names")
    prefs = bpy.context.preferences.addons["TrailPrint3D"].preferences
    prefs.library_folder = folder
    tp3d = bpy.context.scene.tp3d

    def generate(kind, label, name="M", lat=47.42, lon=10.98):
        with scene_utils.generation_collection(bpy.context, kind, label, clear_previous=False) as gen:
            m = _terrain_map(name + str(len(bpy.data.objects)))
            m["latitude"], m["longitude"] = lat, lon
        return gen.collection

    try:
        with patch.object(library, "place_name", lambda lat, lon, timeout=4.0: "Garmisch-Partenkirchen"):
            tp3d.modelname = "Zugspitze via Höllental"   # typed / from the GPX
            assert generate("map", "Map").name == "Zugspitze via Höllental"
            tp3d.modelname = "Terrain"                   # the old placeholder
            assert generate("map", "Map").name == "Garmisch-Partenkirchen"
            assert generate("map", "Map").name == "Garmisch-Partenkirchen 2"
            puzzle = generate("puzzle", "Jigsaw Puzzle")
            assert puzzle.name == "Jigsaw · Garmisch-Partenkirchen", puzzle.name
            library.save_collection(puzzle)
        with patch.object(library, "place_name", lambda lat, lon, timeout=4.0: None):  # offline
            name = generate("map", "Map").name
            assert name.startswith("47.42° N 10.98° E · "), name

        map_id = puzzle[library.LIBRARY_ID_PROP]
        assert library.rename_map(bpy.context.scene, map_id, "  My   Puzzle ") == "My Puzzle"
        assert puzzle.name == "My Puzzle"
        assert "My Puzzle" in [e["name"] for e in library.list_maps(folder)]
        assert library.rename_map(bpy.context.scene, map_id, "   ") is None

        # Renamed while out of the scene: reopened under the new name.
        for obj in list(puzzle.all_objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.collections.remove(puzzle)
        assert library.rename_map(bpy.context.scene, map_id, "Holiday Puzzle") == "Holiday Puzzle"
        assert library.load_map(bpy.context.scene, map_id).name == "Holiday Puzzle"
    finally:
        tp3d.modelname = ""
        prefs.library_folder = _LIBRARY


def test_generation_remembers_its_settings_for_going_back():
    """A generation keeps the settings it was made with (its page's history
    entry) and its generator on its collection -- also through My Maps. Going
    back hands them to that generator's page once: the fields through
    /get_state, the rest through /history_restore; never to another page."""
    import json
    import pathlib
    from unittest.mock import patch

    from TrailPrint3D import library, operators
    from TrailPrint3D.utils import scene as scene_utils

    history = pathlib.Path(_TMP.name) / "map_generator_history.json"
    entry = {"id": "h123", "settings": {"coords": [1, 2, 3, 4], "resolution": 9},
             "settingsState": {"scaleElevation": 2.5}, "thumbnail": "data:image/png;base64,AAAA"}
    history.write_text(json.dumps([{"id": "other"}, entry]), encoding="utf-8")
    page = pathlib.Path("generators/map_generator.html")
    with patch.object(picker_server._Handler, "history_path", history, create=True), \
         patch.object(picker_server._Handler, "html_path", page, create=True):
        with scene_utils.generation_collection(bpy.context, "map", "Map", history_id="h123") as gen:
            m = _terrain_map("BackMap")
    col = gen.collection
    assert col[scene_utils.GENERATOR_PROP] == "map_generator"
    stored = json.loads(col[scene_utils.GENERATOR_STATE_PROP])
    assert stored["settings"]["resolution"] == 9 and stored["page"] == "map_generator"
    assert "thumbnail" not in stored  # images stay in the history file

    # Kept in the saved map: reopened later, it still knows its settings.
    map_id = library.save_collection(col)
    for obj in list(col.all_objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.collections.remove(col)
    col = library.load_map(bpy.context.scene, map_id)
    op_id, origin = operators.TP3D_OT_post_process_generator._map_origin([bpy.data.objects["BackMap"]])
    assert op_id == "map_generator" and origin["id"] == "h123", (op_id, origin)

    picker_server.set_pending_restore(origin)
    assert picker_server._take_pending_restore("puzzleGenerator", "state") is None   # another page
    assert picker_server._take_pending_restore("map_generator", "state")["settings"]["resolution"] == 9
    assert picker_server._take_pending_restore("map_generator", "state") is None     # only once
    assert picker_server._take_pending_restore("map_generator", "settings")["settingsState"] == {"scaleElevation": 2.5}
    assert picker_server._pending_restore is None

    picker_server.set_pending_restore(origin)
    picker_server._pending_restore["at"] -= picker_server._PENDING_RESTORE_SECONDS + 1  # stale
    assert picker_server._take_pending_restore("map_generator", "state") is None


def test_opening_a_map_takes_the_others_out_of_the_scene():
    """Opening a map from My Maps leaves just that one in Blender, so
    switching back and forth doesn't pile up. What wasn't saved stays
    unsaved (the page offers to save first). A map that's gone clears
    nothing."""
    import threading
    from unittest.mock import patch

    from TrailPrint3D import library
    from TrailPrint3D.utils import scene as scene_utils

    with scene_utils.generation_collection(bpy.context, "map", "Map", clear_previous=False) as a:
        _terrain_map("SwitchA")
    with scene_utils.generation_collection(bpy.context, "map", "Map", clear_previous=False) as b:
        _terrain_map("SwitchB", offset=(150.0, 0.0))
    a_id, b_id = library.save_collection(a.collection), library.save_collection(b.collection)
    bpy.data.objects["SwitchB"]["EditedAfterSave"] = True   # never saved

    def open_map(map_id):
        request = {"action": "open", "id": map_id, "done": threading.Event()}
        picker_server._pending_library.put(request)
        with patch.object(picker_server, "_open_in_window", lambda *a, **k: {"ok": True, "next_url": "x"}):
            picker_server.process_library_requests(object())
        return request["result"]

    assert open_map("no-such-map")["ok"] is False
    assert "SwitchA" in bpy.data.objects and "SwitchB" in bpy.data.objects

    assert open_map(a_id)["ok"]
    assert "SwitchA" in bpy.data.objects and "SwitchB" not in bpy.data.objects

    assert open_map(b_id)["ok"]
    assert "SwitchB" in bpy.data.objects and "SwitchA" not in bpy.data.objects
    assert not bpy.data.objects["SwitchB"].get("EditedAfterSave")  # the saved version


def test_configuration_model_switch_finds_the_generators_map():
    """The header's Configuration / Model switch: a generator page is told
    whether its map is in Blender, and "Model" opens Post-processing on
    exactly that map."""
    import threading
    from unittest.mock import patch

    from TrailPrint3D.utils import scene as scene_utils

    with scene_utils.generation_collection(bpy.context, "map", "Map", clear_previous=False):
        _terrain_map("ModelMap")
    other = _terrain_map("Unrelated", offset=(300.0, 0.0))
    _select([other])

    assert picker_server.build_generator_menu("generators/map_generator.html")["hasModel"] is True
    assert picker_server.build_generator_menu("generators/puzzleGenerator.html")["hasModel"] is False
    assert picker_server.build_generator_menu("generators/postProcessGenerator.html")["hasModel"] is False

    request = {"id": "post_process_generator", "from": "map_generator", "done": threading.Event()}
    picker_server._pending_generator_switch.put(request)
    with patch.object(picker_server, "_open_in_window", lambda *a, **k: {"ok": True, "next_url": "x"}):
        assert picker_server.process_generator_switch(object())
    assert [o.name for o in bpy.context.selected_objects] == ["ModelMap"]


def test_glb_parts_name_their_tile():
    """Each part in the viewer's GLB names the tile it sits on, so the page
    can grey a switched-off tile's parts with it."""
    a = _terrain_map("TileA")
    b = _terrain_map("TileB", offset=(101.0, 0.0))
    trail = _element("TrailB", b)
    session = _session([a, b])
    maps, companions = session.page_objects(bpy.context)
    assert trail in companions
    assert post_process.tile_of(trail, maps) == "TileB"
    assert post_process.tile_of(a, maps) == "TileA"
    session.dispose()


def test_svg_cut_in_keeps_a_floor():
    """"Cut in" engraves the SVG -- it must never cut through to the base."""
    from mathutils import Vector

    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    n_verts = len(a.data.vertices)
    result = session.apply(bpy.context, "svg", {
        "map": "TileA", "svgPath": os.path.join(_SAMPLES, "star.svg"), "scale": 3.0,
        "x": 20, "y": 0, "rotation": 0, "bottom": False, "operation": "negative",
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["TileA"]
    assert len(a.data.vertices) != n_verts  # something was cut
    up = Vector((0, 0, 1))
    floors = []
    for dx in range(-4, 5, 2):
        for dy in range(-4, 5, 2):
            hit, loc, _n, _i = a.ray_cast(Vector((20 + dx, dy, -5)), up)
            assert hit and abs(loc.z) < 1e-3, ("bottom missing -- cut through", dx, dy, hit, loc)
            hit, loc, _n, _i = a.ray_cast(loc + up * 1e-3, up)
            assert hit, ("nothing above the base", dx, dy)
            floors.append(loc.z)
    assert min(floors) > 1.0, floors
    session.dispose()


def test_text_cut_in_over_bottom_recess_keeps_a_floor():
    """"Cut in" text over a recess in the map's underside (bottom text here;
    side walls, magnet holes and dovetails alike) must still stop 1 mm below
    the terrain -- not at the recess, which cut straight through."""
    from mathutils import Vector

    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    result = session.apply(bpy.context, "text", {
        "map": "TileA", "text": "MMMM", "size": 14, "x": 20, "y": 0, "rotation": 0, "bottom": True,
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    result = session.apply(bpy.context, "text", {
        "map": "TileA", "text": "MMMM", "size": 14, "x": 20, "y": 0, "rotation": 0,
        "bottom": False, "operation": "negative",
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["TileA"]
    up = Vector((0, 0, 1))
    floors = []
    for dx in range(-16, 17, 2):
        for dy in range(-5, 6, 2):
            hit, loc, _n, _i = a.ray_cast(Vector((20 + dx, dy, -5)), up)
            assert hit and loc.z < 1.0, ("bottom missing -- cut through", dx, dy, hit, loc)
            hit, loc, _n, _i = a.ray_cast(loc + up * 1e-3, up)
            assert hit, ("nothing above the underside", dx, dy)
            floors.append(loc.z)
    # The terrain is at least 3 mm high, so the cut stops at 2 mm or above.
    assert min(floors) > 1.5, sorted(floors)[:5]
    session.dispose()


def test_text_cut_in_at_map_edge_keeps_a_wall():
    """"Cut in" text running off the map's edge leaves a 1 mm wall
    standing there instead of opening up the side."""
    from mathutils import Vector

    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    result = session.apply(bpy.context, "text", {
        "map": "TileA", "text": "MMMM", "size": 14, "x": 45, "y": 0, "rotation": 0,
        "bottom": False, "operation": "negative",
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    a = bpy.data.objects["TileA"]
    inward = Vector((-1, 0, 0))
    walls = []
    cut_found = False
    for dy in range(-4, 5, 2):
        # Between the cut's floor (~2.75 mm) and the terrain (~3.75 mm at
        # the edge): the outer wall, then the cut.
        hit, loc, _n, _i = a.ray_cast(Vector((60, dy, 3.3)), inward)
        assert hit and abs(loc.x - 50) < 1e-3, ("outer wall missing", dy, hit, loc)
        hit, loc2, _n, _i = a.ray_cast(loc + inward * 1e-3, inward)
        if hit and loc2.x > 45:
            cut_found = True
            walls.append(50 - loc2.x)
    assert cut_found, "text did not cut near the edge"
    # Rows through gaps between letters see a thicker wall; the thinnest is
    # where a letter runs off the edge.
    assert 0.95 < min(walls) < 1.05, walls
    session.dispose()


def test_svg_is_30_mm_at_scale_1_and_older_steps_keep_their_size():
    """The page sends svgSize: every SVG starts that long, whatever size the
    file says it has. Without it (older map files) the import size stays."""
    session = _session([_terrain_map("TileA")])
    files = {
        "icon": ('viewBox="0 0 24 24"', 24, 24, 0.677),
        "pixels": ('width="100" height="50"', 100, 50, 2.822),
        "millimetres": ('width="50mm" height="50mm" viewBox="0 0 500 500"', 250, 500, 5.0),
    }
    for name, (attrs, w, h, old) in files.items():
        path = os.path.join(_TMP.name, name + ".svg")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}><path d="M0,0H{w}V{h}H0Z"/></svg>')
        for params, want in (({"svgSize": 30}, 30.0), ({}, old)):
            t = session._preview_svg(bpy.context, {"svgPath": path, **params})["triangles"]
            size = (max(t[::2]) - min(t[::2]), max(t[1::2]) - min(t[1::2]))
            assert abs(max(size) - want) < 0.01, (name, params, size)
            assert abs(size[0] / size[1] - w / h) < 0.01, (name, params, size)
    session.dispose()


def test_svg_import_has_no_sliver_faces_and_bottom_keeps_every_part():
    """Straight runs drawn as curves (a "q" corner with almost collinear
    points, an all-"c" rectangle) used to fill into zero-area triangles,
    which made the bottom-side clip (EXACT boolean) drop whole parts."""
    import bmesh

    from TrailPrint3D.utils.scene import importSVGtoMerge

    path = os.path.join(_TMP.name, "slivers.svg")
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 650">'
            '<path d="M230,650h-6.5c-72.8,0-145.6,0-218.5,0q-6.6,0-6.6-6.4c0-64,0-128-.1-192,0-4,1-6,5-7.6L230,356Z"/>'
            '<path d="M270,10c50,0,100,0,150,.01,0,50,0,100,.01,150-50,0-100,0-150-.01Z"/>'
            '<path d="M0,0H230V300L0,400Z"/></svg>'
        )
    a = _terrain_map("TileA")
    _select([a])
    bpy.context.scene.cursor.location = (0, 0, 0)
    svg = importSVGtoMerge(a, path)
    bm = bmesh.new()
    bm.from_mesh(svg.data)
    slivers = sum(1 for face in bm.faces if face.calc_area() < 1e-6)
    open_edges = sum(1 for e in bm.edges if not e.is_manifold)
    bm.free()
    assert slivers == 0 and open_edges == 0, (slivers, open_edges)
    bpy.data.objects.remove(svg, do_unlink=True)

    session = _session([a])
    result = session.apply(bpy.context, "svg", {
        "map": "TileA", "svgPath": path, "scale": 2.0, "x": 0, "y": 0, "rotation": 0, "bottom": True,
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    inlays = [o for o in bpy.context.scene.objects if o.name != "TileA"]
    assert len(inlays) == 1
    bm = bmesh.new()
    bm.from_mesh(inlays[0].data)
    bm.transform(inlays[0].matrix_world)
    seen, part_points = set(), []
    for face in bm.faces:
        if face.index in seen:
            continue
        stack, comp = [face], []
        seen.add(face.index)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.edges:
                for nb in e.link_faces:
                    if nb.index not in seen:
                        seen.add(nb.index)
                        stack.append(nb)
        down = max(comp, key=lambda f: f.calc_area() if f.normal.z < -0.5 else 0.0)
        part_points.append(down.calc_center_median().copy())
    bm.free()
    assert len(part_points) == 3, len(part_points)
    # ...and every part sits in a real recess: the clipped SVG isn't
    # watertight, and a MANIFOLD-only boolean used to cut nothing at all.
    from mathutils import Vector

    a = bpy.data.objects["TileA"]
    for p in part_points:
        hit, loc, _n, _i = a.ray_cast(Vector((p.x, p.y, -5.0)), Vector((0, 0, 1)))
        assert hit and loc.z > 0.3, ("no recess under part", tuple(p), loc if hit else None)
    session.dispose()


def test_heightmap_apply():
    if not temp.PREMIUMVERSION:
        print("    (free build -- checking the premium gate only)")
        a = _terrain_map("TileA")
        result = _session([a]).apply(bpy.context, "heightmap", {"map": "TileA"})
        assert result["messages"][0]["level"] == "ERROR"
        return
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    n_verts = len(a.data.vertices)
    result = session.apply(bpy.context, "heightmap", {
        "map": "TileA", "gpxPath": os.path.join(_SAMPLES, "BetweenLakes.gpx"),
        "length": 50, "height": 10, "x": 0, "y": 0, "rotation": 0,
    })
    assert result["messages"][0]["level"] == "INFO", _messages_text(result)
    assert len(bpy.data.objects["TileA"].data.vertices) != n_verts
    session.undo(bpy.context)
    assert len(bpy.data.objects["TileA"].data.vertices) == n_verts
    session.dispose()


def test_failed_action_restores_scene():
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    before = set(bpy.data.objects.keys())

    def boom(context, maps, companions, params, messages):
        bpy.data.objects.new("HalfDone", bpy.data.meshes.new("HalfDone"))
        context.scene.collection.objects.link(bpy.data.objects["HalfDone"])
        maps[0]["Broken"] = True
        raise RuntimeError("boom")

    session._apply_magnets = boom
    result = session.apply(bpy.context, "magnets", {})
    assert result["messages"][-1]["level"] == "ERROR" and "boom" in result["messages"][-1]["text"]
    assert set(bpy.data.objects.keys()) == before
    assert "Broken" not in bpy.data.objects["TileA"]
    assert session.info(bpy.context)["undo"] == []


def test_export_colored_flag():
    a = _terrain_map("TileA")
    session = _session([a])
    assert session.info(bpy.context)["colored"] is False
    _element("TileA_Trail", a)
    assert session.info(bpy.context)["colored"] is True
    session.dispose()


def test_export_stl_and_obj():
    a = _terrain_map("TileA")
    trail = _element("TileA_Trail", a)
    tp3d = bpy.context.scene.tp3d
    folder = os.path.join(_TMP.name, "export_test", "")
    os.makedirs(folder, exist_ok=True)
    previous = tp3d.export_path
    tp3d.export_path = folder
    try:
        session = _session([a])
        tp3d.modelname = ""
        assert session.info(bpy.context)["exportName"] == "TileA"
        for fmt in ("stl", "obj"):
            # Default name: the map's own; the page's name replaces it.
            for export_name, expected in (("", ("TileA", "TileA_TileA_Trail")),
                                          ("My Trip", ("My Trip", "My Trip_TileA_Trail"))):
                result = session.export(bpy.context, fmt, export_name)
                assert result["messages"][0]["level"] == "INFO", _messages_text(result)
                for name in expected:
                    assert os.path.isfile(os.path.join(folder, f"{name}.{fmt}")), (fmt, name)
        # The page's maps stay selected afterwards, the parts don't.
        assert a.select_get() and not trail.select_get()
        assert session.export(bpy.context, "fbx")["messages"][0]["level"] == "ERROR"
        if not temp.has3mf:
            assert session.export(bpy.context, "3mf")["messages"][0]["level"] == "ERROR"
        tp3d.export_path = os.path.join(_TMP.name, "missing", "")
        assert session.export(bpy.context, "stl")["messages"][0]["level"] == "ERROR"
        session.dispose()
    finally:
        tp3d.export_path = previous


def test_server_queue_keeps_every_request():
    picker_server._pending_post_process.put({"kind": "apply", "seq": 1})
    picker_server._pending_post_process.put({"kind": "apply", "seq": 2})
    assert picker_server.drain_post_process_request()["seq"] == 1
    assert picker_server.drain_post_process_request()["seq"] == 2
    assert picker_server.drain_post_process_request() is None


# ── Trees ────────────────────────────────────────────────────────────────


def _tree_map(name="TreeMap", scale_mm_per_km=1000.0):
    """_terrain_map at 1 mm per ground meter (1:1,000) by default, with the
    top faces of its left half (x < 0) in the FOREST material."""
    obj = _terrain_map(name)
    obj["Horizontal Scale"] = scale_mm_per_km
    obj["latitude"] = 0.0
    mesh = obj.data
    mesh.materials.append(_material("FOREST", (0.05, 0.3, 0.05)))
    for poly in mesh.polygons:
        if poly.normal.z > 0.5 and poly.center.x < 0:
            poly.material_index = 1
    return obj


def _trees_of(map_obj):
    return [o for o in bpy.context.scene.objects
            if o.get("Object type") == "TREES" and o.get("PARENT") == map_obj]


def _all_manifold(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    try:
        return all(e.is_manifold for e in bm.edges)
    finally:
        bm.free()


def test_trees_on_forest_faces_apply_and_undo():
    m = _tree_map()
    trail = _element("Trail", m)
    trail.location = (-20, 0, 16)
    bpy.context.view_layer.update()
    session = _session([m])
    info = session.info(bpy.context)["maps"][0]
    assert info["treesReason"] is None, info["treesReason"]
    assert abs(info["groundMmPerMeter"] - 1.0) < 1e-6

    result = session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                          "params": {"size": 8, "spacing": 12, "shape": "mixed"}})
    assert "Trees applied" in _messages_text(result), _messages_text(result)
    trees = _trees_of(m)
    assert len(trees) == 1, trees
    tree = trees[0]
    assert tree.data.materials[0].name == "FOREST"
    assert _all_manifold(tree), "tree mesh is not closed"
    xs = [tree.matrix_world @ v.co for v in tree.data.vertices]
    # Only on the forest half, and never past the map's edge.
    assert max(v.x for v in xs) < 1.0, max(v.x for v in xs)
    assert min(v.x for v in xs) >= -50.5 and min(v.y for v in xs) >= -50.5
    # Real size: 8 m crowns at 1 mm/m are ~6.4-9.6 mm wide.
    assert len(tree.data.vertices) > 50
    # The forest ground took the base color.
    assert all(p.material_index == 0 for p in m.data.polygons)
    assert m.get("Trees") is True
    # Planted maps still take trees -- the ones placed by hand.
    assert session.info(bpy.context)["maps"][0]["treesReason"] is None

    # Nothing grows through the trail.
    depsgraph = bpy.context.evaluated_depsgraph_get()
    forest = {"kind": "faces", "slots": {1}, "material": None, "base_slot": 0}
    probe = post_process._SurfaceProbe(m, [trail], forest, depsgraph)
    assert probe.probe(-20, 0) is None

    session.undo(bpy.context)
    assert not _trees_of(m)
    m = bpy.context.scene.objects["TreeMap"]
    assert any(p.material_index == 1 for p in m.data.polygons)
    assert not m.get("Trees")


def test_trees_on_a_huge_map_with_wide_crowns():
    """No map scale is too small for trees: at 1:1,000,000 (the 100 mm map
    spans 100 km) 1 km crowns print about 1 mm wide."""
    m = _tree_map("HugeTreeMap", scale_mm_per_km=1.0)
    session = _session([m])
    info = session.info(bpy.context)["maps"][0]
    assert info["treesReason"] is None, info["treesReason"]
    assert abs(info["groundMmPerMeter"] - 0.001) < 1e-9
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                          "params": {"size": 1000, "spacing": 1500, "shape": "pine"}})
    assert "Trees applied" in _messages_text(result), _messages_text(result)
    trees = _trees_of(m)
    assert len(trees) == 1, trees
    xs = [v.co.x for v in trees[0].data.vertices]
    assert max(xs) - min(xs) > 10, "a forest of trees ~1 mm wide over half the map"
    session.dispose()


def test_trees_preview_changes_nothing_and_matches_apply():
    m = _tree_map()
    session = _session([m])
    params = {"size": 8, "spacing": 12, "shape": "mixed"}
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    entry = preview["trees"][0]
    stride = preview["stride"]
    assert entry["count"] > 0 and len(entry["trees"]) == entry["count"] * stride, entry["count"]
    assert entry["color"] and entry["color"].startswith("#")
    # Nothing was planted or recolored.
    assert not _trees_of(m)
    assert any(p.material_index == 1 for p in m.data.polygons)
    assert not m.get("Trees")
    # A second preview reuses the probe; other settings give other trees.
    bigger = session.handle(bpy.context, {"kind": "preview", "action": "trees",
                                          "params": dict(params, spacing=24)})["preview"]["trees"][0]
    assert 0 < bigger["count"] < entry["count"], (bigger["count"], entry["count"])
    # Another seed moves the trees; the same seed gives the same ones.
    reseeded = session.handle(bpy.context, {"kind": "preview", "action": "trees",
                                            "params": dict(params, seed=7)})["preview"]["trees"][0]
    assert reseeded["trees"][:2] != entry["trees"][:2]
    again = session.handle(bpy.context, {"kind": "preview", "action": "trees",
                                         "params": params})["preview"]["trees"][0]
    assert again["trees"] == entry["trees"]

    # Trees clicked off in the preview stay out: the first two.
    flat = entry["trees"]
    skipped = [0, 1]
    skip = [post_process.tree_key(flat[i * stride:(i + 1) * stride]) for i in skipped]
    session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                 "params": dict(params, skip={m.name: skip})})
    tree = _trees_of(m)[0]
    kept = [i for i in range(entry["count"]) if i not in skipped]
    pines = sum(1 for i in kept if flat[i * stride + 5] == 1)
    rounds = len(kept) - pines
    assert len(tree.data.vertices) == pines * 57 + rounds * 41, (len(tree.data.vertices), pines, rounds)
    # No tree stands where a skipped one was.
    xy = [(tree.matrix_world @ v.co).xy for v in tree.data.vertices]
    for i in skipped:
        x, y, r = flat[i * stride], flat[i * stride + 1], flat[i * stride + 4]
        assert not any(abs(p.x - x) < 1e-3 and abs(p.y - y) < 1e-3 for p in xy), (x, y)
    # Planted: no second spread over the forest, only trees placed by hand.
    after = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]["trees"][0]
    assert after["count"] == 0 and "problem" not in after, after
    # Right on top of a planted tree: no room. On open ground: one more.
    on_tree = [flat[kept[0] * stride], flat[kept[0] * stride + 1]]
    open_ground = [30.0, 30.0]
    more = session.handle(bpy.context, {"kind": "preview", "action": "trees",
                                        "params": dict(params, add={m.name: [on_tree, open_ground]})})
    more = more["preview"]["trees"][0]
    assert more["count"] == 1 and more["rejected"] == [on_tree], more
    assert more["color"] == entry["color"], (more["color"], entry["color"])
    nothing = session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": params})
    assert "already has trees" in _messages_text(nothing), _messages_text(nothing)
    # A refused Apply puts the scene back as copies: look the map up again.
    m = bpy.context.scene.objects["TreeMap"]
    assert len(_trees_of(m)) == 1
    first = _trees_of(m)[0]
    session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                 "params": dict(params, add={m.name: [open_ground]})})
    trees = _trees_of(m)
    assert len(trees) == 2, trees
    second = next(t for t in trees if t != first)
    assert second.data.materials[0] == first.data.materials[0]


def test_real_trees_stand_where_they_are_mapped():
    """Trees and tree rows from OpenStreetMap: planted on their spot at their
    own width, on any ground, without a second one next to them."""
    import json

    from TrailPrint3D.utils.osm import trees as osm_trees

    m = _terrain_map("RealTrees")
    m["Horizontal Scale"], m["latitude"] = 1000.0, 0.0
    m[osm_trees.TREES_DATA_PROP] = json.dumps({
        "trees": [[-30, 30, 6, 0, 1], [-30, 30.5, 6, 0, 1], [30, 30, 0, 10, 2], [500, 0, 5, 0, 0]],
        "rows": [[1, [[-40, -40], [40, -40]]]]})
    m.location = (3.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    session = _session([m])
    info = session.info(bpy.context)["maps"][0]
    assert info["realTrees"] == {"trees": 4, "rows": 1, "status": None}, info["realTrees"]
    params = {"size": 8, "spacing": 12, "shape": "mixed"}
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    entry, stride = preview["trees"][0], preview["stride"]
    flat = entry["trees"]
    planted = [flat[i:i + stride] for i in range(0, len(flat), stride)]
    assert entry["real"] == entry["mapped"] == len(planted) == 12, (entry["real"], entry["mapped"], len(planted))
    assert all(t[9] == post_process.TREE_REAL for t in planted)
    single = [t for t in planted if t[8] == 0]
    assert [(round(t[0], 2), round(t[1], 2), round(2 * t[4], 2), bool(t[5])) for t in single] == [
        (-27.0, 30.0, 6.0, False), (33.0, 30.0, 4.0, True)], single

    off = session.handle(bpy.context, {"kind": "preview", "action": "trees",
                                       "params": dict(params, osm=False)})["preview"]["trees"][0]
    assert not off["trees"]
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": params})
    assert "12 of 12 real trees" in _messages_text(result), _messages_text(result)
    assert len(_trees_of(m)) == 1 and _all_manifold(_trees_of(m)[0])
    # Planted: they don't come a second time.
    again = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    assert not again["trees"][0]["trees"]


def test_real_trees_beside_the_forest_and_roads():
    import json

    from TrailPrint3D.utils.osm import trees as osm_trees

    m = _tree_map("RealForest")
    mesh = m.data
    mesh.materials.append(_material("ROADS", (0.1, 0.1, 0.1)))
    for poly in mesh.polygons:
        if poly.normal.z > 0.5 and 20 < poly.center.x < 25:
            poly.material_index = 2
    road = [mesh.vertices[v].co.x for p in mesh.polygons if p.material_index == 2 for v in p.vertices]
    beside, middle = min(road) - 2.6, (min(road) + max(road)) / 2
    m[osm_trees.TREES_DATA_PROP] = json.dumps({
        "trees": [[-20, 20, 10, 0, 1], [beside, 20, 8, 0, 1], [middle, -20, 8, 0, 1]], "rows": []})
    session = _session([m])
    entry = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": {
        "size": 8, "spacing": 12, "shape": "mixed"}})["preview"]
    stride, entry = entry["stride"], entry["trees"][0]
    flat = entry["trees"]
    planted = [flat[i:i + stride] for i in range(0, len(flat), stride)]
    real = [t for t in planted if t[9] == post_process.TREE_REAL]
    # The street tree keeps its full crown over the road; the one in the
    # middle of the road is left out.
    assert entry["mapped"] == 3 and [round(2 * t[4], 1) for t in real] == [10.0, 8.0], (entry["mapped"], real)
    forest = [t for t in planted if t[9] != post_process.TREE_REAL]
    assert forest, "no forest around the real trees"
    assert min(math.hypot(t[0] + 20, t[1] - 20) for t in forest) > 6.0
    keys = [post_process.tree_key(t) for t in planted]
    assert len(set(keys)) == len(keys)


def test_real_trees_status():
    from TrailPrint3D.utils.osm import trees as osm_trees

    m = _terrain_map("NoRealTrees")
    m[osm_trees.TREES_STATUS_PROP] = "too-big"
    info = _session([m]).info(bpy.context)["maps"][0]["realTrees"]
    assert info["trees"] == 0 and "6 km" in info["status"], info


def test_trees_fill_thin_forest_strips():
    """A forest strip about one crown wide still gets a row of trees: the
    gap-filling pass and smaller crowns cover what the grid misses."""
    m = _terrain_map("StripMap")
    m["Horizontal Scale"] = 1000.0
    m["latitude"] = 0.0
    m.data.materials.append(_material("FOREST", (0.05, 0.3, 0.05)))
    for poly in m.data.polygons:
        if poly.normal.z > 0.5 and abs(poly.center.x) < 4.2:
            poly.material_index = 1
    depsgraph = bpy.context.evaluated_depsgraph_get()
    forest = post_process.forest_source(m, [])
    probe = post_process._SurfaceProbe(m, [], forest, depsgraph)
    messages = []
    trees = post_process.place_trees(m, probe, 8.0, 12.0, "mixed", messages)
    assert trees and not messages, (len(trees), messages)
    assert any(t[9] == post_process.TREE_FILL for t in trees), "no gap fillers"
    strip = 100.0 / 24  # the two forest face columns reach x = ±1 face width
    for t in trees:
        assert abs(t[0]) + t[4] <= strip + 1e-3, ("crown leaves the strip", t)
    # Nowhere along the strip is more than about two spacings from a tree.
    for y in range(-45, 46, 3):
        nearest = min(math.hypot(t[0], t[1] - y) for t in trees)
        assert nearest < 24.0, (y, nearest)
    keys = [post_process.tree_key(t) for t in trees]
    assert len(set(keys)) == len(keys), "tree keys are not unique"


def test_trees_placed_by_hand():
    m = _tree_map()
    session = _session([m])
    params = {"size": 8, "spacing": 12, "shape": "pine",
              "add": {m.name: [[20.0, 10.0], [500.0, 0.0]]}}
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    entry, stride = preview["trees"][0], preview["stride"]
    flat = entry["trees"]
    hand = [flat[i:i + stride] for i in range(0, len(flat), stride) if flat[i + 9] == post_process.TREE_HAND]
    # The one on open (non-forest) ground stands; the one off the map doesn't.
    assert len(hand) == 1, hand
    assert abs(hand[0][0] - 20.0) < 1e-3 and abs(hand[0][1] - 10.0) < 1e-3, hand
    assert post_process.tree_key(hand[0]) == "a:0,0"
    assert entry["rejected"] == [[500.0, 0.0]], entry.get("rejected")

    result = session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": params})
    assert "no room for 1 of the trees placed by hand" in _messages_text(result), _messages_text(result)
    tree = _trees_of(m)[0]
    xs = [(tree.matrix_world @ v.co).x for v in tree.data.vertices]
    # Every other tree stays on the forest half (x < 0).
    assert any(x > 15.0 for x in xs) and max(xs) < 25.0, max(xs)


def _hand_trees(m, points):
    """(placed, rejected) world points of trees placed by hand on *m*."""
    session = _session([m])
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": {
        "size": 4, "spacing": 8, "shape": "pine", "add": {m.name: points}}})["preview"]
    entry, stride = preview["trees"][0], preview["stride"]
    flat = entry["trees"]
    trees = [flat[i:i + stride] for i in range(0, len(flat), stride)]
    session.dispose()
    return trees, entry.get("rejected") or []


def test_trees_keep_off_painted_roads_and_trails():
    m = _tree_map("LineTrees")
    mesh = m.data
    mesh.materials.append(_material("ROADS", (0.1, 0.1, 0.1)))
    mesh.materials.append(_material("TRAIL", (1.0, 0.0, 0.0)))
    for poly in mesh.polygons:
        if poly.normal.z > 0.5 and poly.center.x > 0:
            poly.material_index = 2 if poly.center.y > 0 else 3
    xs = [mesh.vertices[v].co.x for p in mesh.polygons if p.material_index in (2, 3) for v in p.vertices]
    left = min(xs)
    trees, rejected = _hand_trees(m, [[left + 15.0, 15.0], [left + 15.0, -15.0], [-20.0, 10.0]])
    assert len(rejected) == 2, rejected
    assert sum(t[9] == post_process.TREE_HAND for t in trees) == 1
    assert all(t[0] < left for t in trees)


def test_trees_keep_off_lines_painted_in_a_texture():
    from TrailPrint3D.utils.color_styles import COLOR_ROLES_PROP

    m = _terrain_map("TexLineTrees")
    m["Horizontal Scale"], m["latitude"] = 1000.0, 0.0
    mesh = m.data
    uv = mesh.uv_layers.new(name="UVMap")
    for loop in mesh.loops:
        co = mesh.vertices[loop.vertex_index].co
        uv.data[loop.index].uv = ((co.x + 50) / 100, (co.y + 50) / 100)
    image = bpy.data.images.new(f"{mesh.name}_MMU_Paint", width=4, height=1)
    colors = {"BASE": (200, 200, 200), "ROADS": (20, 20, 20), "TRAIL": (250, 0, 0), "FOREST": (30, 90, 30)}
    image.pixels.foreach_set([v for r in ("BASE", "ROADS", "TRAIL", "BASE")
                              for v in (*(c / 255 for c in colors[r]), 1.0)])
    mesh["3mf_is_paint_texture"] = True
    mesh[COLOR_ROLES_PROP] = json.dumps({r: "#%02x%02x%02x" % c for r, c in colors.items()})
    # No forest pixels at all: only trees placed by hand. The columns are
    # 25 mm wide each: base, road, trail, base.
    trees, rejected = _hand_trees(m, [[-37.0, 5.0], [-12.0, 5.0], [12.0, 5.0], [37.0, 5.0]])
    assert sorted(round(t[0]) for t in trees) == [-37, 37], trees
    assert sorted(round(p[0]) for p in rejected) == [-12, 12], rejected


def _geo_tree_map(name="TreeMap", offset=(0.0, 0.0)):
    """_tree_map with a geo position: its center at 0 N, 10 E."""
    m = _tree_map(name)
    m.location = (offset[0], offset[1], 0.0)
    m["latitude"], m["longitude"] = 0.0, 10.0
    m["centerx"], m["centery"] = offset
    bpy.context.view_layer.update()  # matrix_world follows the new location
    return m


def _forget_trees():
    from TrailPrint3D.utils import tree_memory

    if os.path.exists(_constants.tree_memory_path):
        os.remove(_constants.tree_memory_path)
    assert tree_memory.load() == {"version": 1, "hand": [], "off": []}


def test_tree_memory_round_trip_follows_the_map():
    from TrailPrint3D.utils import tree_memory

    m = _geo_tree_map()
    points = [(20.0, 10.0), (-31.5, 44.25)]
    latlons = tree_memory.world_to_latlon(m, points)
    # 1 mm per meter at the equator: 20 mm east is 20 m east, 10 mm north 10 m.
    meters_per_degree = math.radians(1.0) * _constants.R * 1000.0
    assert abs(latlons[0][1] - 10.0 - 20.0 / meters_per_degree) < 1e-9, latlons
    assert abs(latlons[0][0] - 10.0 / meters_per_degree) < 1e-9, latlons
    back = tree_memory.latlon_to_world(m, latlons)
    assert all(abs(a - b) < 1e-6 for p, q in zip(points, back) for a, b in zip(p, q)), back
    # The map moved (or regenerated elsewhere in the scene): the same spot
    # on the ground is the same spot on the map.
    m.location.x += 300.0
    bpy.context.view_layer.update()
    moved = tree_memory.latlon_to_world(m, latlons)
    assert abs(moved[0][0] - 320.0) < 1e-6 and abs(moved[0][1] - 10.0) < 1e-6, moved
    # No scale or position data: nothing, never a wrong spot.
    del m["longitude"]
    assert tree_memory.world_to_latlon(m, points) == []


def test_trees_remembered_for_a_regenerated_map():
    """Apply remembers the trees placed by hand and the forest trees switched
    off; a new map on the same ground (moved in the scene) gets them in its
    info and its preview switches the same trees off again."""
    _forget_trees()
    m = _geo_tree_map()
    session = _session([m])
    params = {"size": 8, "spacing": 12, "shape": "pine", "add": {m.name: [[20.0, 10.0]]}}
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    entry, stride = preview["trees"][0], preview["stride"]
    flat = entry["trees"]
    spread = [flat[i:i + stride] for i in range(0, len(flat), stride) if flat[i + 9] != post_process.TREE_HAND]
    off_tree = spread[len(spread) // 2]
    off_key = post_process.tree_key(off_tree)
    session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                 "params": dict(params, skip={m.name: [off_key]})})
    assert _trees_of(m)
    # A planted map offers nothing to restore.
    assert session.info(bpy.context)["maps"][0]["treeMemory"] is None
    session.dispose()

    # "Regenerate": the old map gone, a new one on the same ground, placed
    # 300 mm further along in the scene.
    for obj in list(bpy.context.scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    new = _geo_tree_map("TreeMap2", offset=(300.0, 0.0))
    session = _session([new])
    memory = session.info(bpy.context)["maps"][0]["treeMemory"]
    assert memory is not None
    assert len(memory["add"]) == 1 and abs(memory["add"][0][0] - 320.0) < 1e-3 \
        and abs(memory["add"][0][1] - 10.0) < 1e-3, memory
    assert len(memory["off"]) == 1 and abs(memory["off"][0][0] - (off_tree[0] + 300.0)) < 1e-3, memory
    again = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": {
        "size": 8, "spacing": 12, "shape": "pine", "add": {new.name: memory["add"]},
        "offAt": {new.name: memory["off"]}}})["preview"]["trees"][0]
    # The tree grid follows the map's place in the scene: on the moved map
    # the tree nearest the remembered spot (within a spacing) goes off.
    nearest = min(
        (math.hypot(again["trees"][i] - memory["off"][0][0], again["trees"][i + 1] - memory["off"][0][1]),
         post_process.tree_key(again["trees"][i:i + stride]))
        for i in range(0, len(again["trees"]), stride) if again["trees"][i + 9] != post_process.TREE_HAND)
    assert nearest[0] <= 12.0 and again["offKeys"] == [nearest[1]], (again.get("offKeys"), nearest)
    hand = [again["trees"][i:i + stride] for i in range(0, len(again["trees"]), stride)
            if again["trees"][i + 9] == post_process.TREE_HAND]
    assert len(hand) == 1, hand

    # Regenerated in the very same place: the very same tree.
    same_place = _geo_tree_map("TreeMap3")
    session.dispose()
    bpy.data.objects.remove(new, do_unlink=True)
    session = _session([same_place])
    exact = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": {
        "size": 8, "spacing": 12, "shape": "pine",
        "offAt": {same_place.name: session.info(bpy.context)["maps"][0]["treeMemory"]["off"]}}})
    assert exact["preview"]["trees"][0]["offKeys"] == [off_key], exact["preview"]["trees"][0].get("offKeys")
    new = same_place

    # Applying without them forgets them for this ground.
    session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                 "params": {"size": 8, "spacing": 12, "shape": "pine"}})
    from TrailPrint3D.utils import tree_memory

    assert tree_memory.load()["hand"] == [] and tree_memory.load()["off"] == []
    session.dispose()


def test_trees_remembered_elsewhere_stay_put():
    """Spots off a map's ground are neither offered nor forgotten by it."""
    from TrailPrint3D.utils import tree_memory

    _forget_trees()
    far = _geo_tree_map("Far")
    far["longitude"] = 11.0   # ~111 km east
    session = _session([far])
    session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": {
        "size": 8, "spacing": 12, "shape": "pine", "add": {far.name: [[20.0, 10.0]]}}})
    session.dispose()
    assert len(tree_memory.load()["hand"]) == 1
    for obj in list(bpy.context.scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    here = _geo_tree_map("Here")
    session = _session([here])
    assert session.info(bpy.context)["maps"][0]["treeMemory"] is None
    session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                 "params": {"size": 8, "spacing": 12, "shape": "pine"}})
    session.dispose()
    assert len(tree_memory.load()["hand"]) == 1


def test_trees_planted_with_thin_crown_warning():
    m = _tree_map("TreeMapThin", scale_mm_per_km=20.0)  # 1:50,000; 8 m crowns are under 1 mm
    session = _session([m])
    assert session.info(bpy.context)["maps"][0]["treesReason"] is None
    params = {"size": 8, "spacing": 12, "shape": "mixed"}
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    assert preview["trees"][0]["count"] > 0
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": params})
    assert _trees_of(m)
    assert any(message["level"] == "WARNING"
               and "narrower than 1 mm" in message["text"] and "at least 50 m" in message["text"]
               for message in result["messages"]), _messages_text(result)
    assert "Planted " in _messages_text(result)


def test_trees_without_forest_only_placed_by_hand():
    m = _terrain_map("NoForest")
    m["Horizontal Scale"] = 1000.0
    m["latitude"] = 0.0
    session = _session([m])
    info = session.info(bpy.context)["maps"][0]
    assert info["treesReason"] is None, info["treesReason"]
    assert info["treesNoForest"] is True

    # Nothing spread over the map, and Apply without a click plants nothing.
    params = {"size": 8, "spacing": 12, "shape": "pine"}
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    assert preview["trees"][0]["count"] == 0, preview["trees"][0]
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": params})
    assert "no forest" in _messages_text(result), _messages_text(result)
    m = bpy.context.scene.objects["NoForest"]  # a failed Apply restores the scene
    assert not _trees_of(m)

    # A tree placed by hand goes on, in the forest color, the ground untouched.
    params["add"] = {m.name: [[20.0, 10.0]]}
    preview = session.handle(bpy.context, {"kind": "preview", "action": "trees", "params": params})["preview"]
    entry = preview["trees"][0]
    assert entry["count"] == 1 and entry["color"], entry
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": params})
    assert "Planted 1 trees." in _messages_text(result), _messages_text(result)
    tree = _trees_of(m)[0]
    assert tree.data.materials[0].name.startswith("FOREST"), tree.data.materials[0].name
    assert all(p.material_index == 0 for p in m.data.polygons)
    assert m.get("Trees") is True


def test_trees_on_textured_forest_replace_its_pixels():
    from TrailPrint3D.utils.color_styles import COLOR_ROLES_PROP

    m = _terrain_map("TexTrees")
    m["Horizontal Scale"] = 1000.0
    m["latitude"] = 0.0
    mesh = m.data
    uv = mesh.uv_layers.new(name="UVMap")
    for loop in mesh.loops:
        co = mesh.vertices[loop.vertex_index].co
        uv.data[loop.index].uv = ((co.x + 50) / 100, (co.y + 50) / 100)
    forest, base = (30, 90, 30), (200, 200, 200)
    image = bpy.data.images.new(f"{mesh.name}_MMU_Paint", width=2, height=1)
    image.pixels.foreach_set([*(c / 255 for c in forest), 1.0, *(c / 255 for c in base), 1.0])
    mat = bpy.data.materials.new("PaintTex")
    mat.use_nodes = True
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    mesh.materials.clear()
    mesh.materials.append(mat)
    mesh["3mf_is_paint_texture"] = True
    mesh[COLOR_ROLES_PROP] = json.dumps({"FOREST": "#1e5a1e", "BASE": "#c8c8c8"})

    session = _session([m])
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                          "params": {"size": 8, "spacing": 12, "shape": "pine"}})
    assert "Trees applied" in _messages_text(result), _messages_text(result)
    tree = _trees_of(m)[0]
    xs = [(tree.matrix_world @ v.co).x for v in tree.data.vertices]
    assert max(xs) < 1.0, max(xs)
    from TrailPrint3D.utils.color import material_to_srgb
    assert tuple(material_to_srgb(tree.data.materials[0])) == forest
    px = list(image.pixels)
    assert [round(c * 255) for c in px[:3]] == list(base), px[:3]

    session.undo(bpy.context)
    assert [round(c * 255) for c in list(image.pixels)[:3]] == list(forest)


def test_trees_on_forest_element_objects():
    m = _terrain_map("ObjTrees")
    m["Horizontal Scale"] = 1000.0
    m["latitude"] = 0.0
    bpy.ops.mesh.primitive_cube_add(size=1, location=(-25, 0, 20))
    slab = bpy.context.object
    slab.scale = (50, 100, 1)
    bpy.ops.object.transform_apply(scale=True)
    slab.name = "ObjTrees_FOREST"
    slab["Object type"] = "FOREST"
    slab.data.materials.append(_material("FOREST", (0.05, 0.3, 0.05)))
    bpy.context.view_layer.update()

    session = _session([m])
    assert session.info(bpy.context)["maps"][0]["treesReason"] is None
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                          "params": {"size": 8, "spacing": 12, "shape": "round"}})
    assert "Trees applied" in _messages_text(result), _messages_text(result)
    tree = _trees_of(m)[0]
    zs = [(tree.matrix_world @ v.co).z for v in tree.data.vertices]
    assert min(zs) > 20.0, min(zs)  # standing on the slab, sunk into it a little
    assert slab.data.materials[0].name == "BASE"


def test_trees_on_multi_extruder_forest_shells():
    """Multi and Single Extruder maps take trees (Contour Lines still
    doesn't, Snow only on Multi Extruder ones); the forest pieces then
    print in the base color."""
    m = _terrain_map("MemTrees")
    m["Horizontal Scale"] = 1000.0
    m["latitude"] = 0.0
    m["elementMode"] = "MULTI_EXTRUDER"
    bpy.ops.mesh.primitive_cube_add(size=1, location=(-25, 0, 20))
    shell = bpy.context.object
    shell.scale = (50, 100, 1)
    bpy.ops.object.transform_apply(scale=True)
    shell.name = "MemTrees_FOREST"
    shell["Object type"] = "FOREST"
    shell["elementMode"] = "MULTI_EXTRUDER"
    shell.data.materials.append(_material("FOREST", (0.05, 0.3, 0.05)))
    bpy.context.view_layer.update()

    session = _session([m])
    entry = session.info(bpy.context)["maps"][0]
    assert entry["recessReason"], entry  # Contour Lines stays off
    assert entry["snowReason"] is None, entry  # Snow goes on Multi Extruder maps
    assert entry["treesReason"] is None, entry["treesReason"]
    result = session.handle(bpy.context, {"kind": "apply", "action": "trees",
                                          "params": {"size": 8, "spacing": 12, "shape": "round"}})
    assert "Trees applied" in _messages_text(result), _messages_text(result)
    tree = _trees_of(m)[0]
    assert tree.data.materials[0].name == "FOREST"
    assert [s.material.name for s in shell.material_slots] == ["BASE"]

    s = _terrain_map("SemTrees", offset=(600.0, 0.0))  # clear of the map above
    s["Horizontal Scale"] = 1000.0
    s["latitude"] = 0.0
    s["elementMode"] = "SINGLECOLORMODE_REMESH"
    # Generated in Single Extruder Mode, but no element was built (none on
    # the spot, WorldCover areas only...): Contour Lines / Snow are open.
    assert post_process.recess_elements_reason(s) is None
    assert post_process.trees_ineligible_reason(s, []) is None
    # With an element piece in a recess they stay off -- also when hidden.
    bpy.ops.mesh.primitive_cube_add(size=1, location=(s.location.x + 10, s.location.y, 10))
    city = bpy.context.object
    city.name = "SemTrees_CITY"
    city["Object type"] = "CITY"
    city["elementMode"] = "SINGLECOLORMODE_REMESH"
    bpy.context.view_layer.update()
    assert post_process.recess_elements_reason(s), "Contour Lines / Snow stay off"
    city.hide_set(True)
    assert post_process.recess_elements_reason(s), "a hidden piece's recess is still cut"
    # A trail in Single Extruder Mode alone doesn't count (as before).
    city["Object type"] = "TRAIL"
    city["singleColorModeTrail"] = True
    assert post_process.recess_elements_reason(s) is None
    bpy.data.objects.remove(city, do_unlink=True)


def test_trees_placed_by_hand_on_single_extruder_pieces():
    """On a Single Extruder map a city piece filling its recess is ground a
    tree placed by hand stands on; a water piece isn't."""
    m = _terrain_map("SemCity")
    m["Horizontal Scale"] = 1000.0
    m["latitude"] = 0.0
    m["elementMode"] = "SINGLECOLORMODE_REMESH"
    pieces = {}
    for kind, xy in (("CITY", (25, -25)), ("WATER", (-25, 25))):
        bpy.ops.mesh.primitive_cube_add(size=1, location=(xy[0], xy[1], 7.5))
        piece = bpy.context.object
        piece.scale = (20, 20, 1)
        bpy.ops.object.transform_apply(scale=True)
        piece.name = f"SemCity_{kind}"
        piece["Object type"] = kind
        piece["elementMode"] = "SINGLECOLORMODE_REMESH"
        piece.data.materials.append(_material(kind, (0.5, 0.5, 0.5)))
        pieces[kind] = piece
    bpy.context.view_layer.update()

    session = _session([m])
    assert session.info(bpy.context)["maps"][0]["treesReason"] is None
    on_city, on_water = [25.0, -25.0], [-25.0, 25.0]
    params = {"size": 4, "spacing": 12, "shape": "pine", "add": {m.name: [on_city, on_water]}}
    entry = session.handle(bpy.context, {"kind": "preview", "action": "trees",
                                         "params": params})["preview"]["trees"][0]
    assert entry["count"] == 1 and entry["rejected"] == [on_water], entry
    session.handle(bpy.context, {"kind": "apply", "action": "trees", "params": params})
    tree = _trees_of(m)[0]
    zs = [(tree.matrix_world @ v.co).z for v in tree.data.vertices]
    assert min(zs) > 7.0, min(zs)  # standing on the city piece's top (8)


def test_trees_keep_out_of_recesses_of_seated_pieces():
    """No tree reaches into the recess a Single Extruder trail / ski line
    is seated in: not on the piece, not in the tolerance gap around it, and
    not when the piece is hidden in the viewport (its recess is still cut,
    and the page doesn't list hidden pieces)."""
    m = _tree_map("RecessMap")
    bpy.ops.mesh.primitive_cube_add(size=1, location=(-20, 0, 16))
    line = bpy.context.object
    line.scale = (6, 2, 1)
    bpy.ops.object.transform_apply(scale=True)
    line.name = "RecessMap_SKISLOPE_LINES"
    line["Object type"] = "ROADS"
    line["elementMode"] = "SINGLECOLORMODE_REMESH"
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    forest = {"kind": "faces", "slots": {1}, "material": None, "base_slot": 0}

    probe = post_process._SurfaceProbe(m, [line], forest, depsgraph)
    assert probe.probe(-20, 0) is None                      # on the piece
    assert probe.probe(-20, 1.15) is None                   # in the gap round it
    assert probe.probe(-20, 6) is not None                  # open forest
    # Off the piece's corner, diagonally: the crown's four probe points
    # clear it, its edge between them doesn't -- a smaller crown it is.
    reach = 2.0 + probe.recess_clearance - 0.1
    d = reach / math.sqrt(2.0)
    fit = post_process._fit_crown(probe, -17 + d, 1 + d, 2.0)
    assert fit is not None and fit[2] < 2.0, fit

    line.hide_set(True)
    try:
        companions = post_process.find_companions(bpy.context, [m])
        assert line not in companions
        probe = post_process._SurfaceProbe(m, companions, forest, depsgraph)
        assert probe.probe(-20, 0) is None, "a hidden piece's recess is open"
        assert probe.probe(-20, 6) is not None
        trees = post_process.place_trees(m, probe, 4, 6, "pine", [])
        assert trees
        # Whole crowns clear of it -- a crown edge in the gap reached
        # down to the recess floor -- and some right beside it.
        gaps = []
        for t in trees:
            near_x = max(-23 - t[0], 0, t[0] + 17)
            near_y = max(-1 - t[1], 0, t[1] - 1)
            gaps.append(math.hypot(near_x, near_y) - t[4])
        assert min(gaps) > 0.1, min(gaps)
        assert min(gaps) < 3.0, min(gaps)
    finally:
        line.hide_set(False)
        bpy.data.objects.remove(line, do_unlink=True)


# ── Procedural Snow ──────────────────────────────────────────────────────


def _mem_shell(map_obj, name, kind, rgb, x_range, y_range, depth=1.0):
    """A Multi Extruder shell like generation makes: the map's top faces in
    the box, lowered *depth* mm into a recess cut into the map, with a
    shell of that thickness filling it, its top at the old terrain."""
    def inside(co):
        return x_range[0] <= co.x <= x_range[1] and y_range[0] <= co.y <= y_range[1]

    mesh = map_obj.data
    top = [p for p in mesh.polygons if p.normal.z > 0.2 and all(inside(mesh.vertices[i].co) for i in p.vertices)]
    bm = bmesh.new()
    verts = {}
    for p in top:
        corners = []
        for i in p.vertices:
            if i not in verts:
                verts[i] = bm.verts.new(mesh.vertices[i].co.copy())
            corners.append(verts[i])
        bm.faces.new(corners)
    ret = bmesh.ops.extrude_face_region(bm, geom=list(bm.faces))
    for v in [e for e in ret["geom"] if isinstance(e, bmesh.types.BMVert)]:
        v.co.z -= depth
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    shell_mesh = bpy.data.meshes.new(name)
    bm.to_mesh(shell_mesh)
    bm.free()
    shell_mesh.materials.append(_material(kind, rgb))
    shell = bpy.data.objects.new(name, shell_mesh)
    bpy.context.scene.collection.objects.link(shell)
    shell.location = map_obj.location
    shell["Object type"] = kind
    shell["elementMode"] = "MULTI_EXTRUDER"
    shell["PARENT"] = map_obj
    # The recess: the map's surface under the shell goes down by its depth.
    for i in {i for p in top for i in p.vertices}:
        mesh.vertices[i].co.z -= depth
    mesh.update()
    bpy.context.view_layer.update()
    return shell, [p.index for p in top]


def test_snow_on_multi_extruder_map_and_its_shells():
    """Multi Extruder maps take snow: on the terrain and on the tops of the
    element shells in its recesses, as one surface; water shells and the
    recess floors hidden under the shells stay as they are."""
    m = _terrain_map("MemSnow")
    m["elementMode"] = "MULTI_EXTRUDER"
    forest, under_forest = _mem_shell(m, "MemSnow_FOREST", "FOREST", (0.05, 0.3, 0.05), (-14, 2), (-10, 10))
    water, under_water = _mem_shell(m, "MemSnow_WATER", "WATER", (0.1, 0.3, 0.8), (4, 14), (-6, 6))

    # A road on part of the forest: the shell's top under it can't be seen.
    _box_piece("MemSnow_Road", "ROADS", m.location.x - 15, m.location.x - 5, m.location.y - 11, m.location.y + 11,
               max(v.co.z for v in m.data.vertices) + 2.0, elementMode="MULTI_EXTRUDER")

    session = _session([m])
    entry = session.info(bpy.context)["maps"][0]
    assert entry["recessReason"] and entry["snowReason"] is None, entry
    params = dict(_SNOW_PAGE, coverage=100, snowline=0, patchiness=0)
    preview = session.handle(bpy.context, {"kind": "preview", "action": "snow", "params": params})["preview"]
    assert preview["snow"][0]["faces"] > 0, preview

    result = session.handle(bpy.context, {"kind": "apply", "action": "snow", "params": params})
    assert "Snow applied" in _messages_text(result), _messages_text(result)
    assert _snow_faces(m), "no snow on the terrain"
    snowed_forest = _snow_faces(forest)
    assert snowed_forest, "no snow on the forest shell"
    assert not [p for p in snowed_forest if (forest.matrix_world @ p.center).x < -6], "snow under the road"
    assert all(p.normal.z > 0 for p in snowed_forest), "snow only on the shell's top"
    assert not _snow_faces(water), "snow painted over a water shell"
    snowed_map = {p.index for p in _snow_faces(m)}
    assert not snowed_map & set(under_forest), "snow on the recess floor under the forest shell"
    assert not snowed_map & set(under_water), "snow on the recess floor under the water shell"
    assert m.get("Snow") is True

    session.undo(bpy.context)
    m = bpy.context.scene.objects["MemSnow"]
    forest = bpy.context.scene.objects["MemSnow_FOREST"]
    assert not _snow_faces(m) and not _snow_faces(forest) and not m.get("Snow")


_SNOW = {"coverage": 40, "snowline": 50, "softness": 20, "maxSlope": 45, "slopeSoftness": 10,
         "smoothing": 2, "hollows": 0.3, "amplitude": 0.3, "scale": 0.3, "seed": 0,
         "minPatch": 1.5}
# What the page sends.
_SNOW_PAGE = {"coverage": 40, "snowline": 50, "maxSlope": 45, "patchiness": 0.3, "patchSize": 3.5, "seed": 0}


def _snow_surface(obj):
    from TrailPrint3D import operators
    from TrailPrint3D.utils.snow import SnowSurface

    low, high = operators._color_height_range(obj)
    z = obj.matrix_world.translation.z
    return SnowSurface(obj, bpy.context.evaluated_depsgraph_get(), (low + z, high + z))


def _flat_map(name="FlatSnow"):
    obj = _terrain_map(name)
    for v in obj.data.vertices:
        if v.co.z > 0.5:
            v.co.z = 5.0
    obj.data.update()
    bpy.context.view_layer.update()
    return obj


def _snow_components(surface, covered):
    """Area of every connected snow patch."""
    adjacency = surface.adjacency()
    seen = set()
    sizes = []
    for start in [int(f) for f in covered.nonzero()[0]]:
        if start in seen:
            continue
        stack, area = [start], 0.0
        seen.add(start)
        while stack:
            f = stack.pop()
            area += surface.areas[f]
            for nb in adjacency[f]:
                if covered[nb] and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        sizes.append(area)
    return sizes


def _snow_faces(obj):
    names = [m.name if m else "" for m in obj.data.materials]
    return [p for p in obj.data.polygons if names[p.material_index] == "HEIGHT_FFFFFF"]


def test_snow_paints_faces_preview_apply_and_undo():
    m = _terrain_map("SnowMap")
    session = _session([m])
    preview = session.handle(bpy.context, {"kind": "preview", "action": "snow", "params": _SNOW_PAGE})["preview"]
    entry = preview["snow"][0]
    assert entry["faces"] > 0 and entry["percent"] > 0, entry
    assert len(entry["triangles"]) == entry["faces"] * 9
    assert not _snow_faces(m), "a preview must not change the scene"

    result = session.handle(bpy.context, {"kind": "apply", "action": "snow", "params": _SNOW_PAGE})
    assert "Snow applied" in _messages_text(result), _messages_text(result)
    snowed = _snow_faces(m)
    assert snowed, "no face got the snow material"
    # Painted, nothing added.
    assert not [o for o in bpy.context.scene.objects if o.get("Object type") == "SNOW"]
    # On the upper part of the hill (snow threshold 50 % -- 3..15 mm --
    # with its 15 % soft band).
    mw = m.matrix_world
    assert min((mw @ p.center).z for p in snowed) > 3.0 + 12 * 0.42, min((mw @ p.center).z for p in snowed)
    assert "HEIGHT_FFFFFF" in list(m.get("heightColorMaterials", []))
    assert m.get("Snow") is True
    again = session.handle(bpy.context, {"kind": "apply", "action": "snow", "params": _SNOW_PAGE})
    assert "already has snow" in _messages_text(again), _messages_text(again)

    session.undo(bpy.context)
    m = bpy.context.scene.objects["SnowMap"]
    assert not _snow_faces(m) and not m.get("Snow")


def test_snow_leaves_water_faces_alone():
    m = _terrain_map("SnowWater")
    m.data.materials.append(_material("WATER", (0.1, 0.3, 0.8)))
    water = [p.index for p in m.data.polygons if p.normal.z > 0.5 and abs(p.center.x) < 6 and abs(p.center.y) < 6]
    for i in water:
        m.data.polygons[i].material_index = 1
    session = _session([m])
    session.handle(bpy.context, {"kind": "apply", "action": "snow",
                                 "params": dict(_SNOW_PAGE, coverage=100, snowline=0)})
    assert _snow_faces(m)
    assert all(m.data.polygons[i].material_index == 1 for i in water), "snow painted over water"


def _textured_hill(name="TexSnow", res=128):
    """_terrain_map painted on a res x res texture (planar UVs over the
    top), all base color except a water strip through the middle."""
    from TrailPrint3D.utils.color_styles import COLOR_ROLES_PROP

    m = _terrain_map(name)
    mesh = m.data
    uv = mesh.uv_layers.new(name="UVMap")
    for loop in mesh.loops:
        co = mesh.vertices[loop.vertex_index].co
        uv.data[loop.index].uv = ((co.x + 50) / 100, (co.y + 50) / 100)
    # Sandy base, well away from every protected color: snow leaves pixels
    # matching the (grey) default building color alone.
    base, water = (200, 180, 140), (30, 80, 200)
    px = [[c / 255 for c in base] + [1.0] for _ in range(res * res)]
    for r in range(res):
        for c in range(res // 2 - 3, res // 2 + 3):
            px[r * res + c] = [v / 255 for v in water] + [1.0]
    image = bpy.data.images.new(f"{mesh.name}_MMU_Paint", width=res, height=res)
    image.pixels.foreach_set([v for p in px for v in p])
    mat = bpy.data.materials.new(f"{name}_Paint")
    mat.use_nodes = True
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    mesh.materials.clear()
    mesh.materials.append(mat)
    mesh["3mf_is_paint_texture"] = True
    mesh[COLOR_ROLES_PROP] = json.dumps({"BASE": "#C8B48C", "WATER": "#1E50C8"})
    mesh["3mf_paint_extruder_colors"] = str({0: "#C8B48C", 1: "#1E50C8"})
    return m, image, base, water, res


def test_snow_paints_the_texture_per_pixel():
    import numpy as _np

    m, image, base, water, res = _textured_hill()
    before = _np.array(image.pixels[:]).reshape(res, res, 4)
    session = _session([m])
    result = session.handle(bpy.context, {"kind": "apply", "action": "snow",
                                          "params": dict(_SNOW_PAGE, coverage=60)})
    assert "Snow applied" in _messages_text(result), _messages_text(result)
    after = _np.array(image.pixels[:]).reshape(res, res, 4)
    rgb = _np.rint(after[..., :3] * 255)
    white = (rgb == 255).all(axis=-1)
    assert white.sum() > 50, white.sum()
    # The water strip is untouched; snow sits around the hill's top
    # (the middle of the texture), not out at the flat edges.
    strip = slice(res // 2 - 3, res // 2 + 3)
    assert _np.allclose(after[:, strip], before[:, strip])
    rows, cols = _np.nonzero(white)
    dist = _np.hypot(rows - res / 2, cols - res / 2)
    assert dist.mean() < res * 0.3, dist.mean()
    # The base-colour anchor block stays, and white is in the 3MF palette.
    assert (_np.rint(after[0:4, 0:4, :3] * 255) == base).all()
    assert "#FFFFFF" in m.data["3mf_paint_extruder_colors"]
    assert not _snow_faces(m), "a textured map is painted in its texture, not by faces"
    # What's painted is what the preview showed: every covered face is
    # white at its centre (unless it's water), every other face isn't.
    p = post_process.PostProcessSession._snow_params(dict(_SNOW_PAGE, coverage=60))
    surface = _snow_surface(m)
    covered = surface.cover(p)
    on_terrain = surface.terrain
    col = _np.clip(((surface.centroids[:, 0] + 50) / 100 * res).astype(int), 0, res - 1)
    row = _np.clip(((surface.centroids[:, 1] + 50) / 100 * res).astype(int), 0, res - 1)
    is_water = (rgb[row, col] == water).all(axis=-1)
    assert white[row, col][covered & on_terrain & ~is_water].all()
    assert not white[row, col][~covered & on_terrain].any()

    session.undo(bpy.context)
    assert _np.allclose(_np.array(image.pixels[:]).reshape(res, res, 4), before)


def test_snow_page_settings_and_fixed_rest():
    from TrailPrint3D.utils import snow

    p = post_process.PostProcessSession._snow_params(
        {"coverage": 30, "snowline": 60, "softness": 25, "maxSlope": 40, "patchiness": 0.5, "patchSize": 4,
         "seed": 3,
         # Gone from the page: ignored if an old page still sends them.
         "hollows": 1, "smoothing": 40, "minPatch": 20, "thickness": 5})
    assert (p["coverage"], p["snowline"], p["softness"], p["maxSlope"], p["amplitude"], p["seed"]) == (
        30, 60, 25, 40, 0.5, 3)
    assert abs(p["scale"] - 0.25) < 1e-12  # 4 mm patches
    assert (p["slopeSoftness"], p["hollows"], p["minPatch"]) == (
        snow.SLOPE_SOFTNESS_DEG, snow.HOLLOWS, snow.MIN_PATCH_MM)
    # Threshold softness: clamped to 0-100, the old fixed band when not sent.
    assert post_process.PostProcessSession._snow_params({"softness": 250})["softness"] == 100
    assert post_process.PostProcessSession._snow_params({"softness": -5})["softness"] == 0
    assert post_process.PostProcessSession._snow_params({})["softness"] == snow.THRESHOLD_SOFTNESS
    assert p["smoothing"] is None and "thickness" not in p
    # Automatic smoothing: 4 of the map's triangles wide (100 mm / 24 grid
    # = 4.2 mm each), capped at 10 mm.
    surface = _snow_surface(_terrain_map("AutoSmooth"))
    assert abs(surface.auto_smoothing - min(4 * 100 / 24, 10.0)) < 1e-6, surface.auto_smoothing
    assert surface.cover(p).any()


def test_snow_on_a_flat_map():
    surface = _snow_surface(_flat_map())
    covered = surface.cover(dict(_SNOW, snowline=0))
    share = surface.areas[covered].sum() / surface.areas[surface.terrain].sum()
    assert 0.25 < share < 0.55, share  # about the 40 % coverage, after the min-patch cleanup


def test_snow_coverage_snowline_and_slope():
    import math as _m

    surface = _snow_surface(_terrain_map("SnowRules"))

    def share(**kw):
        covered = surface.cover(dict(_SNOW, **kw))
        return covered, surface.areas[covered].sum() / surface.areas[surface.terrain].sum()

    _c, low = share(coverage=20)
    _c, high = share(coverage=60)
    assert 0 < low < high, (low, high)
    # Above the top of the hill: nothing.
    nothing, _s = share(snowline=100, softness=0)
    assert not nothing.any()
    # A hard snow threshold: nothing below it.
    hard, _s = share(snowline=70, softness=0, coverage=100, minPatch=0)
    assert hard.any() and (surface.centroids[hard, 2] >= 3.0 + 12 * 0.7 - 1e-6).all()
    # A low max slope: only gentle ground.
    gentle, _s = share(maxSlope=8, slopeSoftness=0, coverage=100, minPatch=0, snowline=0, smoothing=0)
    normals = surface.normals[gentle]
    assert gentle.any() and (normals[:, 2] >= _m.cos(_m.radians(8)) - 1e-9).all()


def test_snow_min_patch_cleans_up_specks():
    surface = _snow_surface(_flat_map("SpeckSnow"))
    p = dict(_SNOW, snowline=0, hollows=0, amplitude=1.0, scale=1.5, coverage=50)
    raw = surface.cover(dict(p, minPatch=0))
    clean = surface.cover(dict(p, minPatch=4))
    raw_sizes, clean_sizes = _snow_components(surface, raw), _snow_components(surface, clean)
    assert len(clean_sizes) < len(raw_sizes), (len(raw_sizes), len(clean_sizes))
    assert min(clean_sizes) >= 16.0 - 1e-6, min(clean_sizes)


def test_snow_smoothing_reads_terraces_as_the_slope_they_form():
    """A 25° hillside of flat steps and steep risers: judged face by face
    the steps are flat and get snow under a 20° max slope; smoothed, the
    hillside is 25° steep and gets none."""
    half = 50.0
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=200, y_segments=20, size=half)
    for v in bm.verts:
        ramp = (half - v.co.x) * math.tan(math.radians(25))
        v.co.z = 3.0 + math.floor(ramp / 1.9) * 1.9
    ret = bmesh.ops.extrude_face_region(bm, geom=list(bm.faces))
    for v in [e for e in ret["geom"] if isinstance(e, bmesh.types.BMVert)]:
        v.co.z = 0.0
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    mesh = bpy.data.meshes.new("Terraces")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("Terraces", mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj["Object type"] = "MAP"
    bpy.context.view_layer.update()

    surface = _snow_surface(obj)
    p = dict(_SNOW, snowline=0, coverage=100, maxSlope=20, slopeSoftness=0, minPatch=0)
    assert surface.cover(dict(p, smoothing=0)).any()
    assert not surface.cover(dict(p, smoothing=4)).any()
    # Never on the map's side walls.
    assert not surface.wall[surface.cover(dict(p, smoothing=0))].any()


# ── Color palette ────────────────────────────────────────────────────────


def _role_hex(obj, role):
    from TrailPrint3D.utils.color import material_to_srgb
    from TrailPrint3D.utils.color_styles import material_role, srgb_to_hex

    for slot in obj.material_slots:
        if material_role(slot.material) == role:
            return srgb_to_hex(material_to_srgb(slot.material))
    return None


def test_palette_recolors_the_map_and_undo_puts_it_back():
    from TrailPrint3D.utils import color_styles

    m = _terrain_map("PaletteMap")
    tp3d = bpy.context.scene.tp3d
    scene_before = color_styles.role_hex_map(color_styles.scene_colors(tp3d))
    style_before = tp3d.color_style
    map_before = _role_hex(m, "BASE")
    session = _session([m])
    info = session.info(bpy.context)
    assert info["palettes"]["builtIn"] and info["mapColors"]["BASE"] == map_before

    result = session.handle(bpy.context, {"kind": "apply", "action": "colors",
                                          "params": {"colors": {"BASE": "#112233"}, "style": ""}})
    assert "Colors applied" in _messages_text(result), _messages_text(result)
    assert _role_hex(m, "BASE") == "#112233"
    assert session.info(bpy.context)["mapColors"]["BASE"] == "#112233"
    # It's the scene's palette now too (what the next generation uses).
    assert color_styles.role_hex_map(color_styles.scene_colors(tp3d))["BASE"] == "#112233"
    # A built-in palette by id.
    style = next(iter(color_styles.BUILT_IN_STYLES))
    colors = color_styles.role_hex_map(color_styles.style_colors(style))
    session.handle(bpy.context, {"kind": "apply", "action": "colors", "params": {"colors": colors, "style": style}})
    assert _role_hex(m, "BASE") == colors["BASE"] and tp3d.color_style == style

    session.undo(bpy.context)
    session.undo(bpy.context)
    m = bpy.context.scene.objects["PaletteMap"]
    assert _role_hex(m, "BASE") == map_before, (_role_hex(m, "BASE"), map_before)
    assert color_styles.role_hex_map(color_styles.scene_colors(tp3d)) == scene_before
    assert tp3d.color_style == style_before


def test_palette_recolors_a_painted_texture():
    import numpy as _np

    m, image, base, water, res = _textured_hill("PaletteTex")
    session = _session([m])
    before = _np.array(image.pixels[:]).reshape(res, res, 4)
    session.handle(bpy.context, {"kind": "apply", "action": "colors",
                                 "params": {"colors": {"BASE": "#336699"}, "style": ""}})
    rgb = _np.rint(_np.array(image.pixels[:]).reshape(res, res, 4)[..., :3] * 255)
    assert (rgb == (0x33, 0x66, 0x99)).all(axis=-1).sum() > res * res // 2
    assert (rgb == water).all(axis=-1).any(), "water should keep its color"
    session.undo(bpy.context)
    assert _np.allclose(_np.array(image.pixels[:]).reshape(res, res, 4), before)


def test_palette_save_and_delete():
    from TrailPrint3D import constants
    from TrailPrint3D.utils import color_styles

    real_dir = constants.color_style_dir
    constants.color_style_dir = os.path.join(_TMP.name, "color_styles")  # never the user's own
    try:
        m = _terrain_map("PaletteSave")
        session = _session([m])
        undo_before = len(session.info(bpy.context)["undo"])
        result = session.handle(bpy.context, {"kind": "palette", "params": {
            "op": "save", "name": "Winter Test", "colors": {"BASE": "#E0E8F0", "FOREST": "#2F5530"}}})
        assert "Saved palette" in _messages_text(result), _messages_text(result)
        info = session.info(bpy.context)
        saved = [s for s in info["palettes"]["user"] if s["name"] == "Winter Test"]
        assert saved and saved[0]["colors"]["BASE"] == "#E0E8F0" and saved[0]["colors"]["FOREST"] == "#2F5530"
        assert bpy.context.scene.tp3d.color_style == "USER:Winter Test"
        assert len(info["undo"]) == undo_before, "saving a palette changes nothing on the map"

        result = session.handle(bpy.context, {"kind": "palette", "params": {"op": "delete", "style": "USER:Winter Test"}})
        assert "Deleted palette" in _messages_text(result), _messages_text(result)
        assert not [s for s in session.info(bpy.context)["palettes"]["user"] if s["name"] == "Winter Test"]
        # Built-in palettes can't be deleted.
        builtin = next(iter(color_styles.BUILT_IN_STYLES))
        refused = session.handle(bpy.context, {"kind": "palette", "params": {"op": "delete", "style": builtin}})
        assert refused["messages"][0]["level"] == "ERROR"
    finally:
        constants.color_style_dir = real_dir


def test_palette_rename():
    from TrailPrint3D import constants
    from TrailPrint3D.utils import color_styles

    real_dir = constants.color_style_dir
    constants.color_style_dir = os.path.join(_TMP.name, "color_styles_rename")  # never the user's own
    try:
        m = _terrain_map("PaletteRename")
        session = _session([m])
        tp3d = bpy.context.scene.tp3d

        def palette(params):
            return session.handle(bpy.context, {"kind": "palette", "params": params})

        def user_names():
            return [s["name"] for s in session.info(bpy.context)["palettes"]["user"]]

        palette({"op": "save", "name": "Other", "colors": {"BASE": "#101010"}})
        palette({"op": "save", "name": "Winter Test", "colors": {"BASE": "#E0E8F0", "FOREST": "#2F5530"}})
        assert tp3d.color_style == "USER:Winter Test"
        undo_before = len(session.info(bpy.context)["undo"])

        result = palette({"op": "rename", "style": "USER:Winter Test", "name": "Alpine"})
        assert "Renamed palette to Alpine" in _messages_text(result), _messages_text(result)
        assert "Alpine" in user_names() and "Winter Test" not in user_names(), user_names()
        alpine = color_styles.style_colors("USER:Alpine")
        assert color_styles.srgb_to_hex(alpine["BASE"]) == "#E0E8F0"
        assert color_styles.srgb_to_hex(alpine["FOREST"]) == "#2F5530"
        # It was the scene's palette, so the scene follows the new name.
        assert tp3d.color_style == "USER:Alpine", tp3d.color_style
        assert len(session.info(bpy.context)["undo"]) == undo_before, "renaming changes nothing on the map"

        # A change of case only.
        palette({"op": "rename", "style": "USER:Alpine", "name": "ALPINE"})
        assert "ALPINE" in user_names() and "Alpine" not in user_names(), user_names()
        assert tp3d.color_style == "USER:ALPINE", tp3d.color_style

        # Taken, reserved and built-in: refused, nothing changes.
        for params in ({"op": "rename", "style": "USER:ALPINE", "name": "other"},
                       {"op": "rename", "style": "USER:ALPINE", "name": "Forest"},
                       {"op": "rename", "style": "USER:ALPINE", "name": "bad/name"},
                       {"op": "rename", "style": next(iter(color_styles.BUILT_IN_STYLES)), "name": "Mine"}):
            refused = palette(params)
            assert refused["messages"][0]["level"] == "ERROR", (params, refused)
        assert sorted(user_names()) == ["ALPINE", "Other"], user_names()
    finally:
        constants.color_style_dir = real_dir


# ── Model info panel ─────────────────────────────────────────────────────


def test_generation_notes_say_where_the_elements_came_from():
    """Model info names the element source (OpenStreetMap / ESA WorldCover)
    when elements were fetched; nothing for a map without any."""
    from TrailPrint3D import progress
    from TrailPrint3D.utils.metadata import stamp_generation_notes

    _clear_scene()
    map_obj = _terrain_map()
    ov = progress.ProgressOverlay.get()
    saved_items = ov.fetch_items
    tp3d = bpy.context.scene.tp3d
    saved_source = tp3d.elementSource
    progress.WarningsOverlay.clear()

    def stamped(items, source):
        ov.fetch_items = items
        tp3d.elementSource = source
        stamp_generation_notes(map_obj)
        return [n["text"] for n in post_process.generation_notes(map_obj)]

    try:
        osm = "Map elements came from OpenStreetMap"
        wc = "Map elements came from ESA WorldCover"
        texts = stamped([{"key": "elevation", "status": "done"}, {"key": "water", "status": "done"}], "OSM")
        assert osm in texts and wc not in texts, texts
        texts = stamped([{"key": "elevation", "status": "done"}, {"key": "landcover", "status": "done"}], "WORLDCOVER")
        assert wc in texts and osm not in texts, texts
        # Terrain only: no element was fetched, so no source.
        texts = stamped([{"key": "elevation", "status": "done"}], "OSM")
        assert osm not in texts and wc not in texts, texts
    finally:
        ov.fetch_items = saved_items
        tp3d.elementSource = saved_source
        progress.WarningsOverlay.clear()


def test_generation_notes_list_elements_disabled_in_the_preview():
    """Model info says which elements were switched off in the prefetch
    preview (the page's excluded_summary, set for the generation): a whole
    kind as "all Forest (97)", part of one as "3 of 122 Water". Nothing when
    none were, and malformed entries from the page are dropped."""
    from TrailPrint3D import progress
    from TrailPrint3D.utils.metadata import stamp_generation_notes
    from TrailPrint3D.utils.osm import exclusions

    _clear_scene()
    map_obj = _terrain_map()
    ov = progress.ProgressOverlay.get()
    saved_items = ov.fetch_items
    progress.WarningsOverlay.clear()
    ov.fetch_items = [{"key": "elevation", "status": "done"}, {"key": "forest", "status": "done"}]

    def notes_with(summary):
        exclusions.set_excluded(["way/1"], summary)
        try:
            stamp_generation_notes(map_obj)
        finally:
            exclusions.clear_excluded()
        return [n["text"] for n in post_process.generation_notes(map_obj)
                if n["text"].startswith("Elements disabled")]

    try:
        texts = notes_with({"FOREST": [97, 97, "Forest"], "WATER": [3, 122, "Water"],
                            "SCREE": [0, 7, "Scree"], "BAD": ["x", 2], "CUSTOM1": [2, 5, "  My  Peaks "]})
        assert texts == ["Elements disabled in the preview: 2 of 5 My Peaks, all Forest (97), 3 of 122 Water"], texts
        assert notes_with({}) == []
        assert notes_with(None) == []
        # Cleared after the run: the next generation records nothing.
        stamp_generation_notes(map_obj)
        assert not [n for n in post_process.generation_notes(map_obj) if n["text"].startswith("Elements disabled")]
    finally:
        ov.fetch_items = saved_items
        progress.WarningsOverlay.clear()


def test_map_info_reports_the_generation_time():
    map_obj = _terrain_map("TimedMap")
    _select([map_obj])
    session = _session([map_obj])
    assert session.info(bpy.context)["maps"][0]["generationTime"] is None
    map_obj["GenerationTime"] = 47
    assert session.info(bpy.context)["maps"][0]["generationTime"] == 47.0
    session.dispose()


def test_generation_notes_from_popup_elements_and_settings():
    """The Model info panel: the end-of-generation popup's messages and the
    element chips are stamped on the map, and the settings that change the
    look are read back from its metadata -- warnings first."""
    from TrailPrint3D import progress
    from TrailPrint3D.utils.metadata import stamp_generation_notes, stamp_trail_stats

    _clear_scene()
    map_obj = _terrain_map()
    ov = progress.ProgressOverlay.get()
    saved_items = ov.fetch_items
    progress.WarningsOverlay.clear()
    try:
        progress.WarningsOverlay.add_warning("Map too big for Buildings.", "warn")
        progress.WarningsOverlay.add_warning("Elevation download failed twice", "error")
        ov.fetch_items = [
            {"key": "forest", "status": "empty"},
            {"key": "glacier", "status": "filtered"},
            {"key": "roads", "status": "failed"},
            {"key": "water", "status": "done"},
        ]
        stamp_generation_notes(map_obj)
    finally:
        ov.fetch_items = saved_items
        progress.WarningsOverlay.clear()

    for key, value in {
        "elementChoice": True, "elementMode": "MULTI_EXTRUDER", "elementSource": "OSM",
        "singleColorMode": False, "trailStyle": "EXTRUDED", "trailHeight": 0.6,
        "overwritePathElevation": False, "elevationMode": "PROPORTIONAL", "Elevation Scale": 1.5,
        "smoothTerrainTop": True, "smoothTerrainStrength": 3, "disableElevationOutlierFix": False,
        "el_Smoothing": 0.25, "show_water": True, "Generate Water": True,
        "col_wMinorActive": True, "col_wFlattenTop": True, "col_wInsert": 0.4, "col_wStreamWidth": 1.0,
        "el_sActive": True, "el_sMultiplier": 1.0,
    }.items():
        map_obj[key] = value
    stamp_trail_stats(map_obj, "Hike", length=12.0, elevation=800, hours=4)

    notes = post_process.generation_notes(map_obj)
    texts = [n["text"] for n in notes]
    kinds = [n["kind"] for n in notes]
    # Problems before the settings, errors first.
    first_info = kinds.index("info")
    assert all(k == "info" for k in kinds[first_info:]), kinds
    assert texts[0] == "Elevation download failed twice", texts
    assert "Map too big for Buildings." in texts
    assert "No Forest found in this area" in texts
    assert "Glaciers found, but all of it was below the minimum size" in texts
    assert "Roads could not be downloaded" in texts
    assert not any(t.startswith("Water") and "found" in t for t in texts), "done elements stay out"
    for expected in (
        "Elements were built in Multi Extruder Mode (thin shells in recesses)",
        "The trail kept its GPX elevation instead of following the terrain",
        "Elevation scale was 1.5x (1 = true to scale)",
        "Terrain was smoothed (strength 3)",
        "Element outlines were smoothed (0.25)",
        "Minor waterways (streams, canals, ditches) were on",
        "Water surfaces were flattened",
        "Water was sunk 0.4 mm into the map",
    ):
        assert expected in texts, (expected, texts)
    # Settings at their neutral values say nothing; the trail style is
    # visible on the model, so it isn't a note either.
    assert not any("widened" in t for t in texts), texts
    assert not any("extruded" in t for t in texts), texts

    # A map without a trail gets no trail notes; one without recorded notes
    # (an older map) still gets its settings.
    stamp_trail_stats(map_obj, "No trail")
    del map_obj["GenerationNotes"]
    texts = [n["text"] for n in post_process.generation_notes(map_obj)]
    assert not any("trail" in t.lower() for t in texts), texts
    assert "Water surfaces were flattened" in texts and "No Forest found in this area" not in texts

    # The sidebar's Map Elements toggle off, but the map came from a
    # generator page (which ignores it): the elements were built.
    map_obj["elementChoice"] = False
    stamp_generation_notes(map_obj)
    texts = [n["text"] for n in post_process.generation_notes(map_obj)]
    assert "Map elements were turned off" not in texts, texts
    assert "Water surfaces were flattened" in texts, texts
    # A sidebar Generate with Map Elements off: said once, no element notes.
    stamp_generation_notes(map_obj, elements_on=False)
    texts = [n["text"] for n in post_process.generation_notes(map_obj)]
    assert "Map elements were turned off" in texts, texts
    assert "Water surfaces were flattened" not in texts, texts

    # Disable Cache on during the generation: a warning that says so.
    def cache_notes():
        return [n for n in post_process.generation_notes(map_obj) if "cache" in n["text"].lower()]

    # Set both ways explicitly: an earlier test may leave it on.
    tp3d = bpy.context.scene.tp3d
    was = tp3d.disableCache
    try:
        tp3d.disableCache = True
        stamp_generation_notes(map_obj)
        assert [n["kind"] for n in cache_notes()] == ["warn"], cache_notes()
        tp3d.disableCache = False
        stamp_generation_notes(map_obj)
        assert not cache_notes(), cache_notes()
    finally:
        tp3d.disableCache = was

    # The page gets them with the map.
    entry = _session([map_obj]).info(bpy.context)["maps"][0]
    assert entry["notes"] == post_process.generation_notes(map_obj)


def test_tutorial_sample_creation():
    """The tutorial's sample request creates a real post-processable map."""
    names = post_process.create_post_process_tutorial_sample(bpy.context)
    assert len(names) == 1
    map_obj = bpy.context.scene.objects.get(names[0])
    assert map_obj is not None
    assert map_obj.get("Object type") == "MAP"
    assert map_obj.get("TP3DTutorialSample") is True
    # Forest and lake are painted onto the map (Paint mode), not hidden parts.
    used = {map_obj.data.materials[p.material_index].name for p in map_obj.data.polygons}
    assert {"FOREST", "WATER"} <= used, used

    session = post_process.PostProcessSession(names)
    info = session.info(bpy.context)
    assert len(info["maps"]) == 1
    # Every tool the Post-processing tutorials teach can run on it.
    entry = info["maps"][0]
    for key in ("treesReason", "recessReason", "dovetailReason", "backplateReason"):
        assert entry[key] is None, (key, entry[key])
    assert not entry["treesNoForest"]
    assert entry["bottomMark"] is False
    placed = {"map": map_obj.name, "x": 5.0, "y": -10.0, "rotation": 0, "bottom": False,
              "operation": "paint", "color": [1, 1, 1]}
    for action, params in (
        ("contour_lines", {"realMeters": True, "distance": 100, "offset": 0, "thickness": 0.4}),
        ("trees", {"shape": "mixed", "size": 8, "spacing": 12, "seed": 0, "skip": {}, "add": {}}),
        ("backplate", {"plateMode": "SOLID_PLATE", "textLayout": "NONE"}),
        ("bottom_mark", {"cutout": True}),
        ("text", dict(placed, text="Peak", font="", size=8)),
        ("pin", dict(placed, style="cone", height=4, diameter=1.6, cutout=False, clearance=0.2)),
    ):
        before = set(bpy.context.scene.objects)
        result = session.apply(bpy.context, action, params)
        levels = [m["level"] for m in result["messages"]]
        assert "INFO" in levels and "ERROR" not in levels, (action, _messages_text(result))
        # Every part the tool made shows on the page (it only looks in the
        # sample's own collection) -- Contour Lines and Backplate made
        # theirs outside it, so they vanished from the 3D view.
        parts = set(session.page_objects(bpy.context)[1])
        lost = [o.name for o in bpy.context.scene.objects
                if o not in before and o.type in {"MESH", "CURVE", "FONT"} and o not in parts]
        assert not lost, (action, lost)
        session.undo(bpy.context)
    session.dispose()


def test_tutorial_sample_replaces_users_map_on_page():
    """A map of the user's already on the page, on the same spot: the
    tutorial's sample replaces it -- the page shows and changes only the
    sample, never the user's map or its parts. A sample deleted in Blender
    (unlinked, still in the file) doesn't keep its name taken."""
    own = _terrain_map("OwnMap")
    own_trail = _element("OwnTrail", own)
    names = post_process.create_post_process_tutorial_sample(bpy.context)
    sample = bpy.context.scene.objects[names[0]]
    session = post_process.PostProcessSession(names)
    maps, parts = session.page_objects(bpy.context)
    assert [m.name for m in maps] == [sample.name], [m.name for m in maps]
    assert own not in parts and own_trail not in parts, [o.name for o in parts]
    session.dispose()

    # Deleted with X in Blender: unlinked, but still in bpy.data.
    bpy.ops.object.select_all(action="DESELECT")
    sample.select_set(True)
    bpy.ops.object.delete()
    assert "Tutorial - Mountain" in bpy.data.objects
    assert "Tutorial - Mountain" not in bpy.context.scene.objects
    names = post_process.create_post_process_tutorial_sample(bpy.context)
    assert names == ["Tutorial - Mountain"], names
    assert own.name in bpy.context.scene.objects  # the user's map stays


def _accessory(kind):
    """A real Medal Holder / Backplate Generator result, made by the
    operator's own _apply_result in its generation collection. Returns the
    plate."""
    from TrailPrint3D import operators
    from TrailPrint3D.utils.scene import generation_collection

    op_class = {
        "medal_holder": operators.TP3D_OT_medal_holder_generator,
        "backplate": operators.TP3D_OT_backplate_generator,
    }[kind]
    proxy = post_process.OperatorProxy(op_class, _edit=None)
    bpy.context.scene.cursor.location = (0.0, 0.0, 0.0)
    with generation_collection(bpy.context, kind, kind, clear_previous=False):
        plate = proxy._apply_result(bpy.context, {"name": f"PP_{kind}"})
    assert plate is not None and post_process.is_accessory(plate), kind
    return plate


def test_accessory_mode_text_and_svg_on_medal_holder_and_backplate():
    """The Medal Holder / Backplate Generators hand off to the page in
    accessory mode: the new plate is its target, with Text and SVG only --
    every map tool is refused."""
    for kind in ("medal_holder", "backplate"):
        _clear_scene()
        plate = _accessory(kind)
        if kind == "medal_holder":
            # It lies on its flat front face: the bottom is whole, the top
            # has the medal pocket cut into it.
            mw = plate.matrix_world
            zs = [(mw @ v.co).z for v in plate.data.vertices]
            assert abs(min(zs)) < 1e-4, min(zs)

            low, high = min(zs), max(zs)

            def cap_area(sign, z):
                return sum(f.area for f in plate.data.polygons
                           if f.normal.z * sign > 0.99 and abs((mw @ f.center).z - z) < 1e-3)

            bottom, top = cap_area(-1, low), cap_area(1, high)
            assert bottom > top + 100, (bottom, top)
        others =[o for o in post_process.home_collection(plate).all_objects if o is not plate]
        # Not a map, so the page never picks it up as one...
        _select([plate])
        assert post_process.find_page_maps(bpy.context) == []
        # ...but the selected plate (or one of its texts) opens accessory mode.
        assert post_process.find_page_accessories(bpy.context) == [plate]
        if others:
            _select([others[0]])
            assert post_process.find_page_accessories(bpy.context) == [plate], kind
        assert post_process.collection_targets(post_process.home_collection(plate)) == ([plate.name], False)
        # The generator page header's Configuration / Model switch finds it.
        assert picker_server.model_collection(f"{kind}_generator") == post_process.home_collection(plate)

        session = post_process.PostProcessSession([plate.name], accessory=True)
        info = session.info(bpy.context)
        json.dumps(info)
        assert info["accessory"] is True and info["puzzle"] is False
        assert [m["name"] for m in info["maps"]] == [plate.name]
        path = os.path.join(_TMP.name, f"pp_{kind}.glb")
        assert session.write_glb(bpy.context, path) > 0

        result = session.apply(bpy.context, "magnets", {"count": 2})
        assert result["messages"][0]["level"] == "ERROR", _messages_text(result)

        x = (plate.matrix_world.translation.x)
        y = (plate.matrix_world.translation.y)
        before = set(bpy.data.objects.keys())
        materials = [m.name for m in plate.data.materials if m is not None]
        for dx, params in (
            # No paint texture on a plate: Paint cuts in instead.
            (-30, {"operation": "paint", "color": [1.0, 0.0, 0.0]}),
            (-10, {"operation": "singleColorMode_remesh"}),
            (10, {"operation": "negative"}),
            (30, {"bottom": True}),
        ):
            faces = len(plate.data.polygons)
            result = session.apply(bpy.context, "text", {
                "map": plate.name, "text": "HI", "size": 6, "x": x + dx, "y": y, "rotation": 0, **params,
            })
            assert result["messages"][0]["level"] == "INFO", (kind, params, _messages_text(result))
            if params.get("operation") != "singleColorMode_remesh":
                # Cut in: the recess keeps the plate's own material(s).
                assert len(plate.data.polygons) > faces, (kind, params)
                now = [m.name if m is not None else None for m in plate.data.materials]
                assert now == materials or now[:len(materials)] == materials and set(now[len(materials):]) <= {None}, (kind, params, now)
                assert all(now[p.material_index] in materials for p in plate.data.polygons), (kind, params, now)
        result = session.apply(bpy.context, "svg", {
            "map": plate.name, "svgPath": os.path.join(_SAMPLES, "star.svg"), "scale": 0.2,
            "x": x, "y": y, "rotation": 0, "bottom": False, "operation": "negative",
        })
        assert result["messages"][0]["level"] == "INFO", (kind, _messages_text(result))
        # Bottom side: the recess (and any inlay) goes into the underside --
        # a backplate's origin is its top face, which mustn't matter.
        faces = len(plate.data.polygons)
        low = min((plate.matrix_world @ v.co).z for v in plate.data.vertices)
        high = max((plate.matrix_world @ v.co).z for v in plate.data.vertices)
        objects = set(bpy.context.scene.objects.keys())
        result = session.apply(bpy.context, "svg", {
            "map": plate.name, "svgPath": os.path.join(_SAMPLES, "star.svg"), "scale": 0.2,
            "x": x - 20, "y": y, "rotation": 0, "bottom": True,
        })
        assert result["messages"][0]["level"] == "INFO", (kind, _messages_text(result))
        assert len(plate.data.polygons) > faces, kind
        for name in set(bpy.context.scene.objects.keys()) - objects:
            o = bpy.context.scene.objects[name]
            top = max((o.matrix_world @ mathutils.Vector(c)).z for c in o.bound_box)
            assert top < (low + high) / 2, (kind, name, top, low, high)
        for _ in range(6):
            session.undo(bpy.context)
        assert set(bpy.data.objects.keys()) == before, kind
        session.dispose()


def test_cut_in_text_keeps_the_maps_own_materials():
    """Cut in (top and bottom): the recess's floor and walls keep the
    material of the surface they were cut into -- not the text's, and no
    slots of its own on the map."""
    a = _terrain_map("TileA")
    forest = _material("FOREST", (0.1, 0.4, 0.1))
    a.data.materials.append(forest)
    for poly in a.data.polygons:
        if poly.center.x > 0:
            poly.material_index = 1
    _select([a])
    session = _session([a])
    for bottom in (False, True):
        slots = [m.name for m in a.data.materials]
        result = session.apply(bpy.context, "text", {
            "map": "TileA", "text": "WWW", "size": 14, "x": 20, "y": -20, "rotation": 0,
            "bottom": bottom, "operation": "negative",
        })
        assert result["messages"][0]["level"] == "INFO", _messages_text(result)
        assert [m.name for m in a.data.materials] == slots, [m.name for m in a.data.materials]
        # The text sits wholly on the FOREST half: so does every face cut there.
        cut = [p for p in a.data.polygons if p.center.x > 12 and -28 < p.center.y < -12
               and abs(p.normal.z) < 0.99]
        assert cut, bottom
        assert all(p.material_index == 1 for p in cut), (bottom, sorted({p.material_index for p in cut}))
    session.dispose()


def test_bottom_side_cut_in_or_multi_extruder_inlay():
    """Underside text / SVG: Cut in leaves just the recess; Multi Extruder
    Mode fills it with the shape as its own part (an inlay)."""
    a = _terrain_map("TileA")
    _select([a])
    session = _session([a])
    shapes = {
        "text": {"text": "AB", "size": 12},
        "svg": {"svgPath": os.path.join(_SAMPLES, "star.svg"), "scale": 0.3},
    }
    for i, (action, shape) in enumerate(shapes.items()):
        for j, (operation, inlays) in enumerate((
                ("negative", 0), ("singleColorMode_remesh", 1), ("multiExtruder", 1))):
            objects = set(bpy.context.scene.objects.keys())
            faces = len(a.data.polygons)
            result = session.apply(bpy.context, action, {
                "map": "TileA", "x": -25 + 50 * i, "y": -30 + 30 * j, "rotation": 0,
                "bottom": True, "operation": operation, **shape,
            })
            assert result["messages"][0]["level"] == "INFO", (action, operation, _messages_text(result))
            assert len(a.data.polygons) > faces, (action, operation)
            added = set(bpy.context.scene.objects.keys()) - objects
            assert len(added) == inlays, (action, operation, added)
    session.dispose()


def _volume(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    volume = abs(bm.calc_volume())
    bm.free()
    return volume


def test_sem_leaves_a_tolerance_gap_mem_an_exact_fit():
    """SEM and MEM both make the text its own part in a recess -- SEM's
    recess is grown by the Elements tolerance (a gap to press the part
    in), MEM's fits it exactly. On top and on the underside."""
    bpy.context.scene.tp3d.toleranceElements = 0.3
    for bottom in (False, True):
        removed = {}
        for operation in ("singleColorMode_remesh", "multiExtruder"):
            _clear_scene()
            a = _terrain_map("TileA")
            _select([a])
            session = _session([a])
            before = _volume(a)
            objects = set(bpy.context.scene.objects.keys())
            result = session.apply(bpy.context, "text", {
                "map": "TileA", "text": "MW", "size": 14, "x": 20, "y": -20, "rotation": 0,
                "bottom": bottom, "operation": operation,
            })
            assert result["messages"][0]["level"] == "INFO", (bottom, operation, _messages_text(result))
            added = set(bpy.context.scene.objects.keys()) - objects
            assert len(added) == 1, (bottom, operation, added)  # the text as its own part
            removed[operation] = before - _volume(a)
            assert removed[operation] > 0.5, (bottom, operation, removed)
            session.dispose()
        # The gap: 0.3 mm all around the letters' outline, a few mm deep.
        assert removed["singleColorMode_remesh"] > removed["multiExtruder"] * 1.15, (bottom, removed)


def test_late_progress_update_keeps_the_hand_off():
    """An update after the generation finished (a fetch thread still
    reporting) must not write "active" over the hand-off: the generator
    page waits for it to switch to Post-processing."""
    import json
    import pathlib
    from unittest.mock import patch

    from TrailPrint3D import progress

    path = pathlib.Path(_TMP.name) / "progress_handoff.json"
    sub = progress.SubprocessProgress()
    with patch.object(progress.SubprocessProgress, "_json_path", path), \
         patch.object(progress.SubprocessProgress, "_cancel_path", path.with_suffix(".flag")):
        sub.start()
        sub.update(0.5, "Fetching", "")
        assert json.loads(path.read_text(encoding="utf-8"))["active"] is True
        sub.finish()
        sub.hand_off("http://127.0.0.1:1/next")
        sub.update(1.0, "Done", "late")
        state = json.loads(path.read_text(encoding="utf-8"))
        assert state["active"] is False and state.get("handoff") is True, state
        assert state.get("next_url") == "http://127.0.0.1:1/next", state
        # The next generation reports again.
        sub.start()
        sub.update(0.1, "Fetching", "")
        state = json.loads(path.read_text(encoding="utf-8"))
        assert state["active"] is True and "handoff" not in state, state


def main():
    print(f"Post-processing tests (premium={bool(temp.PREMIUMVERSION)})")
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            _run(name, fn)
    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)


main()
