"""
Obstacle-aware path search for ER links — pure geometry, no Qt.

Implements rules R8..R10 of docs/ER_DIAGRAMS_ROUTING.md: a link never runs
through a table, and when its default path does, the cheapest clean
alternative is searched among four forms (straight, L, Z, U).

Points are (x, y) tuples, rectangles are (x0, y0, x1, y1) tuples.

The search is exact, not sampled. A path is described by two or three
coordinates (its anchors, plus the middle run of a Z or the outer run of a U).
Whether it hits a table only changes when one of those coordinates crosses the
edge of a table, so the edges cut each coordinate's range into cells inside
which every value is equivalent: testing one value per cell covers them all.
"""

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

Point = Tuple[float, float]
Rect = Tuple[float, float, float, float]
Path = List[Point]

GAP = 25.0             # preferred distance between a table and a U's outer run
CLEARANCE = 6.0        # room kept between a segment and a foreign table
TOUCH = 2.0            # below this a segment is considered to run through
MIN_END = 14.0         # shortest first/last segment (room for marker + arrow)
ANCHOR_MARGIN = 10.0   # anchors keep away from the corners of their edge
ANCHOR_SPACING = 12.0  # two anchors of one edge are never closer than this
STRAIGHT_MIN_OVERLAP = 20.0
U_REACH = 400.0        # how far out a U may go to get around the tables

FORM_STRAIGHT, FORM_L, FORM_Z, FORM_U = 0, 1, 2, 3

SIDES = ('left', 'right', 'top', 'bottom')


def is_lateral(side: str) -> bool:
    return side in ('left', 'right')


def span(r: Rect, side: str) -> Tuple[float, float]:
    """(start, end) of an edge along its own axis."""
    return (r[1], r[3]) if is_lateral(side) else (r[0], r[2])


def anchor(r: Rect, side: str, c: float) -> Point:
    """Point of `side` at coordinate `c` along that edge."""
    if side == 'left':
        return (r[0], c)
    if side == 'right':
        return (r[2], c)
    if side == 'top':
        return (c, r[1])
    return (c, r[3])


def coord_of(side: str, p: Point) -> float:
    """Coordinate of an anchor along its edge."""
    return p[1] if is_lateral(side) else p[0]


def side_at(r: Rect, p: Point, tol: float = 1.5) -> Optional[str]:
    """Edge of `r` the point lies on, or None."""
    in_x = r[0] - tol <= p[0] <= r[2] + tol
    in_y = r[1] - tol <= p[1] <= r[3] + tol
    if in_y and abs(p[0] - r[0]) <= tol:
        return 'left'
    if in_y and abs(p[0] - r[2]) <= tol:
        return 'right'
    if in_x and abs(p[1] - r[1]) <= tol:
        return 'top'
    if in_x and abs(p[1] - r[3]) <= tol:
        return 'bottom'
    return None


def out_dist(r: Rect, side: str, p: Point) -> float:
    """How far `p` stands outside `r`, measured along the normal of `side`."""
    if side == 'left':
        return r[0] - p[0]
    if side == 'right':
        return p[0] - r[2]
    if side == 'top':
        return r[1] - p[1]
    return p[1] - r[3]


def grow(r: Rect, pad: float) -> Rect:
    return (r[0] - pad, r[1] - pad, r[2] + pad, r[3] + pad)


def hits_any(path: Sequence[Point], rects: Sequence[Rect]) -> bool:
    """Does any segment of the axis-aligned `path` enter one of `rects`?"""
    for i in range(len(path) - 1):
        px, py = path[i]
        qx, qy = path[i + 1]
        lox, hix = (px, qx) if px < qx else (qx, px)
        loy, hiy = (py, qy) if py < qy else (qy, py)
        for r in rects:
            if lox < r[2] and hix > r[0] and loy < r[3] and hiy > r[1]:
                return True
    return False


def ends_ok(path: Sequence[Point], fs: str, ts: str, fr: Rect, tr: Rect) -> bool:
    """R6/R9 — both end segments leave their table outward, and are long
    enough to carry the marker and the arrow."""
    need = 1.0 if len(path) == 2 else MIN_END
    return (out_dist(fr, fs, path[1]) >= need and
            out_dist(tr, ts, path[-2]) >= need)


