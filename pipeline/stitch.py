"""Partial floor plans stitched into whole floors.

Large buildings are drawn in pieces: an overall plan at a small scale (1/16" = 1'-0")
and partial plans of each area at a larger one (1/8", "AREA A / B / C"). The partial plans
carry the detail (every door swing, every room tag); the overall plan shows how they fit.

Each partial plan is placed by sliding it over the overall plan until its walls land on
the overall plan's walls (votes from pairs of walls of the same length and direction,
then checked by how much of the partial's wall length lies on an overall wall). Without
an overall plan, partials are placed against each other where they overlap.

  stitch(parts, base=None) -> (floor or None, notes)
"""
import math
from collections import Counter

BIN = 0.2                 # offsets are voted in 20 cm bins
MIN_LEN = 1.5             # walls shorter than this don't vote
ON_WALL_M = 0.3           # a wall lies on another within 30 cm (centrelines of two drawings)
MIN_FIT = 0.6             # where the plans overlap, 60% of the partial's walls must match
MIN_FIT_PIECES = 0.85      # without an overall plan only a small overlap to go on: be stricter
MIN_MATCH_M = 6.0         # and at least 6 m of wall must match,
MIN_BOTH_M = 2.0          # at least 2 m of it in each direction
CELL = 2.0                # occupancy cells for "does the other plan show anything here"


def _axis(w):
    (x1, y1), (x2, y2) = w["start"], w["end"]
    if abs(y2 - y1) <= 0.035 * abs(x2 - x1):
        return "h", min(x1, x2), max(x1, x2), (y1 + y2) / 2
    if abs(x2 - x1) <= 0.035 * abs(y2 - y1):
        return "v", min(y1, y2), max(y1, y2), (x1 + x2) / 2
    return None


def _axes(walls, min_len=0.0):
    out = []
    for w in walls:
        a = _axis(w)
        if a and a[2] - a[1] >= min_len:
            out.append(a)
    return out


def _covered(a, others, dx=0.0, dy=0.0, tol=ON_WALL_M):
    """Length of axis wall a (shifted by dx, dy) that lies on any of others."""
    kind, lo, hi, c = a
    lo, hi, c = (lo + dx, hi + dx, c + dy) if kind == "h" else (lo + dy, hi + dy, c + dx)
    spans = sorted((max(lo, o[1]), min(hi, o[2])) for o in others
                   if o[0] == kind and abs(o[3] - c) <= tol and o[1] < hi and o[2] > lo)
    total, end = 0.0, lo
    for s, e in spans:
        s = max(s, end)
        if e > s:
            total += e - s
            end = e
    return total


class _Index:
    """Axis walls bucketed by kind and position across, for quick 'what's near this line'."""
    def __init__(self, axes):
        self.b = {}
        for a in axes:
            self.b.setdefault((a[0], math.floor(a[3])), []).append(a)
        self.occ = set()
        for kind, lo, hi, c in axes:
            for s in range(math.floor(lo / CELL), math.floor(hi / CELL) + 1):
                cx, cy = (s, math.floor(c / CELL)) if kind == "h" else (math.floor(c / CELL), s)
                self.occ |= {(cx + ex, cy + ey) for ex in (-1, 0, 1) for ey in (-1, 0, 1)}

    def near(self, kind, c):
        k = math.floor(c)
        return self.b.get((kind, k - 1), []) + self.b.get((kind, k), []) + self.b.get((kind, k + 1), [])


def score(part_axes, index, dx, dy):
    """(length that lands on the other plan's walls, length that lands where the other plan
    has walls but not these: a sign of the wrong place, and the smaller of the matched
    lengths across and along: a real fit matches walls running both ways)."""
    cov = clash = 0.0
    by_kind = {"h": 0.0, "v": 0.0}
    for a in part_axes:
        kind, lo, hi, c = a
        cc = c + (dy if kind == "h" else dx)
        got = _covered(a, index.near(kind, cc), dx, dy)
        cov += got
        by_kind[kind] += got
        lo2, hi2 = (lo + dx, hi + dx) if kind == "h" else (lo + dy, hi + dy)
        mid = (lo2 + hi2) / 2
        cell = (math.floor(mid / CELL), math.floor(cc / CELL)) if kind == "h" else (math.floor(cc / CELL), math.floor(mid / CELL))
        if cell in index.occ:
            clash += (hi - lo) - got
    return cov, clash, min(by_kind.values())


