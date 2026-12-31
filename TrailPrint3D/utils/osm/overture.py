"""Overture map data for Premium members, in place of the Overpass servers.

EmGi's own server has it, the one the web app uses too. The addon asks the
Premium login server for it (server/ in this repo, POST /overture/...), which
wants a valid Patreon login (patreon_login.py) with every request: what is
checked here only decides what is shown and asked for.

fetch() answers like an Overpass request that is already split by kind, so
everything after it (fetch_group.py) is the same for both sources. The server's
formats are described in TrailPrint3D_WebApp: scripts/overture/browser-blocks.mjs
(map), worker/overture-trees.mjs, overture-ocean.mjs and overture-ski.mjs.

No bpy: runs on the fetch worker threads. Only options() reads the scene.
"""

import itertools
import json
import math
import struct
import zlib

import requests

from ... import constants as const
from ... import patreon_login
from ..geo import near_lon
from . import extras as _extras
from . import trees as _trees
from .date_line import _LINE_TOLERANCE, near_date_line, wrapped_parts
from .fetch_utils import requested_highway_tags

SERVER = patreon_login.SITE + "/overture/"
# Seconds: to connect, and without a byte before a download is given up on.
_TIMEOUT_S = (10, 20)

# The addon's kinds -> the map packs' own. The other kinds have a small request
# of their own (_SMALL_KINDS) or none: squares and custom elements always come
# from Overpass.
_MAP_KINDS = {
    "WATER": "water", "FOREST": "forest", "SCREE": "scree", "CITY": "city",
    "GREENSPACE": "greenspace", "FARMLAND": "farmland", "GLACIER": "glacier",
    "BUILDINGS": "buildings", "STREETS": "roads", "RAILWAY": "RAILWAY",
    "RUNWAY": "RUNWAY", "CITYWALL": "CITYWALL", "SPORTS": "SPORTS",
    "BEACH": "BEACH", "GOLF": "GOLF",
}
_KIND_OF = {theirs: ours for ours, theirs in _MAP_KINDS.items()}
_COAST = "COASTLINE"

# Requests one tile may be split into (each counts towards the daily limits),
# and what they may bring together.
_MAX_PARTS = 8
_MAX_BYTES = 64 * 1024 * 1024
_MAX_BLOCK = 8 * 1024 * 1024

# Ids of ski runs and coastlines, apart from the map packs' 48-bit ones.
_SKI_ID = 1 << 50
_COAST_ID = 1 << 51

# From this size a water area that is partly ocean is a sea, km².
_SEA_KM2 = 1000.0


class OvertureError(Exception):
    """No Overture data; the message is a sentence part and translation key.
    *status*: the server's HTTP status, 0 without one."""

    def __init__(self, reason, status=0):
        super().__init__(reason)
        self.status = status


REASON_LOGIN = "it needs a new Patreon login. Log in below Element Source in the sidebar"
REASON_BLOCKED = "your Premium login can't use it. Please contact us"
REASON_OUTSIDE = "our Overture server does not cover this place yet"
REASON_TOO_BIG = "this map is too big for Overture data"
REASON_LIMIT = "today's or this minute's limit for Overture data is reached"
REASON_SERVER = "the Overture server is not available right now"
REASON_TIMEOUT = "the Overture server did not answer in time"
REASON_BROKEN = "the Overture data could not be read"
_REASONS = {400: REASON_OUTSIDE, 401: REASON_LOGIN, 403: REASON_BLOCKED, 413: REASON_TOO_BIG, 429: REASON_LIMIT}

# Whether the latest fetch with Overture had to use OpenStreetMap instead, for
# the map's notes (metadata.stamp_generation_notes).
fell_back = False


# --------------------------------------------------------------------------
# Settings (main thread)
# --------------------------------------------------------------------------


def available():
    """Whether this build offers Overture: Premium only."""
    from ... import temp

    return bool(temp.PREMIUMVERSION)


def is_on(tp3d):
    return available() and tp3d.elementSource == "OSM" and bool(tp3d.useOverture)


def page_source(tp3d):
    """The element source as the generator pages know it."""
    return "OVERTURE" if is_on(tp3d) else tp3d.elementSource


