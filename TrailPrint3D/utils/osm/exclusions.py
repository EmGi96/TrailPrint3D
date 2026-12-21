"""User-disabled OSM elements (picked in the map generator's prefetch preview).

The picker page lists every prefetched feature by its OSM key ("way/123",
"relation/45"); the ones the user switched off are sent back with the
/confirm payload, stored here for the duration of one generation, and dropped
from every fetched tile by filter_excluded() -- right where the tile data
enters the pipeline, so coloring_main/create_buildings/create_roads never see
them. The on-disk Overpass cache itself is never modified.

ESA WorldCover areas ride along in the same set as "lc/<kind>/<lat>,<lon>"
ids; satellite._apply_landcover_exclusions() resolves those, filter_excluded()
never matches them.
"""

_excluded: frozenset = frozenset()
# What the page said those ids are, per prefetch kind: {"FOREST": [off,
# total, "Forest"]} (the legend's label last, the user's own name for a
# custom slot) -- only for the Post-processing page's Model info
# (stamp_generation_notes).
_summary: dict = {}


def set_excluded(keys, summary=None) -> None:
    global _excluded, _summary
    _excluded = frozenset(str(k) for k in (keys or ()))
    _summary = _clean_summary(summary)


def clear_excluded() -> None:
    set_excluded(())


def get_excluded() -> frozenset:
    return _excluded


def get_excluded_summary() -> dict:
    """{kind: [off, total, label]} of the elements switched off in the
    preview for the running generation ({} when none, or from an older page)."""
    return dict(_summary)


def _clean_summary(summary) -> dict:
    """Only well-formed entries: a kind name -> [off, total, label] with
    0 < off <= total; the label falls back to the kind's name."""
    if not isinstance(summary, dict):
        return {}
    clean = {}
    for kind, counts in summary.items():
        try:
            off, total = int(counts[0]), int(counts[1])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if not (0 < off <= total and isinstance(kind, str) and 0 < len(kind) <= 40):
            continue
        label = counts[2] if len(counts) > 2 and isinstance(counts[2], str) else ""
        label = " ".join(label.split())[:60] or kind.replace("_", " ").title()
        clean[kind] = [off, total, label]
    return clean


def filter_excluded(data, excluded=None):
    """Return *data* (an Overpass response dict) without the excluded elements.

    Never mutates *data* -- returns a shallow copy with a new "elements" list
    when anything was dropped, otherwise *data* itself.

    Dropping a relation also drops its untagged member ways (the skeleton
    ways `>;` pulls in): with the relation gone nothing consumes them as
    ring parts any more, so the pipeline would otherwise treat each one as a
    stand-alone polygon. A member way is kept if a surviving relation still
    references it, or if it is a tagged feature in its own right.
    """
    if excluded is None:
        excluded = _excluded
    if not excluded or not data:
        return data
    elements = data.get("elements")
    if not elements:
        return data

    dropped_relation_members: set = set()
    kept_relation_members: set = set()
    drop_keys: set = set()
    for el in elements:
        el_type = el.get("type")
        if el_type == "node":
            continue
        key = f"{el_type}/{el.get('id')}"
        is_excluded = key in excluded
        if is_excluded:
            drop_keys.add(key)
        if el_type == "relation":
            target = dropped_relation_members if is_excluded else kept_relation_members
            for member in el.get("members", ()):
                if member.get("type") == "way":
                    target.add(member.get("ref"))
    if not drop_keys:
        return data

    orphaned = dropped_relation_members - kept_relation_members
    kept = []
    for el in elements:
        el_type = el.get("type")
        if el_type != "node":
            if f"{el_type}/{el.get('id')}" in drop_keys:
                continue
            if el_type == "way" and not el.get("tags") and el.get("id") in orphaned:
                continue
        kept.append(el)
    filtered = dict(data)
    filtered["elements"] = kept
    return filtered