def register(part_walls, base_walls, min_fit=None):
    """(dx, dy, fit) that places the partial on the base, or None. fit: the share of the
    partial's walls that match where the two plans overlap."""
    P, B = _axes(part_walls, MIN_LEN), _axes(base_walls, MIN_LEN)
    if not P or not B:
        return None
    votes = Counter()
    by_kind = {"h": [b for b in B if b[0] == "h"], "v": [b for b in B if b[0] == "v"]}
    for p in P:
        lp = p[2] - p[1]
        for b in by_kind[p[0]]:
            lb = b[2] - b[1]
            if abs(lp - lb) > max(0.25, 0.04 * lp):
                continue
            along = ((b[1] - p[1]) + (b[2] - p[2])) / 2
            across = b[3] - p[3]
            dx, dy = (along, across) if p[0] == "h" else (across, along)
            votes[(round(dx / BIN), round(dy / BIN))] += min(lp, lb)
    if not votes:
        return None
    P_all, index = _axes(part_walls, 0.5), _Index(_axes(base_walls, 0.3))
    best = None
    for (bx, by), _ in votes.most_common(40):
        # the true shift is within a bin of the vote: try the neighbourhood finely
        for ex in (-0.1, 0.0, 0.1):
            for ey in (-0.1, 0.0, 0.1):
                dx, dy = bx * BIN + ex, by * BIN + ey
                cov, clash, both = score(P_all, index, dx, dy)
                if both < MIN_BOTH_M:
                    continue
                s = cov - 2 * clash
                if best is None or s > best[0]:
                    best = (s, dx, dy, cov, clash)
    if not best:
        return None
    _, dx, dy, cov, clash = best
    f = cov / (cov + clash) if cov + clash else 0.0
    return (dx, dy, f) if f >= (min_fit or MIN_FIT) and cov >= MIN_MATCH_M else None


# ------------------------------------------------------------------ merging
def _shift(floor, dx, dy):
    def m(p):
        return [round(p[0] + dx, 3), round(p[1] + dy, 3)]
    out = dict(floor)
    out["walls"] = [dict(w, start=m(w["start"]), end=m(w["end"])) for w in floor["walls"]]
    out["rooms"] = [dict(r, outline=[m(p) for p in r["outline"]]) for r in floor["rooms"]]
    out["junctions"] = [dict(j, point=m(j["point"])) for j in floor.get("junctions", [])]
    out["openings"] = [dict(o) for o in floor["openings"]]
    return out


def _extent(floor, shrink=0.0):
    xs = [p[0] for w in floor["walls"] for p in (w["start"], w["end"])]
    ys = [p[1] for w in floor["walls"] for p in (w["start"], w["end"])]
    return (min(xs) + shrink, min(ys) + shrink, max(xs) - shrink, max(ys) - shrink)


def _inside(pt, box):
    return box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]


def _length(w):
    return math.dist(w["start"], w["end"])


def _area(pts):
    return abs(sum(pts[i][0] * pts[i - 1][1] - pts[i - 1][0] * pts[i][1] for i in range(len(pts)))) / 2


def _centroid(pts):
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _cells(walls, dilate=1):
    occ = set()
    for w in walls:
        L = _length(w)
        n = max(int(L / (CELL / 2)), 1)
        for i in range(n + 1):
            x = w["start"][0] + (w["end"][0] - w["start"][0]) * i / n
            y = w["start"][1] + (w["end"][1] - w["start"][1]) * i / n
            cx, cy = math.floor(x / CELL), math.floor(y / CELL)
            for ex in range(-dilate, dilate + 1):
                for ey in range(-dilate, dilate + 1):
                    occ.add((cx + ex, cy + ey))
    return occ