def options(tp3d, map_km, obj_size=0.0):
    """The Overture fields of an OsmFetchSettings. *obj_size*: the map's size in
    mm if it is printed as one piece, 0 to get the full detail."""
    if not is_on(tp3d):
        return {}
    # Reads the login file here once: afterwards it is only read from memory.
    patreon_login.token()
    return {
        "overture": True,
        "overture_level": _detail_level(map_km, obj_size),
        "overture_ocean": bool(
            tp3d.show_water and tp3d.el_oActive == 1 and map_km <= const.COASTLINE_MAXSIZE
        ),
    }


# The server's reduced packs, made for a 100 mm map of 1.4 times this many km:
# without what is too small to print. A bigger number is a coarser pack.
_LEVELS = (75, 30, 10)


def _detail_level(map_km, obj_size):
    if not map_km or not obj_size:
        return 0
    # 1.5: the fetched area is up to 1.4 times wider than a turned map.
    scale = 1.5 * obj_size / map_km
    return next((km for km in _LEVELS if scale <= 100.0 / (km * 1.4)), 0)


def _detail_params(level):
    """What the server picks its packs by (scripts/overture/detail.mjs there)."""
    if not level:
        # Full detail, but only the bigger roads' own pack where it is enough.
        return {"scale": 1, "tolerance": 1e-9, "minArea": 1e-12, "buildingArea": 0}
    scale = 100.0 / (level * 1.4)
    spacing = 100.0 / 512.0
    return {
        "scale": scale,
        "tolerance": spacing / 4.0 / scale * 1.0001,
        "minArea": (spacing / scale) ** 2 / 2.0 * 1.0001,
        "buildingArea": (0.15 / scale) ** 2 * 1.0001,
    }


# --------------------------------------------------------------------------
# What comes from here
# --------------------------------------------------------------------------


def provides(kind, bbox, settings):
    if kind == "WATER" and settings.overture_ocean and near_date_line(bbox):
        return False  # _without_seas can't tell the seas there
    if kind in _MAP_KINDS or kind == _trees.KIND or kind.startswith("SKI"):
        return True
    # The sea's outline is cut at the edge of what was asked for. Maps of
    # several tiles need it unbroken, so theirs comes from Overpass.
    south, west, north, east = bbox
    return kind == _COAST and north - south < 1.999 and east - west < 1.999


def cache_fields(kind, bbox, settings):
    """What the cache key of *kind* needs on top of Overpass's, {} for a kind
    that comes from Overpass."""
    if not settings.overture or not provides(kind, bbox, settings):
        return {}
    fields = {"source": "overture1"}
    if kind in _MAP_KINDS:
        fields["level"] = settings.overture_level
    if kind == "WATER":
        fields["ocean"] = settings.overture_ocean
    return fields


# --------------------------------------------------------------------------
# Requests
# --------------------------------------------------------------------------


def _post(what, body, ticket=None, progress=None):
    """One request's (bytes, headers). Raises OvertureError."""
    token = patreon_login.overture_token()
    if not token:
        raise OvertureError(REASON_LOGIN, 401)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "TrailPrint3D",
    }
    if ticket:
        headers["X-Map-Ticket"] = ticket
    try:
        # No redirects: the login pass goes to our server only.
        with requests.post(
            SERVER + what, data=body, headers=headers, timeout=_TIMEOUT_S, stream=True, allow_redirects=False
        ) as response:
            if response.status_code != 200:
                raise OvertureError(_REASONS.get(response.status_code, REASON_SERVER), response.status_code)
            chunks, size = [], 0
            for chunk in response.iter_content(chunk_size=262144):
                chunks.append(chunk)
                size += len(chunk)
                if size > _MAX_BYTES:
                    raise OvertureError(REASON_TOO_BIG, 413)
                if progress:
                    progress(size)
            return b"".join(chunks), response.headers
    except requests.exceptions.Timeout as e:
        raise OvertureError(REASON_TIMEOUT) from e
    except requests.RequestException as e:
        # A read that times out in the middle of a download arrives as this.
        raise OvertureError(REASON_TIMEOUT if "timed out" in str(e) else REASON_SERVER) from e


def _number(value):
    return format(value, ".12g")


def _box_text(bbox):
    south, west, north, east = bbox
    return ",".join(_number(v) for v in (west, south, east, north))


def _halves(bbox):
    south, west, north, east = bbox
    if north - south > (east - west) * math.cos(math.radians((south + north) / 2)):
        middle = (south + north) / 2
        return [(south, west, middle, east), (middle, west, north, east)]
    middle = (west + east) / 2
    return [(south, west, north, middle), (south, middle, north, east)]