def is_clean(path: Sequence[Point], fs: str, ts: str, fr: Rect, tr: Rect,
             others: Iterable[Rect], pad: float = TOUCH) -> bool:
    """R8/R9 — the path runs through no foreign table, not through the inside
    of its own two tables, and its end segments are sound."""
    if not ends_ok(path, fs, ts, fr, tr):
        return False
    blockers = [grow(r, pad) for r in others] + [grow(fr, -1.0), grow(tr, -1.0)]
    return not hits_any(path, blockers)


def _cross(a: Point, b: Point, c: Point, d: Point) -> bool:
    """Proper crossing of two axis-aligned segments."""
    ah, ch = abs(a[1] - b[1]) < 0.5, abs(c[1] - d[1]) < 0.5
    av, cv = abs(a[0] - b[0]) < 0.5, abs(c[0] - d[0]) < 0.5
    if ah and cv:
        h, v = (a, b), (c, d)
    elif av and ch:
        h, v = (c, d), (a, b)
    else:
        return False
    hx0, hx1 = sorted((h[0][0], h[1][0]))
    vy0, vy1 = sorted((v[0][1], v[1][1]))
    return hx0 + 1 < v[0][0] < hx1 - 1 and vy0 + 1 < h[0][1] < vy1 - 1


def _overlap(a: Point, b: Point, c: Point, d: Point) -> bool:
    """Two collinear segments running on top of each other."""
    for ax in (0, 1):
        o = 1 - ax
        if abs(a[o] - b[o]) < 0.5 and abs(c[o] - d[o]) < 0.5 and abs(a[o] - c[o]) < 4:
            lo = max(min(a[ax], b[ax]), min(c[ax], d[ax]))
            hi = min(max(a[ax], b[ax]), max(c[ax], d[ax]))
            if hi - lo > 6:
                return True
    return False


def _bbox(path: Sequence[Point]) -> Rect:
    xs = [p[0] for p in path]
    ys = [p[1] for p in path]
    return (min(xs), min(ys), max(xs), max(ys))


def conflicts(path: Sequence[Point], other_paths: Iterable[Sequence[Point]],
              boxes: Optional[Sequence[Rect]] = None) -> int:
    """R5 — number of other links this path crosses or runs on top of.

    `boxes`, the bounding boxes of `other_paths`, skips the links that are
    nowhere near without looking at their segments.
    """
    n = 0
    bx0, by0, bx1, by1 = _bbox(path)
    for k, op in enumerate(other_paths):
        if boxes is not None:
            b = boxes[k]
            if b[0] > bx1 + 4 or b[2] < bx0 - 4 or b[1] > by1 + 4 or b[3] < by0 - 4:
                continue
        hit = False
        for i in range(len(path) - 1):
            for j in range(len(op) - 1):
                if (_cross(path[i], path[i + 1], op[j], op[j + 1]) or
                        _overlap(path[i], path[i + 1], op[j], op[j + 1])):
                    hit = True
                    break
            if hit:
                break
        n += hit
    return n


def cells(lo: float, hi: float, prefer: float, critical: Iterable[float],
          taken: Sequence[float] = (), margin: float = ANCHOR_MARGIN,
          limit: Optional[int] = None) -> List[float]:
    """One candidate coordinate per cell of [lo, hi], nearest to `prefer` first.

    `critical` are the coordinates at which a path may start or stop hitting
    something; they cut the range into cells of equivalent values. In each
    cell the value closest to `prefer` is kept. Cells within reach of an
    anchor already in use (`taken`) are dropped.
    """
    lo2, hi2 = lo + margin, hi - margin
    if lo2 > hi2:
        lo2 = hi2 = (lo + hi) / 2
    cuts = {lo2, hi2}
    for c in critical:
        if lo2 < c < hi2:
            cuts.add(c)
    for t in taken:
        for c in (t - ANCHOR_SPACING, t + ANCHOR_SPACING):
            if lo2 < c < hi2:
                cuts.add(c)
    cuts = sorted(cuts)
    out = []
    if len(cuts) == 1:
        out.append(cuts[0])
    for c0, c1 in zip(cuts, cuts[1:]):
        if c1 - c0 < 2:
            p = (c0 + c1) / 2
        else:
            p = min(max(prefer, c0 + 1), c1 - 1)
        if all(abs(p - t) >= ANCHOR_SPACING for t in taken):
            out.append(p)
    out.sort(key=lambda p: abs(p - prefer))
    return out[:limit] if limit else out


def _length(path: Sequence[Point]) -> float:
    return sum(abs(path[i + 1][0] - path[i][0]) + abs(path[i + 1][1] - path[i][1])
               for i in range(len(path) - 1))


