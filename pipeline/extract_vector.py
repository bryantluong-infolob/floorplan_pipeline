"""Step 7 for vector pages: turn a floor plan's lines into walls, doors,
windows and rooms in meters, in the standard floor plan format.

  1. Collect line segments (skip the sheet border and title block)
  2. Keep the heavy lines (walls are usually drawn with the heaviest pen)
  3. Pair parallel lines a wall's thickness apart -> wall centerlines
  4. Join wall pieces that line up; a gap between them is an opening
  5. Decide each opening: door (swing arc), window (thin lines), or plain opening
  6. Extend wall ends to meet each other -> junctions
  7. Find rooms: the closed areas between walls, named by the label inside
  8. Check the scale with door widths, convert everything to meters

First version: works on clean CAD exports that draw walls as double
lines. Filled (solid) walls and single-line walls aren't handled yet.
"""
import hashlib
import math
import re
from collections import defaultdict

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union

from .classify import find_sheet_number, group_lines

M_PER_INCH = 0.0254
WALL_T_RANGE_M = (0.05, 0.65)        # believable wall thickness
OPENING_RANGE_M = (0.5, 2.6)         # gap between wall pieces that counts as a door/window
DOOR_H, WINDOW_H, WINDOW_SILL = 2.1, 1.2, 0.9
ABOVE_SILL = 2.1        # windows marked ABOVE (borrowed lites, clerestories): sill at door-head height
STOREFRONT_H = 2.4      # storefront glass filling a gap between walls, from the floor
DIM_RE = re.compile(r"^\d+'\s*-?\s*\d*\"?$|^\d+(\.\d+)?$|^\d+\"$")


# ---------------------------------------------------------------- geometry helpers
class Seg:
    __slots__ = ("p", "q", "width", "angle", "length", "id")

    def __init__(self, p, q, width, sid):
        if (q[0], q[1]) < (p[0], p[1]):
            p, q = q, p
        self.p, self.q, self.width, self.id = tuple(p), tuple(q), width or 0.0, sid
        self.length = math.dist(p, q)
        self.angle = math.atan2(q[1] - p[1], q[0] - p[0]) % math.pi

    def unit(self):
        return ((self.q[0] - self.p[0]) / self.length, (self.q[1] - self.p[1]) / self.length)


def angle_diff(a, b):
    d = abs(a - b) % math.pi
    return min(d, math.pi - d)


def project(pt, origin, u):
    return (pt[0] - origin[0]) * u[0] + (pt[1] - origin[1]) * u[1]


def perp(pt, origin, u):
    return -(pt[0] - origin[0]) * u[1] + (pt[1] - origin[1]) * u[0]


def at(origin, u, s, n=0.0):
    return (origin[0] + u[0] * s - u[1] * n, origin[1] + u[1] * s + u[0] * n)


# ---------------------------------------------------------------- 1. segments
def collect(drawings, page_w, page_h, exclude_box, chains=None, fills=None):
    """chains (optional list) receives paths made of 4+ connected straight pieces:
    arcs drawn as polylines (door swings often are). fills (optional list) receives the
    shapes of dark, fill-only paths (walls drawn as solid poche, columns, shading)."""
    segs, curves, thin = [], [], []
    if chains is None:
        chains = []
    if fills is None:
        fills = []

    def keep(p, q):
        x0, x1 = sorted((p[0], q[0]))
        y0, y1 = sorted((p[1], q[1]))
        if exclude_box and x0 >= exclude_box[0] and y0 >= exclude_box[1] and x1 <= exclude_box[2] and y1 <= exclude_box[3]:
            return False
        length = math.dist(p, q)
        near_edge = min(x0, y0, page_w - x1, page_h - y1) < 0.06 * min(page_w, page_h)
        if near_edge and length > 0.5 * min(page_w, page_h):
            return False                       # sheet border
        return length > 1.0

    for order, d in enumerate(drawings):
        if d.get("color") is None:             # fill only (no stroke): kept with their paint order
            f = d.get("fill")
            if f is not None:
                dark = sum(f) / len(f) <= 0.9
                fills.extend((g, dark, order) for g in _fill_shapes(d))
            continue
        width = d.get("width") or 0.0
        ls = [it for it in d["items"] if it[0] == "l"]
        if len(ls) >= 4 and len(ls) == len(d["items"]) and \
                all(math.dist(a[2], b[1]) < 0.5 for a, b in zip(ls, ls[1:])):
            chains.append([tuple(ls[0][1])] + [tuple(it[2]) for it in ls])
        for item in d["items"]:
            kind = item[0]
            if kind == "l":
                pts = [(item[1], item[2])]
            elif kind == "re":
                x0, y0, x1, y1 = item[1]
                pts = [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))]
            elif kind == "qu":
                ul, ur, ll, lr = item[1]
                pts = [(ul, ur), (ur, lr), (lr, ll), (ll, ul)]
            elif kind == "c":
                curves.append([tuple(p) for p in item[1:5]])
                continue
            else:
                continue
            for p, q in pts:
                if keep(p, q):
                    segs.append(Seg(p, q, width, len(segs)))
    return segs, curves