def _load_map(boxes, params, report):
    """The map packs' answers for *boxes*, a box cut in two wherever the
    server finds it too big."""
    from urllib.parse import urlencode

    queue, answers, total = list(boxes), [], 0
    while queue:
        box = queue.pop(0)
        body = urlencode([("bbox", _box_text(box)), *params], safe=",")
        try:
            ticket = _post("ticket", body)[0].decode("ascii", "replace")
            data, headers = _post(
                "map", body, ticket, lambda size, before=total: report(f"{(before + size) / 1e6:.1f} MB")
            )
        except OvertureError as e:
            if e.status != 413 or len(answers) + len(queue) + 2 > _MAX_PARTS:
                raise
            queue[:0] = _halves(box)
            continue
        try:
            expected = json.loads(headers.get("X-Overture-Stats") or "null")["bytes"]
        except (ValueError, KeyError, TypeError) as e:
            raise OvertureError(REASON_BROKEN) from e
        if len(data) != expected:
            raise OvertureError(REASON_BROKEN)
        total += len(data)
        if total > _MAX_BYTES:
            raise OvertureError(REASON_TOO_BIG, 413)
        answers.append((box, data))
    return answers


# --------------------------------------------------------------------------
# The server's formats
# --------------------------------------------------------------------------


def _gunzip_json(data):
    return json.loads(zlib.decompress(data, 31))


def _blocks(data, magic, header):
    """(header fields, block) of an answer: *magic*, then blocks that each start
    with *header* (a struct format whose last field is the block's length)."""
    if data[:4] != magic:
        raise ValueError("unexpected Overture answer")
    size = struct.calcsize(header)
    at = 4
    while at < len(data):
        fields = struct.unpack_from(header, data, at)
        at += size
        length = fields[-1]
        if length > _MAX_BLOCK or at + length > len(data):
            raise ValueError("incomplete Overture answer")
        yield fields[:-1], data[at : at + length]
        at += length


class _Elements:
    """Collects one kind's elements in Overpass's format. Longitudes are moved
    next to the map where it lies at the 180 degree line (date_line.py)."""

    def __init__(self, bbox):
        self.nodes = {}
        self.others = []
        self.seen = set()
        self._centre = (bbox[1] + bbox[3]) / 2.0 if near_date_line(bbox) else None

    def lon(self, lon):
        if self._centre is None:
            return lon
        line = 180.0 if self._centre >= 0 else -180.0
        lon = near_lon(lon, self._centre)
        return line if abs(lon - line) <= _LINE_TOLERANCE else lon

    def node(self, lat, lon):
        """The id of the node there: made from the place (1 cm), so ways that
        meet share it, across tiles too."""
        lon = self.lon(lon)
        node_id = round((lat + 90.0) * 1e7) * 8_000_000_000 + round((lon + 360.0) * 1e7)
        if node_id not in self.nodes:
            self.nodes[node_id] = {"type": "node", "id": node_id, "lat": lat, "lon": lon}
        return node_id

    def way(self, way_id, points, tags=None):
        """*points*: (lat, lon)."""
        way = {"type": "way", "id": way_id, "nodes": [self.node(lat, lon) for lat, lon in points]}
        if tags:
            way["tags"] = tags
        self.others.append(way)
        return way

    def relation(self, relation_id, rings, outer, tags):
        members = []
        for i, ring in enumerate(rings):
            # Negative and made from the relation's: unique across tiles.
            member = -(relation_id * 65536 + i)
            self.way(member, ring)
            members.append({"type": "way", "ref": member, "role": "outer" if i < outer else "inner"})
        self.others.append({
            "type": "relation", "id": relation_id, "members": members, "tags": {**tags, "type": "multipolygon"},
        })

    def data(self):
        return {"elements": [*self.nodes.values(), *self.others]}


def _wanted(kind, tags, settings, highways):
    """The sub-types a pack holds more of than was asked for."""
    if kind == "STREETS":
        return tags.get("highway") in highways
    if kind == "WATER":
        if not tags.get("waterway"):
            return settings.water_ponds
        small = settings.water_small_rivers and settings.mapsize <= const.SMALL_RIVERS_MAXSIZE
        return small or (settings.water_big_rivers and bool(tags.get("wikidata")))
    return True


