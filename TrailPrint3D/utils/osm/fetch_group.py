import hashlib
import json
import os
import time

import bpy  # type: ignore
from bpy.app.translations import pgettext_rpt as _rpt

from ... import constants as const
from ... import progress as _progress
from .bbox_snap import snap as snap_bbox
from .date_line import near_date_line, request_elements, wrapped_parts
from . import extras as _extras
from . import overture as _overture
from . import trees as _trees
from .fetch_utils import (
    OVERPASS_URL,
    _overpass_request,
    cache_kind_version,
    failure_reason,
    requested_highway_tags,
    resolve_road_tiers,
)


# Seconds without a byte before a combined request is given up on; see
# fetch_osm_combined.
_CLIENT_TIMEOUT_S = 180


def _make_cache_path(bbox, kind, settings=None):
    """Return the cache file path for a given bbox + kind + settings.

    Mirrors the key computation inside fetch_osm_data so that
    fetch_osm_combined writes to exactly the same files that fetch_osm_data
    would later read, giving a warm-cache hit.
    """
    south, west, north, east = snap_bbox(bbox)
    if settings is not None:
        mapsize = settings.mapsize
        water_ponds = settings.water_ponds
        water_small_rivers = settings.water_small_rivers
        water_big_rivers = settings.water_big_rivers
        exclude_alleys = settings.exclude_alleys
    else:
        mapsize = bpy.context.scene.tp3d.sMapInKm
        _tp3d = bpy.context.scene.tp3d
        water_ponds = bool(_tp3d.show_water and _tp3d.col_wBodiesActive)
        water_small_rivers = bool(_tp3d.show_water and _tp3d.col_wMinorActive)
        water_big_rivers = bool(_tp3d.show_water and _tp3d.col_wMajorActive)
        exclude_alleys = True
    road_tiers = resolve_road_tiers(settings)

    # Keep in sync with the same gate in fetch_osm_data / _build_union_query
    # so the cache key matches whatever was actually queried.
    water_small_rivers = water_small_rivers and mapsize <= const.SMALL_RIVERS_MAXSIZE

    cache_kind = cache_kind_version(kind)
    if kind == "STREETS":
        cache_kind = kind + str(sorted(road_tiers.items())) + str(exclude_alleys)
    elif kind == "WATER":
        cache_kind = (
            kind + str(water_ponds) + str(water_small_rivers) + str(water_big_rivers)
        )

    payload = {
        "bbox": [round(south, 7), round(west, 7), round(north, 7), round(east, 7)],
        "kind": cache_kind,
    }
    if near_date_line(bbox):
        payload["dateLine"] = 1  # tiles cached before date_line.py lack a side
    if settings is not None:
        payload.update(_overture.cache_fields(kind, bbox, settings))
    key = hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()
    cache_dir = const.overpass_cache_dir
    os.makedirs(cache_dir, exist_ok=True)
    return os.path.join(cache_dir, f"{key}.json")


def _write_cache(cache_path, data, kind):
    try:
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    except OSError as exc:
        print(f"[fetch_osm_combined] cache write failed for {kind}: {exc}")


def is_cached(bbox, kind, settings, max_cache_age_hours=720):
    """Whether fetch_osm_combined would answer *kind* for *bbox* from its
    disk cache (fresh file, cache not disabled) -- no network involved."""
    if settings.disable_cache:
        return False
    cache_path = _make_cache_path(bbox, kind, settings)
    try:
        age_hours = (time.time() - os.path.getmtime(cache_path)) / 3600
    except OSError:
        return False
    return age_hours < max_cache_age_hours


