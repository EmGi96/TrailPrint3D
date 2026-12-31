"""Weighted simplification of element areas for Single Extruder Mode.

Every spot of the map goes to the element that holds most of its
neighbourhood (a blurred "how much of this is rock, forest or bare map
here"), instead of each thin part being cut away on its own. Where an element
is dense, its fingers and the thin strips between them close up into one
piece; where there is only a thin line or a speck of it, it gives way. A
small bias per element keeps its total area near the original.

The strict minimum width (part_width.py) runs afterwards."""

import math

import numpy as np

from .flat_shapes import EMPTY, areas_only, common, minus, parts, simple

_REACH = 0.5  # blur sigma, times Minimum part width
_BALANCE = 0.12  # how far the area balance may tilt the vote
_MAX_CELLS = 6e6


class _Grid:
    def __init__(self, bounds, width):
        self.sigma_mm = _REACH * width
        pad = 3.5 * self.sigma_mm
        x0, y0, x1, y1 = bounds
        wide, high = x1 - x0 + 2 * pad, y1 - y0 + 2 * pad
        self.h = max(width / 8, math.sqrt(wide * high / _MAX_CELLS))
        self.nx, self.ny = math.ceil(wide / self.h) + 2, math.ceil(high / self.h) + 2
        self.x0, self.y0 = x0 - pad - self.h, y0 - pad - self.h

    def inside(self, geom):
        """Which cells' middles lie in *geom*, as a (ny, nx) mask."""
        rings = [r for p in parts(geom) for r in (p.exterior, *p.interiors)]
        # Every ring edge flips the cells right of it, in each row it crosses.
        flips = np.zeros((self.ny, self.nx + 1), dtype=np.int32)
        for ring in rings:
            pts = np.asarray(ring.coords)[:, :2]
            a, b = pts[:-1], pts[1:]
            up = a[:, 1] <= b[:, 1]
            low, high = np.where(up[:, None], a, b), np.where(up[:, None], b, a)
            first = np.maximum(0, np.ceil((low[:, 1] - self.y0) / self.h - 0.5)).astype(np.int64)
            last = np.minimum(self.ny, np.ceil((high[:, 1] - self.y0) / self.h - 0.5)).astype(np.int64)
            count = np.maximum(0, last - first)
            total = int(count.sum())
            if not total:
                continue
            edge = np.repeat(np.arange(len(count)), count)
            row = np.arange(total) - np.repeat(np.cumsum(count) - count, count) + first[edge]
            lo, hi = low[edge], high[edge]
            y = self.y0 + (row + 0.5) * self.h
            x = lo[:, 0] + (hi[:, 0] - lo[:, 0]) * (y - lo[:, 1]) / (hi[:, 1] - lo[:, 1])
            col = np.clip(np.ceil((x - self.x0) / self.h - 0.5), 0, self.nx).astype(np.int64)
            np.add.at(flips, (row, col), 1)
        return np.cumsum(flips, axis=1)[:, : self.nx] % 2 == 1


def _box_mean(a, half, axis):
    n = a.shape[axis]
    total = np.cumsum(a, axis=axis, dtype=np.float64)
    total = np.concatenate([np.zeros_like(np.take(total, [0], axis=axis)), total], axis=axis)
    at = np.arange(n)
    high = np.take(total, np.minimum(at + half + 1, n), axis=axis)
    low = np.take(total, np.maximum(at - half, 0), axis=axis)
    return ((high - low) / (2 * half + 1)).astype(np.float32)


def _blur(a, sigma):
    """Three box blurs each way: close to a Gaussian of *sigma* cells."""
    half = max(1, int((math.sqrt(4 * sigma * sigma + 1) - 1) / 2 + 0.5))
    for _unused in range(3):
        a = _box_mean(_box_mean(a, half, 1), half, 0)
    return a


# Marching squares: the cell sides (0 bottom, 1 right, 2 top, 3 left) an
# outline joins, by which corners are inside (1, 2, 4, 8 counterclockwise).
_SIDES = {
    1: ((0, 3),), 14: ((0, 3),), 2: ((0, 1),), 13: ((0, 1),), 4: ((1, 2),), 11: ((1, 2),),
    8: ((2, 3),), 7: ((2, 3),), 3: ((3, 1),), 12: ((3, 1),), 6: ((0, 2),), 9: ((0, 2),),
}


