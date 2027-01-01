import copy
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field

import bmesh  # type: ignore
import bpy  # type: ignore
import numpy as np  # type: ignore
from bpy.app.translations import pgettext as _
from bpy.app.translations import pgettext_rpt as _rpt
from shapely import make_valid

from .. import drawn
from .. import geometry2d as g2d
from ..dataclasses import GenerationContext, GenerationError

# ---------------------------------------------------------------------------
# Module-level constants
# ---------------------------------------------------------------------------

TIER_TAGS: dict[str, set[str]] = {
    "highways": {"motorway", "motorway_link"},
    "major": {"trunk", "primary", "trunk_link", "primary_link"},
    "minor": {
        "secondary",
        "tertiary",
        "secondary_link",
        "tertiary_link",
        "unclassified",
    },
    "residential": {"residential", "living_street"},
    "service": {"service"},
    "footway": {"footway"},
    "pedestrian": {"pedestrian"},
    "cycle_bridle": {"cycleway", "bridleway"},
    "track": {"track"},
    "path": {"path"},
    "raceway": {"raceway"},
}

# Dense, short-segment tiers -- dropped above STREETS_PRIMARY_THRESHOLD to
# avoid width-scaled roads fusing into solid blocks on zoomed-out maps.
DENSE_TIERS: frozenset[str] = frozenset(
    {"residential", "service", "footway", "pedestrian", "cycle_bridle", "path"}
)

# Sparse, long-segment tiers -- survive up to ROADS_MAXSIZE. Tracks are
# usually a handful of long rural/wilderness lines (often the one trail a
# user actually wants) rather than urban clutter, so they get the same
# headroom as the arterial road network instead of the dense-tier cutoff.
# Raceways likewise: a circuit is a handful of long ways, never clutter.
SPARSE_TIERS: frozenset[str] = frozenset({"highways", "major", "minor", "track", "raceway"})

ALLEY_SERVICE_TYPES: frozenset[str] = frozenset(
    {"alley", "driveway", "drive-through"}
)


# ---------------------------------------------------------------------------
# Config dataclass
# ---------------------------------------------------------------------------


@dataclass
class RoadConfig:
    min_lat: float
    min_lon: float
    max_lat: float
    max_lon: float
    street_width_multiplier: float
    enforce_min_width: bool
    # Always True (see from_scene) -- alley/driveway/drive-through filtering
    # isn't user-configurable, just always-on cleanup of Service Roads.
    exclude_alleys: bool
    tier_active: dict[str, bool] = field(
        default_factory=lambda: {t: True for t in TIER_TAGS}
    )

    @classmethod
    def from_scene(cls, tp3d) -> "RoadConfig":
        from ...props import get_road_active  # deferred to avoid circular import at load time

        # Every tier the user enabled is built, in every element mode --
        # including Single Extruder's full-depth road piece. Dense tiers
        # (service/footway/path/...) used to be dropped silently there, so an
        # area with only such roads generated "0 roads" although the prefetch
        # preview showed them.
        tier_active = {tier: get_road_active(tp3d, tier) for tier in TIER_TAGS}

        return cls(
            min_lat=tp3d.minLat,
            min_lon=tp3d.minLon,
            max_lat=tp3d.maxLat,
            max_lon=tp3d.maxLon,
            # Older .blend files can still hold less than the property's minimum.
            street_width_multiplier=max(0.2, tp3d.el_sMultiplier),
            enforce_min_width=tp3d.el_sEnforceMinWidth,
            exclude_alleys=True,
            tier_active=tier_active,
        )


# ---------------------------------------------------------------------------
# Width helpers
# ---------------------------------------------------------------------------


def highway_default_width(highway: str) -> float:
    mapping = {
        "motorway": 6.0,
        "trunk": 6.0,
        "primary": 6.0,
        "secondary": 6.0,
        "footway": 6.0,
        "pedestrian": 6.0,
        "tertiary": 6.0,
        "residential": 6.0,
        "service": 6.0,
        "track": 6.0,
        "path": 6.0,
        "raceway": 6.0,
    }
    return mapping.get(highway, 6.0)


def _compute_half_width(
    scale_hor: float, multiplier: float, enforce_min: bool = True
) -> tuple[float, bool]:
    """Return ``(half_width, was_clamped)``.  The caller owns the warning side-effect."""
    width_m = highway_default_width("residential")
    # Widen Thin Roads (enforce_min) keeps every road at least 0.4 mm wide.
    half_width = (width_m * 0.5) * 0.2 * scale_hor * 0.01 * multiplier
    if enforce_min and half_width < 0.2:
        return 0.2, True
    return half_width, False


def road_half_width(tp3d, scale_hor: float) -> tuple[float, bool]:
    """_compute_half_width with the scene's road settings (railways too)."""
    return _compute_half_width(
        scale_hor, max(0.2, float(tp3d.el_sMultiplier)), bool(tp3d.el_sEnforceMinWidth)
    )


# ---------------------------------------------------------------------------
# Geometry helper
# ---------------------------------------------------------------------------


def _debug_dump_union_rings(
    name: str,
    road_union,
    z: float = 0.0,
    color: tuple = (1.0, 0.0, 0.0, 1.0),
) -> int:
    """
    Dump all exterior AND interior rings of a Shapely geometry as polygon-array
    curves in Blender.  Interior rings (holes = city blocks) are included so you
    can verify the union preserved the road gaps correctly.  Returns ring count.
    """
    rings: list[np.ndarray] = []
    for part in g2d.iter_polygons(road_union):
        ext = list(part.exterior.coords)[:-1]
        if len(ext) >= 3:
            rings.append(np.array(ext, dtype=np.float32))
        for interior in part.interiors:
            coords = list(interior.coords)[:-1]
            if len(coords) >= 3:
                rings.append(np.array(coords, dtype=np.float32))

    if rings:
        g2d.debug_dump_polygon_arrays(
            name,
            rings,
            collection_name="TP3D_Debug_Roads",
            z=z,
            color=color,
        )
    return len(rings)