def _cell(pt):
    return math.floor(pt[0] / CELL), math.floor(pt[1] / CELL)


def _merge(placed, base):
    """placed: [floor in the base's frame]. Walls that another piece already has are dropped
    (their doors and windows move to the wall that stays); the base fills what no partial covers."""
    walls, openings, rooms, junctions = [], [], [], []
    kept_axes = []
    moved = 0

    # The base fills only where no partial shows anything; a partial's pieces where the
    # overall plan shows nothing (a key plan in a sheet corner, notes) are left out.
    base_occ = _cells(base["walls"], dilate=2) if base is not None else None
    part_occ = _cells([w for f in placed for w in f["walls"]], dilate=1)

    def keep(pt, from_base):
        c = _cell(pt)
        return c not in part_occ if from_base else (base_occ is None or c in base_occ)

    def add_floor(f, from_base=False):
        nonlocal moved
        ids = {}
        for w in f["walls"]:
            mid = ((w["start"][0] + w["end"][0]) / 2, (w["start"][1] + w["end"][1]) / 2)
            if not keep(mid, from_base):
                continue
            a = _axis(w)
            L = _length(w)
            if a and L and _covered(a, kept_axes, tol=0.2) >= 0.8 * L:
                ids[w["id"]] = None              # a duplicate: another piece has this wall
                continue
            walls.append(w)
            ids[w["id"]] = w
            if a:
                kept_axes.append(a)
        by_id = {w["id"]: w for w in walls}
        for o in f["openings"]:
            if o["wall_id"] not in ids:
                continue
            if ids[o["wall_id"]] is not None:
                openings.append(o)
                continue
            # the wall was a duplicate: keep the opening on the wall that stayed, unless that
            # wall already has one there
            src = next(w for w in f["walls"] if w["id"] == o["wall_id"])
            u = _unit(src)
            pt = (src["start"][0] + u[0] * (o["offset"] + o["width"] / 2),
                  src["start"][1] + u[1] * (o["offset"] + o["width"] / 2))
            host = _host(pt, walls)
            if host is None:
                continue
            hu = _unit(host)
            centre = (pt[0] - host["start"][0]) * hu[0] + (pt[1] - host["start"][1]) * hu[1]
            if any(p["wall_id"] == host["id"] and abs(p["offset"] + p["width"] / 2 - centre) < 0.6
                   for p in openings):
                continue
            openings.append(dict(o, wall_id=host["id"], offset=round(max(centre - o["width"] / 2, 0), 3)))
            moved += 1
        for r in f["rooms"]:
            c = _centroid(r["outline"])
            if not keep(c, from_base):
                continue
            twin = next((q for q in rooms if (r.get("number") and q.get("number") == r.get("number"))
                         or math.dist(_centroid(q["outline"]), c) < 1.0), None)
            if twin is None:
                rooms.append(r)
            elif _area(r["outline"]) > _area(twin["outline"]):
                rooms[rooms.index(twin)] = r   # the piece that shows the whole room
        junctions.extend(j for j in f.get("junctions", []) if all(i in by_id for i in j["walls"]))

    confirmed = 0
    if base is not None:
        # a partial plan's wall that the overall plan also shows has been read twice
        base_axes = _axes(base["walls"], 0.3)
        for f in placed:
            for w in f["walls"]:
                a = _axis(w)
                if a and _covered(a, base_axes) >= 0.8 * (a[2] - a[1]):
                    w["confidence"] = max(w["confidence"], 0.95)
                    confirmed += 1
    for f in placed:
        add_floor(f)
    if base is not None:
        add_floor(base, from_base=True)
    return walls, openings, rooms, junctions, moved, confirmed