# ----------------------------------------------------------------------
# Path builders
# ----------------------------------------------------------------------

def l_path(fr: Rect, tr: Rect, fs: str, ts: str, a: float, b: float) -> Path:
    fp, tp = anchor(fr, fs, a), anchor(tr, ts, b)
    corner = (tp[0], fp[1]) if is_lateral(fs) else (fp[0], tp[1])
    return [fp, corner, tp]


def z_path(fr: Rect, tr: Rect, fs: str, ts: str, a: float, b: float, m: float) -> Path:
    fp, tp = anchor(fr, fs, a), anchor(tr, ts, b)
    if is_lateral(fs):
        return [fp, (m, fp[1]), (m, tp[1]), tp]
    return [fp, (fp[0], m), (tp[0], m), tp]


def u_path(fr: Rect, tr: Rect, side: str, a: float, b: float, o: float) -> Path:
    fp, tp = anchor(fr, side, a), anchor(tr, side, b)
    if is_lateral(side):
        return [fp, (o, fp[1]), (o, tp[1]), tp]
    return [fp, (fp[0], o), (tp[0], o), tp]


# ----------------------------------------------------------------------
# Candidate generation, one generator per form
# ----------------------------------------------------------------------

# Distance kept from another link when a path is aimed past it (R5)
LINK_CLEARANCE = 12


class _Ctx:
    def __init__(self, fr, tr, others, prefer, taken, pad, other_paths=(), wide=False):
        # `wide`: second-chance search — more candidates are kept per form
        self.k = 3 if wide else 1
        self.fr, self.tr = fr, tr
        self.prefer = prefer
        self.taken = taken
        self.pad = pad
        self.own = [grow(fr, -1.0), grow(tr, -1.0)]
        self.box = (min(fr[0], tr[0]), min(fr[1], tr[1]),
                    max(fr[2], tr[2]), max(fr[3], tr[3]))
        self.all = [grow(r, pad) for r in others]
        # Straight, L and Z never leave the box around the two tables
        self.near = self.within(self.box)
        self.near_x, self.near_y = self.critical(self.near)
        # The other links cut the ranges as well: a candidate on each side of
        # every segment standing in the way, clear of it
        for op in other_paths:
            for (px, py), (qx, qy) in zip(op, op[1:]):
                if abs(px - qx) < 0.5:
                    self.near_x.update((px - LINK_CLEARANCE, px + LINK_CLEARANCE))
                    self.near_y.update((py, qy))
                else:
                    self.near_y.update((py - LINK_CLEARANCE, py + LINK_CLEARANCE))
                    self.near_x.update((px, qx))

    def within(self, box: Rect) -> List[Rect]:
        """Foreign tables (already grown by the clearance) reaching into `box`."""
        return [r for r in self.all
                if r[0] < box[2] and r[2] > box[0] and r[1] < box[3] and r[3] > box[1]]

    def critical(self, rects: Sequence[Rect]):
        """Coordinates where a path may start or stop hitting something."""
        xs, ys = set(), set()
        for r in rects:
            xs.update((r[0], r[2]))
            ys.update((r[1], r[3]))
        for r in (self.fr, self.tr):
            xs.update((r[0], r[2], r[0] - MIN_END, r[2] + MIN_END))
            ys.update((r[1], r[3], r[1] - MIN_END, r[3] + MIN_END))
        return xs, ys

    def pref(self, end: str, side: str) -> float:
        r = self.fr if end == 'f' else self.tr
        lo, hi = span(r, side)
        return self.prefer.get((end, side), (lo + hi) / 2)

    def used(self, end: str, side: str) -> Sequence[float]:
        return self.taken.get((end, side), ())

    def anchors(self, end: str, side: str, xs, ys, limit=None) -> List[float]:
        r = self.fr if end == 'f' else self.tr
        return cells(*span(r, side), self.pref(end, side),
                     ys if is_lateral(side) else xs, self.used(end, side),
                     limit=limit)

    def ok(self, path, fs, ts, rects) -> bool:
        return (ends_ok(path, fs, ts, self.fr, self.tr) and
                not hits_any(path, rects) and not hits_any(path, self.own))