def _buffer_tiers_to_polygons(
    tier_polylines: dict[str, list],
    half_width: float,
    map_footprint=None,
) -> tuple[list[tuple[float, float]], list[tuple[int, int, int]], object]:
    """
    For each tier: buffer each road segment individually, then union the buffered
    areas within that tier.  Finally union across tiers.  Tessellate the result
    (including holes = city blocks) into triangles.

    Per-segment buffering → no self-intersecting prisms at intersections.
    Per-tier union first → Shapely's spatial index works on smaller sets.
    Final cross-tier union → single clean 2-D road footprint.
    make_valid instead of buffer(0) → preserves geometry, handles GEOS quirks.

    Returns (flat_verts_2d, triangle_faces, road_union_polygon). The polygon is
    returned too so the caller can later clip the terrain's own grid to the
    exact same 2-D shape (see finalize_roads / geometry2d.clip_triangles_to_polygon).
    """
    from ..geometry2d import union

    tier_unions = []

    for tier_name, polylines in tier_polylines.items():
        # tier_buffered is INSIDE the outer loop — one list per tier
        tier_buffered = []

        for coords in polylines:
            pts = list(coords)
            if len(pts) < 2:
                continue
            ln = g2d.LineString(pts)
            if ln.is_empty or ln.length == 0:
                continue

            buf = ln.buffer(
                half_width, quad_segs=2, cap_style="round", join_style="round"
            )
            if buf.is_empty:
                continue
            if not buf.is_valid:
                # buf = make_valid(buf, method="structure")
                buf = union(buf)
            if buf and not buf.is_empty:
                tier_buffered.append(buf)

        if not tier_buffered:
            continue

        tier_union = union(tier_buffered)
        if tier_union.is_empty:
            continue
        if not tier_union.is_valid:
            tier_union = make_valid(tier_union, method="structure")
        if tier_union and not tier_union.is_empty:
            if bpy.app.debug:
                n_segs = len(tier_buffered)
                n_rings = sum(
                    1 + len(list(p.interiors)) for p in g2d.iter_polygons(tier_union)
                )
                print(
                    f"[DEBUG] Stage 2 ({tier_name}): {n_segs} segments → "
                    f"{n_rings} ring(s) after tier union"
                )
            tier_unions.append(tier_union)

    if not tier_unions:
        return [], [], None

    road_union = union(tier_unions)
    if road_union.is_empty:
        return [], [], None
    if not road_union.is_valid:
        road_union = make_valid(road_union)
    if road_union is None or road_union.is_empty:
        return [], [], None

    # Clip to map boundary in 2D — avoids a 3D boolean against a non-manifold terrain
    if map_footprint is not None and not map_footprint.is_empty:
        road_union = road_union.intersection(map_footprint)
        if road_union is None or road_union.is_empty:
            return [], [], None
        if not road_union.is_valid:
            road_union = make_valid(road_union)

    # --- DEBUG: Stage 2 — 2-D road union before tessellation ---------------
    # Shows exterior rings (road outlines) AND interior rings (city block holes).
    # If holes are missing here, the extrusion will be a solid block — not roads.
    if bpy.app.debug:
        n_rings = _debug_dump_union_rings(
            "roads_stage2_2d_union",
            road_union,
            z=2.0,
            color=(1.0, 0.0, 0.0, 1.0),  # Red
        )
        n_polys = sum(1 for _ in g2d.iter_polygons(road_union))
        print(
            f"[DEBUG] Stage 2: Dumped {n_polys} polygon(s), {n_rings} total ring(s) "
            f"(exterior + holes) at z=2.0"
        )

    all_verts_2d: list[tuple[float, float]] = []
    all_tris: list[tuple[int, int, int]] = []
    n_skipped = 0

    for part in g2d.iter_polygons(road_union):
        part = g2d.orient(part)  # exterior CCW, holes CW
        ext = list(part.exterior.coords)[:-1]
        if len(ext) < 3:
            continue

        holes = [
            list(ring.coords)[:-1] for ring in part.interiors if len(ring.coords) >= 4
        ]

        ec = g2d._cdt_triangulate(part, ext, holes)
        if ec is None:
            n_skipped += 1
            continue
        verts2d_part, tris_part, _ = ec
        base = len(all_verts_2d)
        all_verts_2d.extend(verts2d_part)
        for i, j, k in tris_part:
            all_tris.append((base + i, base + j, base + k))

    if n_skipped:
        print(
            f"[TP3D roads] Warning: {n_skipped} polygon(s) skipped due to "
            "tessellation failure"
        )

    return all_verts_2d, all_tris, road_union


# ---------------------------------------------------------------------------
# Mesh construction
# ---------------------------------------------------------------------------


def _build_extruded_mesh(
    verts_2d: list[tuple[float, float]],
    tris: list[tuple[int, int, int]],
    bottom_z: float,
    top_z: float,
    origin: tuple[float, float] = (0.0, 0.0),
) -> bpy.types.Object:
    """Build a watertight extruded slab from a pre-triangulated 2D road mesh.

    verts_2d are world XY. Mesh vertices are float32, which at real-world map
    locations snaps them to a ~0.06 mm grid, so they're stored relative to
    *origin* (pass the map's location) and the object is placed there.
    """
    from collections import defaultdict

    n = len(verts_2d)
    ox, oy = origin

    # Bottom verts then top verts
    all_verts = [(x - ox, y - oy, bottom_z) for x, y in verts_2d]
    all_verts += [(x - ox, y - oy, top_z) for x, y in verts_2d]

    faces = []

    # Bottom cap (reversed winding for downward-facing normals)
    for i, j, k in tris:
        faces.append((k, j, i))

    # Top cap
    for i, j, k in tris:
        faces.append((i + n, j + n, k + n))

    # Side walls — only on boundary edges (edges shared by exactly one triangle)
    edge_count: dict[tuple[int, int], int] = defaultdict(int)
    for i, j, k in tris:
        for a, b in ((i, j), (j, k), (k, i)):
            edge_count[(min(a, b), max(a, b))] += 1

    # Collect directed boundary edges (preserving triangle winding)
    for i, j, k in tris:
        for a, b in ((i, j), (j, k), (k, i)):
            if edge_count[(min(a, b), max(a, b))] == 1:
                faces.append((a, b, b + n, a + n))

    mesh = bpy.data.meshes.new("road_mesh")
    mesh.from_pydata(all_verts, [], faces)
    mesh.update(calc_edges=True)
    mesh.validate(verbose=False)

    roads = bpy.data.objects.new("Roads", mesh)
    roads.location = (ox, oy, 0.0)
    bpy.context.collection.objects.link(roads)
    return roads


# ---------------------------------------------------------------------------
# Terrain-grid draping
# ---------------------------------------------------------------------------


def _triangulated_terrain_faces(map_obj: bpy.types.Object) -> list:
    """Return only the upward-facing triangles of the terrain as world-space triples.

    Must be captured BEFORE any boolean cuts a road/element out of the terrain.
    Filtering to upward-facing faces (normal.z > 0.05) excludes side walls and
    the flat base, both of which would inject wrong-Z geometry into the road
    mesh if allowed to be clipped by the road polygon. The cutoff must stay
    near 0 (walls are vertical): steep real terrain -- trenches, ramps, cliffs,
    amplified by elevation scale -- easily exceeds 60 degrees, and any terrain
    triangle dropped here becomes a hole in the road surface.
    """
    map_data: bpy.types.Mesh = map_obj.data
    
    bm = bmesh.new()
    bm.from_mesh(map_data)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bm.normal_update()
    mw = map_obj.matrix_world
    mw_rot = mw.to_3x3().normalized()
    # mathutils math is float32: at real-world map locations `mw @ co` snaps
    # to a ~0.06 mm grid, so transform in float64 instead.
    mw64 = np.array(mw, dtype=np.float64)

    def _world(co):
        x, y, z = float(co.x), float(co.y), float(co.z)
        return tuple(
            mw64[r, 0] * x + mw64[r, 1] * y + mw64[r, 2] * z + mw64[r, 3]
            for r in range(3)
        )

    tris = []
    for f in bm.faces:
        if len(f.verts) != 3:
            continue
        world_normal = mw_rot @ f.normal
        if world_normal.z <= 0.05:  # skip walls and bottom — only top surface
            continue
        tris.append(tuple(_world(v.co) for v in f.verts))
    bm.free()
    return tris


