"""Snap tile bboxes to ones a picker prefetch already fetched.

The Overpass disk cache is keyed on the tile bbox rounded to 7 decimals
(~1 cm). The bbox the picker computes for a prefetch and the one the generator
later derives from its real mesh describe the same area, but Blender stores
vertices as float32, so they routinely differ by ~1e-6 degrees -- enough to
land on a different cache file. Snapping the *cache key's* bbox to the
prefetched one (within ~2 m) makes the generator reuse what was prefetched.
The Overpass query itself still uses the bbox it was given.

The targets are kept in a small file next to the Overpass cache, so a
regeneration after a Blender restart (or an addon reload) still finds the
prefetched files instead of downloading them again -- and failing outright
when Overpass is busy.

No bpy: snap() runs on the Overpass worker threads.
"""

import json
import os
import threading

from ... import constants as const

SNAP_TOLERANCE_DEG = 2e-5
# Oldest dropped first; a scan of this many is still negligible per fetch.
_MAX_TARGETS = 500
_FILE_NAME = "bbox_snap_targets.json"

_targets: list = []
# Path _targets were loaded from: reloads when the cache folder changes (tests).
_loaded_from = None
_lock = threading.Lock()


def _path():
    return os.path.join(const.overpass_cache_dir, _FILE_NAME)


def _ensure_loaded():
    """Caller holds _lock."""
    global _loaded_from
    path = _path()
    if _loaded_from == path:
        return
    _loaded_from = path
    _targets.clear()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(data, list):
        return
    for bbox in data:
        try:
            bbox = tuple(float(v) for v in bbox)
        except (TypeError, ValueError):
            continue
        if len(bbox) == 4 and bbox not in _targets:
            _targets.append(bbox)
    del _targets[:-_MAX_TARGETS]


def _save():
    """Caller holds _lock. Atomic, so a crash never leaves half a file."""
    path = _path()
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump([list(t) for t in _targets], fh)
        os.replace(tmp, path)
    except OSError as exc:
        print(f"[bbox_snap] could not save snap targets: {exc}")


def register(bboxes) -> None:
    """Remember prefetched tile bboxes as snap targets (and save them)."""
    with _lock:
        _ensure_loaded()
        for bbox in bboxes:
            bbox = tuple(float(v) for v in bbox)
            if bbox in _targets:
                _targets.remove(bbox)  # most recent last: dropped last
            _targets.append(bbox)
        del _targets[:-_MAX_TARGETS]
        _save()


def clear() -> None:
    """Forget every target in memory (tests). The file is left alone."""
    global _loaded_from
    with _lock:
        _targets.clear()
        _loaded_from = _path()


def snap(bbox):
    """The registered bbox within SNAP_TOLERANCE_DEG of *bbox* on every side,
    else *bbox* unchanged."""
    with _lock:
        _ensure_loaded()
        for target in _targets:
            if all(abs(a - b) <= SNAP_TOLERANCE_DEG for a, b in zip(bbox, target)):
                return target
    return bbox