def _build_union_query(south, west, north, east, kinds, settings=None):
    """Build a single Overpass QL union query covering all requested kinds.

    Returns the QL string, or None if the combination of requested kinds and
    settings produces no filter statements (e.g. WATER requested but all
    water sub-types are disabled).
    """
    if settings is not None:
        mapsize = settings.mapsize
        water_ponds = settings.water_ponds
        water_small_rivers = settings.water_small_rivers
        water_big_rivers = settings.water_big_rivers
        exclude_alleys = settings.exclude_alleys
    else:
        _tp3d = bpy.context.scene.tp3d
        mapsize = _tp3d.sMapInKm
        water_ponds = bool(_tp3d.show_water and _tp3d.col_wBodiesActive)
        water_small_rivers = bool(_tp3d.show_water and _tp3d.col_wMinorActive)
        water_big_rivers = bool(_tp3d.show_water and _tp3d.col_wMajorActive)
        exclude_alleys = True
    road_tiers = resolve_road_tiers(settings)

    # Small/minor waterways are expensive on large maps -- drop them above
    # SMALL_RIVERS_MAXSIZE. Big (wikidata-tagged) rivers and ponds keep
    # applying up to the regular WATER_MAXSIZE cap.
    water_small_rivers = water_small_rivers and mapsize <= const.SMALL_RIVERS_MAXSIZE

    filters = []

    if "FOREST" in kinds:
        filters += [
            'way["natural"="wood"]',
            'relation["natural"="wood"]',
            'way["landuse"="forest"]',
            'relation["landuse"="forest"]',
        ]

    if "WATER" in kinds:
        if water_ponds:
            # 2D Polygons: Lakes, ponds, reservoirs, wide rivers
            filters += [
                'way["natural"="water"]',
                'relation["natural"="water"]',
                'way["water"~"river|lake|stream|canal"]',
                'relation["water"~"river|lake|stream|canal"]',
            ]
            
        if water_big_rivers or water_small_rivers:
            # 1D Lines: one combined waterway request for either river toggle;
            # the big/small split is made per feature afterwards.
            filters.append('way["waterway"~"river|canal|stream|ditch|drain"]')

    if "SCREE" in kinds:
        filters += [
            'nwr["natural"="scree"]',
            'nwr["natural"="stone"]',
            'nwr["natural"="boulder"]',
            'nwr["natural"="rock"]',
            'nwr["natural"="bare_rock"]',
        ]

    if "CITY" in kinds:
        filters += [
            'way["landuse"~"residential|urban|commercial|industrial"]',
            'relation["landuse"~"residential|urban|commercial|industrial"]',
        ]

    if "GREENSPACE" in kinds:
        filters += [
            'way["leisure"="park"]',
            'relation["leisure"="park"]',
            'way["leisure"="garden"]',
            'relation["leisure"="garden"]',
            'way["leisure"="recreation_ground"]',
            'relation["leisure"="recreation_ground"]',
            'way["landuse"="grass"]',
            'relation["landuse"="grass"]',
            'way["natural"="grass"]',
            'relation["natural"="grass"]',
            'way["landuse"="village_green"]',
            'relation["landuse"="village_green"]',
            'way["landuse"~"^(vineyard|orchard)$"]',
            'relation["landuse"~"^(vineyard|orchard)$"]',
        ]

    if "FARMLAND" in kinds:
        filters += [
            'way["landuse"="farmland"]',
            'way["landuse"="farmyard"]',
            'relation["landuse"="farmland"]',
            'relation["landuse"="farmyard"]',
        ]

    if "GLACIER" in kinds:
        filters += [
            'way["natural"="glacier"]',
            'relation["natural"="glacier"]',
        ]

    if "COASTLINE" in kinds:
        filters.append('way["natural"="coastline"]')

    if _trees.KIND in kinds:
        filters += _trees.FILTERS

    filters += _extras.overpass_filters(kinds)

    if "BUILDINGS" in kinds:
        filters += [
            'nwr["building"]', 
            'nwr["building:part"]',
        ]

    if "STREETS" in kinds:
        # requested_highway_tags applies the mapsize-based performance gate
        # (see fetch_utils.allowed_road_tiers) -- dense short-segment tiers
        # are dropped above STREETS_PRIMARY_THRESHOLD, sparse long-segment
        # tiers (including Tracks) survive up to ROADS_MAXSIZE.
        highway_types = sorted(requested_highway_tags(road_tiers, mapsize)) or [
            "motorway",
            "primary",
        ]

        # Same service=* sub-tag split as _build_streets_query -- see that
        # function's comment for why length-based filtering is the wrong
        # tool here.
        regex_types = [h for h in highway_types if h != "service"]
        if regex_types:
            pattern = "|".join(regex_types)
            filters.append(f'way["highway"~"^({pattern})$"]')
        if "service" in highway_types:
            if exclude_alleys:
                filters.append(
                    'way["highway"="service"]["service"!~"alley|driveway|drive-through"]'
                )
            else:
                filters.append('way["highway"="service"]')

    if not filters:
        return None

    filter_lines = "\n".join(f"  {f};" for f in filters)
    return (
        f"[out:json][timeout:120][bbox:{south},{west},{north},{east}];\n"
        f"(\n{filter_lines}\n);\n"
        f"out body;\n>;\nout skel qt;\n"
    )