def _read_map(answers, bbox, kinds, settings, highways):
    """{kind: _Elements} out of the map packs' answers."""
    found = {kind: _Elements(bbox) for kind in kinds}
    for (south, west, north, east), data in answers:
        for _group, block in _blocks(data, b"TPB1", "<BI"):
            for row in _gunzip_json(block):
                _layer, _order, w, s, e, n, key, theirs, tags, rings, _area, _points = row
                kind = _KIND_OF.get(theirs)
                if kind not in found or s > north or n < south or w > east or e < west:
                    continue
                elements = found[kind]
                if key in elements.seen:  # it reaches into two parts
                    continue
                tags = json.loads(tags)
                if not _wanted(kind, tags, settings, highways):
                    continue
                elements.seen.add(key)
                rings = [[(lat, lon) for lon, lat in ring] for ring in json.loads(rings)]
                if len(rings) == 1:
                    elements.way(key, rings[0], tags)
                else:
                    elements.relation(key, rings, 1, tags)
    return found


def _unpack_line(flat):
    """(lat, lon) points of [lon, lat, dlon, dlat, ...] in millionths."""
    points, lon, lat = [], 0, 0
    for i in range(0, len(flat) - 1, 2):
        lon += flat[i]
        lat += flat[i + 1]
        points.append((lat / 1e6, lon / 1e6))
    return points


def _outside(points, bbox):
    south, west, north, east = bbox
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    return min(lats) > north or max(lats) < south or min(lons) > east or max(lons) < west


_LEAVES = {1: "broadleaved", 2: "needleleaved"}


def _read_trees(data, part, elements):
    south, west, north, east = part
    for _none, block in _blocks(data, b"TPT1", "<I"):
        tile = _gunzip_json(block)
        points = tile.get("p", ())
        for i in range(0, len(points) - 4, 5):
            lon, lat, leaf, height, crown = points[i : i + 5]
            if not (west <= lon <= east and south <= lat <= north):
                continue
            tags = {"natural": "tree"}
            if leaf in _LEAVES:
                tags["leaf_type"] = _LEAVES[leaf]
            if height > 0:
                tags["height"] = str(height)
            if crown > 0:
                tags["diameter_crown"] = str(crown)
            node = elements.nodes[elements.node(lat, lon)]
            node["tags"] = tags
        for key, leaf, *flat in tile.get("r", ()):
            line = [(flat[i + 1], flat[i]) for i in range(0, len(flat) - 1, 2)]
            if key in elements.seen or len(line) < 2 or _outside(line, part):
                continue
            elements.seen.add(key)
            tags = {"natural": "tree_row"}
            if leaf in _LEAVES:
                tags["leaf_type"] = _LEAVES[leaf]
            elements.way(len(elements.seen), line, tags)


def _read_ski(data, part, elements):
    for _none, block in _blocks(data, b"TPS1", "<I"):
        for key, tags, outer, *rings in _gunzip_json(block):
            lines = [_unpack_line(flat) for flat in rings]
            if key in elements.seen or not lines or _outside([p for line in lines for p in line], part):
                continue
            elements.seen.add(key)
            ski_id = _SKI_ID + int(key[1:])
            if key[0] == "w":
                elements.way(ski_id, lines[0], tags)
            else:
                elements.relation(ski_id, lines, outer, tags)


_SEA_TILE = 1.0 / 8.0
_SEA_OVERLAP = 2e-5


def _read_sea(data):
    """The sea as one shape in degrees (lon, lat)."""
    from shapely import make_valid, union_all
    from shapely.geometry import Polygon, box

    shapes = []
    for (x, y), block in _blocks(data, b"TPO1", "<iiI"):
        if not block:  # nothing but sea
            shapes.append(box(
                x * _SEA_TILE - _SEA_OVERLAP, y * _SEA_TILE - _SEA_OVERLAP,
                (x + 1) * _SEA_TILE + _SEA_OVERLAP, (y + 1) * _SEA_TILE + _SEA_OVERLAP,
            ))
            continue
        # Outer rings run anticlockwise, holes clockwise. A hole belongs to the
        # smallest outer ring around it: a lagoon's island is not its sea's.
        outers, holes = [], []
        for flat in _gunzip_json(block):
            ring = [(lon, lat) for lat, lon in _unpack_line(flat)]
            if len(ring) < 3:
                continue
            shape = Polygon(ring)
            (outers if shape.exterior.is_ccw else holes).append(shape)
        outers.sort(key=lambda shape: shape.area)
        inside = [[] for _ in outers]
        for hole in holes:
            point = hole.exterior.coords[0]
            for i, outer in enumerate(outers):
                if outer.area > hole.area and _touches(outer, point):
                    inside[i].append(hole.exterior)
                    break
        shapes += [make_valid(Polygon(outer.exterior, rings)) for outer, rings in zip(outers, inside)]
    return union_all(shapes)


