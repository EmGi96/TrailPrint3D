"""Puzzle pieces export watertight: two faces sharing two edges in a row
(a boolean sliver, Blender calls it manifold) triangulate into the same
triangle twice -- the slicer's "non-manifold, 1 open edge".

  blender --background --factory-startup --python-exit-code 1 -P tests/test_mesh_unfold.py
"""
import os
import sys
import traceback
from collections import Counter

import bmesh
import bpy

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from TrailPrint3D.utils.mesh_ops import _unfold_shared_edge_runs  # noqa: E402


def _folded_box():
    """A 10 x 10 x 5 box whose top and front faces both run through one
    extra vertex just inside their shared edge: the top face and the front
    wall share the two edges a-v and v-b."""
    a, b = (0.0, 0.0, 5.0), (10.0, 0.0, 5.0)
    v = (5.0, 0.002, 4.999)
    verts = [
        (0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0),   # 0-3 bottom
        a, b, (10, 10, 5), (0, 10, 5),                    # 4-7 top
        v,                                                # 8
    ]
    faces = [
        (0, 3, 2, 1),          # bottom
        (4, 8, 5, 6, 7),       # top, through v
        (0, 1, 5, 8, 4),       # front, through v
        (1, 2, 6, 5),          # right
        (2, 3, 7, 6),          # back
        (3, 0, 4, 7),          # left
    ]
    mesh = bpy.data.meshes.new("Folded")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    return mesh


def _open_triangle_edges(mesh):
    """Edges of the triangulated mesh (what STL / 3MF hold) not used by
    exactly two triangles."""
    mesh.calc_loop_triangles()
    count = Counter()
    for t in mesh.loop_triangles:
        a, b, c = t.vertices
        for e in ((a, b), (b, c), (c, a)):
            count[tuple(sorted(e))] += 1
    return [e for e, n in count.items() if n != 2]


def _bmesh_manifold(mesh):
    bm = bmesh.new()
    bm.from_mesh(mesh)
    ok = all(e.is_manifold for e in bm.edges)
    bm.free()
    return ok


def test_shared_edge_run_is_joined():
    mesh = _folded_box()
    assert _bmesh_manifold(mesh)
    assert len([e for e in mesh.edges if 8 in e.vertices]) == 2
    removed = _unfold_shared_edge_runs(mesh)
    assert removed == 1, removed
    assert len(mesh.vertices) == 8
    assert _bmesh_manifold(mesh)
    assert not _open_triangle_edges(mesh), _open_triangle_edges(mesh)


def test_plain_box_is_left_alone():
    bpy.ops.mesh.primitive_cube_add(size=2)
    mesh = bpy.context.object.data
    assert _unfold_shared_edge_runs(mesh) == 0
    assert len(mesh.vertices) == 8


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