# A strip standing in sunk water reaches this far (mm) into its bed.
_BRIDGE_EMBED = 0.1
# Ground less than this (mm) below its old height isn't sunk, only rounding.
_SUNK_EPS = 0.01


class GroundSampler:
    """Height of a terrain given as triangles (_triangulated_terrain_faces)."""

    def __init__(self, terrain_tris: list):
        from mathutils.bvhtree import BVHTree

        pts = np.asarray(terrain_tris, dtype=np.float64).reshape(-1, 3)
        # Relative to one of its points: maps sit hundreds of km out, and
        # mathutils computes in float32.
        self._ox, self._oy = float(pts[0, 0]), float(pts[0, 1])
        self._dz = 0.0
        self._top = float(pts[:, 2].max()) + 10.0
        local = pts - (self._ox, self._oy, 0.0)
        faces = np.arange(len(pts)).reshape(-1, 3)
        self._bvh = BVHTree.FromPolygons(local.tolist(), faces.tolist())

    def shift(self, dz: float) -> None:
        self._dz += dz

    def z(self, x: float, y: float) -> float | None:
        hit = self._bvh.ray_cast(
            (x - self._ox, y - self._oy, self._top), (0.0, 0.0, -1.0)
        )[0]
        return None if hit is None else float(hit.z) + self._dz


class BridgedTerrain(list):
    """Terrain triangles from before Water Insert sank the water, with the
    terrain after it in *lowered*: strips keep their height over the water
    and stand in it like a solid bridge."""

    def __init__(self, tris: list, lowered: GroundSampler):
        super().__init__(tris)
        self.lowered = lowered

    def shifted(self, dz: float) -> "BridgedTerrain":
        """This terrain moved up by *dz* (with a sampler of its own)."""
        lowered = copy.copy(self.lowered)
        lowered.shift(dz)
        return BridgedTerrain(
            [tuple((x, y, z + dz) for x, y, z in tri) for tri in self], lowered
        )


def _ground_down_to_water(ground: list, tris: list, terrain_tris: list):
    """Where a strip on *ground* (its clipped terrain, *tris* the triangles)
    stands in sunk water: (ground, bottom Z per vertex, whether each triangle
    does). The ground is unchanged, except where Flatten Water Surface
    raised it. A triangle with any sunk water under it reaches down to it
    with all its corners -- those on the bank then end inside the map --
    so no gap is left under the strip along the shore."""
    bottoms = [z for _x, _y, z in ground]
    lowered = getattr(terrain_tris, "lowered", None)
    if lowered is None:
        return ground, bottoms, [False] * len(tris)
    now = [lowered.z(x, y) for x, y, _z in ground]
    wet = []
    for tri in tris:
        a, b, c = (ground[i] for i in tri)
        low = None
        for wa, wb, wc in ((.5, .5, 0.), (0., .5, .5), (.5, 0., .5), (1 / 3, 1 / 3, 1 / 3)):
            x, y, z = (wa * p + wb * q + wc * r for p, q, r in zip(a, b, c))
            under = lowered.z(x, y)
            if under is not None and z - under > _SUNK_EPS:
                low = under if low is None else min(low, under)
        for i in tri:
            if now[i] is not None and ground[i][2] - now[i] > _SUNK_EPS:
                low = now[i] if low is None else min(low, now[i])
        wet.append(low is not None)
        if low is not None:
            for i in tri:
                bottoms[i] = min(bottoms[i], low - _BRIDGE_EMBED)
    out = [
        (x, y, max(z, under) if under is not None else z)
        for (x, y, z), under in zip(ground, now)
    ]
    return out, bottoms, wet


def bridge_geometry(terrain_tris: list, polygon):
    """(verts, faces) of the solid between the sunk water within *polygon*
    and the terrain's old height there, or (None, None) without any."""
    if getattr(terrain_tris, "lowered", None) is None:
        return None, None
    ground, tris = g2d.clip_triangles_to_polygon(terrain_tris, polygon, 0.0)
    if not tris:
        return None, None
    ground, bottoms, wet = _ground_down_to_water(ground, tris, terrain_tris)
    tris = [t for t, w in zip(tris, wet) if w]
    if not tris:
        return None, None
    used = sorted({i for t in tris for i in t})
    index = {v: i for i, v in enumerate(used)}
    return _build_variable_extruded_mesh(
        [ground[v] for v in used],
        [tuple(index[i] for i in t) for t in tris],
        [bottoms[v] for v in used],
    )


def terrain_surface_min_z(terrain_tris: list) -> float:
    """Lowest Z among a terrain's upward-facing surface triangles (see
    ``_triangulated_terrain_faces``) -- the actual relief's lowest point,
    not the Z of the solid's flat bottom face (which sits further down to
    give every point minThickness of material)."""
    return min(pt[2] for tri in terrain_tris for pt in tri)