def _touches(shape, point):
    from shapely.geometry import Point

    return shape.intersects(Point(point))


def _coastlines(sea, part, elements):
    """The sea's outline as OpenStreetMap's coastline ways: land to their left.
    The answer covers whole tiles; where it just ends is no coast."""
    from shapely.geometry import box
    from shapely.geometry.polygon import orient

    south, west, north, east = part
    left, bottom = math.floor(west * 8) / 8, math.floor(south * 8) / 8
    right = min(180.0, (math.floor(east * 8) + 1) / 8)
    top = min(90.0, (math.floor(north * 8) + 1) / 8)

    def on_edge(a, b):
        return any(
            abs(a[axis] - line) < 1e-9 and abs(b[axis] - line) < 1e-9
            for axis, line in ((0, left), (0, right), (1, bottom), (1, top))
        )

    clipped = sea.intersection(box(left, bottom, right, top))
    for shape in getattr(clipped, "geoms", [clipped]):
        if shape.geom_type != "Polygon" or shape.is_empty:
            continue
        shape = orient(shape, sign=-1.0)
        for ring in (shape.exterior, *shape.interiors):
            points = list(ring.coords)
            cuts = [i for i in range(len(points) - 1) if on_edge(points[i], points[i + 1])]
            if not cuts:
                chains = [points]
            else:
                # Start behind a cut, so no coast is split at the ring's start.
                start = cuts[0] + 1
                points = points[start:-1] + points[: start + 1]
                chains, chain = [], [points[0]]
                for a, b in itertools.pairwise(points):
                    if on_edge(a, b):
                        chains.append(chain)
                        chain = [b]
                    else:
                        chain.append(b)
                chains.append(chain)
            for chain in chains:
                if len(chain) > 1:
                    elements.way(_COAST_ID + len(elements.others), [(lat, lon) for lon, lat in chain],
                                 {"natural": "coastline"})


def _without_seas(water, sea, bbox):
    """Drop the seas, bays and straits among the lakes, up to the whole Aegean:
    often without all of their islands, they would flood them. A water area is
    a sea when at least half of it (on this map) is ocean, when it covers nearly
    all of the map's ocean, or when it is far bigger than a bay and partly ocean.
    The web app's withoutSeas (src/engine/ocean.ts)."""
    from shapely import make_valid, prepare
    from shapely.geometry import Polygon, box

    south, west, north, east = bbox
    area = box(west, south, east, north)
    sea = sea.intersection(area)
    if sea.is_empty:
        return
    prepare(sea)
    ways = {e["id"]: e for e in water.others if e["type"] == "way"}

    def ring(way):
        return [(water.nodes[n]["lon"], water.nodes[n]["lat"]) for n in way["nodes"]]

    def is_sea(rings):
        shape = make_valid(Polygon(rings[0], rings[1:]))
        if not sea.intersects(shape):
            return False
        on_map = shape.intersection(area)
        if not on_map.area:
            return False
        shared = on_map.intersection(sea).area
        lat = math.radians(min(85.0, abs(rings[0][0][1])))
        km2 = Polygon(rings[0]).area * 111.2**2 * math.cos(lat)
        return shared > 0 and (
            shared >= on_map.area * 0.5 or shared >= sea.area * 0.9
            or (shared >= on_map.area * 0.05 and km2 >= _SEA_KM2)
        )

    dropped = set()
    for element in water.others:
        tags = element.get("tags") or {}
        if not tags or tags.get("waterway"):
            continue
        members = [m["ref"] for m in element.get("members", ())]
        rings = [ring(ways[m]) for m in members] or [ring(element)]
        if len(rings[0]) > 3 and is_sea(rings):
            dropped.update([element["id"], *members])
    water.others = [e for e in water.others if e["id"] not in dropped]
    used = {n for e in water.others for n in e.get("nodes", ())}
    water.nodes = {k: v for k, v in water.nodes.items() if k in used}


