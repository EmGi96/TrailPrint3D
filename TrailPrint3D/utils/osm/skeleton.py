"""Straight skeleton of a building footprint, for roofs on any outline.

Every edge of the outline moves inward at the same speed; the areas the edges
sweep are the planes of the roof. This follows the moving outline (the
wavefront) from event to event:

  - edge events: an edge shrinks to a point and its neighbours meet
  - split events: an inward (reflex) corner hits an edge and cuts the
    wavefront in two, or joins a courtyard to the outline
  - zero-width spikes are trimmed back to where the outline still has width

Each step between two events adds one planar strip per wavefront edge. The
strips share vertex ids, so the roof closes up without welding. Callers still
check the finished solid and use a simpler roof if anything is off.

Same method as src/engine/skeleton.ts in the web app. Pure Python, no bpy.
"""

import math

_EPS = 1e-7
_MEET = 1e-6  # two wavefront points this close are one (outline scaled to size 1)
# The work grows with the cube of the corner count.
MAX_VERTS = 400


class SkelLine:
    """One edge of the outline: start (ax, ay), direction (dx, dy), inward
    normal (nx, ny) and length."""

    __slots__ = ("ax", "ay", "dx", "dy", "nx", "ny", "len")

    def __init__(self, ax, ay, dx, dy, nx, ny, length):
        self.ax, self.ay = ax, ay
        self.dx, self.dy = dx, dy
        self.nx, self.ny = nx, ny
        self.len = length


class Skeleton:
    """verts: [x, y, t], the outline's own corners first (t = 0, in ring
        order); t is how far the outline had moved inward at that point.
    pieces: (line, ids) roof strips, counter-clockwise seen from above.
    lines: the outline's edges; edge i runs from corner i to the next one.
    ends: (line, apex id) of the edges whose face is a triangle closing a
        ridge -- these can become a gable.
    t_max: the largest t, where the highest ridge is.
    """

    __slots__ = ("verts", "pieces", "lines", "ends", "t_max")

    def __init__(self, verts, pieces, lines, ends, t_max):
        self.verts = verts
        self.pieces = pieces
        self.lines = lines
        self.ends = ends
        self.t_max = t_max


class _Vert:
    """A corner of the wavefront, between the edges lin and lout."""

    __slots__ = ("x", "y", "vx", "vy", "lin", "lout", "prev", "next", "id", "alive", "reflex")

    def __init__(self, x, y, lin, lout, vid):
        self.x, self.y = x, y
        self.vx = self.vy = 0.0
        self.lin, self.lout = lin, lout
        self.prev = self.next = None
        self.id = vid
        self.alive = True
        self.reflex = False


def clean_rings(rings, tol):
    """Drop repeated points, points on a straight line and spikes. Returns
    None if the outline itself is gone; a courtyard that vanishes is left out."""
    out = []
    for ring in rings:
        r = list(ring)
        changed = True
        while changed and len(r) >= 3:
            changed = False
            i = 0
            while i < len(r) and len(r) >= 3:
                a, b, c = r[i - 1], r[i], r[(i + 1) % len(r)]
                abx, aby = b[0] - a[0], b[1] - a[1]
                bcx, bcy = c[0] - b[0], c[1] - b[1]
                lab, lbc = math.hypot(abx, aby), math.hypot(bcx, bcy)
                if (
                    lab < tol
                    or lbc < tol
                    or abs(abx * bcy - aby * bcx) < tol * tol * 0.01 + 1e-9 * lab * lbc
                ):
                    r.pop(i)
                    changed = True
                else:
                    i += 1
        if len(r) >= 3:
            out.append(r)
        elif not out:
            return None
    return out or None