def _drop_text_strokes(segs, words):
    """Strokes that lie inside a word's box are letters (text drawn as shapes), not walls."""
    if not words:
        return segs
    from collections import defaultdict
    cell = 40.0
    grid = defaultdict(list)
    for w in words:
        b = (w[0] - 1, w[1] - 1, w[2] + 1, w[3] + 1)
        for gx in range(int(b[0] // cell), int(b[2] // cell) + 1):
            for gy in range(int(b[1] // cell), int(b[3] // cell) + 1):
                grid[(gx, gy)].append(b)

    def in_text(s):
        for pt in (s.p, s.q):
            boxes = grid.get((int(pt[0] // cell), int(pt[1] // cell)), ())
            if not any(b[0] <= pt[0] <= b[2] and b[1] <= pt[1] <= b[3] for b in boxes):
                return False
        return True

    return [s for s in segs if not in_text(s)]


def heavy_lines(segs):
    """Walls are usually the heaviest pen. Keep lines at least 75% as heavy as
    the heaviest width that makes up a real share of the drawing."""
    by_width = defaultdict(float)
    for s in segs:
        by_width[round(s.width, 2)] += s.length
    total = sum(by_width.values()) or 1
    heavy = max((w for w, l in by_width.items() if l / total >= 0.10), default=0)
    walls = [s for s in segs if s.width >= 0.75 * heavy]
    others = [s for s in segs if s.width < 0.75 * heavy]
    return walls, others, heavy


def _fill_shapes(d):
    """Polygons of a filled path: its rectangles, and a closed outline of straight pieces."""
    out, pts = [], []
    for it in d["items"]:
        if it[0] == "re":
            x0, y0, x1, y1 = it[1]
            out.append(Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)]))
        elif it[0] == "qu":
            ul, ur, ll, lr = it[1]
            out.append(Polygon([ul, ur, lr, ll]))
        elif it[0] == "l":
            if not pts:
                pts.append(tuple(it[1]))
            pts.append(tuple(it[2]))
    if len(pts) >= 4:
        out.append(Polygon(pts).buffer(0))
    return [g for g in out if not g.is_empty and g.area > 0]


def _wall_axis(g, t_min, t_max, min_len):
    """(p, q, thickness) if a polygon is wall-shaped: nearly a rectangle, its short side a
    wall thickness, its long side at least 3x that and min_len. Else None."""
    r = g.minimum_rotated_rectangle
    if r.geom_type != "Polygon" or r.area == 0 or g.area / r.area < 0.8:
        return None
    c = list(r.exterior.coords)[:4]
    a, b = math.dist(c[0], c[1]), math.dist(c[1], c[2])
    t, L = min(a, b), max(a, b)
    if not (t_min <= t <= t_max and L >= 3 * t and L >= min_len):
        return None
    if a >= b:          # long sides c0-c1 and c2-c3: centreline joins the short sides' middles
        p = ((c[0][0] + c[3][0]) / 2, (c[0][1] + c[3][1]) / 2)
        q = ((c[1][0] + c[2][0]) / 2, (c[1][1] + c[2][1]) / 2)
    else:
        p = ((c[0][0] + c[1][0]) / 2, (c[0][1] + c[1][1]) / 2)
        q = ((c[3][0] + c[2][0]) / 2, (c[3][1] + c[2][1]) / 2)
    return p, q, t


def _chromatic(c):
    """A real colour (brown, red, blue), not black, white or grey: those are what every
    drawing uses, so they say nothing about what a line is."""
    return c is not None and len(c) == 3 and max(c) - min(c) >= 0.15


def wall_colour(drawings, t_min, t_max):
    """Some plans draw their walls in a colour of their own (brown, say) and everything else
    (fixtures, furniture, dimensions, note tags) in black. Returns, for the colour whose shapes
    look most like walls: (its name, how long its wall-shaped pieces are in total, the area
    its shapes cover), or None when no colour draws walls."""
    groups = {}
    for d in drawings:
        for key in ("fill", "color"):
            c = d.get(key)
            if not _chromatic(c):
                continue
            g = groups.setdefault(tuple(round(v * 20) / 20 for v in c), {"fills": [], "lines": [], "segs": []})
            if key == "fill":
                g["fills"] += _fill_shapes(d)
            else:
                for it in d["items"]:
                    if it[0] == "l" and math.dist(it[1], it[2]) > 1.0:
                        g["lines"].append(LineString([tuple(it[1]), tuple(it[2])]))
                        g["segs"].append(Seg(tuple(it[1]), tuple(it[2]), d.get("width") or 0.0, len(g["segs"])))
    best = None
    for col, g in groups.items():
        length = 0.0
        for shape in g["fills"]:
            ax = _wall_axis(shape, t_min, t_max, 3 * t_min)
            if ax:
                length += math.dist(ax[0], ax[1])
        length += sum(math.dist(w["p"], w["q"]) for w in pair_walls(g["segs"], t_min, t_max))
        if length and (best is None or length > best[1]):
            best = (col, length, g)
    if best is None:
        return None
    col, length, g = best
    area = unary_union([s.buffer(t_max * 0.25) for s in g["fills"]] +
                       [ln.buffer(t_max * 0.5) for ln in g["lines"]]).buffer(t_max * 0.25)
    name = "#" + "".join(f"{round(v * 255):02x}" for v in col)
    return name, length, area


def on_colour(w, area, share=0.5):
    """True if at least `share` of a wall's centreline lies on the wall colour's shapes."""
    line = LineString([tuple(w["p"]), tuple(w["q"])])
    return line.length > 0 and line.intersection(area).length >= share * line.length


LABEL_WINDOW_NOTE = "their width (0.9 m) and height (0.6 m) are defaults: check them against the window types"
WIDE_OPENING_M = 7.0      # widest opening read between two wall ends (overhead doors, storefronts)


def bridged_wide_gaps(walls, thin, k):
    """Gaps wider than a usual door (2.6 m up to 7 m) between two wall ends on one line, with
    at least two thin lines running across the whole gap: an overhead door or a run of glass,
    drawn between the walls. Returns [{"a", "b", "t"}]."""
    out = []
    lo, hi = OPENING_RANGE_M[1] / k, WIDE_OPENING_M / k
    ends = []
    for i, w in enumerate(walls):
        L = math.dist(w["p"], w["q"])
        if L <= 0:
            continue
        ang = math.atan2(w["q"][1] - w["p"][1], w["q"][0] - w["p"][0]) % math.pi
        ends.append((i, w, ang))
    for i, wa, ang_a in ends:
        u = (math.cos(ang_a), math.sin(ang_a))
        for end_a in (wa["p"], wa["q"]):
            best = None
            for j, wb, ang_b in ends:
                if j == i or angle_diff(ang_a, ang_b) > math.radians(2):
                    continue
                for end_b in (wb["p"], wb["q"]):
                    gap = math.dist(end_a, end_b)
                    if not lo < gap <= hi or abs(perp(end_b, end_a, u)) > max(wa["t"], wb["t"]):
                        continue
                    # the gap must lie beyond both walls (end to end), not along one of them
                    far_a = wa["q"] if end_a is wa["p"] else wa["p"]
                    far_b = wb["q"] if end_b is wb["p"] else wb["p"]
                    if math.dist(far_a, end_b) <= gap or math.dist(far_b, end_a) <= gap:
                        continue
                    if best is None or gap < best[0]:
                        best = (gap, end_b, max(wa["t"], wb["t"]))
            if best is None:
                continue
            gap, end_b, tw = best
            g = {"a": tuple(end_a), "b": tuple(end_b), "t": tw}
            if any(math.dist(g["a"], o["b"]) < 1e-6 and math.dist(g["b"], o["a"]) < 1e-6 for o in out):
                continue                                   # found from the other end already
            # nothing else may stand in the gap (another wall end along the line)
            gu = ((g["b"][0] - g["a"][0]) / gap, (g["b"][1] - g["a"][1]) / gap)
            if any(0.05 * gap < project(e, g["a"], gu) < 0.95 * gap and abs(perp(e, g["a"], gu)) < tw
                   for _, w, _ in ends for e in (w["p"], w["q"]) if e is not end_a and e is not end_b):
                continue
            # thin lines across it: group by their offset from the gap's line; two tracks must
            # each cover 70% of the gap
            tracks = defaultdict(list)
            for s in thin:
                if angle_diff(s.angle % math.pi, math.atan2(gu[1], gu[0]) % math.pi) > math.radians(2):
                    continue
                off = perp(((s.p[0] + s.q[0]) / 2, (s.p[1] + s.q[1]) / 2), g["a"], gu)
                if abs(off) > 0.75 * tw:
                    continue
                s0, s1 = sorted((project(s.p, g["a"], gu), project(s.q, g["a"], gu)))
                s0, s1 = max(s0, 0.0), min(s1, gap)
                if s1 > s0:
                    tracks[round(off / max(0.1 * tw, 1e-6))].append((s0, s1))
            full = whole_face = 0
            for key, spans in tracks.items():
                spans.sort()
                cov, end = 0.0, 0.0
                for s0, s1 in spans:
                    s0 = max(s0, end)
                    if s1 > s0:
                        cov += s1 - s0
                        end = s1
                full += cov >= 0.7 * gap
                # one line carrying a wall face right across, end to end (an overhead door's
                # panel is often drawn so)
                off = abs(key) * max(0.1 * tw, 1e-6)
                whole_face += cov >= 0.95 * gap and 0.3 * tw <= off <= 0.7 * tw
            if full >= 2 or whole_face:
                out.append(g)
    return out


def walls_from_fills(fills, t_min, t_max, min_len):
    """Walls drawn as solid fill. fills: (polygon, dark, paint order).

    CAD programs often fill a whole wall and then paint each window or door opening white on
    top, so light fills painted after a dark one cut it: each dark shape keeps only what's
    still visible, and every cut across a wall-shaped fill is returned as an opening there.
    Visible pieces that are wall-shaped become walls along their long axis; columns, symbols
    and shaded areas fail the shape test. Returns (walls, openings); an opening is
    {"a", "b", "t"} on the wall's centreline, like a gap between wall pieces."""
    from shapely.strtree import STRtree
    light = [(g, o) for g, dark, o in fills if not dark]
    tree = STRtree([g for g, _ in light]) if light else None
    walls, openings = [], []
    for g, dark, order in fills:
        if not dark:
            continue
        whole_axis = _wall_axis(g, t_min, t_max, min_len)
        over = [light[i][0] for i in tree.query(g) if light[i][1] > order] if tree is not None else []
        visible = g.difference(unary_union(over)) if over else g
        for piece in getattr(visible, "geoms", [visible]):
            if piece.geom_type != "Polygon" or piece.area == 0:
                continue
            ax = _wall_axis(piece, t_min, t_max, min_len)
            if ax:
                walls.append({"p": ax[0], "q": ax[1], "t": ax[2], "faces": [], "filled": True})
        if whole_axis and over:
            p, q, t = whole_axis
            L = math.dist(p, q)
            u = ((q[0] - p[0]) / L, (q[1] - p[1]) / L)
            cut = g.intersection(unary_union(over))
            for c in getattr(cut, "geoms", [cut]):
                if c.geom_type != "Polygon" or c.area == 0:
                    continue
                xs = [((x - p[0]) * u[0] + (y - p[1]) * u[1]) for x, y in c.exterior.coords]
                s0, s1 = max(min(xs), 0), min(max(xs), L)
                span = s1 - s0
                # a real opening runs right across the wall (not a small mask inside it)
                if span >= 0.3 * t and c.area >= 0.8 * span * t:
                    openings.append({"a": (p[0] + u[0] * s0, p[1] + u[1] * s0),
                                     "b": (p[0] + u[0] * s1, p[1] + u[1] * s1), "t": t, "cut": True})
    return walls, openings


# ---------------------------------------------------------------- 2. pairing
def pair_walls(segs, t_min, t_max):
    cell = max(t_max * 2, 20)
    grid = defaultdict(list)
    for s in segs:
        x0, x1 = sorted((s.p[0], s.q[0]))
        y0, y1 = sorted((s.p[1], s.q[1]))
        for gx in range(int((x0 - t_max) // cell), int((x1 + t_max) // cell) + 1):
            for gy in range(int((y0 - t_max) // cell), int((y1 + t_max) // cell) + 1):
                grid[(gx, gy)].append(s)

    candidates = {}
    for cell_segs in grid.values():
        for i, a in enumerate(cell_segs):
            for b in cell_segs[i + 1:]:
                key = (min(a.id, b.id), max(a.id, b.id))
                if key in candidates or angle_diff(a.angle, b.angle) > math.radians(2):
                    continue
                u = a.unit()
                d = abs(perp(b.p, a.p, u))
                if not (t_min <= d <= t_max):
                    continue
                sb = sorted((project(b.p, a.p, u), project(b.q, a.p, u)))
                s0, s1 = max(0, sb[0]), min(a.length, sb[1])
                overlap = s1 - s0
                if overlap < 0.5 * min(a.length, b.length) or overlap < 2 * d:
                    continue
                candidates[key] = (overlap, d, a, b, s0, s1)

    used = defaultdict(list)        # seg id -> list of used intervals (in that seg's own axis)
    walls = []
    for overlap, d, a, b, s0, s1 in sorted(candidates.values(), key=lambda c: (-c[0], c[1])):
        u = a.unit()
        ia = (s0, s1)
        pb = sorted((project(at(a.p, u, s0), b.p, b.unit()), project(at(a.p, u, s1), b.p, b.unit())))
        if any(min(ia[1], x[1]) - max(ia[0], x[0]) > 0.2 * overlap for x in used[a.id]) or \
           any(min(pb[1], x[1]) - max(pb[0], x[0]) > 0.2 * overlap for x in used[b.id]):
            continue
        used[a.id].append(ia)
        used[b.id].append(tuple(pb))
        side = perp(b.p, a.p, u)
        half = side / 2
        walls.append({"p": at(a.p, u, s0, half), "q": at(a.p, u, s1, half), "t": d,
                      "faces": [a.id, b.id]})
    return walls


# ---------------------------------------------------------------- 3. join pieces / gaps
def merge_collinear(walls, gap_max, min_solid=0.0):
    """Joins wall pieces that lie on one line (same direction, centrelines within half a
    thickness, similar thickness, end-to-end gap <= gap_max). A gap between joined pieces
    is returned as a possible opening. Works line by line in one sweep along each line.
    Openings are measured between solid pieces (at least min_solid long): short pieces
    inside an opening (window frames, mullions) are absorbed instead of splitting it."""
    if not walls:
        return walls, []
    info = []
    for i, w in enumerate(walls):
        L = math.dist(w["p"], w["q"])
        if L == 0:
            continue
        a = math.atan2(w["q"][1] - w["p"][1], w["q"][0] - w["p"][0]) % math.pi
        info.append((math.degrees(a), i))
    info.sort()
    # 1. directions: walls within 1.5° of each other
    dir_groups, cur = [], [info[0]]
    for item in info[1:]:
        if item[0] - cur[-1][0] <= 1.5:
            cur.append(item)
        else:
            dir_groups.append(cur)
            cur = [item]
    dir_groups.append(cur)
    if len(dir_groups) > 1 and (dir_groups[-1][-1][0] - 180) + 1.5 >= dir_groups[0][0][0]:
        dir_groups[0] = dir_groups.pop() + dir_groups[0]          # 179.5° and 0.5° are the same direction
    out, gaps = [], []
    for grp in dir_groups:
        ref = walls[grp[0][1]]
        L0 = math.dist(ref["p"], ref["q"])
        u = ((ref["q"][0] - ref["p"][0]) / L0, (ref["q"][1] - ref["p"][1]) / L0)
        o = ref["p"]

        def span(w):
            a, b = sorted((project(w["p"], o, u), project(w["q"], o, u)))
            return a, b

        # 2. lines: centreline offsets within half a thickness
        by_off = sorted((perp(((walls[i]["p"][0] + walls[i]["q"][0]) / 2, (walls[i]["p"][1] + walls[i]["q"][1]) / 2), o, u), i)
                        for _, i in grp)
        lines_, cur = [], [by_off[0]]
        for item in by_off[1:]:
            if item[0] - cur[-1][0] <= max(walls[item[1]]["t"], walls[cur[-1][1]]["t"]) / 2:
                cur.append(item)
            else:
                lines_.append(cur)
                cur = [item]
        lines_.append(cur)
        # 3. sweep along each line
        for line in lines_:
            pieces = sorted(((span(walls[i]), i) for _, i in line), key=lambda x: x[0][0])
            run = None
            for (a, b), i in pieces:
                w = walls[i]
                Lw = b - a
                offv = perp(((w["p"][0] + w["q"][0]) / 2, (w["p"][1] + w["q"][1]) / 2), o, u)
                solid = Lw >= min_solid
                if run and a - run["b"] <= gap_max and abs(w["t"] - run["t"]) <= 0.3 * max(w["t"], run["t"]):
                    if solid:
                        gap = a - run["solid_b"]
                        if gap > 0 and gap <= gap_max:
                            gaps.append({"a": at(o, u, run["solid_b"], run["off"]), "b": at(o, u, a, run["off"]),
                                         "t": max(w["t"], run["t"])})
                        run["solid_b"] = max(run["solid_b"], b)
                    tot = run["len"] + Lw
                    run["t"] = (run["t"] * run["len"] + w["t"] * Lw) / tot
                    run["off"] = (run["off"] * run["len"] + offv * Lw) / tot
                    run["len"] = tot
                    run["b"] = max(run["b"], b)
                    run["faces"] += w.get("faces", [])
                else:
                    if run:
                        out.append(run)
                    run = {"a": a, "b": b, "t": w["t"], "off": offv, "len": Lw, "faces": list(w.get("faces", [])),
                           "solid_b": b if solid else a}
            if run:
                out.append(run)
        # convert runs of this direction to walls
        converted = []
        for r in out:
            if "o" not in r:
                r["o"], r["u"] = o, u
            converted.append(r)
        out = converted
    walls_out = [{"p": at(r["o"], r["u"], r["a"], r["off"]), "q": at(r["o"], r["u"], r["b"], r["off"]),
                  "t": r["t"], "faces": r["faces"]} for r in out]
    return walls_out, gaps


# ---------------------------------------------------------------- 4. junctions
def line_intersection(p1, u1, p2, u2):
    den = u1[0] * u2[1] - u1[1] * u2[0]
    if abs(den) < 1e-9:
        return None
    t = ((p2[0] - p1[0]) * u2[1] - (p2[1] - p1[1]) * u2[0]) / den
    return (p1[0] + u1[0] * t, p1[1] + u1[1] * t)


def snap_ends(walls):
    junctions = defaultdict(set)
    for i, w in enumerate(walls):
        for end in ("p", "q"):
            other_end = "q" if end == "p" else "p"
            L = math.dist(w["p"], w["q"])
            if L == 0:
                continue
            u = ((w[end][0] - w[other_end][0]) / L, (w[end][1] - w[other_end][1]) / L)   # outward
            best = None
            for j, v in enumerate(walls):
                if i == j:
                    continue
                Lv = math.dist(v["p"], v["q"])
                if Lv == 0:
                    continue
                uv = ((v["q"][0] - v["p"][0]) / Lv, (v["q"][1] - v["p"][1]) / Lv)
                x = line_intersection(w[end], u, v["p"], uv)
                if x is None:
                    continue
                along = project(x, w[end], u)                 # >0: beyond the end
                tol = max(w["t"], v["t"]) * 1.0 + 2
                if not (-tol <= along <= tol):
                    continue
                sv = project(x, v["p"], uv)
                if not (-tol <= sv <= Lv + tol):
                    continue
                if best is None or abs(along) < abs(best[0]):
                    best = (along, x, j)
            if best:
                w[end] = best[1]
                key = (round(best[1][0], 1), round(best[1][1], 1))
                junctions[key] |= {i, best[2]}
    # merge junction points that are very close
    merged = []
    for pt, ids in junctions.items():
        for m in merged:
            if math.dist(m[0], pt) < 3:
                m[1].update(ids)
                break
        else:
            merged.append([pt, set(ids)])
    return merged


# ---------------------------------------------------------------- 5. openings
def classify_gap(gap, curves, thin, heavy=()):
    """door (swing arc at the gap), window (thin lines across it), None (another wall
    crosses it: a junction, not an opening), or a plain opening (nothing there)."""
    a, b = gap["a"], gap["b"]
    width = math.dist(a, b)
    u = ((b[0] - a[0]) / width, (b[1] - a[1]) / width)
    box = Polygon([at(a, u, -2, -width - 2), at(a, u, width + 2, -width - 2),
                   at(a, u, width + 2, width + 2), at(a, u, -2, width + 2)])
    for c in curves:
        if sum(box.contains(Point(p)) for p in c) >= 2:
            return "door", 0.9
    inner = Polygon([at(a, u, 0, -gap["t"]), at(a, u, width, -gap["t"]),
                     at(a, u, width, gap["t"]), at(a, u, 0, gap["t"])])
    lines_in_gap = [s for s in thin if angle_diff(s.angle, math.atan2(u[1], u[0]) % math.pi) < math.radians(3)
                    and inner.buffer(1).contains(LineString([s.p, s.q]))]
    if len(lines_in_gap) >= 2:
        return "window", 0.85
    gap_angle = math.atan2(u[1], u[0]) % math.pi
    for s in heavy:                                            # another wall runs through the gap
        if angle_diff(s.angle, gap_angle) > math.radians(30) and inner.intersects(LineString([s.p, s.q])):
            return None, 0.0
    return "door", 0.5      # plain opening (no door or window drawn); low confidence, for review


# ---------------------------------------------------------------- 3b. tidy geometry to building rules
STANDARD_DOORS_M = [0.61, 0.71, 0.76, 0.81, 0.86, 0.91, 0.97, 1.02, 1.07, 1.22, 1.42, 1.52, 1.63, 1.73, 1.83]


def _wall_dir(w):
    L = math.dist(w["p"], w["q"])
    return ((w["q"][0] - w["p"][0]) / L, (w["q"][1] - w["p"][1]) / L), L


def regularize(walls, k):
    """Buildings follow rules; nudge walls to obey them:
      - walls run in the building's few main directions (0/90°, sometimes 45°): straighten
        walls within 3° of one onto it exactly
      - pieces of one wall share a line: align near-collinear pieces onto one line
      - a set uses a few wall thicknesses: snap each wall to its group's size
    Returns a summary of what changed."""
    import numpy as np
    if not walls:
        return {}
    ang = np.array([math.degrees(math.atan2(w["q"][1] - w["p"][1], w["q"][0] - w["p"][0])) % 180 for w in walls])
    lens = np.array([math.dist(w["p"], w["q"]) for w in walls])
    hist = np.zeros(180)
    for a, L in zip(ang, lens):
        hist[int(round(a)) % 180] += L
    smooth = hist + np.roll(hist, 1) + np.roll(hist, -1)
    peaks = []
    work = smooth.copy()
    while len(peaks) < 6:
        i = int(work.argmax())
        if work[i] < 0.04 * smooth.sum():
            break
        peaks.append(i)
        for d in range(-6, 7):
            work[(i + d) % 180] = 0
    for p in list(peaks):                                  # every main direction implies its square
        q = (p + 90) % 180
        if all(min(abs(q - x), 180 - abs(q - x)) > 3 for x in peaks):
            peaks.append(q)
    # refine each direction to the length-weighted mean of the walls near it
    refined = []
    for p in peaks:
        d = (ang - p + 90) % 180 - 90
        near = np.abs(d) <= 3
        refined.append(p + (float((d[near] * lens[near]).sum() / lens[near].sum()) if near.any() else 0.0))
    straightened = 0
    groups = {}
    for i, w in enumerate(walls):
        diffs = [((ang[i] - r + 90) % 180 - 90) for r in refined]
        j = int(np.argmin(np.abs(diffs))) if diffs else None
        if j is None or abs(diffs[j]) > 3:
            continue
        target = math.radians(refined[j])
        u = (math.cos(target), math.sin(target))
        mx, my = (w["p"][0] + w["q"][0]) / 2, (w["p"][1] + w["q"][1]) / 2
        half = lens[i] / 2
        sign = 1 if (w["q"][0] - w["p"][0]) * u[0] + (w["q"][1] - w["p"][1]) * u[1] >= 0 else -1
        if abs(diffs[j]) > 0.05:
            straightened += 1
        w["p"] = (mx - sign * u[0] * half, my - sign * u[1] * half)
        w["q"] = (mx + sign * u[0] * half, my + sign * u[1] * half)
        groups.setdefault(j, []).append(i)
    # align near-collinear pieces of the same direction onto one line
    aligned = 0
    for j, members in groups.items():
        theta = math.radians(refined[j])
        n = (-math.sin(theta), math.cos(theta))
        offs = sorted(members, key=lambda i: (walls[i]["p"][0] + walls[i]["q"][0]) / 2 * n[0] +
                      (walls[i]["p"][1] + walls[i]["q"][1]) / 2 * n[1])
        cluster = []

        def flush(cl):
            nonlocal aligned
            if len(cl) < 2:
                return
            tot = sum(lens[i] for i in cl)
            target = sum(off(i) * lens[i] for i in cl) / tot
            for i in cl:
                shift = target - off(i)
                if abs(shift) > 0.01:
                    aligned += 1
                w = walls[i]
                w["p"] = (w["p"][0] + n[0] * shift, w["p"][1] + n[1] * shift)
                w["q"] = (w["q"][0] + n[0] * shift, w["q"][1] + n[1] * shift)

        def off(i):
            w = walls[i]
            return (w["p"][0] + w["q"][0]) / 2 * n[0] + (w["p"][1] + w["q"][1]) / 2 * n[1]

        for i in offs:
            if cluster and abs(off(i) - off(cluster[-1])) > min(walls[i]["t"], walls[cluster[-1]]["t"]) / 2:
                flush(cluster)
                cluster = []
            cluster.append(i)
        flush(cluster)
    # thicknesses: group within ~1 inch, snap each wall to its group's median
    order = sorted(range(len(walls)), key=lambda i: walls[i]["t"])
    tol = 0.025 / k
    sizes, current = [], [order[0]]
    for i in order[1:]:
        if walls[i]["t"] - walls[current[0]]["t"] <= tol:
            current.append(i)
        else:
            sizes.append(current)
            current = [i]
    sizes.append(current)
    for grp in sizes:
        med = float(np.median([walls[i]["t"] for i in grp]))
        for i in grp:
            walls[i]["t"] = med
    return {"straightened": straightened, "aligned": aligned, "thicknesses": len(sizes)}


def close_loose_ends(walls, junctions, k, reach_m=0.6):
    """Wall ends that stop short of another wall (by up to reach_m) are extended to meet it."""
    joined_ends = set()
    for pt, ids in junctions:
        for i in ids:
            w = walls[i]
            for end in ("p", "q"):
                if math.dist(w[end], pt) < 3:
                    joined_ends.add((i, end))
    reach = reach_m / k
    closed = 0
    # walls indexed on a grid, so each loose end only looks at walls within reach
    from collections import defaultdict
    cell = max(reach * 2, 40.0)
    grid = defaultdict(set)
    for j, v in enumerate(walls):
        x0, x1 = sorted((v["p"][0], v["q"][0]))
        y0, y1 = sorted((v["p"][1], v["q"][1]))
        for gx in range(int((x0 - v["t"]) // cell), int((x1 + v["t"]) // cell) + 1):
            for gy in range(int((y0 - v["t"]) // cell), int((y1 + v["t"]) // cell) + 1):
                grid[(gx, gy)].add(j)
    for i, w in enumerate(walls):
        for end in ("p", "q"):
            if (i, end) in joined_ends:
                continue
            other = "q" if end == "p" else "p"
            L = math.dist(w["p"], w["q"])
            if L == 0:
                continue
            u = ((w[end][0] - w[other][0]) / L, (w[end][1] - w[other][1]) / L)
            best = None
            gx, gy = int(w[end][0] // cell), int(w[end][1] // cell)
            nearby = set().union(*(grid.get((gx + dx, gy + dy), set()) for dx in (-1, 0, 1) for dy in (-1, 0, 1)))
            for j in nearby:
                v = walls[j]
                if j == i:
                    continue
                uv, Lv = _wall_dir(v) if math.dist(v["p"], v["q"]) else ((0, 0), 0)
                if not Lv or angle_diff(math.atan2(u[1], u[0]) % math.pi, math.atan2(uv[1], uv[0]) % math.pi) < math.radians(30):
                    continue
                x = line_intersection(w[end], u, v["p"], uv)
                if x is None:
                    continue
                along = project(x, w[end], u)
                if not (0 < along <= reach + v["t"] / 2):
                    continue
                sv = project(x, v["p"], uv)
                if not (-v["t"] <= sv <= Lv + v["t"]):
                    continue
                if best is None or along < best[0]:
                    best = (along, x, j)
            if best:
                w[end] = best[1]
                junctions.append([best[1], {i, best[2]}])
                closed += 1
    return closed


def snap_door_width(width_m):
    best = min(STANDARD_DOORS_M, key=lambda s: abs(s - width_m))
    return best if abs(best - width_m) <= 0.05 else width_m


# ---------------------------------------------------------------- 4b. scale check from dimensions
FT_IN_RE = re.compile(r"^(\d{1,3})'\s*-?\s*(\d{1,2})?(?:\s+(\d)/(\d{1,2}))?\"?$")


def parse_dimension(text):
    """'24'-6"' / '12'-0"' / '3'-6 1/2"' -> metres, or None. Metric: '7470' (mm)."""
    t = text.strip().replace("’", "'").replace("”", '"').replace("″", '"').replace("′", "'")
    m = FT_IN_RE.match(t)
    if m:
        feet, inches = int(m.group(1)), int(m.group(2) or 0)
        frac = int(m.group(3)) / int(m.group(4)) if m.group(3) else 0
        if inches >= 12:
            return None
        return (feet * 12 + inches + frac) * 0.0254
    return None


def _dimension_texts(words, lines):
    """(value in metres, centre, reading direction, text height) for every dimension string.
    Text lines carry their direction (dimensions can run at any angle); without them,
    neighbouring words on a row are joined ("14'" "-" "4"")."""
    out = []
    if lines:
        for l in lines:
            v = parse_dimension(l["text"])
            if v and v >= 0.6:                                   # short ones are too imprecise
                x0, y0, x1, y1 = l["bbox"]
                d = l.get("dir") or [1, 0]
                out.append((v, ((x0 + x1) / 2, (y0 + y1) / 2), (d[0], d[1]), max(l.get("size") or 8, 4)))
        return out
    ws = sorted(words, key=lambda w: (round((w[1] + w[3]) / 4), w[0]))
    i = 0
    while i < len(ws):
        w = ws[i]
        h = (w[3] - w[1]) or 1
        best, text, box = None, "", list(w[:4])
        for j in range(i, min(i + 4, len(ws))):
            o = ws[j]
            if j > i and (abs(o[1] - ws[j - 1][1]) > 0.5 * h or not (-1 <= o[0] - ws[j - 1][2] < 1.5 * h)):
                break
            text = (text + " " + o[4]).strip()
            box[2] = o[2]
            v = parse_dimension(text)
            if v:
                best = (v, list(box), j)
        if best and best[0] >= 0.6:
            b = best[1]
            out.append((best[0], ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), (1.0, 0.0), b[3] - b[1]))
            i = best[2] + 1
        else:
            i += 1
    return out


def dimension_scale_check(words, segs, k, lines=None):
    """Measures printed dimensions ('24'-6"') against the dimension line they sit on (a
    line in the same direction as the text, centred on it, just beside it).
    Returns (factor, samples): factor ~1.0 means the scale is right; a consistent other
    value (e.g. 2.0 for a half-size print) means the stated scale is off by that much."""
    import statistics
    from collections import defaultdict
    dims = _dimension_texts(words, lines)
    if not dims:
        return None, 0
    cell = 60.0
    grid = defaultdict(list)
    for s in segs:
        mx, my = (s.p[0] + s.q[0]) / 2, (s.p[1] + s.q[1]) / 2
        grid[(int(mx // cell), int(my // cell))].append(s)
    ratios = []
    for value, (cx, cy), (dx, dy), h in dims:
        ang = math.atan2(dy, dx) % math.pi
        best = None
        for gx in range(int(cx // cell) - 3, int(cx // cell) + 4):
            for gy in range(int(cy // cell) - 3, int(cy // cell) + 4):
                for s in grid.get((gx, gy), ()):
                    if angle_diff(s.angle, ang) > math.radians(2):
                        continue
                    mx, my = (s.p[0] + s.q[0]) / 2, (s.p[1] + s.q[1]) / 2
                    along = (mx - cx) * dx + (my - cy) * dy
                    across = -(mx - cx) * dy + (my - cy) * dx
                    if abs(along) > 0.25 * s.length or abs(across) > 2.5 * h:
                        continue
                    r = value / (s.length * k)
                    if 0.3 <= r <= 3.5 and (best is None or abs(math.log(r)) < abs(math.log(best))):
                        best = r
        if best:
            ratios.append(best)
    if len(ratios) < 3:
        return None, len(ratios)
    med = statistics.median(ratios)
    close = [r for r in ratios if abs(r / med - 1) < 0.03]
    if len(close) < max(3, 0.4 * len(ratios)):
        return None, len(ratios)                               # no clear agreement
    return statistics.median(close), len(close)


# ---------------------------------------------------------------- 4c. deciding the scale
STANDARD_LEAVES_M = [0.61, 0.71, 0.76, 0.81, 0.86, 0.91, 0.97, 1.02, 1.07, 1.22,      # 2'-0" .. 4'-0"
                     0.70, 0.80, 0.90, 1.00]                                            # metric leaves


def leafed_swing_radii(curves, chains, thin, segs):
    """Radii (in page points) of door swings that have a door leaf drawn from the hinge.
    Searched in page units at three scales, so the stated scale can't decide which arcs are
    looked at; the leaf (a line from the hinge, 0.85-1.1x the radius) keeps out tag symbols,
    leader curves and hatch corners, which are arcs too."""
    found = []
    for n in (16, 48, 128):
        kk = n * M_PER_INCH / 72
        short = [(s.p, s.q) for s in thin if 0.01 <= s.length * kk < 0.35]
        for sw in find_door_swings(curves, kk, chains, short, min_r=0.25):
            if not any(math.dist(sw["hinge"], o["hinge"]) < 1 and abs(sw["radius"] - o["radius"]) < 1 for o in found):
                found.append(sw)
    grid = defaultdict(list)
    for s in segs:
        for pt in (s.p, s.q):
            grid[(int(pt[0] // 20), int(pt[1] // 20))].append(s)
    radii = []
    for sw in found:
        h, r = sw["hinge"], sw["radius"]
        near = [s for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                for s in grid.get((int(h[0] // 20) + dx, int(h[1] // 20) + dy), ())]
        if any(min(math.dist(s.p, h), math.dist(s.q, h)) <= 0.08 * r and 0.85 * r <= s.length <= 1.1 * r
               for s in near):
            radii.append(r)
    return radii


def door_scale_votes(radii_pt, candidates):
    """For each candidate scale (real size = drawn x n), how many leafed swings land within
    3 cm of a standard door width. Returns (winner or None, {n: votes})."""
    votes = {}
    for n in candidates:
        kk = n * M_PER_INCH / 72
        votes[n] = sum(any(abs(r * kk - s) <= 0.03 for s in STANDARD_LEAVES_M) for r in radii_pt)
    ranked = sorted(votes.items(), key=lambda x: -x[1])
    best = ranked[0] if ranked else (None, 0)
    second = ranked[1][1] if len(ranked) > 1 else 0
    # a clear winner: 3+ doors and 1.5x the runner-up, or (small drawings) 2 doors and no rival
    winner = best[0] if (best[1] >= 3 and best[1] >= 1.5 * max(second, 1)) or (best[1] >= 2 and second == 0) \
        else None
    return winner, votes


def decide_scale(scale_n, words, lines, segs, curves, chains, thin, notes, scale_from=None, sheet_scales=()):
    """The drawing's scale, from the strongest evidence available, before anything is
    measured. Returns (metres per PDF point, record for the standard file).

    Candidates: the stated scale, half and double it (half-size prints, a drawing given the
    wrong one of a sheet's two scales), and every other scale printed on the sheet.
      1. dimension check: printed dimensions measured against their dimension lines, at the
         stated scale and then at each candidate. When enough agree, they decide.
      2. door swings: leafed swings scored against standard door widths at each candidate;
         the clear winner decides when the dimensions can't.
      3. otherwise the scale label as printed.
    Doors and dimensions check each other: when both answer and disagree, it's noted.
    A scale typed by a reviewer (scale_from="user") is kept; the checks only add notes.
    """
    M = M_PER_INCH / 72
    k_stated = scale_n * M
    source = {"user": "user", "other plans": "other plans"}.get(scale_from, "scale label")
    evidence = {"user": "entered on the review page",
                "other plans": "no label; taken from the set's other floor plans"}.get(scale_from,
                                                                                   "as printed on the drawing")
    candidates = sorted({scale_n, scale_n / 2, scale_n * 2} | {s for s in sheet_scales if s and 4 <= s <= 400})

    # 1. dimensions: at the stated scale, then (if they can't decide there) at each candidate
    dim_n, n_dims = None, 0
    # a measurement within 4% of a candidate confirms that candidate exactly (dimension
    # strings are rounded to the inch, so their ratio is a little noisy)
    factor, n_dims = dimension_scale_check(words, segs, k_stated, lines)
    if factor:
        dim_n = scale_n if abs(factor - 1) <= 0.04 else scale_n * factor
    else:
        for c in candidates:
            if c == scale_n:
                continue
            f, nd = dimension_scale_check(words, segs, c * M, lines)
            if f and abs(f - 1) <= 0.04:
                dim_n, n_dims = c, nd
                break

    # 2. door swings with a leaf, voting for a candidate
    radii = leafed_swing_radii(curves, chains, thin, segs)
    door_n, votes = door_scale_votes(radii, candidates)

    def label(n):
        return f"1:{n:g}"

    if scale_from == "user":
        for what, n in (("printed dimensions", dim_n), ("door swings", door_n)):
            if n and abs(n / scale_n - 1) > 0.04:
                notes.append(f"{what} suggest {label(n)}, not the entered scale; the entered scale was kept")
        n_final = scale_n
    elif dim_n:
        n_final = dim_n
        source = "dimension check"
        if abs(dim_n / scale_n - 1) > 0.04:
            evidence = f"{n_dims} printed dimensions agree on {label(dim_n)} (label says {label(scale_n)})"
            notes.append(f"{n_dims} printed dimensions measure the drawing at {label(dim_n)}, not the stated "
                         f"{label(scale_n)}, so the scale was corrected")
        else:
            evidence = f"label confirmed by {n_dims} printed dimensions"
            notes.append(f"scale confirmed by {n_dims} printed dimensions")
        if door_n and abs(door_n / dim_n - 1) > 0.04:
            notes.append(f"door swings point to {label(door_n)} ({votes[door_n]} doors) but the printed dimensions "
                         f"to {label(dim_n)}; the dimensions were used. Check this drawing's scale")
    elif door_n:
        n_final = door_n
        if abs(door_n / scale_n - 1) > 0.04:
            source = "door swings"
            evidence = (f"{votes[door_n]} door swings land on standard door widths at {label(door_n)}, "
                        f"{votes.get(scale_n, 0)} at the stated {label(scale_n)}")
            notes.append(f"door swings measure the drawing at {label(door_n)}, not the stated {label(scale_n)}"
                         f" ({votes[door_n]} doors against {votes.get(scale_n, 0)}), so the scale was corrected "
                         f"before measuring walls and openings")
        else:
            evidence = f"label confirmed by {votes[door_n]} door swings"
    else:
        n_final = scale_n
        if radii and max(votes.values(), default=0) >= 3:
            notes.append(f"door swings don't clearly confirm the scale ({', '.join(f'{label(c)}: {v}' for c, v in votes.items() if v)}); "
                         f"the printed scale was used. Check it")
    k = n_final * M
    return k, {"n": round(n_final, 3), "stated_n": scale_n, "source": source, "evidence": evidence,
               "door_votes": {label(c): v for c, v in votes.items() if v}}


# ---------------------------------------------------------------- 5b. doors from swing arcs
def _arc_from_curve(c):
    """A Bezier piece of a circular arc -> (centre, radius, start, end), or None.
    The centre is where the normals at the two ends cross."""
    p0, p1, p2, p3 = c
    t0 = (p1[0] - p0[0], p1[1] - p0[1])
    t3 = (p3[0] - p2[0], p3[1] - p2[1])
    if math.hypot(*t0) < 1e-6 or math.hypot(*t3) < 1e-6:
        return None
    n0, n3 = (-t0[1], t0[0]), (-t3[1], t3[0])
    centre = line_intersection(p0, n0, p3, n3)
    if centre is None:
        return None
    r0, r3 = math.dist(centre, p0), math.dist(centre, p3)
    if r0 == 0 or abs(r0 - r3) > 0.1 * r0:
        return None
    return centre, (r0 + r3) / 2, p0, p3


def _arc_from_chain(pts):
    """A polyline that follows a circle -> (centre, radius, start, end), or None."""
    import numpy as np
    a = np.array(pts, float)
    x, y = a[:, 0], a[:, 1]
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    cx, cy, c = np.linalg.lstsq(A, x ** 2 + y ** 2, rcond=None)[0]
    r2 = c + cx * cx + cy * cy
    if r2 <= 0:
        return None
    r = math.sqrt(r2)
    if np.abs(np.hypot(x - cx, y - cy) - r).max() > 0.05 * r:
        return None
    srt = np.sort(np.arctan2(y - cy, x - cx))
    gap = np.diff(np.concatenate([srt, [srt[0] + 2 * math.pi]])).max()
    if 2 * math.pi - gap > math.radians(150):                # whole circles (grid bubbles etc.)
        return None
    return (float(cx), float(cy)), r, tuple(pts[0]), tuple(pts[-1])


def _bezier_points(c, n=6):
    p0, p1, p2, p3 = c
    out = []
    for i in range(n + 1):
        u = i / n
        a, b, cc, d = (1 - u) ** 3, 3 * u * (1 - u) ** 2, 3 * u * u * (1 - u), u ** 3
        out.append((a * p0[0] + b * p1[0] + cc * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + cc * p2[1] + d * p3[1]))
    return out


def _fit_circle(pts):
    """Least-squares circle -> (centre, radius, worst error), or None."""
    import numpy as np
    a = np.asarray(pts, float)
    x, y = a[:, 0], a[:, 1]
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    cx, cy, c = np.linalg.lstsq(A, x ** 2 + y ** 2, rcond=None)[0]
    r2 = c + cx * cx + cy * cy
    if r2 <= 0:
        return None
    r = math.sqrt(r2)
    return (float(cx), float(cy)), r, float(np.abs(np.hypot(x - cx, y - cy) - r).max())


def find_door_swings(curves, k, chains=(), short_lines=(), min_r=0.3):
    """Door swings: a quarter circle (or a 45° part of one) with the radius of a door leaf.
    They're drawn as true curves or polylines, often in several pieces and sometimes in
    dozens of tiny ones. Pieces that touch are joined while the result still fits one
    circle (so the two swings of a double door stay apart), then each joined arc is
    checked. Returns [{"hinge", "radius", "ends"}]."""
    import numpy as np
    from collections import defaultdict
    max_r = 1.5 / k
    pieces = []
    for c in curves:
        if math.dist(c[0], c[3]) <= 2 * max_r:
            pieces.append(_bezier_points(c, 4))
    for ch in chains:
        if max(math.dist(p, q) for p, q in zip(ch, ch[1:])) * k < 0.35:
            pieces.append(list(ch))
    for a, b in short_lines:                    # arcs drawn as separate one-line paths
        pieces.append([a, b])
    if not pieces:
        return []

    # endpoints -> pieces, on a 1 pt grid
    grid = defaultdict(list)
    for i, pc in enumerate(pieces):
        for pt in (pc[0], pc[-1]):
            grid[(round(pt[0]), round(pt[1]))].append(i)

    def touching(i):
        out = set()
        for pt in (pieces[i][0], pieces[i][-1]):
            gx, gy = round(pt[0]), round(pt[1])
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    out.update(grid.get((gx + dx, gy + dy), ()))
        out.discard(i)
        return out

    group_of = {}
    groups = []
    for i in range(len(pieces)):
        if i in group_of:
            continue
        members, pts, queue = [i], list(pieces[i]), [i]
        group_of[i] = len(groups)
        while queue and len(members) < 80:
            j = queue.pop()
            for n in touching(j):
                if n in group_of:
                    continue
                trial = pts + pieces[n]
                xs_ = [q[0] for q in trial]
                ys_ = [q[1] for q in trial]
                short = max(max(xs_) - min(xs_), max(ys_) - min(ys_)) < 0.35 / k
                fit = None if short else _fit_circle(trial)
                if short or (fit and fit[2] <= 0.04 * fit[1] and fit[1] <= max_r):
                    members.append(n)
                    pts = trial
                    group_of[n] = len(groups)
                    queue.append(n)
        groups.append(pts)

    swings = []
    for pts in groups:
        if len(pts) < 4:
            continue
        fit = _fit_circle(pts)
        if not fit:
            continue
        (cx, cy), r, err = fit
        if err > 0.05 * r or not min_r <= r * k <= 1.4:
            continue
        ang = np.sort(np.arctan2([p[1] - cy for p in pts], [p[0] - cx for p in pts]))
        gaps = np.diff(np.concatenate([ang, [ang[0] + 2 * math.pi]]))
        i = int(np.argmax(gaps))
        start, sweep = ang[(i + 1) % len(ang)], 2 * math.pi - gaps[i]
        if not math.radians(30) <= sweep <= math.radians(120):   # 45° swings are drawn too
            continue
        ends = [(cx + r * math.cos(start), cy + r * math.sin(start)),
                (cx + r * math.cos(start + sweep), cy + r * math.sin(start + sweep))]
        swings.append({"hinge": (cx, cy), "radius": r, "ends": ends})
    return swings


def doors_from_swings(swings, walls):
    """Each swing becomes an opening on the wall it sits in: from the hinge to the leaf's
    closed position. Two swings that meet in the middle are one double door."""
    doors = []
    for s in swings:
        h = s["hinge"]
        best = None
        for wi, w in enumerate(walls):
            L = math.dist(w["p"], w["q"])
            if L == 0:
                continue
            u = ((w["q"][0] - w["p"][0]) / L, (w["q"][1] - w["p"][1]) / L)
            # the door sits at one face of the wall (plus its frame), so the hinge can be a
            # little off the centreline; the closed leaf runs parallel to the wall from it
            tol = max(w["t"] * 0.75, 0.25 * s["radius"]) + 2
            off_h = perp(h, w["p"], u)
            if abs(off_h) > tol:
                continue
            closed = [e for e in s["ends"] if abs(perp(e, w["p"], u) - off_h) <= 0.12 * s["radius"]]
            if not closed:
                # neither end lies along the wall (a partly-open swing): the closed position is
                # on the wall line, one radius from the hinge, on the side the arc is on
                mid = ((s["ends"][0][0] + s["ends"][1][0]) / 2, (s["ends"][0][1] + s["ends"][1][1]) / 2)
                sign = 1 if project(mid, h, u) >= 0 else -1
                closed = [(h[0] + sign * u[0] * s["radius"], h[1] + sign * u[1] * s["radius"])]
                # the arc must sit within the wall's reach, not across a room
                if abs(perp(mid, w["p"], u) - off_h) > 1.0 * s["radius"]:
                    continue
            for e in closed:
                a, b = sorted((project(h, w["p"], u), project(e, w["p"], u)))
                if -tol <= a and b <= L + tol and (best is None or abs(off_h) < best[0]):
                    best = (abs(off_h), wi, a, b)
        if best:
            doors.append({"wall": best[1], "a": best[2], "b": best[3]})
    merged = []
    for d in sorted(doors, key=lambda d: (d["wall"], d["a"])):
        last = merged[-1] if merged else None
        if last and last["wall"] == d["wall"] and d["a"] <= last["b"] + 0.15 * (d["b"] - d["a"]):
            last["b"] = max(last["b"], d["b"])
            last["double"] = True
        else:
            merged.append(dict(d))
    out = []
    for d in merged:
        w = walls[d["wall"]]
        L = math.dist(w["p"], w["q"])
        u = ((w["q"][0] - w["p"][0]) / L, (w["q"][1] - w["p"][1]) / L)
        out.append({"a": at(w["p"], u, d["a"]), "b": at(w["p"], u, d["b"]), "t": w["t"],
                    "wall": d["wall"], "span": (d["a"], d["b"])})
    return out


# ---------------------------------------------------------------- 6. rooms
def find_rooms(walls, words, room_words, min_area_pt2):
    lines = [LineString([w["p"], w["q"]]) for w in walls]
    faces = [f for f in polygonize(unary_union(lines)) if f.area >= min_area_pt2]
    rooms = []
    for f in faces:
        inside = [w for w in words if f.contains(Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))]
        number = next((w[4] for w in inside if re.fullmatch(r"\d{3,4}[A-Z]?", w[4])), None)
        label_words = [w for w in inside if not DIM_RE.match(w[4]) and not re.fullmatch(r"\d{3,4}[A-Z]?", w[4])]
        name, conf = None, 0.6
        for line in sorted(group_lines(label_words), key=lambda l: -l["height"]):
            if set(line["text"].upper().split()) & room_words:
                name, conf = line["text"].title(), 0.9
                break
        if name is None:
            alpha = [l for l in group_lines(label_words) if re.search(r"[A-Za-z]{3,}", l["text"])]
            if alpha:
                name, conf = max(alpha, key=lambda l: l["height"])["text"].title(), 0.75
        rooms.append({"poly": f, "name": name or "Unnamed room", "number": number, "confidence": conf})
    return rooms


# ---------------------------------------------------------------- 6b. rooms from labels
AREA_RE = re.compile(r"^(\d{1,3}(?:,\d{3})+|\d+)\s*(SF|S\.F\.|SQ\.?\s*FT\.?|M2|M²)$", re.I)
NUMBER_RE = re.compile(r"^[A-Z]{0,6}\d{1,4}[A-Z]?(\.\d+)?$")
NOTE_WORDS = {"DOOR", "JAMB", "INFILL", "REMOVAL", "REMOVE", "REMAIN", "EXISTING", "ALIGN", "FRAME",
              "PATCH", "SEE", "TYP", "PROVIDE", "ABOVE", "BELOW", "VERIFY", "MATCH", "PARTITION",
              "REF", "SIM", "NOTE", "NOTES", "DETAIL", "SHOWN", "INSTALL", "FLOORING", "CANOPY", "JOINT",
              "SYSTEM", "RAIL", "UNIT", "TO", "AT", "W/", "OF", "EQ", "CLR", "MIN", "MAX", "SURFACE"}


def room_labels(words, room_words):
    """Room tags: a name, usually with a room number and/or an area just below it."""
    lines = sorted(group_lines(words), key=lambda l: l["y0"])
    cands = []
    for l in lines:
        text = l["text"].strip()
        if DIM_RE.match(text) or AREA_RE.match(text) or sum(c.isalpha() for c in text) < 3:
            continue
        cx = (l["x0"] + l["x1"]) / 2
        near = [o for o in lines if o is not l and 0 <= o["y0"] - l["y1"] < 4 * l["height"]
                and abs((o["x0"] + o["x1"]) / 2 - cx) < max(l["x1"] - l["x0"], 40)]
        number = next((o["text"].strip() for o in near if NUMBER_RE.match(o["text"].strip().upper())
                       and o["text"].strip().upper() != text.upper()), None)
        area = next((o["text"].strip() for o in near if AREA_RE.match(o["text"].strip())), None)
        keyword = bool(set(re.split(r"[\s/&-]+", text.upper())) & room_words)
        if not (keyword or number or area):
            continue
        sqm = None
        if area:
            m = AREA_RE.match(area)
            value = float(m.group(1).replace(",", ""))
            sqm = value * 0.092903 if m.group(2).upper().startswith(("S", "SQ")) else value
        cands.append({"name": text, "number": number, "area_m2": sqm, "line": l,
                      "pt": (cx, (l["y0"] + l["y1"]) / 2)})
    # a tag's number line isn't a room of its own
    numbers = {c["number"].upper() for c in cands if c["number"]}
    cands = [c for c in cands if c["name"].upper() not in numbers]
    # names over two lines ("GATHERING" / "SPACE"): join into the upper one
    out = []
    for c in cands:
        l = c["line"]
        prev = next((o for o in out if 0 <= l["y0"] - o["line"]["y1"] < 1.6 * l["height"]
                     and abs(o["pt"][0] - c["pt"][0]) < 0.6 * max(l["x1"] - l["x0"], 30)
                     and c["name"].replace(" ", "").isalpha()), None)
        if prev:
            prev["name"] = f"{prev['name']} {c['name']}"
            prev["line"] = {**prev["line"], "y1": l["y1"]}
            prev["number"] = prev["number"] or c["number"]
            prev["area_m2"] = prev["area_m2"] or c["area_m2"]
        else:
            out.append(c)
    # notes and leader text aren't room names
    def note_like(name):
        words_ = re.findall(r"[A-Za-z0-9./-]+", name)
        up = name.upper()
        return (len(words_) > 5 or len(name) > 40 or re.match(r"^\d", name)
                or set(re.findall(r"[A-Z]+", up)) & NOTE_WORDS
                or (len(name.replace(" ", "")) <= 3 and not set(up.split()) & room_words))
    out = [c for c in out if not note_like(c["name"])]
    # where the drawing tags rooms with numbers/areas, notes without them aren't rooms
    strong = [c for c in out if c["number"] or c["area_m2"]]
    if len(strong) >= 3:
        out = strong
    for c in out:
        c["name"] = c["name"].title()
    return out


def _merge_toward_tags(ws, labels, n_labels, cell_m2):
    """A tagged room absorbs neighbouring unlabelled pieces while that brings its area
    closer to the area printed on its tag."""
    import numpy as np
    areas = np.bincount(ws.ravel()).astype(float) * cell_m2
    neighbours = {}
    for a, b in ((ws[:, :-1], ws[:, 1:]), (ws[:-1, :], ws[1:, :])):
        m = (a != b) & (a > 0) & (b > 0)
        for x, y in set(zip(a[m].tolist(), b[m].tolist())):
            neighbours.setdefault(x, set()).add(y)
            neighbours.setdefault(y, set()).add(x)
    owner = {}                                      # anonymous piece -> label it was merged into
    for i, lab in enumerate(labels, 1):
        target = lab.get("area_m2")
        if not target or i >= len(areas):
            continue
        current = areas[i]
        members = {i}
        while True:
            cands = {a for m_ in members for a in neighbours.get(m_, ()) if a > n_labels and a not in owner}
            best = min(cands, key=lambda a: abs(current + areas[a] - target), default=None)
            if best is None or abs(current + areas[best] - target) >= abs(current - target):
                break
            owner[best] = i
            members.add(best)
            current += areas[best]
    for a, i in owner.items():
        ws[ws == a] = i
    return set(owner.values())


def flood_rooms(barriers, labels, k, outline=()):
    """Each labelled room = the open area around its label, bounded by the plan's heavy
    linework (walls), the known door/window openings and the building footprint. Labels
    sharing one open area split it at its narrowest points."""
    import numpy as np
    import cv2
    if not barriers or not labels:
        return [], []
    xs = [c for b in barriers for c in (b[0][0], b[1][0])]
    ys = [c for b in barriers for c in (b[0][1], b[1][1])]
    x0, y0 = min(xs) - 20, min(ys) - 20
    cell = max(0.6, 0.05 / k)                                   # about 5 cm per cell
    gw, gh = int((max(xs) + 20 - x0) / cell) + 1, int((max(ys) + 20 - y0) / cell) + 1
    base = np.zeros((gh, gw), np.uint8)

    def P(pt):
        return (int(round((pt[0] - x0) / cell)), int(round((pt[1] - y0) / cell)))

    for a, b, thick in barriers:
        cv2.line(base, P(a), P(b), 255, thickness=max(1, int(round(thick / cell))))

    # Building footprint: close the outline of the walls (bridging exterior openings up to
    # ~3 m: storefronts, windows drawn with thin lines) and fill it in. Everything outside
    # the footprint counts as wall, so rooms can't leak out of the building.
    from scipy import ndimage
    shape_mask = base.copy()
    for a, b in outline:                                     # thin linework too: storefronts, windows
        cv2.line(shape_mask, P(a), P(b), 255, thickness=1)
    rad = max(1, int(round(1.5 / k / cell)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rad + 1, 2 * rad + 1))
    padded = cv2.copyMakeBorder(shape_mask, rad + 2, rad + 2, rad + 2, rad + 2, cv2.BORDER_CONSTANT, value=0)
    closed = cv2.erode(cv2.dilate(padded, kernel), kernel)
    footprint = ndimage.binary_fill_holes(closed > 0)[rad + 2:-rad - 2, rad + 2:-rad - 2]
    base[~footprint] = 255

    # Rooms grow from their labels. Where several labels share one open area, the area is
    # divided between them at its narrowest points (doorways, wall ends): a seeded watershed
    # on the distance to the nearest wall. Closing small gaps first (an undetected door, a
    # break in a wall) is tried too; when the tag prints an area, the closest match wins.
    from skimage.segmentation import watershed
    seeds = []
    for i, lab_info in enumerate(labels, 1):
        cx, cy = P(lab_info["pt"])
        if 0 <= cx < gw and 0 <= cy < gh:
            seeds.append((i, cx, cy))
    results = {i: [] for i, _, _ in seeds}
    for radius_m in (0.0, 0.3, 0.6):
        r = int(round(radius_m / k / cell))
        m = cv2.dilate(base, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))) if r else base
        free = m == 0
        markers = np.zeros(free.shape, np.int32)
        for i, cx, cy in seeds:
            if not free[cy, cx]:                                  # label on a line: nearest free cell
                ys_, xs_ = np.nonzero(free[max(cy - 6, 0):cy + 7, max(cx - 6, 0):cx + 7])
                if not len(ys_):
                    continue
                j = int(np.argmin((ys_ - 6) ** 2 + (xs_ - 6) ** 2))
                cy2, cx2 = max(cy - 6, 0) + ys_[j], max(cx - 6, 0) + xs_[j]
            else:
                cy2, cx2 = cy, cx
            markers[cy2, cx2] = i
        dist = ndimage.distance_transform_edt(free)
        # Unlabelled open spaces (corridors, out-of-scope areas) get anonymous seeds at the
        # centres of open areas far from every label, so they keep their own share.
        from skimage.feature import peak_local_max
        far = int(round(5.0 / k / cell))
        peaks = peak_local_max(dist, min_distance=max(3, int(round(2.0 / k / cell))),
                               threshold_abs=0.6 / k / cell, exclude_border=False)
        label_pts = np.array([(cy, cx) for _, cx, cy in seeds]) if seeds else np.zeros((0, 2))
        extra = len(labels) + 1
        for py, px in peaks:
            if markers[py, px] == 0 and (not len(label_pts) or
                                         np.min(np.hypot(label_pts[:, 0] - py, label_pts[:, 1] - px)) > far):
                markers[py, px] = extra
                extra += 1
        ws = watershed(-dist, markers, mask=free)
        merged = _merge_toward_tags(ws, labels, len(labels), (cell * k) ** 2)
        for i, _, _ in seeds:
            comp = (ws == i).astype(np.uint8)
            if not comp.any():
                continue
            if r:
                comp = cv2.dilate(comp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
                comp[base > 0] = 0
            area = float(comp.sum()) * (cell * k) ** 2
            if area >= 1.0:
                results[i].append((radius_m, comp, area, i in merged))

    rooms, notes = [], []
    mismatched, estimated = [], []
    for i, _, _ in seeds:
        lab_info = labels[i - 1]
        options = results[i]
        if not options:
            continue
        if lab_info["area_m2"]:
            radius_m, comp, area, pieced = min(options, key=lambda o: abs(o[2] / lab_info["area_m2"] - 1))
        else:
            radius_m, comp, area, pieced = options[0]
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        c = max(contours, key=cv2.contourArea)
        approx = cv2.approxPolyDP(c, max(1.0, 0.04 / k / cell), True).reshape(-1, 2)
        if len(approx) < 3:
            continue
        poly = Polygon([(float(px) * cell + x0, float(py) * cell + y0) for px, py in approx]).buffer(0)
        conf = 0.8
        if lab_info["area_m2"]:
            ratio = area / lab_info["area_m2"]
            if 0.9 <= ratio <= 1.1:
                conf = 0.95
            else:
                conf = 0.6
                mismatched.append(f"{lab_info['name']} ({area:.0f} m² vs tag {lab_info['area_m2']:.0f} m²)")
        if pieced:
            conf = min(conf, 0.6)
            estimated.append(lab_info["name"])
        rooms.append({"poly": poly, "name": lab_info["name"], "number": lab_info["number"],
                      "confidence": conf, "tag_area": lab_info["area_m2"]})
    if estimated:
        notes.append(f"{len(estimated)} rooms are open to their surroundings, so their outline was pieced "
                     f"together to match the area on their tag; check their shape: " + ", ".join(estimated[:6]))
    open_rooms, overlapping = [], []
    if mismatched:
        notes.append(f"{len(mismatched)} rooms don't match the area on their tag (a wall or opening may be "
                     f"missing): " + ", ".join(mismatched[:6]) + (" ..." if len(mismatched) > 6 else ""))

    def listing(names):
        return ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    if open_rooms:
        notes.append(f"{len(open_rooms)} labelled rooms aren't closed off by walls on the drawing "
                     f"(an opening or wall wasn't found), so they were left out: {listing(open_rooms)}")
    if overlapping:
        notes.append(f"{len(overlapping)} labelled rooms share one open area with another room, so only "
                     f"the first was kept: {listing(overlapping)}")
    return rooms, notes


# ---------------------------------------------------------------- run
def extract_floor(drawings, words, meta, scale_n, level, sheet, room_words, exclude=None, lines=None,
                  scale_from=None, window_families=None, sheet_scales=()):
    """Returns (floor dict in the standard format, notes list, stats). `drawings` and
    `words` may already be clipped to one drawing on the sheet; `exclude` is a box to
    leave out (the title block) when reading a whole sheet."""
    notes = []
    w_pt, h_pt = meta["width_pt"], meta["height_pt"]

    chains, fills = [], []
    segs, curves = collect(drawings, w_pt, h_pt, exclude, chains, fills)
    segs = _drop_text_strokes(segs, words)          # text drawn as shapes isn't walls
    wall_segs, thin, heavy = heavy_lines(segs)
    # The scale is settled before anything is measured: wall thicknesses, opening widths and
    # door sizes are all tested in metres, so they must use the final scale.
    k, scale = decide_scale(scale_n, words, lines, segs, curves, chains, thin, notes, scale_from, sheet_scales)
    t_min, t_max = WALL_T_RANGE_M[0] / k, WALL_T_RANGE_M[1] / k
    walls = pair_walls(wall_segs, t_min, t_max)
    filled, cut_openings = walls_from_fills(fills, t_min, t_max, 0.3 / k)
    # Walls drawn in a colour of their own: when that colour's wall-shaped pieces add up to a
    # good part of what was read, trust only walls lying on it. Black outlines elsewhere are
    # fixtures, furniture, note boxes and dimensions.
    found = sum(math.dist(w["p"], w["q"]) for w in walls + filled)
    colour = wall_colour(drawings, t_min, t_max)
    if colour and found and colour[1] >= 0.35 * found and colour[1] * k >= 20:
        name, _, area = colour
        before = len(walls) + len(filled)
        walls = [w for w in walls if on_colour(w, area)]
        filled = [w for w in filled if on_colour(w, area)]
        dropped = before - len(walls) - len(filled)
        if dropped:
            notes.append(f"walls are drawn in their own colour ({name}): {dropped} black outlines that "
                         f"looked like walls (fixtures, furniture, note boxes, dimensions) were left out")
    outlined = list(walls)

    def drawn_as_wall(c):
        """A white shape over a grey wall is an opening only where no wall is drawn with heavy
        outlines along it: new partitions are often drawn white over the grey existing walls."""
        L = math.dist(c["a"], c["b"]) or 1
        u = ((c["b"][0] - c["a"][0]) / L, (c["b"][1] - c["a"][1]) / L)
        covered = 0.0
        for w in outlined:
            wl = math.dist(w["p"], w["q"])
            if not wl or angle_diff(math.atan2(w["q"][1] - w["p"][1], w["q"][0] - w["p"][0]) % math.pi,
                                    math.atan2(u[1], u[0]) % math.pi) > math.radians(5):
                continue
            mid = ((w["p"][0] + w["q"][0]) / 2, (w["p"][1] + w["q"][1]) / 2)
            if abs(perp(mid, c["a"], u)) > max(w["t"], c["t"]):
                continue
            s0, s1 = sorted((project(w["p"], c["a"], u), project(w["q"], c["a"], u)))
            covered += max(0.0, min(s1, L) - max(s0, 0.0))
        return covered > 0.5 * L
    cut_openings = [c for c in cut_openings if not drawn_as_wall(c)]
    if filled:
        walls += filled              # duplicates of outlined walls are joined when lines are merged
        notes.append(f"{len(filled)} wall pieces read from solid fills")
    if not walls:
        return None, notes + ["no walls found (they may be drawn as single lines)"], {}
    walls, gaps = merge_collinear(walls, OPENING_RANGE_M[1] / k, 0.3 / k)
    tidy = regularize(walls, k)                        # straighten, align, unify thicknesses
    walls, more_gaps = merge_collinear(walls, OPENING_RANGE_M[1] / k, 0.3 / k)   # aligned pieces may join now
    gaps += more_gaps
    gaps = [g for g in gaps if math.dist(g["a"], g["b"]) * k >= OPENING_RANGE_M[0]]
    # Openings cut out of filled walls: add those not already found as gaps. Up to the usual
    # opening size they are gaps like any other; wider ones with glass in them are
    # storefronts and become glazed walls (no wall spans them).
    wide_glazing = []
    for c in cut_openings:
        w = math.dist(c["a"], c["b"]) * k
        if w < OPENING_RANGE_M[0]:
            continue
        mid = ((c["a"][0] + c["b"][0]) / 2, (c["a"][1] + c["b"][1]) / 2)
        if any(math.dist(mid, ((g["a"][0] + g["b"][0]) / 2, (g["a"][1] + g["b"][1]) / 2)) < 0.5 * w / k for g in gaps):
            continue
        if w <= OPENING_RANGE_M[1]:
            gaps.append(c)
        elif w <= 15 and classify_gap(c, [], thin, [])[0] == "window":
            wide_glazing.append(c)
    for c in wide_glazing:
        walls.append({"p": c["a"], "q": c["b"], "t": c["t"], "faces": [], "glazed": True})
    # Wider openings drawn between wall ends (overhead doors, runs of glass): a wall piece
    # holds each, with an opening its full width. Read as a window until a schedule says it's
    # a door (overhead doors are listed on the door schedule by size).
    wide_spans = bridged_wide_gaps(walls, thin, k)
    for c in wide_spans:
        walls.append({"p": c["a"], "q": c["b"], "t": c["t"], "faces": []})
    if wide_spans:
        notes.append(f"{len(wide_spans)} openings wider than a usual door found between wall ends "
                     f"(overhead doors or runs of glass)")

    # Doors come from their swing arcs (hinge = arc centre, width = radius); gaps in the
    # walls then decide windows and plain openings.
    door_widths = []
    typed = []
    short_lines = [(s.p, s.q) for s in thin if 0.02 <= s.length * k < 0.35]
    doors = doors_from_swings(find_door_swings(curves, k, chains, short_lines), walls)
    for d in doors:
        typed.append((d, "door", 0.9))
        door_widths.append(math.dist(d["a"], d["b"]) * k)

    def covered_by_door(g):
        mid = ((g["a"][0] + g["b"][0]) / 2, (g["a"][1] + g["b"][1]) / 2)
        for d in doors:
            if math.dist(mid, ((d["a"][0] + d["b"][0]) / 2, (d["a"][1] + d["b"][1]) / 2)) < \
                    0.5 * (math.dist(g["a"], g["b"]) + math.dist(d["a"], d["b"])):
                return True
        return False

    for c in wide_glazing:
        typed.append(({"a": c["a"], "b": c["b"], "t": c["t"]}, "window", 0.85))
    for c in wide_spans:
        typed.append(({"a": c["a"], "b": c["b"], "t": c["t"], "wide": True}, "window", 0.6))
    for g in gaps:
        if covered_by_door(g):
            continue
        kind, conf = classify_gap(g, [], thin, wall_segs)        # arcs already used for doors
        if kind is None:
            continue                                           # a junction: the wall just continues
        typed.append((g, kind, conf))
    if door_widths:
        mid = sorted(door_widths)[len(door_widths) // 2]
        if mid > 1.4 or mid < 0.6:
            notes.append(f"doors measure {mid:.2f} m wide; the scale may be wrong")

    walls = [w for w in walls if math.dist(w["p"], w["q"]) >= 1.0]
    junctions = snap_ends(walls)
    tidy["ends_closed"] = close_loose_ends(walls, junctions, k)
    joined = {i for _, ids in junctions for i in ids}
    keep = [i for i, w in enumerate(walls)
            if math.dist(w["p"], w["q"]) * k >= 0.05                     # not snapped to nothing
            and (i in joined or math.dist(w["p"], w["q"]) * k >= 0.4)]   # tiny loose bits aren't walls
    remap = {old: new for new, old in enumerate(keep)}
    walls = [walls[i] for i in keep]
    junctions = [[pt, {remap[i] for i in ids if i in remap}] for pt, ids in junctions]
    # Windows from the drawing's own window tags (W3, SF12...): they replace windows guessed
    # from wall gaps at the same place; storefronts filling a gap become glazed walls.
    if window_families:
        from .windows import find_tags, windows_from_tags
        tagged, glazed_walls, wnotes = windows_from_tags(find_tags(words, window_families), thin, walls, k,
                                                             [g for g, _, _ in typed] + gaps)
        notes += wnotes
        if tagged:
            def covered(g):
                mid = ((g["a"][0] + g["b"][0]) / 2, (g["a"][1] + g["b"][1]) / 2)
                for wnd in tagged:
                    L = math.dist(wnd["a"], wnd["b"]) or 1
                    u = ((wnd["b"][0] - wnd["a"][0]) / L, (wnd["b"][1] - wnd["a"][1]) / L)
                    if -0.3 / k <= project(mid, wnd["a"], u) <= L + 0.3 / k and \
                            abs(perp(mid, wnd["a"], u)) <= max(wnd["t"], g["t"]) + 0.2 / k:
                        return True
                return False
            before = sum(kind == "window" for _, kind, _ in typed)
            typed = [(g, kind, conf) for g, kind, conf in typed
                     if not (covered(g) and (kind == "window" or conf <= 0.5))]
            replaced = before - sum(kind == "window" for _, kind, _ in typed)
            walls += glazed_walls
            typed += [({"a": wnd["a"], "b": wnd["b"], "t": wnd["t"], "code": wnd["code"], "above": wnd["above"]},
                       "window", wnd["confidence"]) for wnd in tagged]
            if replaced:
                notes.append(f"{replaced} windows guessed from wall gaps were replaced by tagged windows")
            if glazed_walls:
                notes.append(f"{len(glazed_walls)} storefronts fill a gap between walls, so they were added as "
                             f"glazed wall segments")
    # Transom and clerestory windows named in words beside a wall (their tags can be shapes)
    from .windows import windows_from_labels
    named = windows_from_labels(words, walls, k, [g for g, kind, _ in typed if kind == "window"])
    if named:
        typed += [(g, "window", 0.7) for g in named]
        notes.append(f"{len(named)} high windows placed where the drawing names them in words "
                     f"({', '.join(sorted({g['label'] for g in named}))}); {LABEL_WINDOW_NOTE}")

    barriers = [(s.p, s.q, 1.0) for s in wall_segs] + [(g["a"], g["b"], g["t"]) for g, _, _ in typed] + \
               [(w["p"], w["q"], w["t"]) for w in walls]
    import numpy as np
    if segs:
        arr = np.array([[*s.p, *s.q] for s in segs])
        lens = np.array([s.length for s in segs])
        span = max(np.ptp(arr[:, [0, 2]]), np.ptp(arr[:, [1, 3]]))
        solid = ~_dashed(arr, lens, 0.1 * span) & (lens < 0.35 * span)
        outline = [(s.p, s.q) for s, ok in zip(segs, solid) if ok]
    else:
        outline = []
    labelled, room_notes = flood_rooms(barriers, room_labels(words, room_words), k, outline)
    notes += room_notes
    faces = find_rooms(walls, words, room_words, 1.0 / (k * k))
    # keep enclosed areas between walls that don't overlap a labelled room
    rooms = labelled + [f for f in faces
                        if not any(f["poly"].representative_point().within(r["poly"]) or
                                   r["poly"].representative_point().within(f["poly"]) for r in labelled)]
    # An area closed off by walls on every side is a real space even without a label (on a
    # renovation, rooms outside the work often carry no tag): its outline is sure, only its
    # name is missing. Cavities under 0.5 m² are the inside of a wall, not a space.
    cavities = [r for r in rooms if r["name"] == "Unnamed room" and r["poly"].area * k * k < 0.5]
    rooms = [r for r in rooms if r not in cavities]
    small = 0
    for r in rooms:
        if r["name"] == "Unnamed room" and r in faces:
            r["confidence"] = 0.8
            small += r["poly"].area * k * k < 2.5
    if cavities:
        notes.append(f"{len(cavities)} spaces under 0.5 m² between wall lines left out (wall cavities, not rooms)")
    if small:
        notes.append(f"{small} small unlabelled spaces (under 2.5 m², likely shafts or chases) kept as unnamed rooms")

    # Convert to meters, y pointing up, origin at the floor's lower-left corner
    xs = [c for w in walls for c in (w["p"][0], w["q"][0])]
    ys = [c for w in walls for c in (w["p"][1], w["q"][1])]
    ox, oy = min(xs), max(ys)

    def m(pt):
        return [round((pt[0] - ox) * k, 3), round((oy - pt[1]) * k, 3)]

    def bbox(pts, pad=0):
        px = [p[0] for p in pts]; py = [p[1] for p in pts]
        return [round(min(px) - pad, 1), round(min(py) - pad, 1), round(max(px) + pad, 1), round(max(py) + pad, 1)]

    size = ((max(xs) - min(xs)) * k, (max(ys) - min(ys)) * k)
    if not (2 <= max(size) <= 500):
        notes.append(f"floor measures {size[0]:.1f} x {size[1]:.1f} m; check the scale")

    page_no = meta["page_no"]
    used_ids = set()
    place = sheet or f"page{page_no + 1}"

    def stable_id(prefix, *parts):
        """Same element, same id: a hash of the sheet, the element type and its geometry
        (page points on a 2 pt grid), not its position in a list. Lets revisions and the
        estimator's comparison match elements across runs."""
        h = hashlib.sha1("|".join(str(x) for x in (place, prefix) + parts).encode()).hexdigest()[:10]
        eid, n = f"{prefix}-{h}", 2
        while eid in used_ids:                       # identical geometry twice: keep both, distinct
            eid, n = f"{prefix}-{h}-{n}", n + 1
        used_ids.add(eid)
        return eid

    def grid(pt):
        return (round(pt[0] / 2) * 2, round(pt[1] / 2) * 2)

    out_walls, wall_ids = [], {}
    for i, w in enumerate(walls):
        wid = stable_id("w", *sorted([grid(w["p"]), grid(w["q"])]))
        wall_ids[i] = wid
        t_m = w["t"] * k
        conf = 0.9 if 0.08 <= t_m <= WALL_T_RANGE_M[1] else 0.75     # old masonry runs to 0.65 m
        out_walls.append({"id": wid, "start": m(w["p"]), "end": m(w["q"]), "thickness": round(t_m, 3),
                          "confidence": conf, "source": {"page": page_no, "bbox": bbox([w["p"], w["q"]], w["t"] / 2)}})
        if w.get("glazed"):
            out_walls[-1]["wall_type"] = "GLAZED"

    out_openings = []
    for n, (g, kind, conf) in enumerate(typed, 1):
        # find the wall this gap sits in and its distance along that wall
        mid_pt = ((g["a"][0] + g["b"][0]) / 2, (g["a"][1] + g["b"][1]) / 2)
        best = min(range(len(walls)), key=lambda i: LineString([walls[i]["p"], walls[i]["q"]]).distance(Point(mid_pt)))
        w = walls[best]
        L = math.dist(w["p"], w["q"])
        u = ((w["q"][0] - w["p"][0]) / L, (w["q"][1] - w["p"][1]) / L)
        offset = min(project(g["a"], w["p"], u), project(g["b"], w["p"], u))
        width = math.dist(g["a"], g["b"])
        if kind == "door":                                 # standard door sizes, centre kept
            snapped = snap_door_width(width * k) / k
            offset += (width - snapped) / 2
            width = snapped
        oid = stable_id("d" if kind == "door" else "n", wall_ids[best], round(offset * k / 0.05),
                        round(width * k / 0.05))
        o = {"id": oid, "type": kind, "wall_id": wall_ids[best],
             "offset": round(max(offset, 0) * k, 3), "width": round(width * k, 3),
             "height": DOOR_H if kind == "door" else WINDOW_H, "confidence": conf,
             "source": {"page": page_no, "bbox": bbox([g["a"], g["b"]], w["t"])}}
        if kind == "window":
            o["sill_height"] = WINDOW_SILL
            if g.get("code"):
                o["type_code"] = g["code"]
            if g.get("above"):                    # high window / borrowed lite over a solid wall
                o["sill_height"] = ABOVE_SILL
            if g.get("height_m"):
                o["height"] = g["height_m"]
            if walls[best].get("glazed"):         # storefront: glass to the usual storefront head
                o["sill_height"] = 0.0
                o["height"] = STOREFRONT_H
        out_openings.append(o)
    if any(tidy.get(x) for x in ("straightened", "aligned", "ends_closed")):
        notes.append(f"geometry tidied: {tidy.get('straightened', 0)} walls straightened, "
                     f"{tidy.get('aligned', 0)} wall pieces aligned, {tidy.get('ends_closed', 0)} loose wall ends "
                     f"connected, {tidy.get('thicknesses', 0)} wall thicknesses used")

    out_junctions = [{"point": m(pt), "walls": sorted(wall_ids[i] for i in ids)}
                     for pt, ids in junctions if len(ids) >= 2]

    out_rooms = []
    for n, r in enumerate(rooms, 1):
        poly = r["poly"]
        if poly.geom_type != "Polygon":                     # split into pieces: keep the main one
            parts = [g for g in getattr(poly, "geoms", []) if g.geom_type == "Polygon"]
            if not parts:
                continue
            poly = max(parts, key=lambda g: g.area)
        pts = list(poly.exterior.coords)[:-1]
        anchor = (r["name"], r.get("number") or "") if r["name"] != "Unnamed room" else \
            ("", grid((poly.centroid.x, poly.centroid.y)))
        room = {"id": stable_id("r", *anchor), "name": r["name"], "outline": [m(p) for p in pts],
                "confidence": r["confidence"], "source": {"page": page_no, "bbox": bbox(pts)}}
        if r.get("number"):
            room["number"] = r["number"]
        if r.get("tag_area"):
            room["tag_area_m2"] = round(r["tag_area"], 2)
        out_rooms.append(room)
    if not out_rooms:
        notes.append("no closed rooms found; walls may not connect")

    floor = {"level": level, "elevation": 0.0, "height": 0.0, "source_sheet": sheet or "",
             "walls": out_walls, "junctions": out_junctions, "openings": out_openings, "rooms": out_rooms}
    floor["scale"] = scale
    stats = {"scale_source": scale["source"], "walls": len(out_walls), "doors": sum(o["type"] == "door" for o in out_openings),
             "windows": sum(o["type"] == "window" for o in out_openings), "rooms": len(out_rooms),
             "wall_pen": heavy, "origin_pt": [ox, oy], "m_per_pt": k}
    return floor, notes, stats


# ---------------------------------------------------------------- drawing areas on a sheet
def _segments_array(drawings):
    """All straight pieces of every path as an (n, 4) array: x0, y0, x1, y1."""
    import numpy as np
    segs = []
    for d in drawings:
        for item in d["items"]:
            k = item[0]
            if k == "l":
                segs.append((*item[1], *item[2]))
            elif k == "re":
                x0, y0, x1, y1 = item[1]
                segs += [(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)]
            elif k == "qu":
                a, b, c, e = item[1]
                segs += [(*a, *b), (*b, *e), (*e, *c), (*c, *a)]
            elif k == "c":
                segs.append((*item[1], *item[4]))
    return np.array(segs, dtype=float).reshape(-1, 4)


def _dashed(segs, length, min_span):
    """Marks segments that are dashes of a long dashed line: many short pieces on the
    same straight line whose combined span is long."""
    import numpy as np
    from collections import defaultdict
    ang = np.arctan2(segs[:, 3] - segs[:, 1], segs[:, 2] - segs[:, 0]) % np.pi
    off = -segs[:, 0] * np.sin(ang) + segs[:, 1] * np.cos(ang)       # distance of the line from origin
    groups = defaultdict(list)
    short = np.where((length > 0.2) & (length < 30))[0]
    for i in short:
        groups[(round(float(ang[i]), 2), round(float(off[i]) / 1.5))].append(i)
    out = np.zeros(len(segs), bool)
    for idx in groups.values():
        if len(idx) < 4:
            continue
        a = ang[idx[0]]
        u = np.array([np.cos(a), np.sin(a)])
        s = np.concatenate([segs[idx, 0:2] @ u, segs[idx, 2:4] @ u])
        if s.max() - s.min() >= min_span:
            out[idx] = True
    return out


def _occupancy(drawings, W, H, exclude, cell, max_len_frac=0.6):
    import numpy as np
    segs = _segments_array(drawings)
    gw, gh = int(W / cell) + 1, int(H / cell) + 1
    grid = np.zeros((gh, gw), bool)
    if not len(segs):
        return grid
    length = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1])
    keep = (length < max_len_frac * min(W, H)) & ~_dashed(segs, length, 0.12 * min(W, H))
    segs, length = segs[keep], length[keep]                # drop long and dashed lines (grid lines)
    if not len(segs):
        return grid
    n = np.maximum((length / cell).astype(int), 1) + 1
    idx = np.repeat(np.arange(len(segs)), n)
    t = np.concatenate([np.linspace(0, 1, k) for k in n])
    x = segs[idx, 0] + (segs[idx, 2] - segs[idx, 0]) * t
    y = segs[idx, 1] + (segs[idx, 3] - segs[idx, 1]) * t
    if exclude:
        inside = (x >= exclude[0]) & (x <= exclude[2]) & (y >= exclude[1]) & (y <= exclude[3])
        x, y = x[~inside], y[~inside]
    margin = 0.045 * min(W, H)                                # sheet border and its zone markers
    keep = (x > margin) & (x < W - margin) & (y > margin) & (y < H - margin)
    x, y = x[keep], y[keep]
    grid[np.clip((y / cell).astype(int), 0, gh - 1), np.clip((x / cell).astype(int), 0, gw - 1)] = True
    return grid


def _xy_cut(grid, box, gap_cells, thr, out, depth=0):
    """Recursive XY-cut: split on empty gutters. A gutter may be crossed by a few thin
    lines (grid lines, leaders): it's 'empty' when under thr of its cells are filled."""
    import numpy as np
    y0, y1, x0, x1 = box
    sub = grid[y0:y1, x0:x1]
    if not sub.any() or depth > 12:
        return
    rows, cols = np.where(sub)
    y0, y1, x0, x1 = y0 + rows.min(), y0 + rows.max() + 1, x0 + cols.min(), x0 + cols.max() + 1
    sub = grid[y0:y1, x0:x1]
    for axis in (0, 1):                     # 0: vertical gutters (split x), 1: horizontal (split y)
        profile = sub.mean(axis=axis)
        empty = profile < thr
        runs, start = [], None
        for i, e in enumerate(empty):
            if e and start is None:
                start = i
            if (not e or i == len(empty) - 1) and start is not None:
                end = i if not e else i + 1
                if end - start >= gap_cells and start > 0 and end < len(empty):
                    runs.append((start, end))
                start = None
        if runs:
            cuts = [0] + [c for r in runs for c in r] + [len(empty)]
            for a, b in zip(cuts[::2], cuts[1::2]):
                child = (y0, y1, x0 + a, x0 + b) if axis == 0 else (y0 + a, y0 + b, x0, x1)
                _xy_cut(grid, child, gap_cells, thr, out, depth + 1)
            return
    out.append((y0, y1, x0, x1))


def drawing_regions(drawings, W, H, exclude=None, captions=(), cell=6.0, dilate=3, max_len_frac=0.6):
    """Splits the sheet's linework into separate drawings. Long and dashed lines (grid
    lines, long leaders) are left out because they bridge between drawings. A group that
    still holds several captions is cut along its emptiest line between them.
    Returns [x0, y0, x1, y1] boxes."""
    from scipy import ndimage
    occ = _occupancy(drawings, W, H, exclude, cell, max_len_frac)
    grid = ndimage.binary_dilation(occ, iterations=dilate)
    labels, _ = ndimage.label(grid)
    boxes = []
    for sl in ndimage.find_objects(labels):
        b = [sl[1].start * cell, sl[0].start * cell, sl[1].stop * cell, sl[0].stop * cell]
        if (b[2] - b[0]) * (b[3] - b[1]) > 0.002 * W * H:     # ignore small notes and symbols
            boxes.extend(_split_on_captions(occ, b, list(captions), cell))
    return boxes


def _captions_in(box, captions):
    return [c for c in captions if box[0] - 20 <= c[0] <= box[2] and box[1] <= c[1] <= box[3] + 60]


def _split_on_captions(occ, box, captions, cell, depth=0):
    """Recursively cut a box until each part holds at most one caption. Captions sit at
    the bottom-left of their drawing, so a vertical cut must have captions on both sides,
    and a horizontal cut must fall below an upper caption and above a lower one."""
    caps = _captions_in(box, captions)
    if len(caps) <= 1 or depth > 8:
        return [box]
    x0, y0, x1, y1 = [int(v / cell) for v in box]
    sub = occ[y0:y1, x0:x1]
    best = None
    # vertical cuts between captions side by side (same row of captions)
    cols = sub.mean(axis=0)
    band = 0.1 * (box[3] - box[1])
    by_x = sorted(caps, key=lambda c: c[0])
    for ca, cb in zip(by_x, by_x[1:]):
        if abs(ca[3] - cb[3]) > band:
            continue
        a, b = int(ca[2] / cell) - x0, int(cb[0] / cell) - x0     # after the left caption ends
        if b - a > 4:
            i = a + 2 + int(cols[a + 2:b - 1].argmin())
            score = cols[max(i - 2, 0):i + 3].mean()
            if best is None or score < best[0]:
                best = (score, "x", i)
    # horizontal cuts between captions (just below the upper caption)
    ys = sorted(set(int(c[3] / cell) - y0 for c in caps))
    rows = sub.mean(axis=1)
    for a, b in zip(ys, ys[1:]):
        lo, hi = a + 1, min(b - 3, a + 30)        # within ~180 pt below the upper caption
        if hi - lo > 2:
            i = lo + int(rows[lo:hi].argmin())
            score = rows[max(i - 2, 0):i + 3].mean()
            if best is None or score < best[0]:
                best = (score, "y", i)
    if best is None:
        return [box]
    _, axis, i = best
    span = (x1 - x0) if axis == "x" else (y1 - y0)
    if not (4 <= i <= span - 4):
        return [box]
    if axis == "x":
        parts = [[box[0], box[1], (x0 + i) * cell, box[3]], [(x0 + i) * cell, box[1], box[2], box[3]]]
    else:
        parts = [[box[0], box[1], box[2], (y0 + i) * cell], [box[0], (y0 + i) * cell, box[2], box[3]]]
    out = []
    for part in parts:
        out.extend(_split_on_captions(occ, part, captions, cell, depth + 1))
    return out


def region_for_caption(regions, caption):
    """The drawing a caption belongs to: captions sit at the bottom of their drawing."""
    cx0, cy0, cx1, cy1 = caption
    best = None
    for r in regions:
        overlap_x = min(r[2], cx1) - max(r[0], cx0)
        if overlap_x <= 0 and not (r[0] - 50 <= cx0 <= r[2]):
            continue
        if not (r[1] < cy0 and r[3] >= cy0 - 150):           # drawing above (or around) the caption
            continue
        dist = max(0, cy0 - r[3])
        area = (r[2] - r[0]) * (r[3] - r[1])
        key = (dist > 60, dist, -area)
        if best is None or key < best[0]:
            best = (key, r)
    return best[1] if best else None


def clip_page(drawings, words, box, pad=8):
    """Only the linework and words inside one drawing's area."""
    x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad

    def inside(p):
        return x0 <= p[0] <= x1 and y0 <= p[1] <= y1

    out = []
    for d in drawings:
        items = []
        for item in d["items"]:
            k = item[0]
            if k == "l":
                pts = [item[1], item[2]]
            elif k == "re":
                pts = [item[1][:2], item[1][2:]]
            elif k == "qu":
                pts = item[1]
            elif k == "c":
                pts = item[1:5]
            else:
                continue
            if all(inside(p) for p in pts):
                items.append(item)
        if items:
            out.append({**d, "items": items})
    kept = [w for w in words if inside(((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))]
    return out, kept