def _outlines(grid, f):
    """The closed outlines of f > 0, as (n, 2) arrays."""
    ny, nx = f.shape
    pos = f > 0
    a, b, c, d = pos[:-1, :-1], pos[:-1, 1:], pos[1:, 1:], pos[1:, :-1]
    code = a + 2 * b + 4 * c + 8 * d
    rows, cols = np.nonzero((code > 0) & (code < 15))
    if not len(rows):
        return []
    codes = code[rows, cols]
    p = rows * nx + cols
    # An edge of the grid: 2 * point for the one to its right, + 1 up.
    side = np.stack([2 * p, 2 * (p + 1) + 1, 2 * (p + nx), 2 * p + 1], axis=1)
    links = []
    for value, joins in _SIDES.items():
        at = codes == value
        links += [side[at][:, list(j)] for j in joins]
    middle = (
        f[rows, cols] + f[rows, cols + 1] + f[rows + 1, cols + 1] + f[rows + 1, cols]
    ) > 0
    for value in (5, 10):  # two opposite corners: the middle decides which belong together
        for whole in (True, False):
            at = (codes == value) & (middle == whole)
            joins = ((0, 1), (2, 3)) if (value == 5) == whole else ((0, 3), (1, 2))
            links += [side[at][:, list(j)] for j in joins]
    links = np.concatenate(links)

    edges, ends = np.unique(links, return_inverse=True)
    ends = ends.reshape(-1, 2)
    flat = f.ravel()
    start = edges >> 1
    other = np.where(edges & 1, start + nx, start + 1)
    t = flat[start] / (flat[start] - flat[other])
    x, y = (start % nx).astype(np.float64), (start // nx).astype(np.float64)
    points = np.stack([
        grid.x0 + (x + 0.5 + np.where(edges & 1, 0.0, t)) * grid.h,
        grid.y0 + (y + 0.5 + np.where(edges & 1, t, 0.0)) * grid.h,
    ], axis=1)
    # Every point has two neighbours: the outlines are closed.
    order = np.argsort(np.concatenate([ends[:, 0], ends[:, 1]]), kind="stable")
    beside = np.concatenate([ends[:, 1], ends[:, 0]])[order].reshape(-1, 2).tolist()
    seen = bytearray(len(edges))
    rings = []
    for first in range(len(edges)):
        if seen[first]:
            continue
        ring, last, at = [], -1, first
        while not seen[at]:
            seen[at] = 1
            ring.append(at)
            one, two = beside[at]
            last, at = at, two if one == last else one
        if len(ring) >= 3:
            rings.append(points[ring])
    return rings


def _ring_area(ring):
    x, y = ring[:, 0] - ring[0, 0], ring[:, 1] - ring[0, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _polygon(rings):
    """The area of outlines that lie in each other: outside, hole, island."""
    from shapely import build_area, linearrings, multilinestrings

    return areas_only(build_area(multilinestrings([linearrings(r) for r in rings])))


def weighted_areas(regions, outline, width, least, fixed=EMPTY):
    """One new region per region of *regions* (highest priority first; where
    two overlap, the first counts). They don't overlap, and stay inside
    *outline* and out of *fixed*, the area that takes no part (water). *least*:
    the smallest loose piece and hole (mm2) of each."""
    count = len(regions)
    if not count or width <= 0 or all(r.is_empty for r in regions):
        return list(regions)
    grid = _Grid(outline.bounds, width)
    # Who holds each cell: 0 the map, k + 1 regions[k], 255 takes no part.
    on_map = grid.inside(outline)
    label = np.where(on_map, 0, 255).astype(np.uint8)
    for k in range(count - 1, -1, -1):
        if not regions[k].is_empty:
            label[grid.inside(regions[k]) & on_map] = k + 1
    if not fixed.is_empty:
        label[grid.inside(fixed)] = 255
    part = label != 255
    sigma = grid.sigma_mm / grid.h
    weight = _blur(part.astype(np.float32), sigma)
    known = weight > 0.02
    share, target = [], []
    for k in range(count + 1):
        own = label == k
        target.append(int(own.sum()))
        blurred = _blur(own.astype(np.float32), sigma)
        share.append(np.divide(blurred, weight, out=np.zeros_like(blurred), where=known))

    # Tilt the vote per element until its area is back near the original.
    bias = [0.0] * (count + 1)

    def best_other(k):
        rest = np.full(label.shape, -9.0, dtype=np.float32)
        for j in range(count + 1):
            if j != k:
                np.maximum(rest, share[j] + np.float32(bias[j]), out=rest)
        return rest

    for _sweep in range(3):
        for k in range(1, count + 1):
            if not target[k]:
                continue
            ahead = (share[k] - best_other(k))[part]
            low, high = -_BALANCE, _BALANCE
            for _step in range(9):
                middle = (low + high) / 2
                if np.count_nonzero(ahead + middle > 0) > target[k]:
                    high = middle
                else:
                    low = middle
            bias[k] = (low + high) / 2

    out = []
    for k in range(1, count + 1):
        rings = []
        if target[k]:
            f = np.where(known, share[k] + np.float32(bias[k]) - best_other(k), -1.0)
            # Exactly 0 would put an outline's point onto the next cell's.
            f[f == 0] = -1e-7
            rings = [r for r in _outlines(grid, f) if _ring_area(r) >= least[k - 1]]
        if not rings:
            out.append(EMPTY)
            continue
        region = minus(common(_polygon(rings), outline), fixed)
        out.append(simple(region, grid.h * 0.08))
    return out