class _Wavefront:
    def __init__(self, rings, size, ox, oy):
        self.verts = []
        self.parent = []
        self.lines = []
        self.alive = []
        self.pieces = []
        self.ends = []
        self.split_lines = set()
        self.degenerate = False
        start = 0
        for ring in rings:
            n = len(ring)
            pts = [((x - ox) / size, (y - oy) / size) for x, y in ring]
            vs = []
            for i, (ax, ay) in enumerate(pts):
                bx, by = pts[(i + 1) % n]
                dx, dy = bx - ax, by - ay
                length = math.hypot(dx, dy)
                if length < _EPS:
                    self.degenerate = True
                    return
                dx, dy = dx / length, dy / length
                self.lines.append(SkelLine(ax, ay, dx, dy, -dy, dx, length))
                vs.append(_Vert(ax, ay, start + (i - 1) % n, start + i, self.new_vert(ax, ay, 0.0)))
            for i, v in enumerate(vs):
                v.prev, v.next = vs[i - 1], vs[(i + 1) % n]
            self.alive.extend(vs)
            start += n

    # -- vertex ids, merged where wavefront points meet ----------------------

    def new_vert(self, x, y, t):
        self.verts.append([x, y, t])
        self.parent.append(len(self.parent))
        return len(self.verts) - 1

    def find(self, i):
        parent = self.parent
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)

    # -- wavefront corners ---------------------------------------------------

    def live(self):
        self.alive = [v for v in self.alive if v.alive]
        return self.alive

    def turn(self, v):
        """Cross and dot product of the two edge directions at a corner."""
        a, b = self.lines[v.lin], self.lines[v.lout]
        return a.dx * b.dy - a.dy * b.dx, a.dx * b.dx + a.dy * b.dy

    def set_velocity(self, v):
        a, b = self.lines[v.lin], self.lines[v.lout]
        det = a.nx * b.ny - a.ny * b.nx
        v.reflex = det < -1e-12
        if abs(det) < 1e-12:
            v.vx, v.vy = a.nx, a.ny
            return a.nx * b.nx + a.ny * b.ny >= 0
        v.vx = (b.ny - a.ny) / det
        v.vy = (a.nx - b.nx) / det
        return True

    def collapse(self, u):
        """Join u with u.next: the edge between them is gone."""
        w = u.next
        gone = u.lout
        self.union(u.id, w.id)
        u.id = self.find(u.id)
        u.x, u.y = (u.x + w.x) / 2, (u.y + w.y) / 2
        u.lout = w.lout
        u.next = w.next
        w.next.prev = u
        w.alive = False
        if u.next is u:
            u.alive = False
        elif self.turn(u)[1] < -0.94:
            self.ends.append((gone, u.id))

    def _edge_events(self):
        changed = False
        for u in self.live():
            if not u.alive:
                continue
            w = u.next
            meet = math.hypot(u.x - w.x, u.y - w.y) < _MEET
            if w is u or w.next is u:
                # A point or a doubled segment: a finished ridge.
                if w is not u and meet:
                    self.union(u.id, w.id)
                w.alive = u.alive = False
                changed = True
            elif meet:
                self.collapse(u)
                changed = True
        return changed

    def _trim_spikes(self):
        changed = False
        for u in self.live():
            if not u.alive:
                continue
            cross, dot = self.turn(u)
            if abs(cross) >= 1e-9 or dot >= 0:
                continue
            # Tip of a zero-width spike: trim back to the nearer neighbour.
            p, q = u.prev, u.next
            dp = math.hypot(p.x - u.x, p.y - u.y)
            dq = math.hypot(q.x - u.x, q.y - u.y)
            u.alive = False
            p.next, q.prev = q, p
            if abs(dp - dq) >= _MEET:  # else p and q meet: an edge event
                if dq < dp:
                    q.lin = u.lin
                else:
                    p.lout = u.lout
            changed = True
        return changed

    def _split_event(self):
        """Cut the wavefront at the first reflex corner lying on another edge."""
        vs = self.live()
        for r in vs:
            if self.turn(r)[0] >= -1e-12:
                continue
            for x in vs:
                y = x.next
                if x is r or y is r:
                    continue
                e = self.lines[x.lout]
                rx, ry = r.x - x.x, r.y - x.y
                if abs(rx * e.nx + ry * e.ny) > _MEET:
                    continue
                along = rx * e.dx + ry * e.dy
                if not -_MEET <= along <= (y.x - x.x) * e.dx + (y.y - x.y) * e.dy + _MEET:
                    continue
                a = _Vert(r.x, r.y, x.lout, r.lout, r.id)
                b = _Vert(r.x, r.y, r.lin, x.lout, r.id)
                a.prev, a.next = x, r.next
                b.prev, b.next = r.prev, y
                x.next = r.next.prev = a
                r.prev.next = y.prev = b
                r.alive = False
                self.alive += [a, b]
                self.split_lines.add(x.lout)
                return True
        return False

    def settle(self):
        """Repair the wavefront after it moved. False if it got into a state
        this can't handle."""
        guard = 0
        # Only look for a later kind of event once the earlier ones are done,
        # so every collapsing end is seen.
        while self._edge_events() or self._trim_spikes() or self._split_event():
            guard += 1
            # Each repair removes a corner or splits at one: far more rounds
            # than corners means it is going in circles.
            if guard > 3 * len(self.live()) + 20:
                return False
        # Drop wavefronts with no area left.
        seen = set()
        for v in self.live():
            if v in seen:
                continue
            cycle = []
            c = v
            while True:
                cycle.append(c)
                seen.add(c)
                c = c.next
                if c is v:
                    break
                if len(cycle) > len(self.alive):
                    return False
            area = sum(p.x * p.next.y - p.next.x * p.y for p in cycle)
            if len(cycle) < 3 or abs(area) < 1e-10:
                for p in cycle:
                    p.alive = False
        return all([self.set_velocity(v) for v in self.live()])

    def next_event(self, vs):
        """How long until the next edge or split event (inf if none)."""
        tau = math.inf
        edges = []
        for x in vs:
            y, e = x.next, self.lines[x.lout]
            length = (y.x - x.x) * e.dx + (y.y - x.y) * e.dy
            rate = (y.vx - x.vx) * e.dx + (y.vy - x.vy) * e.dy
            if rate < -1e-12:
                tau = min(tau, max(0.0, -length / rate))
            edges.append((x, y, e.nx, e.ny, e.dx, e.dy))
        for r in vs:
            if not r.reflex:
                continue
            rx, ry, rvx, rvy = r.x, r.y, r.vx, r.vy
            for x, y, nx, ny, dx, dy in edges:
                rate = 1 - (rvx * nx + rvy * ny)
                if rate <= 1e-12:
                    continue
                s = (rx - x.x) * nx + (ry - x.y) * ny
                if s < -1e-9 or s >= tau * rate or x is r or y is r:
                    continue
                tt = max(0.0, s) / rate
                hx, hy = rx + rvx * tt, ry + rvy * tt
                ax, ay = x.x + x.vx * tt, x.y + x.vy * tt
                along = (hx - ax) * dx + (hy - ay) * dy
                if along < -1e-9:
                    continue
                bx, by = y.x + y.vx * tt, y.y + y.vy * tt
                if along <= (bx - ax) * dx + (by - ay) * dy + 1e-9:
                    tau = tt
        return tau

    def advance(self, vs, tau, t):
        """Move the wavefront by tau to time t and add this step's strips.
        False if it can't be repaired afterwards."""
        bottom = {v: v.id for v in vs}
        for v in vs:
            v.x += v.vx * tau
            v.y += v.vy * tau
            v.id = self.new_vert(v.x, v.y, t)
        step_ids = [v.id for v in vs]
        strips = [(v.lout, [bottom[v], bottom[v.next], v.next.id, v.id]) for v in vs]
        self.pieces += strips
        if not self.settle():
            return False

        verts, find = self.verts, self.find
        # Points of this step on the same spot are one (a tiny step, or two
        # events meeting), else they'd leave a hairline seam.
        by_x = sorted(step_ids, key=lambda i: verts[i][0])
        for n, i in enumerate(by_x):
            xi, yi = verts[i][0], verts[i][1]
            for j in by_x[n + 1 :]:
                if verts[j][0] - xi >= _MEET:
                    break
                if math.hypot(verts[j][0] - xi, verts[j][1] - yi) < _MEET:
                    self.union(i, j)
        # A point of this step lying inside a strip's top edge belongs to it.
        points = [(find(i), verts[i][0], verts[i][1]) for i in step_ids]
        for _line, ids in strips:
            ax, ay, _ = verts[ids[3]]
            bx, by, _ = verts[ids[2]]
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy)
            if length < _EPS:
                continue
            dx, dy = dx / length, dy / length
            done = {find(ids[3]), find(ids[2])}
            inner = []
            for vid, x, y in points:
                if abs((x - ax) * dy - (y - ay) * dx) >= _MEET or vid in done:
                    continue
                s = (x - ax) * dx + (y - ay) * dy
                if _MEET < s < length - _MEET:
                    inner.append((s, vid))
                    done.add(vid)
            inner.sort(reverse=True)  # the top edge runs from b back to a
            ids[3:3] = [vid for _s, vid in inner]
        return True


