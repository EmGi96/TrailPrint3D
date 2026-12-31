"""Tells the user when no part of the trail is on the map."""

import math

from bpy.app.translations import pgettext_rpt as _rpt  # type: ignore
from shapely.affinity import rotate as _rotate
from shapely.affinity import translate as _translate
from shapely.geometry import LineString, box
from shapely.prepared import prep


def trail_on_map(lines, outline, half_width):
    """Whether any of *lines* (lists of (x, y, ...) points), as wide as the
    trail is printed, reaches *outline*. Both in Blender world space."""
    area = prep(outline.buffer(half_width))
    return any(
        area.intersects(LineString([p[:2] for p in line])) for line in lines if len(line) >= 2
    )


def file_lines(paths):
    """The trails of GPX/IGC files *paths*, placed like generateJustTrail does."""
    from .geo import (  # deferred to avoid circular import at load time
        convert_to_blender_coordinates_batch,
        projection_origin_lon,
        segments_near_lon,
        unbroken_segments,
    )
    from .io_gpx import read_gpx_file  # deferred to avoid circular import at load time

    lines = []
    for path in paths:
        try:
            segments = read_gpx_file(path) or []
        except Exception as e:  # noqa: BLE001 - parsing raises many types; building the trail reports it
            print(f"Could not read {path} to see if its trail is on the map: {e}")
            continue
        origin_lon = projection_origin_lon()
        segments = unbroken_segments(segments) if origin_lon is None else segments_near_lon(segments, origin_lon)
        lines += [convert_to_blender_coordinates_batch(segment) for segment in segments if segment]
    return lines


def map_outline_world(map_obj):
    """The outline of *map_obj* (its bounding box without one) in world space."""
    from .outline import map_outline_local

    outline = map_outline_local(map_obj)
    if outline is None or outline.is_empty:
        xs = [c[0] for c in map_obj.bound_box]
        ys = [c[1] for c in map_obj.bound_box]
        outline = box(min(xs), min(ys), max(xs), max(ys))
    outline = _rotate(outline, map_obj.rotation_euler.z, origin=(0, 0), use_radians=True)
    return _translate(outline, xoff=map_obj.location.x, yoff=map_obj.location.y)


def warn_trail_outside(lines, outline, width):
    """Add the message if there is a trail and none of it is on the map."""
    from .. import progress as _progress  # deferred to avoid circular import at load time

    # A broken GPS fix past a pole has no place on the plane.
    lines = [[p for p in line if math.isfinite(p[0]) and math.isfinite(p[1])] for line in lines]
    lines = [line for line in lines if len(line) >= 2]
    if lines and not trail_on_map(lines, outline, width / 2):
        _progress.WarningsOverlay.add_warning(_rpt("The trail lies outside the map."), "warn")