def _bary_z(tri: tuple, x: float, y: float) -> float:
    """Interpolate Z at (x, y) inside a flat 3-D triangle via barycentric coords."""
    (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = tri
    d = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    if abs(d) < 1e-12:
        return (z0 + z1 + z2) / 3.0
    w0 = ((y1 - y2) * (x - x2) + (x2 - x1) * (y - y2)) / d
    w1 = ((y2 - y0) * (x - x2) + (x0 - x2) * (y - y2)) / d
    w2 = 1.0 - w0 - w1
    return w0 * z0 + w1 * z1 + w2 * z2


def _clip_terrain_grid_to_polygon(
    terrain_tris: list,
    polygon,
    z_offset: float,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Clip the terrain's own triangulated grid to a 2-D road polygon (holes included).

    Triangles fully inside the polygon are kept verbatim -- same vertices, same
    connectivity as the terrain mesh -- which is what gives the road top the
    identical resolution/pattern as the terrain and painted elements, instead
    of an independent (and much uglier) earcut triangulation. Triangles
    straddling the polygon boundary are Shapely-clipped and earcut-filled only
    for that sliver; height at any new vertex is barycentric-interpolated from
    the original flat terrain triangle, so it's exact, not approximated.
    Terrain outside the polygon (or inside a hole, e.g. a city block) is
    dropped, which is what carves the hole into the road mesh.
    """
    from shapely.geometry import Polygon as ShPolygon
    from shapely.prepared import prep

    if polygon is None or polygon.is_empty:
        return [], []

    # Cheap bounding-box pre-filter: only construct ShPolygon for triangles
    # whose AABB overlaps the road polygon bbox.  For a road covering ~5% of
    # the terrain this eliminates ~95% of ShPolygon constructions vs. the old
    # STRtree approach (which built ShPolygon for every tri unconditionally).
    pbounds = polygon.bounds          # (minx, miny, maxx, maxy)
    px0, py0, px1, py1 = pbounds
    prepared = prep(polygon)

    tri_polys = []
    tri_data = []
    for tri in terrain_tris:
        (x0, y0, _z0), (x1, y1, _z1), (x2, y2, _z2) = tri
        if max(x0, x1, x2) < px0 or min(x0, x1, x2) > px1:
            continue
        if max(y0, y1, y2) < py0 or min(y0, y1, y2) > py1:
            continue
        tp = ShPolygon(((x0, y0), (x1, y1), (x2, y2)))
        if tp.is_empty or not tp.is_valid or tp.area <= 1e-12:
            continue
        tri_polys.append(tp)
        tri_data.append(tri)

    if not tri_polys:
        return [], []

    out_verts: list[tuple[float, float, float]] = []
    out_tris: list[tuple[int, int, int]] = []
    vert_cache: dict[tuple[float, float, float], int] = {}

    def _get_vert(x: float, y: float, z: float) -> int:
        key = (round(x, 5), round(y, 5), round(z, 5))
        idx = vert_cache.get(key)
        if idx is None:
            idx = len(out_verts)
            out_verts.append((x, y, z))
            vert_cache[key] = idx
        return idx

    for idx in range(len(tri_polys)):
        tp = tri_polys[idx]
        tri = tri_data[idx]

        if prepared.contains(tp):
            i0 = _get_vert(tri[0][0], tri[0][1], tri[0][2] + z_offset)
            i1 = _get_vert(tri[1][0], tri[1][1], tri[1][2] + z_offset)
            i2 = _get_vert(tri[2][0], tri[2][1], tri[2][2] + z_offset)
            out_tris.append((i0, i1, i2))
            continue

        if not prepared.intersects(tp):
            continue

        inter = tp.intersection(polygon)
        if inter.is_empty:
            continue

        for part in g2d.iter_polygons(inter):
            part = g2d.orient(part, sign=1.0)  # exterior CCW, holes CW -- matches terrain winding
            ext = list(part.exterior.coords)[:-1]
            if len(ext) < 3:
                continue
            holes = [
                list(ring.coords)[:-1] for ring in part.interiors if len(ring.coords) >= 4
            ]
            ec = g2d._cdt_triangulate(part, ext, holes)
            if ec is None:
                continue
            verts2d_part, tris_part, _ring_idx_lists = ec
            local_idx = []
            for vx, vy in verts2d_part:
                vz = _bary_z(tri, vx, vy) + z_offset
                local_idx.append(_get_vert(vx, vy, vz))
            for a, b, c in tris_part:
                out_tris.append((local_idx[a], local_idx[b], local_idx[c]))

    return out_verts, out_tris


def _build_variable_extruded_mesh(
    top_verts: list[tuple[float, float, float]],
    top_tris: list[tuple[int, int, int]],
    bottom_zs: list[float],
) -> tuple[list[tuple[float, float, float]], list[tuple]]:
    """Mirror a clipped top surface straight down to build the full watertight slab.

    ``bottom_zs`` gives one Z per top vertex -- either a repeated flat value
    (full-depth printable base) or a terrain-following value (thin PAINT
    slab). Reuses the exact same triangle connectivity for both caps and for
    boundary-edge wall detection, so there's no separate bottom tessellation
    to fall out of sync with the top.
    """
    n = len(top_verts)
    all_verts = list(top_verts)
    all_verts += [(x, y, bottom_zs[i]) for i, (x, y, _z) in enumerate(top_verts)]

    faces: list[tuple] = []
    for i, j, k in top_tris:
        faces.append((i, j, k))  # top cap
    for i, j, k in top_tris:
        faces.append((k + n, j + n, i + n))  # bottom cap, reversed winding

    edge_count: dict[tuple[int, int], int] = defaultdict(int)
    for i, j, k in top_tris:
        for a, b in ((i, j), (j, k), (k, i)):
            edge_count[(min(a, b), max(a, b))] += 1
    for i, j, k in top_tris:
        for a, b in ((i, j), (j, k), (k, i)):
            if edge_count[(min(a, b), max(a, b))] == 1:
                faces.append((a, b, b + n, a + n))

    return all_verts, faces


_LEVEL_TERRAIN_CACHE: dict = {}
# _smooth_ground: grid cells per side at most, and how often it averages
# (three box averages come close to a round, soft one).
_LEVEL_MAX_CELLS = 2048
_LEVEL_PASSES = 3
# On the roads object (create_roads): the road width level_road_tops uses.
_LEVEL_RADIUS_PROP = "tp3d_road_level_radius"


def road_level_radius(roads) -> float:
    """How far level_road_tops reaches across *roads* (its road width), 0
    when unknown."""
    try:
        return float(roads.get(_LEVEL_RADIUS_PROP, 0.0) or 0.0) if roads is not None else 0.0
    except ReferenceError:
        return 0.0


def _road_ground(terrain_tris: list, road_polygon, width: float, known=None):
    """_smooth_ground of the whole road, or None. The terrain clipped to the
    road: every terrain vertex inside it plus where the terrain's edges cross
    the road's edge. Cached for the last (terrain, road): a puzzle levels
    every piece against it."""
    key = (id(terrain_tris), len(terrain_tris), id(road_polygon), width)
    if _LEVEL_TERRAIN_CACHE.get("key") == key:
        return _LEVEL_TERRAIN_CACHE["ground"]
    if known is not None:
        verts = known  # the caller already clipped it (finalize_roads)
    else:
        verts, _tris = g2d.clip_triangles_to_polygon(terrain_tris, road_polygon, 0.0)
    ground = None
    if verts:
        ground = _smooth_ground(
            np.asarray(verts, dtype=np.float64), road_polygon, width, _terrain_spacing(terrain_tris)
        )
    _LEVEL_TERRAIN_CACHE.clear()
    # The key's objects are held too, so their ids can't be reused.
    _LEVEL_TERRAIN_CACHE.update(key=key, ground=ground, refs=(terrain_tris, road_polygon))
    return ground


def _terrain_spacing(terrain_tris: list) -> float:
    """The terrain grid's spacing (mm), from a sample of its triangles."""
    sample = np.asarray(terrain_tris[:: max(1, len(terrain_tris) // 2000)], dtype=np.float64)
    e1, e2 = sample[:, 1, :2] - sample[:, 0, :2], sample[:, 2, :2] - sample[:, 0, :2]
    return math.sqrt(float(np.median(np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]))))


def _box_average(a, r):
    """Mean over 2 r + 1 cells in both directions, zeros outside."""
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r + 1, r)
        total = np.cumsum(np.pad(a, pad), axis=axis)
        n = a.shape[axis]
        a = (np.take(total, np.arange(2 * r + 1, 2 * r + 1 + n), axis=axis)
             - np.take(total, np.arange(n), axis=axis)) / (2 * r + 1)
    return a


def _box_max(a, r):
    """Largest value within *r* cells in both directions (values >= 0)."""
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r, r)
        a = np.pad(a, pad)
        size = 1
        while size < 2 * r + 1:  # a window of *size* cells, doubled until it's full
            step = min(size, 2 * r + 1 - size)
            n = a.shape[axis]
            a = np.maximum(np.take(a, np.arange(n - step), axis=axis),
                           np.take(a, np.arange(step, n), axis=axis))
            size += step
    return a


def _smooth_ground(points, road_polygon, width: float, spacing: float):
    """Function (N x 2 points) -> the ground heights a road's top is built
    on: *points* (the ground under the road, never the hillside beside it)
    averaged over about one road width, so close to level across the road,
    then raised smoothly where the terrain sticks out above that. nan where
    the road isn't."""
    import shapely

    min_x, min_y, max_x, max_y = road_polygon.bounds
    reach = max(width, 2.0 * spacing)
    cell = max(width / 6.0, spacing / 2.0, max(max_x - min_x, max_y - min_y) / _LEVEL_MAX_CELLS)
    x0, y0 = min_x - cell, min_y - cell
    w, h = math.ceil((max_x - x0) / cell) + 2, math.ceil((max_y - y0) / cell) + 2

    # The cells on the road: its inside, plus the four around every bit of
    # outline (so a thin road can't fall between them).
    shapely.prepare(road_polygon)
    gx, gy = np.meshgrid(x0 + np.arange(w) * cell, y0 + np.arange(h) * cell)
    mask = shapely.contains_xy(road_polygon, gx, gy)
    rim = shapely.get_coordinates(shapely.segmentize(road_polygon.boundary, cell))
    i, j = ((rim[:, 0] - x0) / cell).astype(int), ((rim[:, 1] - y0) / cell).astype(int)
    for di, dj in ((0, 0), (1, 0), (0, 1), (1, 1)):
        mask[j + dj, i + di] = True

    # Each cell's own height: the ground points within 1.5 cells, nearer ones
    # counting more. They lie at most two cells apart.
    base = float(points[:, 2].min())
    px, py = (points[:, 0] - x0) / cell, (points[:, 1] - y0) / cell
    total, weights = np.zeros(h * w), np.zeros(h * w)
    for di in range(-1, 3):
        for dj in range(-1, 3):
            i, j = np.floor(px).astype(int) + di, np.floor(py).astype(int) + dj
            part = np.clip(1.5 - np.abs(px - i), 0.0, None) * np.clip(1.5 - np.abs(py - j), 0.0, None)
            part[(i < 0) | (j < 0) | (i >= w) | (j >= h)] = 0.0
            at_cell = np.clip(j, 0, h - 1) * w + np.clip(i, 0, w - 1)
            total += np.bincount(at_cell, part * (points[:, 2] - base), h * w)
            weights += np.bincount(at_cell, part, h * w)
    mask &= weights.reshape(h, w) > 1e-9
    ground = np.where(mask, (total / np.maximum(weights, 1e-9)).reshape(h, w), 0.0)

    radius = max(1, round(reach * 0.6 / cell))
    on_road = np.zeros((h, w))
    on_road[mask] = 1.0

    def soft(a):
        for _pass in range(_LEVEL_PASSES):
            a = _box_average(a, radius)
        return a

    share = np.where(mask, soft(on_road), 1.0)

    def average(a):
        return np.where(mask, soft(a) / share, 0.0)

    even = average(ground)
    # Where the terrain is higher than the average: lifted by the largest
    # shortfall within the average's reach, itself averaged. Every value in
    # that average is at least the cell's own shortfall, so it's covered.
    lift = np.where(mask, np.maximum(0.0, ground - even), 0.0)
    even += average(np.where(mask, _box_max(lift, radius * _LEVEL_PASSES), 0.0))

    def at(xy):
        fx, fy = (xy[:, 0] - x0) / cell, (xy[:, 1] - y0) / cell
        i = np.clip(np.floor(fx).astype(int), 0, w - 2)
        j = np.clip(np.floor(fy).astype(int), 0, h - 2)
        u, v = np.clip(fx - i, 0.0, 1.0), np.clip(fy - j, 0.0, 1.0)
        total, weights = np.zeros(len(xy)), np.zeros(len(xy))
        for di, dj, part in (
            (0, 0, (1 - u) * (1 - v)), (1, 0, u * (1 - v)), (0, 1, (1 - u) * v), (1, 1, u * v)
        ):
            part = part * on_road[j + dj, i + di]
            total += part * even[j + dj, i + di]
            weights += part
        return np.where(weights > 1e-6, base + total / np.maximum(weights, 1e-6), np.nan)

    return at


def level_road_tops(
    top_verts: list, terrain_tris: list, height: float, radius: float, road_polygon=None,
    whole=False,
) -> list:
    """A smooth road top, close to level across the road. *top_verts* are
    terrain Z + *height*; each is raised to the even ground of the whole road
    (*road_polygon*, *radius* mm wide; _smooth_ground), plus *height*, so the
    road is never thinner than *height*. Ground beside the road (the
    hillside) doesn't count. Depends only on the point and the whole road, so
    neighbouring puzzle pieces' roads meet. *whole*: *top_verts* already are
    the whole road (finalize_roads), so its ground needn't be clipped again."""
    if not top_verts or radius <= 0 or road_polygon is None or road_polygon.is_empty:
        return top_verts
    known = [(x, y, z - height) for x, y, z in top_verts] if whole else None
    ground = _road_ground(terrain_tris, road_polygon, radius, known)
    if ground is None:
        return top_verts
    even = ground(np.asarray(top_verts, dtype=np.float64)[:, :2]) + height
    return [(x, y, max(z, e) if e == e else z)
            for (x, y, z), e in zip(top_verts, even.tolist())]


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


# Parts of a separate strip cut at the buildings that are too small (mm^2) or
# too thin (mm; or this share of the strip's width) to print are left out.
_LOOSE_BIT = 2.0
_THIN_BIT = 0.4
_THIN_BIT_SHARE = 0.75
# A hair more than the tolerance, so the slot's side never lies in a wall.
_BUILDING_CLEARANCE = 0.02


def building_keepout(footprints: list, tolerance: float):
    """What a separate strip's footprint must stay out of so that no building
    stands over its slot (the strip grown by *tolerance*), or None."""
    gap = max(0.025, float(tolerance)) + _BUILDING_CLEARANCE
    return g2d.union([p.buffer(gap, join_style="mitre") for p in footprints])


def strip_beside_buildings(strip, keepout, width: float):
    """*strip* (a separate road or line, *width* mm wide) without what lies
    in *keepout*, and without the bits too thin or small to print the cut
    leaves. Returns (polygon or None, whether it lost over a quarter)."""
    if strip is None or strip.is_empty or keepout is None or keepout.is_empty:
        return strip, False
    cut = strip.difference(keepout)
    if strip.area - cut.area < 1e-6:
        return strip, False
    thin = min(_THIN_BIT, _THIN_BIT_SHARE * width) / 2.0
    wide = (
        cut.buffer(-thin, join_style="mitre").buffer(thin, join_style="mitre")
        .intersection(cut)
        # No hairlines along shared edges.
        .buffer(-0.004, join_style="mitre").buffer(0.004, join_style="mitre")
    )
    # A bit that was small from the start and lost nothing stays.
    small = [p for p in g2d.iter_polygons(strip) if p.area < _LOOSE_BIT]
    kept = [
        p
        for p in g2d.iter_polygons(wide)
        if p.area >= _LOOSE_BIT
        or any(p.area > 0.95 * s.area and s.buffer(0.01).contains(p) for s in small)
    ]
    result = g2d.validate(g2d.union(kept)) if kept else None
    if result is not None and result.is_empty:
        result = None
    return result, (result.area if result is not None else 0.0) < 0.75 * strip.area


def compute_full_depth_bottom_z(
    terrain_tris: list,
    road_polygon,
    el_sHeight: float,
) -> float | None:
    """Compute the flat printable-base Z for full-depth roads (SINGLECOLORMODE*), the road equivalent of how single-color-mode elements
    get their own recess depth (see single_color_mode_mesh_remesh: bottom_z =
    min(v.z) of the element's OWN geometry, not the map floor).

    A road's top surface follows terrain_z(x, y) + el_sHeight across its
    footprint. Placing the flat bottom at the LOWEST point that surface
    reaches, minus el_sHeight, guarantees the slab is at least el_sHeight
    thick everywhere along the road while sinking into the terrain/elements
    below only as deep as this specific road actually needs -- not all the
    way down to the map's own base the way a full elevation column would.

    Returns None if the polygon/tris yield no geometry under the footprint
    (caller should treat this the same as "no road here").
    """
    # A negative height is a depth below the ground (flush_road_height).
    top_verts, _top_tris = g2d.clip_triangles_to_polygon(
        terrain_tris, road_polygon, 0.0
    )
    if not top_verts:
        return None
    return min(z for _x, _y, z in top_verts) + min(0.0, el_sHeight)


# mm of map that always stay under a road level with the ground.
_FLUSH_FLOOR = 0.2


def flush_road_height(terrain_tris, road_polygon, el_sHeight, map_bottom, cut_depth=0.0):
    """The height of roads that are level with the ground (Flush with
    Terrain): minus their depth, as deep as they would be high. None where the
    map is too thin for 0.2 mm of road."""
    ground, tris = g2d.clip_triangles_to_polygon(terrain_tris, road_polygon, 0.0)
    if not tris:
        return None
    _ground, bottoms, _wet = _ground_down_to_water(ground, tris, terrain_tris)
    depth = min(max(0.2, el_sHeight), min(bottoms) - map_bottom - _FLUSH_FLOOR - cut_depth)
    return -depth if depth >= 0.2 - 1e-6 else None


def _flush_slab(terrain_tris, road_polygon, depth):
    """(top vertices, triangles, bottom Z per vertex) of a road level with
    the ground: the terrain itself, *depth* thick."""
    ground, tris = g2d.clip_triangles_to_polygon(terrain_tris, road_polygon, 0.0)
    if not tris:
        return [], [], []
    ground, bottoms, _wet = _ground_down_to_water(ground, tris, terrain_tris)
    return ground, tris, [z - depth for z in bottoms]


def flush_road_cutter(terrain_tris, road_polygon, depth, outline, top_z):
    """(verts, faces) of what is cut out of the map for such a road: its slab
    up to *top_z*, a hair past the map's *outline* where the road runs off it."""
    from shapely.geometry import Point

    ground, tris, bottoms = _flush_slab(terrain_tris, road_polygon, depth)
    if not tris:
        return None, None
    top = [(x, y, top_z) for x, y, _z in ground]
    if outline is not None and not outline.is_empty:
        edge = outline.boundary
        beyond = outline.buffer(0.02, join_style="mitre").boundary
        for i, (x, y, z) in enumerate(top):
            point = Point(x, y)
            if edge.distance(point) < 2e-3:
                out = beyond.interpolate(beyond.project(point))
                top[i] = (out.x, out.y, z)
    return _build_variable_extruded_mesh(top, tris, bottoms)


def finalize_roads(
    roads: bpy.types.Object,
    terrain_tris: list,
    road_polygon,
    el_sHeight: float,
    full_depth: bool,
    map_polygon=None,
    cut_depth: float = 0.05,
    level_radius: float = 0.0,
    under_trail=None,
    bottom_z=None,
) -> None:
    """Rebuild the road mesh's top surface from the terrain's own triangulated
    grid, clipped to the road footprint, so it shares the exact same
    resolution/pattern as the terrain and painted elements instead of an
    independent (uglier) earcut triangulation, and has no stray/spiked verts
    from ray-cast misses.

    ``terrain_tris`` must have been captured from the terrain BEFORE any
    boolean cut removed geometry under the road footprint (see
    _triangulated_terrain_faces, cached early in _rg_build_terrain_elements).
    Call this AFTER the road mesh has been used as a (coarse, cheap) boolean
    cutter against terrain/elements -- this rebuild is independent of that
    coarse mesh's own vertices, so it doesn't matter that they no longer
    exist by the time this runs.

    full_depth=True (SINGLECOLORMODE*): bottom cap is flat, matching
    the same flush-bottom-into-a-recess pattern single-color-mode elements
    use -- see compute_full_depth_bottom_z. It's computed from the road's OWN
    footprint here (not passed in), so it always matches whatever recess the
    caller cut for it.
    full_depth=False (PAINT, MULTI_EXTRUDER): the bottom cap is the terrain
    surface and the top sits el_sHeight above it -- level across the road
    when *level_radius* (the road's width, road_level_radius) is given, see
    level_road_tops. Over sunk water (BridgedTerrain) it stands in the water.
    *under_trail*: the part of the road left out of *road_polygon* because a
    trail lies on the map there: over sunk water it is filled up to the
    ground's old height, so the trail has something to lie on.
    *bottom_z*: the flat bottom of a full-depth strip that shares one with
    others.
    A negative *el_sHeight* (flush_road_height): the top is the ground itself,
    and the road goes that deep into it.
    """
    depth = max(0.0, -el_sHeight)
    el_sHeight = max(0.0, el_sHeight)
    _t0 = 0
    _t1 = 0
    _t2 = 0
    _t3 = 0
    _t4 = 0
    if roads.data.get("tp3d_roads_finalized"):
        return
    if not terrain_tris or road_polygon is None or road_polygon.is_empty:
        return

    # --- CLIP ROAD FOOTPRINT TO MAP BOUNDARY & HOLES ---
    if map_polygon is not None and not map_polygon.is_empty:
        road_polygon = road_polygon.intersection(map_polygon)
        if road_polygon.is_empty:
            print(
                "[TP3D roads] finalize_roads: road footprint sits entirely outside map boundary"
            )
            return

    dbg = bpy.app.debug_events

    if dbg:
        _t0 = time.time()
    top_verts, top_tris = g2d.clip_triangles_to_polygon(
        terrain_tris, road_polygon, el_sHeight
    )
    if not top_verts or not top_tris:
        print("[TP3D roads] finalize_roads: terrain-grid clip produced no geometry")
        return

    if full_depth:
        if bottom_z is None:
            bottom_z = min(z for _x, _y, z in top_verts) - el_sHeight - depth - cut_depth
        bottom_zs = [bottom_z] * len(top_verts)
    elif depth:
        top_verts, top_tris, bottom_zs = _flush_slab(terrain_tris, road_polygon, depth)
    else:
        # top = terrain_z + el_sHeight; bottom = terrain_z (slab sits on surface, not inside it)
        ground, bottom_zs, _wet = _ground_down_to_water(
            [(x, y, z - el_sHeight) for x, y, z in top_verts], top_tris, terrain_tris
        )
        top_verts = [(x, y, z + el_sHeight) for x, y, z in ground]
        # Level across the road (level_road_tops); the bottom stays on
        # the terrain.
        top_verts = level_road_tops(
            top_verts, terrain_tris, el_sHeight, level_radius, road_polygon, whole=True
        )

    if dbg:
        _t1 = time.time()
    all_verts, faces = _build_variable_extruded_mesh(top_verts, top_tris, bottom_zs)
    if under_trail is not None and not under_trail.is_empty and not full_depth:
        if map_polygon is not None and not map_polygon.is_empty:
            under_trail = under_trail.intersection(map_polygon)
        verts, more = bridge_geometry(terrain_tris, under_trail)
        if verts:
            base = len(all_verts)
            all_verts = list(all_verts) + verts
            faces = list(faces) + [tuple(i + base for i in f) for f in more]

    if dbg:
        _t2 = time.time()
    # vectorized transform from world space to local space (4x4 matrix)
    mw_inv = roads.matrix_world.inverted()
    verts_arr = np.array(all_verts, dtype=np.float64)  # (N, 3)
    mw_inv_np = np.array(mw_inv)  # (4, 4)
    homo = np.hstack([verts_arr, np.ones((verts_arr.shape[0], 1))])  # (N, 4)
    local_verts = (homo @ mw_inv_np.T)[:, :3]

    mesh = bpy.data.meshes.new("road_mesh")
    mesh.from_pydata(local_verts.tolist(), [], faces)
    mesh.update(calc_edges=True)
    mesh.validate(verbose=False)

    old_mesh: bpy.types.Mesh = roads.data
    for mat in old_mesh.materials:
        mesh.materials.append(mat)  # from_pydata() starts with no material slots
    roads.data = mesh
    bpy.data.meshes.remove(old_mesh)
    roads.data["tp3d_roads_finalized"] = 1  # type: ignore[index]

    if dbg:
        _t3 = time.time()
    from ..mesh_ops import recalculateNormals

    recalculateNormals(roads)

    if dbg:
        _t4 = time.time()
        print(
            f"[TP3D roads] clip={_t1 - _t0:.2f}s extrude={_t2 - _t1:.2f}s mesh_build={_t3 - _t2:.2f}s normals={_t4 - _t3:.2f}s"
        )


_PINCH_EPS = 1e-3  # mm -- far below anything a printer can resolve


def _separate_pinched_parts(polygon):
    """Pull apart road areas that only touch at a single point.

    Clipping the road union to a puzzle piece (or the union itself) can leave
    two road areas meeting at exactly one corner. clip_triangles_to_polygon
    dedupes vertices, so both areas then share that corner's top and bottom
    vertex, and after extrusion the vertical wall edge there belongs to four
    faces -- a non-manifold edge that slicers flag.

    Shrinking every outline inward by one micrometre (mitred, so corners stay
    sharp) pulls such corners apart, well beyond the 1e-5 vertex dedupe in
    clip_triangles_to_polygon. Growing back afterwards is deliberately skipped:
    a mitred grow restores the exact corner and re-creates the pinch. One
    micrometre per side is far below anything a printer can resolve.
    """
    if polygon is None or polygon.is_empty:
        return polygon
    try:
        shrunk = polygon.buffer(-_PINCH_EPS, join_style="mitre", mitre_limit=10.0)
    except Exception:
        return polygon
    # Never let the safety net remove real geometry (e.g. a degenerate input).
    if shrunk.is_empty or shrunk.area < polygon.area * 0.9:
        return polygon
    return shrunk


def roads_geometry_for_polygon(
    road_polygon,
    terrain_tris: list,
    el_sHeight: float,
    level_radius: float = 0.0,
    whole_road=None,
) -> tuple[list | None, list | None]:
    """Return (verts, faces) for the road footprint clipped to *road_polygon*.

    Mirrors finalize_roads but for an arbitrary polygon (e.g. one puzzle piece).
    *whole_road*: the unclipped road footprint, so a piece's road top is
    leveled against the whole road like its neighbour's (default
    *road_polygon*). Returns (None, None) if the polygon yields no geometry.
    """
    if whole_road is None:
        whole_road = road_polygon
    road_polygon = _separate_pinched_parts(road_polygon)
    if road_polygon is None or road_polygon.is_empty:
        return None, None
    if el_sHeight < 0:  # level with the ground, see flush_road_height
        top_verts, top_tris, bottom_zs = _flush_slab(terrain_tris, road_polygon, -el_sHeight)
        if not top_tris:
            return None, None
        return _build_variable_extruded_mesh(top_verts, top_tris, bottom_zs)
    top_verts, top_tris = g2d.clip_triangles_to_polygon(
        terrain_tris, road_polygon, el_sHeight
    )
    if not top_verts or not top_tris:
        return None, None
    ground, bottom_zs, _wet = _ground_down_to_water(
        [(x, y, z - el_sHeight) for x, y, z in top_verts], top_tris, terrain_tris
    )
    top_verts = [(x, y, z + el_sHeight) for x, y, z in ground]
    top_verts = level_road_tops(top_verts, terrain_tris, el_sHeight, level_radius, whole_road)
    all_verts, faces = _build_variable_extruded_mesh(top_verts, top_tris, bottom_zs)
    return all_verts, faces


@dataclass
class RoadFootprint:
    """All roads of a map seen from above."""

    verts: list  # 2D points and triangles
    tris: list
    polygon: object
    half_width: float
    widened: bool  # some were too thin


def road_footprint(gen: GenerationContext, scaleHor=1.0, prefetched_tiles=None, mapped=True):
    """The roads' RoadFootprint, those drawn by hand included, clipped to the
    map. *mapped* False: only the drawn ones. Raises GenerationError."""
    from ... import progress as _progress
    from ..geometry2d import debug_dump_polylines, map_footprint_polygon
    from .fetch_solo import fetch_tier_polylines

    _ov = _progress.ProgressOverlay.get()

    # --- Configuration ---------------------------------------------------
    try:
        config = RoadConfig.from_scene(bpy.context.scene.tp3d)
    except Exception as e:
        raise GenerationError(_rpt("Failed to load road configuration: {error}").format(error=e))

    # --- Fetch road polylines from OSM -----------------------------------
    by_hand = drawn.road_lines()
    try:
        tier_polylines = {} if not mapped else fetch_tier_polylines(
            gen.runtime.tbMinLat,
            gen.runtime.tbMinLon,
            gen.runtime.tbMaxLat,
            gen.runtime.tbMaxLon,
            TIER_TAGS,
            config.tier_active,
            config.exclude_alleys,
            ALLEY_SERVICE_TYPES,
            progress_overlay=_ov,
            prefetched_tiles=prefetched_tiles,
        )
    except Exception as e:
        raise GenerationError(_rpt("Failed to fetch road polylines from OSM: {error}").format(error=e))

    if tier_polylines is None and by_hand:
        _progress.WarningsOverlay.add_warning(
            _rpt("Failed to fetch any elements from the API."), "warn"
        )
        tier_polylines = {}
    if by_hand:
        tier_polylines["highways"] = [*tier_polylines.get("highways", ()), *by_hand]
    if tier_polylines is None:
        raise GenerationError(_rpt("No road polylines fetched (tier_polylines is None)."))

    # --- DEBUG: Stage 1 - raw polylines ----------------------------------
    if bpy.app.debug:
        all_polylines = []
        for tier_name, polylines in tier_polylines.items():
            if polylines:
                all_polylines.extend(polylines)
        if all_polylines:
            debug_dump_polylines(
                "roads_stage1_raw_polylines",
                all_polylines,
                collection_name="TP3D_Debug_Roads",
                z=0.0,
                color=(0.0, 1.0, 0.0, 1.0),  # Green
            )
            print(
                f"[DEBUG] Stage 1: Dumped {len(all_polylines)} raw polylines at z=0.0"
            )

    if _ov.active:
        _ov.set_fetch_progress("roads", 0.30)
        _ov.update(message="Roads: buffering each tier…")

    # --- Width computation ------------------------------------------------
    half_width, width_was_adjusted = _compute_half_width(
        scaleHor, config.street_width_multiplier, config.enforce_min_width
    )

    # --- Clip to map footprint -------------------------------------------
    try:
        map_fp = map_footprint_polygon(gen.runtime.mapObject)
        if map_fp is None or map_fp.is_empty:
            raise GenerationError(_rpt("Failed to obtain valid map footprint polygon."))
    except Exception as e:
        raise GenerationError(_rpt("Map footprint computation failed: {error}").format(error=e))

    # --- Buffer tiers into polygons --------------------------------------
    try:
        verts_2d, tris, road_union = _buffer_tiers_to_polygons(
            tier_polylines, half_width, map_fp
        )
    except Exception as e:
        raise GenerationError(_rpt("Failed to buffer road polylines into polygons: {error}").format(error=e))

    return RoadFootprint(verts_2d, tris, road_union, half_width, width_was_adjusted)


def create_roads(
    gen: GenerationContext, default_height=10.0, scaleHor=1.0, terrain_tris=None,
    prefetched_tiles=None, footprint=None, mapped=True,
):
    """
    Generate road geometry from OSM polylines and return the final mesh plus the road union polygon.

    Args:
        gen: Generation context (must contain mapObject, tile bounds, etc.)
        default_height: Fallback height for extrusion if terrain data is missing.
        scaleHor: Horizontal scaling factor.
        terrain_tris: Optional pre-triangulated terrain surface (see
            ``_triangulated_terrain_faces``), used to set the cutter's bottom Z exactly at
            the terrain surface's lowest point instead of the model's own bounding box.
        footprint: What road_footprint() returned, if it was needed before.
        mapped: False for only the roads drawn by hand.

    Returns:
        tuple: (roads_mesh_object, road_union_polygon) on success, or None
        when no road lies inside the map footprint.

    Raises:
        GenerationError: On any critical failure (missing data, fetch error, mesh creation failure).
    """
    import time

    from mathutils import Vector

    from ... import progress as _progress

    # --- Input validation ------------------------------------------------
    if gen is None:
        raise GenerationError(_rpt("Generation context is None."))
    if gen.runtime.mapObject is None:
        raise GenerationError(_rpt("No map object assigned; cannot create roads."))
    # Check that tile bounds are present and reasonable
    required_bounds = ["tbMinLat", "tbMinLon", "tbMaxLat", "tbMaxLon"]
    for attr in required_bounds:
        if not hasattr(gen.runtime, attr) or getattr(gen.runtime, attr) is None:
            raise GenerationError(_rpt("Missing tile bound: '{attr}'").format(attr=attr))

    _t_setup = time.time()
    _ov = _progress.ProgressOverlay.get()
    if _ov.active:
        _ov.set_fetch_progress("roads", 0.0)

    if footprint is None:
        footprint = road_footprint(gen, scaleHor, prefetched_tiles, mapped)
    verts_2d, tris, road_union = footprint.verts, footprint.tris, footprint.polygon

    # --- Z bounds from terrain --------------------------------------------
    # A full_depth cutter only needs to reach exactly as deep as the road
    # piece it will later stand in for (see finalize_roads, which sits
    # 0.6mm below the terrain surface's lowest point) -- not all the way
    # down to the model's own base. This cutter is never booleaned against
    # that final piece itself, so matching its depth exactly is safe.
    try:
        mc = [gen.runtime.mapObject.matrix_world @ Vector(c) for c in gen.runtime.mapObject.bound_box]
        if terrain_tris:
            bottom_z = terrain_surface_min_z(terrain_tris) - 0.6
        else:
            bottom_z = min(v.z for v in mc) - 1.0
        top_z = max(v.z for v in mc) + default_height
    except Exception as e:
        # Fallback to default heights if bounding box fails
        print(_("Warning: Could not compute bounding box Z, using fallback: {error}").format(error=e))
        bottom_z = -10.0
        top_z = default_height

    if not verts_2d or not tris:
        # No road inside the map footprint (e.g. a remote area) -- not an
        # error; the caller skips roads with a warning, same as no OSM data.
        print("INFO: No road data returned after buffering (empty vertices or triangles).")
        return None

    # --- Build extruded mesh ---------------------------------------------
    try:
        _map_loc = gen.runtime.mapObject.matrix_world.translation
        roads = _build_extruded_mesh(
            verts_2d, tris, bottom_z, top_z,
            origin=(float(_map_loc.x), float(_map_loc.y)),
        )
        if roads is None:
            raise GenerationError(_rpt(" _build_extruded_mesh returned None."))
    except Exception as e:
        raise GenerationError(_rpt("Failed to build extruded road mesh: {error}").format(error=e))

    # This is a coarse cutter mesh only -- finalize_roads() will rebuild the top
    # surface from the terrain's own grid, clipped to road_union, later.

    # --- DEBUG: Stage 3 - Extruded mesh copy -----------------------------
    if bpy.app.debug:
        try:
            debug_roads = roads.copy()
            debug_roads.data = roads.data.copy()
            debug_roads.name = "roads_stage3_extruded"
            debug_roads.location.z = -30.0
            bpy.context.collection.objects.link(debug_roads)
            print("[DEBUG] Stage 3: Created extruded mesh copy at z=-30.0")
        except Exception as e:
            print(f"[DEBUG] Failed to create debug copy: {e}")

    if _ov.active:
        _ov.set_fetch_progress("roads", 0.90)

    # --- DEBUG: Stage 5 - Final mesh copy (if any later modifications) --
    # This is just a placeholder; finalization will be done elsewhere.
    # We can still create a copy of the current state.
    if bpy.app.debug:
        try:
            debug_roads_final = roads.copy()
            debug_roads_final.data = roads.data.copy()
            debug_roads_final.name = "roads_stage5_final"
            debug_roads_final.location.z = -60.0
            bpy.context.collection.objects.link(debug_roads_final)
            print("[DEBUG] Stage 5: Created final mesh copy at z=-60.0")
        except Exception as e:
            print(f"[DEBUG] Failed to create final debug copy: {e}")

    # --- Finalise (select the road object) --------------------------------
    try:
        bpy.ops.object.select_all(action="DESELECT")
        roads.select_set(True)
        bpy.context.view_layer.objects.active = roads
    except Exception as e:
        # Non-critical, but log it
        print(f"Warning: Could not select/finalise road object: {e}")

    if _ov.active:
        _ov.set_fetch_progress("roads", 1.0)

    if footprint.widened:
        _progress.WarningsOverlay.add_warning(
            _rpt("Some roads were too thin and made thicker"), "warn"
        )

    print(
        f"[TP3D roads] final mesh ({len(roads.data.vertices)} verts) took "
        f"{time.time() - _t_setup:.1f}s total"
    )
    # The road's width: how far level_road_tops reaches across it.
    roads[_LEVEL_RADIUS_PROP] = 2.0 * footprint.half_width
    gen.runtime.roadObj = roads
    gen.runtime.roadUnion = road_union
    return roads, road_union