def straight_skeleton(rings, breaks=(), max_verts=MAX_VERTS):
    """Straight skeleton of *rings* (from clean_rings: the outline
    counter-clockwise, then courtyards clockwise). Every strip is also cut at
    the *breaks* (distances from the outline), so that a roof that bends there
    stays planar per strip. Returns a Skeleton, or None if the outline is too
    detailed or too degenerate."""
    flat = [p for ring in rings for p in ring]
    if not 3 <= len(flat) <= max_verts:
        return None
    # Scaled to size 1, so the tolerances are relative.
    min_x, max_x = min(p[0] for p in flat), max(p[0] for p in flat)
    min_y, max_y = min(p[1] for p in flat), max(p[1] for p in flat)
    size = math.hypot(max_x - min_x, max_y - min_y)
    if not size > 0:
        return None
    ox, oy = (min_x + max_x) / 2, (min_y + max_y) / 2
    breaks = sorted(b / size for b in breaks if b / size > _EPS)

    front = _Wavefront(rings, size, ox, oy)
    if front.degenerate or not front.settle():
        return None
    t = 0.0
    steps_left = 4 * len(flat) + len(breaks) + 20
    while vs := list(front.live()):
        steps_left -= 1
        if steps_left < 0:
            return None
        tau = front.next_event(vs)
        for b in breaks:
            if b > t + 1e-9:
                tau = min(tau, b - t)
                break
        if not math.isfinite(tau):
            return None
        t += tau
        if not front.advance(vs, tau, t):
            return None

    find = front.find
    verts = [[x * size + ox, y * size + oy, vt * size] for x, y, vt in front.verts]
    for v, (x, y) in zip(verts, flat):
        v[0], v[1] = x, y
    pieces = []
    for line, ids in front.pieces:
        ids = [find(i) for i in ids]
        ids = [vid for n, vid in enumerate(ids) if vid != ids[n - 1]]
        if len(ids) >= 3:
            pieces.append((line, ids))
    for ln in front.lines:
        ln.ax, ln.ay, ln.len = ln.ax * size + ox, ln.ay * size + oy, ln.len * size
    ends = [(line, find(apex)) for line, apex in front.ends]
    apexes = [apex for _line, apex in ends]
    ends = [
        (line, apex)
        for line, apex in ends
        if line not in front.split_lines and apexes.count(apex) == 1
    ]
    return Skeleton(verts, pieces, front.lines, ends, max(v[2] for v in verts))
