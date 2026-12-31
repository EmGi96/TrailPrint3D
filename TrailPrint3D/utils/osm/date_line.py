"""Overpass requests for maps at the 180 degree meridian (Fiji, Chukotka).

A map across it has an unbroken bbox running past 180 (or below -180), but
Overpass only knows -180..180: request_elements() asks once per side and moves
every node next to the map, so everything after the fetch can treat longitude
as continuous. Maps away from the line are requested unchanged.

No bpy: runs on the Overpass worker threads.
"""

from ..geo import near_lon

# Ways are split at the line: they end at 180 on one side and start at -180 on
# the other. This close to it (degrees) both get the very same longitude, so
# the rings still join.
_LINE_TOLERANCE = 2e-7


def near_date_line(bbox):
    """Whether data for *bbox* (south, west, north, east) can lie on the
    other side of the 180 degree meridian."""
    _south, west, _north, east = bbox
    return east > 175.0 or west < -175.0


def wrapped_parts(bbox):
    """*bbox* within -180..180: itself, or its parts west and east of the line."""
    south, west, north, east = bbox
    if west >= -180.0 and east <= 180.0:
        return [bbox]
    if east - west >= 360.0:
        return [(south, -180.0, north, 180.0)]
    turn = 360.0 * ((west + 180.0) // 360.0)
    west, east = west - turn, east - turn
    if east <= 180.0:
        return [(south, west, north, east)]
    return [(south, west, north, 180.0), (south, -180.0, north, east - 360.0)]


def _join(parts, bbox):
    """One Overpass answer from the *parts* of *bbox*, nodes moved next to it."""
    centre = (bbox[1] + bbox[3]) / 2.0
    line = 180.0 if centre >= 0 else -180.0
    elements = {}
    for part in parts:
        for element in part.get("elements", []):
            key = (element.get("type"), element.get("id"))
            # Both sides can hold the same way, on one of them only as a
            # relation's member, which comes without its tags.
            if key in elements and not element.get("tags"):
                continue
            elements[key] = element
    for element in elements.values():
        if element.get("type") != "node" or element.get("lon") is None:
            continue
        lon = near_lon(element["lon"], centre)
        element["lon"] = line if abs(lon - line) <= _LINE_TOLERANCE else lon
    return {**parts[0], "elements": list(elements.values())}


def request_elements(bbox, request):
    """The Overpass answer for *bbox*. *request*(south, west, north, east)
    makes one request and returns its data, or None if it failed -- then this
    returns None too: half a map would be cached as the whole one."""
    south, west, north, east = bbox
    bbox = (max(-90.0, south), west, min(90.0, north), east)
    if not near_date_line(bbox):
        return request(*bbox)
    parts = []
    for part in wrapped_parts(bbox):
        data = request(*part)
        if data is None:
            return None
        parts.append(data)
    return _join(parts, bbox)
