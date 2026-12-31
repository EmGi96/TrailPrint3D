"""Small helpers for planning pieces in 2D (part_width.py, weighted_areas.py,
ski_shapes.py). Every function takes and returns Shapely polygons; nothing is
an empty polygon, never None."""

from shapely.geometry import Polygon

from . import geometry2d as _g2d

EMPTY = Polygon()
_ROUND = 6  # segments per quarter of a rounded corner


def parts(geom):
    """The separate polygons of *geom*, each with its holes."""
    return [] if geom is None or geom.is_empty else list(_g2d.iter_polygons(geom))


def areas_only(geom):
    """*geom* without the points and lines a cut can leave."""
    if geom is None or geom.is_empty:
        return EMPTY
    if geom.geom_type not in ("Polygon", "MultiPolygon"):
        geom = _g2d.union(parts(geom))
    geom = _g2d.validate(geom) if geom is not None else None
    return EMPTY if geom is None else geom


def union(geoms):
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    if not geoms:
        return EMPTY
    return geoms[0] if len(geoms) == 1 else areas_only(_g2d.union(geoms))


def minus(geom, other):
    if geom.is_empty or other is None or other.is_empty:
        return geom
    return areas_only(geom.difference(other))


def common(geom, other):
    if geom.is_empty or other.is_empty:
        return EMPTY
    return areas_only(geom.intersection(other))


def grown(geom, by):
    """*geom* grown (or shrunk) by *by* mm, with round corners."""
    return geom if geom.is_empty else areas_only(geom.buffer(by, quad_segs=_ROUND))


def mitred(geom, by):
    """The same with sharp corners."""
    return geom if geom.is_empty else areas_only(geom.buffer(by, join_style="mitre"))


def opened(geom, by):
    """*geom* without what is thinner than 2 * *by*."""
    return mitred(mitred(geom, -by), by)


def meshable(geom):
    """*geom* 0.002 mm smaller, with nothing touching at a single point: where
    it does, the mesh made from it would have edges with four faces, and
    coloring_main() drops triangles there."""
    return simple(mitred(mitred(geom, -0.01), 0.008), 0.001)


def simple(geom, by):
    return geom if geom.is_empty else areas_only(geom.simplify(by))


def outer_area(polygon):
    """The area inside its outline, holes included."""
    return Polygon(polygon.exterior).area


def without_small(geom, least):
    """*geom* without its separate parts under *least* mm2, holes counted in."""
    kept = [p for p in parts(geom) if outer_area(p) >= least]
    return geom if len(kept) == len(parts(geom)) else union(kept)