def _unit(w):
    L = _length(w) or 1.0
    return ((w["end"][0] - w["start"][0]) / L, (w["end"][1] - w["start"][1]) / L)


def _host(pt, walls, tol=0.3):
    best = None
    for w in walls:
        u = _unit(w)
        s = (pt[0] - w["start"][0]) * u[0] + (pt[1] - w["start"][1]) * u[1]
        if not -0.05 <= s <= _length(w) + 0.05:
            continue
        d = abs((pt[0] - w["start"][0]) * u[1] - (pt[1] - w["start"][1]) * u[0])
        if d <= max(tol, w.get("thickness", 0)) and (best is None or d < best[0]):
            best = (d, w)
    return best[1] if best else None


def stitch(parts, base=None):
    """parts: floors read from the partial plans of one level. base: that level's overall
    plan, if the set has one. Returns (stitched floor, notes); the floor is None when fewer
    than two pieces could be placed (nothing to gain over the floor as read)."""
    notes = []
    parts = [p for p in parts if p and p["walls"]]
    if not parts:
        return None, notes
    sheets = [p["source_sheet"] or "?" for p in parts]
    placed, unplaced = [], []
    if base is not None:
        for p, s in zip(parts, sheets):
            r = register(p["walls"], base["walls"])
            if r:
                placed.append(_shift(p, r[0], r[1]))
                notes.append(f"partial plan {s} placed on the overall plan {base['source_sheet']} "
                             f"({round(r[2] * 100)}% of its walls line up)")
            else:
                unplaced.append(s)
    else:
        # no overall plan: start from the biggest piece, place the rest where they overlap it
        order = sorted(range(len(parts)), key=lambda i: -sum(_length(w) for w in parts[i]["walls"]))
        placed.append(parts[order[0]])
        pending = order[1:]
        progress = True
        while pending and progress:
            progress = False
            so_far = [w for f in placed for w in f["walls"]]
            for i in list(pending):
                r = register(parts[i]["walls"], so_far, min_fit=MIN_FIT_PIECES)
                if r:
                    placed.append(_shift(parts[i], r[0], r[1]))
                    notes.append(f"partial plan {sheets[i]} placed where it overlaps "
                                 f"{', '.join(f['source_sheet'] or '?' for f in placed[:-1])} "
                                 f"({round(r[2] * 100)}% of the overlap lines up)")
                    pending.remove(i)
                    progress = True
        unplaced = [sheets[i] for i in pending]
    if unplaced:
        notes.append(f"couldn't place partial plan{'s' if len(unplaced) > 1 else ''} {', '.join(unplaced)} "
                     f"(their walls don't line up with the {'overall plan' if base else 'other pieces'})")
    if (base is None and len(placed) < 2) or not placed:
        return None, notes

    walls, openings, rooms, junctions, moved, confirmed = _merge(placed, base)
    first = placed[0]
    floor = {"level": first["level"], "elevation": first.get("elevation", 0.0), "height": first.get("height"),
             "source_sheet": ", ".join(f["source_sheet"] or "?" for f in placed),
             "walls": walls, "junctions": junctions, "openings": openings, "rooms": rooms,
             "scale": dict(first["scale"])}
    if base is not None:
        floor["placed_on"] = base["source_sheet"]
    # keep the frame starting at 0, 0
    xs = [p[0] for w in walls for p in (w["start"], w["end"])]
    ys = [p[1] for w in walls for p in (w["start"], w["end"])]
    ox, oy = min(xs), min(ys)
    if base is None and (ox or oy):
        floor.update(_shift(floor, -ox, -oy))
    notes.append(f"{first['level']}: {len(placed)} partial plans stitched into one floor"
                 + (f", with the overall plan {base['source_sheet']} filling the areas they don't show"
                    if base is not None else "")
                 + (f"; {moved} doors and windows on walls that two plans both show were kept once" if moved else "")
                 + (f"; {confirmed} walls appear on both the partial and the overall plan (confidence raised)"
                    if confirmed else ""))
    return floor, notes