def _straight_sides(fr: Rect, tr: Rect):
    """Yield (fs, ts, lo, hi) for each axis on which the tables face each other."""
    lo, hi = max(fr[1], tr[1]), min(fr[3], tr[3])
    if hi - lo >= STRAIGHT_MIN_OVERLAP:
        if (tr[0] + tr[2]) > (fr[0] + fr[2]):
            yield 'right', 'left', lo, hi
        else:
            yield 'left', 'right', lo, hi
    lo, hi = max(fr[0], tr[0]), min(fr[2], tr[2])
    if hi - lo >= STRAIGHT_MIN_OVERLAP:
        if (tr[1] + tr[3]) > (fr[1] + fr[3]):
            yield 'bottom', 'top', lo, hi
        else:
            yield 'top', 'bottom', lo, hi


def _gen_straight(c: _Ctx, only):
    for fs, ts, lo, hi in _straight_sides(c.fr, c.tr):
        if only and (fs, ts) != only:
            continue
        prefer = c.prefer.get(('f', fs), c.prefer.get(('t', ts), (lo + hi) / 2))
        taken = list(c.used('f', fs)) + list(c.used('t', ts))
        crit = c.near_y if is_lateral(fs) else c.near_x
        for x in cells(lo, hi, prefer, crit, taken):
            path = [anchor(c.fr, fs, x), anchor(c.tr, ts, x)]
            if c.ok(path, fs, ts, c.near):
                yield abs(x - prefer), path, fs, ts


def _gen_l(c: _Ctx, only):
    for fs in SIDES:
        for ts in SIDES:
            if is_lateral(fs) == is_lateral(ts):
                continue
            if only and (fs, ts) != only:
                continue
            pa, pb = c.pref('f', fs), c.pref('t', ts)
            a_list = c.anchors('f', fs, c.near_x, c.near_y)
            b_list = c.anchors('t', ts, c.near_x, c.near_y)
            if not a_list or not b_list:
                continue
            # The corner must be able to stand outside both tables: how far
            # out it stands only grows with one anchor at each end, so the
            # extreme anchors tell whether this pair of sides can work at all.
            if not any(ends_ok(l_path(c.fr, c.tr, fs, ts, a, b), fs, ts, c.fr, c.tr)
                       for a in (min(a_list), max(a_list))
                       for b in (min(b_list), max(b_list))):
                continue
            # Sliding the anchors of the current L is preferred to the other
            # L: the sides were chosen for a reason (R3.2), and keeping them
            # leaves the distribution of both edges untouched.
            moved = 0.0 if (('f', fs) in c.prefer and ('t', ts) in c.prefer) else 1e6
            for a in a_list:
                for b in b_list:
                    path = l_path(c.fr, c.tr, fs, ts, a, b)
                    if c.ok(path, fs, ts, c.near):
                        yield moved + abs(a - pa) + abs(b - pb), path, fs, ts


def _gen_z(c: _Ctx, only):
    fr, tr = c.fr, c.tr
    combos = []
    if tr[0] - fr[2] >= 2 * MIN_END:
        combos.append(('right', 'left', fr[2] + MIN_END, tr[0] - MIN_END))
    if fr[0] - tr[2] >= 2 * MIN_END:
        combos.append(('left', 'right', tr[2] + MIN_END, fr[0] - MIN_END))
    if tr[1] - fr[3] >= 2 * MIN_END:
        combos.append(('bottom', 'top', fr[3] + MIN_END, tr[1] - MIN_END))
    if fr[1] - tr[3] >= 2 * MIN_END:
        combos.append(('top', 'bottom', tr[3] + MIN_END, fr[1] - MIN_END))
    for fs, ts, lo, hi in combos:
        if only and (fs, ts) != only:
            continue
        pa, pb = c.pref('f', fs), c.pref('t', ts)
        mid = (lo + hi) / 2
        a_list = c.anchors('f', fs, c.near_x, c.near_y, limit=6 * c.k)
        b_list = c.anchors('t', ts, c.near_x, c.near_y, limit=6 * c.k)
        crit = c.near_x if is_lateral(fs) else c.near_y
        for m in cells(lo, hi, mid, crit, margin=0, limit=8 * c.k):
            for a in a_list:
                for b in b_list:
                    path = z_path(fr, tr, fs, ts, a, b, m)
                    if c.ok(path, fs, ts, c.near):
                        yield abs(a - pa) + abs(b - pb) + abs(m - mid) * 0.5, path, fs, ts