# --------------------------------------------------------------------------


def fetch(bbox, kinds, settings, progress_callback=None):
    """{kind: {"elements": [...]}} for the *kinds* of one tile that provides()
    names. A kind whose extra data (trees, sea, ski runs) could not be loaded is
    left out, for Overpass to deliver. Raises OvertureError when the map itself has no data."""
    def report(message):
        if progress_callback:
            progress_callback(message)

    south, west, north, east = bbox
    bbox = (max(-90.0, south), west, min(90.0, north), east)
    parts = wrapped_parts(bbox)
    result = {}

    def small(what, read):
        """A request without a ticket, for each side of the 180 degree line."""
        try:
            for part in parts:
                read(_post(what, "bbox=" + _box_text(part))[0], part)
            return True
        except OvertureError as e:
            if e.status in (401, 403):
                raise
            print(f"[overture] {what}: {e}")
        except (ValueError, KeyError, IndexError, TypeError, struct.error, zlib.error) as e:
            print(f"[overture] {what} could not be read: {e!r}")
        return False

    report("Downloading Overture data…")
    map_kinds = [k for k in kinds if k in _MAP_KINDS]
    found = {}
    if map_kinds:
        highways = set()
        if "STREETS" in map_kinds:
            # The same fallback as fetch_group._build_union_query.
            highways = requested_highway_tags(settings.road_tiers, settings.mapsize) or {"motorway", "primary"}
        params = [("kind", _MAP_KINDS[k]) for k in map_kinds]
        params += [("highway", tag) for tag in sorted(highways)]
        if "WATER" in map_kinds:
            if settings.water_ponds:
                params.append(("ponds", "1"))
            if settings.water_small_rivers and settings.mapsize <= const.SMALL_RIVERS_MAXSIZE:
                params.append(("rivers", "all"))
            elif settings.water_big_rivers:
                params.append(("rivers", "big"))
        params += [(k, _number(v)) for k, v in _detail_params(settings.overture_level).items()]
        answers = _load_map(parts, params, lambda size: report(f"Downloading Overture data… {size}"))
        report("Reading Overture data…")
        try:
            found = _read_map(answers, bbox, map_kinds, settings, highways)
        except (ValueError, KeyError, IndexError, TypeError, struct.error, zlib.error) as e:
            print(f"[overture] the map could not be read: {e!r}")
            raise OvertureError(REASON_BROKEN) from e

    if _COAST in kinds or ("WATER" in map_kinds and settings.overture_ocean):
        coast, seas = _Elements(bbox), []

        def read_sea(data, part):
            sea = _read_sea(data)
            _coastlines(sea, part, coast)
            seas.append(sea)

        if small("ocean", read_sea):
            if _COAST in kinds:
                result[_COAST] = coast.data()
            if "WATER" in found and settings.overture_ocean:
                _without_seas(found["WATER"], seas[0], bbox)
        elif settings.overture_ocean:
            found.pop("WATER", None)  # with its seas it would flood the islands

    if _trees.KIND in kinds:
        trees = _Elements(bbox)
        if small("trees", lambda data, part: _read_trees(data, part, trees)):
            result[_trees.KIND] = trees.data()

    ski_kinds = [k for k in kinds if k.startswith("SKI")]
    if ski_kinds:
        ski = _Elements(bbox)
        if small("ski", lambda data, part: _read_ski(data, part, ski)):
            result.update(_split_ski(ski, ski_kinds))

    result.update((kind, elements.data()) for kind, elements in found.items())
    return result


def _split_ski(ski, kinds):
    """A run can be of several kinds: each gets its own copy, as from Overpass."""
    edges = _extras.slope_edges(ski.others)
    ways = {e["id"]: e for e in ski.others if e["type"] == "way"}
    result = {}
    for kind in kinds:
        chosen = {}
        for element in ski.others:
            if not _extras.classify(element, (kind,), edges):
                continue
            chosen[element["id"]] = element
            for member in element.get("members", ()):
                chosen[member["ref"]] = ways[member["ref"]]
        nodes = {n: ski.nodes[n] for e in chosen.values() for n in e.get("nodes", ())}
        result[kind] = {"elements": [*nodes.values(), *chosen.values()]}
    return result