def _classify_element(element, active_kinds, settings=None):
    """Classify a way or relation element into one of *active_kinds*.

    Returns the kind string, or None if no kind matches.
    Priority order mirrors tag-filter specificity (most-specific first).
    Bare nodes carry no kind-level tags and are not classified here.
    """
    tags = element.get("tags", {})

    # STREETS — road network is unambiguous
    if "STREETS" in active_kinds:
        highway = tags.get("highway", "")
        if highway:
            if settings is not None:
                # Mirrors _build_union_query's STREETS filter above.
                allowed = requested_highway_tags(settings.road_tiers, settings.mapsize)
                if highway in allowed and not (
                    highway == "service"
                    and settings.exclude_alleys
                    and tags.get("service")
                    in {"alley", "driveway", "drive-through"}
                ):
                    return "STREETS"
            else:
                exclude_alleys = True
                if not (
                    highway == "service"
                    and exclude_alleys
                    and tags.get("service")
                    in {"alley", "driveway", "drive-through"}
                ):
                    return "STREETS"

    # BUILDINGS — anything with a building=* or building:part=* tag
    if "BUILDINGS" in active_kinds and (tags.get("building") or tags.get("building:part")):
        return "BUILDINGS"

    # WATER — natural water bodies and waterways
    if "WATER" in active_kinds:
        natural = tags.get("natural", "")
        water = tags.get("water", "")
        waterway = tags.get("waterway", "")

        is_pond_or_lake = natural == "water" or water in {
            "river",
            "lake",
            "stream",
            "canal",
        }
        is_small_river = waterway in {"stream", "river", "canal", "ditch", "drain"}
        is_big_river = is_small_river and tags.get("wikidata")

        ponds_on = settings is None or settings.water_ponds
        small_on = settings is None or settings.water_small_rivers
        big_on = settings is not None and settings.water_big_rivers

        if (
            (is_pond_or_lake and ponds_on)
            or (is_small_river and small_on)
            or (is_big_river and big_on)
        ):
            return "WATER"

    # FOREST
    if "FOREST" in active_kinds and (
        tags.get("natural") == "wood" or tags.get("landuse") == "forest"
    ):
        return "FOREST"

    # GLACIER
    if "GLACIER" in active_kinds and tags.get("natural") == "glacier":
        return "GLACIER"

    # SCREE
    if "SCREE" in active_kinds and (
        tags.get("natural") in {"scree", "stone", "boulder", "rock", "bare_rock"}
    ):
        return "SCREE"

    # CITY — urban land use
    if "CITY" in active_kinds and (
        tags.get("landuse") in {"residential", "urban", "commercial", "industrial"}
    ):
        return "CITY"

    # GREENSPACE — parks and grassy areas
    if "GREENSPACE" in active_kinds:
        leisure = tags.get("leisure", "")
        landuse = tags.get("landuse", "")
        natural = tags.get("natural", "")
        if leisure in {"park", "garden", "recreation_ground"}:
            return "GREENSPACE"
        if landuse in {"grass", "village_green", "vineyard", "orchard"}:
            return "GREENSPACE"
        if natural == "grass":
            return "GREENSPACE"

    # FARMLAND
    if "FARMLAND" in active_kinds and (tags.get("landuse") in {"farmland", "farmyard"}):
        return "FARMLAND"

    # COASTLINE
    if "COASTLINE" in active_kinds and tags.get("natural") == "coastline":
        return "COASTLINE"

    return None