def _gen_u(c: _Ctx, only):
    fr, tr = c.fr, c.tr
    bx0, by0, bx1, by1 = c.box
    for side in SIDES:
        if only and (side, side) != only:
            continue
        # The outer run lies beyond both tables, within U_REACH of them
        if side == 'top':
            lo, hi = by0 - U_REACH, by0 - MIN_END
            base, box = by0 - GAP, (bx0, lo, bx1, by1)
        elif side == 'bottom':
            lo, hi = by1 + MIN_END, by1 + U_REACH
            base, box = by1 + GAP, (bx0, by0, bx1, hi)
        elif side == 'left':
            lo, hi = bx0 - U_REACH, bx0 - MIN_END
            base, box = bx0 - GAP, (lo, by0, bx1, by1)
        else:
            lo, hi = bx1 + MIN_END, bx1 + U_REACH
            base, box = bx1 + GAP, (bx0, by0, hi, by1)
        pa, pb = c.pref('f', side), c.pref('t', side)
        tight = c.within(box)
        # A U is a detour: give it the same breathing room around the tables
        # it goes round as around its own (GAP), and only hug them when there
        # is no other way.
        roomy = [grow(r, GAP - c.pad) for r in tight] if GAP > c.pad else tight
        found = False
        for rects in (roomy, tight):
            xs, ys = c.critical(rects)
            a_list = c.anchors('f', side, xs, ys, limit=5)
            b_list = c.anchors('t', side, xs, ys, limit=5)
            crit = xs if is_lateral(side) else ys
            for o in cells(lo, hi, base, crit, margin=0):
                for a in a_list:
                    for b in b_list:
                        path = u_path(fr, tr, side, a, b, o)
                        if c.ok(path, side, side, rects):
                            yield (abs(o - base) + abs(a - pa) + abs(b - pb),
                                   path, side, side)
                            found = True
                            break
                    if found:
                        break
                if found:
                    break  # the nearest clean run on this side is enough
            if found or rects is tight:
                break


_GENERATORS = {FORM_STRAIGHT: _gen_straight, FORM_L: _gen_l,
               FORM_Z: _gen_z, FORM_U: _gen_u}


def find_route(fr: Rect, tr: Rect, others: Iterable[Rect],
               prefer: Dict[Tuple[str, str], float],
               taken: Dict[Tuple[str, str], Sequence[float]],
               other_paths: Sequence[Sequence[Point]],
               forms: Sequence[int],
               only: Optional[Tuple[str, str]] = None,
               pad: float = CLEARANCE,
               explored: Optional[set] = None):
    """Cheapest clean path between two tables, or None.

    `forms` lists the allowed forms by decreasing preference (R1). A form
    further down the list wins only when it saves at least as many conflicts
    with other links (R5) as the ranks it loses.

    `prefer` / `taken` are keyed by (end, side) with end in 'f' / 't': the
    anchor coordinate to stay close to, and the coordinates already in use.
    `only` restricts the search to one pair of sides. `explored`, when given,
    collects the forms that were actually tried — a search that never reached
    the U only looked at the tables standing between the two ends.

    Returns (score, form, from_side, to_side, path); the score is the rank of
    the form in `forms` plus the number of conflicts, 0 being a perfect path.
    """
    other_paths = list(other_paths)
    boxes = [_bbox(op) for op in other_paths]

    def search(ctx, keep):
        best = None
        for rank, form in enumerate(forms):
            if best is not None and best[0] <= rank:
                break  # no later form can score better
            if explored is not None:
                explored.add(form)
            cands = sorted(_GENERATORS[form](ctx, only),
                           key=lambda t: (t[0], _length(t[1])))[:keep]
            form_best = None
            for dev, path, fs, ts in cands:
                key = (conflicts(path, other_paths, boxes), dev)
                if form_best is None or key < form_best[0]:
                    form_best = (key, path, fs, ts)
                    if key[0] == 0:
                        break
            if form_best is None:
                continue
            score = rank + form_best[0][0]
            if best is None or score < best[0]:
                best = (score, form, form_best[2], form_best[3], form_best[1])
        return best

    best = search(_Ctx(fr, tr, others, prefer, taken, pad), 10)
    if best is not None and best[0] > forms.index(best[1]):
        # The best path crosses other links. The first search only knows the
        # tables; look again with a candidate on each side of the links
        # standing between the two ends — passing under a link instead of
        # through it is often all it takes.
        box = _Ctx(fr, tr, others, prefer, taken, pad).box
        close = [op for op, b in zip(other_paths, boxes)
                 if b[0] <= box[2] and b[2] >= box[0] and b[1] <= box[3] and b[3] >= box[1]]
        again = search(_Ctx(fr, tr, others, prefer, taken, pad, close, wide=True), 80)
        if again is not None and again[0] < best[0]:
            best = again
    return best