def fetch_osm_combined(
    bbox,
    kinds,
    settings=None,
    semaphore=None,
    max_cache_age_hours=720,
    tile_progress=None,
    progress_callback=None,
):
    """Fetch all requested OSM kinds for one tile bbox in a single Overpass request.

    Cache is checked per-kind first.  Only cache-miss kinds are bundled into
    the request.  After the request the response is split by kind and each
    subset is written to the standard per-kind cache file so that any later
    fetch_osm_data() call for the same bbox+kind gets a cache hit.

    Parameters
    ----------
    bbox      : (south, west, north, east) tuple
    kinds     : sequence of OSM kind strings (e.g. ['FOREST', 'WATER'])
    settings  : OsmFetchSettings snapshot, or None to read bpy.context live
    semaphore : optional threading.Semaphore — acquired only during the
                network request so that cache-only calls never contend
    max_cache_age_hours : freshness threshold for the per-kind cache files
    tile_progress : optional (index, total) tuple — this tile's 1-based
                position among all tiles in the current batch, used only to
                annotate the console log (e.g. "(5/43)")
    progress_callback : optional callable(str) for short, user-facing status
                messages (reading cache, waiting for Overpass, download size,
                processing).  Called from this worker thread.

    Returns
    -------
    dict  {kind: (data_dict, from_cache_bool)}
    Only kinds successfully fetched (or found in cache) are present.
    """
    # ── 1. Per-kind cache check (no semaphore needed) ────────────────────
    if settings is not None:
        disable_cache = settings.disable_cache
        api_retries = settings.api_retries
    else:
        disable_cache = bpy.context.scene.tp3d.disableCache
        api_retries = bpy.context.scene.tp3d.apiRetries

    # " (tile 2/4)" -- only worth showing when there is more than one tile.
    tile_label = (
        f" (tile {tile_progress[0]}/{tile_progress[1]})"
        if tile_progress and tile_progress[1] > 1 else ""
    )

    def report(message):
        if progress_callback is not None:
            progress_callback(message)

    result: dict = {}
    missing: list = []
    for kind in kinds:
        cache_path = _make_cache_path(bbox, kind, settings)
        if not disable_cache and os.path.exists(cache_path):
            age_hours = (time.time() - os.path.getmtime(cache_path)) / 3600
            if age_hours < max_cache_age_hours:
                report(f"Reading cached {kind.title()}{tile_label}…")
                try:
                    with open(cache_path, "r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    result[kind] = (data, True)
                    continue
                except (OSError, json.JSONDecodeError):
                    pass  # fall through to network fetch
        missing.append(kind)

    if not missing:
        return result

    # ── 1b. Overture data, for the kinds it has ──────────────────────────
    # Raises OvertureError: _fetch_all_kinds_parallel then starts over without,
    # so a map is never made of both sources by accident.
    if settings is not None and settings.overture:
        wanted = [k for k in missing if _overture.provides(k, bbox, settings)]
        if wanted:
            print(f"[fetch_osm_combined] Overture: {wanted} for bbox {bbox}")
            fetched = _overture.fetch(
                bbox, wanted, settings, lambda message: report(f"{message}{tile_label}")
            )
            for kind, data in fetched.items():
                _write_cache(_make_cache_path(bbox, kind, settings), data, kind)
                result[kind] = (data, False)
            missing = [k for k in missing if k not in fetched]
        settings = settings._replace(overture=False)
        # A kind Overture has no data for may be cached from Overpass.
        rest = fetch_osm_combined(
            bbox, missing, settings, semaphore, max_cache_age_hours, tile_progress, progress_callback
        ) if missing else {}
        return {**result, **rest}

    # ── 2. Build union query ──────────────────────────────────────────────
    if _build_union_query(*bbox, missing, settings) is None:
        return result

    overpass_url = OVERPASS_URL
    progress_suffix = (
        f"  ({tile_progress[0]}/{tile_progress[1]})" if tile_progress else ""
    )
    print(
        f"[fetch_osm_combined] requesting {missing} for bbox {wrapped_parts(bbox)}{progress_suffix}"
    )

    # ── 3. Network request (hold semaphore only here) ─────────────────────
    # Only pass the progress kwargs when wanted, so callers/tests that patch
    # _overpass_request with the older signature keep working.
    progress_kwargs = (
        {"progress_callback": progress_callback, "progress_label": tile_label}
        if progress_callback is not None else {}
    )
    report(f"Waiting for Overpass{tile_label}…")

    def _request(*part):
        # The query itself may run for its full [timeout:120] budget, plus the
        # time it waits for a free slot on a busy server -- a client timeout
        # equal to that budget cut off answers that were just about to arrive.
        return _overpass_request(
            _build_union_query(*part, missing, settings),
            overpass_url,
            method="POST",
            timeout=_CLIENT_TIMEOUT_S,
            max_retries=api_retries,
            **progress_kwargs,
        )

    if semaphore is not None:
        with semaphore:
            data = request_elements(bbox, _request)
    else:
        data = request_elements(bbox, _request)

    if data is None:
        # Same thread as the request, so this is its own reason.
        reason = failure_reason(_rpt)
        _progress.WarningsOverlay.add_warning(
            _rpt("Failed to fetch elements from Overpass API: {reason}").format(reason=reason)
            if reason else _rpt("Failed to fetch elements from Overpass API"),
            "error",
        )
        return result  # return whatever cache hits we already have

    # ── 4. Split response elements by kind ───────────────────────────────
    elements = data.get("elements", [])
    report(f"Processing {len(elements):,} OSM objects{tile_label}…")

    # Index all node elements by id for O(1) lookup
    all_nodes: dict = {e["id"]: e for e in elements if e.get("type") == "node"}

    # Index all way elements by id so relation member ways can be looked up
    all_ways: dict = {e["id"]: e for e in elements if e.get("type") == "way"}

    # First pass: classify all way/relation elements into per-kind buckets.
    # When a relation is classified, also include its member ways — those
    # boundary ways carry no feature tags of their own, so _classify_element
    # returns None for them, but extract_multipolygon_bodies needs them to
    # stitch the polygon rings.
    per_kind: dict = {kind: {"elements": []} for kind in missing}
    # (type, id) of everything already in each bucket -- kept alongside the
    # list so adding a relation's member ways doesn't rescan the whole bucket
    # for every relation. Keyed by type too: node/way/relation ids overlap.
    per_kind_seen: dict = {kind: set() for kind in missing}
    slope_edges = _extras.slope_edges(elements)
    for element in elements:
        if element.get("type") == "node":
            # The only feature that is a node: a single tree.
            if _trees.KIND in per_kind and _trees.is_tree(element):
                per_kind[_trees.KIND]["elements"].append(element)
            continue
        # One classic kind at most, plus any extras on top: a ski slope that
        # is also a highway=track must reach both STREETS and SKISLOPE.
        kinds_hit = [_classify_element(element, missing, settings)]
        kinds_hit += _extras.classify(element, missing, slope_edges)
        if _trees.KIND in per_kind and _trees.is_tree_row(element):
            kinds_hit.append(_trees.KIND)
        for kind in kinds_hit:
            if kind is None:
                continue
            seen = per_kind_seen[kind]
            element_key = (element.get("type"), element["id"])
            if element_key in seen:
                continue
            per_kind[kind]["elements"].append(element)
            seen.add(element_key)
            if element.get("type") == "relation":
                for member in element.get("members", []):
                    if member.get("type") == "way":
                        way = all_ways.get(member["ref"])
                        if way is not None and ("way", way["id"]) not in seen:
                            per_kind[kind]["elements"].append(way)
                            seen.add(("way", way["id"]))

    # Second pass: add only the nodes that are actually referenced by each
    # kind's ways.  Including every node from every kind in every bucket
    # causes e.g. STREETS to receive hundreds of thousands of CITY/BUILDINGS
    # nodes, making build_osm_nodes and create_roads dramatically slower.
    for kind in missing:
        referenced_ids: set = set()
        for el in per_kind[kind]["elements"]:
            if el.get("type") == "way":
                referenced_ids.update(el.get("nodes", []))
            # relation members are ways, not raw nodes — no node ids here
        kind_nodes = [all_nodes[nid] for nid in referenced_ids if nid in all_nodes]
        per_kind[kind]["elements"] = kind_nodes + per_kind[kind]["elements"]

    # ── 5. Write per-kind cache files and build return value ──────────────
    for kind in missing:
        kind_data = per_kind[kind]
        _write_cache(_make_cache_path(bbox, kind, settings), kind_data, kind)
        result[kind] = (kind_data, False)

    return result
