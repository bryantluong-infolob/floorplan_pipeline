"""Windows from the drawings' own window tags.

Floor plans tag every window or storefront with its type code (W1, W5, SF3...), and the
set explains those codes on a window schedule, window types or storefront types sheet.
Reading windows from the tags is far more reliable than guessing from thin lines in wall
gaps, because the tag says there IS a window here, and which type.

  1. learn_window_codes(): which code families (W, SF, ...) are windows in this set: codes
     on the floor plans that also appear on a window / storefront / glazing sheet, and not
     mainly on a wall-types sheet.
  2. find_tags(): the window tags on one floor plan drawing, with "ABOVE" notes (a high
     window or borrowed lite over a solid wall).
  3. windows_from_tags(): for each tag, follow its leader line if it has one (the leader
     ends on the window), find the run of thin glazing lines there, and measure its length.
     That run becomes the window. Storefronts that fill a gap between walls become their
     own glazed wall segment, so rooms close at them and nothing is counted twice.
"""
import math
import re
import statistics
from collections import Counter, defaultdict

CODE_RE = re.compile(r"^([A-Z]{1,3})-?(\d{1,3})([A-Z]?)$")
# Titles of sheets/drawings that explain window codes (short lines only: notes that merely
# mention a storefront don't count)
WINDOW_TITLE_RE = re.compile(r"\b(WINDOW\s+(SCHEDULE|TYPES?|ELEVATIONS?|LEGEND)|STOREFRONT\s+(TYPES?|ELEVATIONS?|"
                             r"SCHEDULE)|CURTAIN\s*WALL\s+(TYPES?|ELEVATIONS?)|GLAZING\s+TYPES?|"
                             r"WINDOW\s+AND\s+STOREFRONT|BORROWED\s+LITES?)\b", re.I)
DEFAULT_WIDTH_M = 1.2
_DEFAULT_PREFIXES = ["W", "WN", "WD", "WT", "WIN", "SF", "CW", "GL", "SG", "CL", "BL"]


def window_prefixes():
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "config" / "drawing_words.json"
    try:
        return set(json.loads(path.read_text()).get("window_tag_prefixes", _DEFAULT_PREFIXES))
    except Exception:
        return set(_DEFAULT_PREFIXES)


def family(code):
    m = CODE_RE.match(code)
    return m.group(1) if m else None


def is_window_sheet(lines):
    return any(WINDOW_TITLE_RE.search(l["text"]) and len(l["text"].split()) <= 7 for l in (lines or []))


def learn_window_codes(plan_words, other_pages, prefixes=None):
    """plan_words: words of the floor plan pages. other_pages: [(words, lines)] of every page.
    Window tags start with a conventional prefix (config: window_tag_prefixes). Grid lines and
    view references (A, B, C...) also look like codes, so a prefix is only used when its tags
    also appear on one of the set's window / storefront / curtain wall sheets. A set with no
    such sheet uses the prefixes as they are. Returns (families, notes)."""
    prefixes = prefixes or window_prefixes()
    plan_codes = Counter(w[4] for w in plan_words if family(w[4]) in prefixes)
    if not plan_codes:
        return set(), []
    window_words = [{w[4] for w in words} for words, lines in other_pages if is_window_sheet(lines)]
    counts = Counter(family(c) for c in plan_codes.elements())
    if window_words:
        families = {f for f in counts if any(any(family(c) == f for c in ws if c in plan_codes) for ws in window_words)}
        dropped = sorted(set(counts) - families)
        notes = ["window tags read from the plans: " + ", ".join(f"{f} ({counts[f]})" for f in sorted(families))] \
            if families else []
        if dropped:
            notes.append("tags starting with " + ", ".join(dropped) + " look like window tags but aren't on the "
                         "set's window sheets, so they were not used")
        return families, notes
    families = set(counts)
    return families, ["no window schedule or types sheet found; tags starting with " + ", ".join(sorted(families))
                      + " were taken as window tags"]


def find_tags(words, families):
    """[(code, box, above)] for window tags among a drawing's words."""
    tags = []
    for w in words:
        if family(w[4]) not in families:
            continue
        h = (w[3] - w[1]) or 1
        above = any(o[4].upper() in ("ABOVE", "ABV", "ABV.", "HIGH") and abs(o[1] - w[1]) < 0.6 * h
                    and 0 <= o[0] - w[2] < 4 * h for o in words)
        tags.append((w[4], tuple(w[:4]), above))
    return tags


# ---------------------------------------------------------------- geometry helpers
def _angle_diff(a, b):
    d = abs(a - b) % math.pi
    return min(d, math.pi - d)


def _project(pt, o, u):
    return (pt[0] - o[0]) * u[0] + (pt[1] - o[1]) * u[1]


def _perp(pt, o, u):
    return -(pt[0] - o[0]) * u[1] + (pt[1] - o[1]) * u[0]


def _at(o, u, s, t=0.0):
    return (o[0] + u[0] * s - u[1] * t, o[1] + u[1] * s + u[0] * t)


def _leader_end(box, thin):
    """The far end of a leader line starting at the tag (the tag's symbol is drawn around the
    text, so a leader starts within about one tag width of it and runs well beyond)."""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    size = max(x1 - x0, y1 - y0)
    near, far_min = 1.3 * size, 2.0 * size
    best = None
    for s in thin:
        for a, b in ((s.p, s.q), (s.q, s.p)):
            da, db = math.dist(a, (cx, cy)), math.dist(b, (cx, cy))
            if da <= near and db >= far_min and db < 25 * size and (best is None or db > best[0]):
                best = (db, b)
    return best[1] if best else None


def _glazing_run(anchor, thin, walls, k, reach_m, gaps=()):
    """The window at a tag, found along a wall line: returns (start, end, thickness,
    direction, inside_wall) or None.

    Windows sit in line with the walls. For each wall line near the anchor:
      - anchor within a solid wall (a window drawn inside the wall, or a gap already
        bridged when walls were joined): the window is the stretch of that wall covered by
        thin glazing lines around the anchor
      - anchor in the gap between two wall ends on the same line (a storefront): the window
        is that gap, if glazing lines cover most of it
    Glazing lines must lie inside the wall's band, which keeps dimension lines, grid lines
    and leaders out."""
    reach = reach_m / k
    best = None
    for w in walls:
        L = math.dist(w["p"], w["q"])
        if not L:
            continue
        u = ((w["q"][0] - w["p"][0]) / L, (w["q"][1] - w["p"][1]) / L)
        off = _perp(anchor, w["p"], u)
        target = _project(anchor, w["p"], u)
        if abs(off) > reach + w["t"] / 2 or not -15 / k <= target <= L + 15 / k:
            continue
        ang = math.atan2(u[1], u[0]) % math.pi
        half = w["t"] / 2 + 0.03 / k

        def on_line(p_):
            return abs(_perp(p_, w["p"], u)) <= half
        # solid walls on this line, and thin lines inside its band
        solid = sorted(sorted((_project(v["p"], w["p"], u), _project(v["q"], w["p"], u))) for v in walls
                       if _angle_diff(math.atan2(v["q"][1] - v["p"][1], v["q"][0] - v["p"][0]) % math.pi, ang)
                       < math.radians(3) and on_line(((v["p"][0] + v["q"][0]) / 2, (v["p"][1] + v["q"][1]) / 2)))
        glass = [s for s in thin if s.length >= 0.1 / k and _angle_diff(s.angle, ang) < math.radians(3)
                 and on_line(s.p) and on_line(s.q)]
        if len({round(_perp(s.p, w["p"], u) * k / 0.01) for s in glass}) < 2:
            continue                                   # glass is drawn as 2+ parallel lines
        gspans = sorted(sorted((_project(s.p, w["p"], u), _project(s.q, w["p"], u))) for s in glass)
        runs = []
        for a, b in gspans:
            if runs and a <= runs[-1][1] + 0.15 / k:
                runs[-1][1] = max(runs[-1][1], b)
            else:
                runs.append([a, b])

        def covered(a, b):
            return sum(max(0, min(b, r[1]) - max(a, r[0])) for r in runs)

        host = next(((a, b) for a, b in solid if a - 0.05 / k <= target <= b + 0.05 / k), None)
        if host:
            # Within a wall. Its heavy lines break where the window is (walls were joined
            # across those breaks): the break nearest the target is the window. Without a
            # break, the glazed stretch around the target, unless it runs along most of the
            # wall (then it's the wall's own thin face lines, not glass).
            breaks = [sorted((_project(g["a"], w["p"], u), _project(g["b"], w["p"], u))) for g in gaps
                      if on_line(((g["a"][0] + g["b"][0]) / 2, (g["a"][1] + g["b"][1]) / 2))
                      and abs(_angle_diff(math.atan2(g["b"][1] - g["a"][1], g["b"][0] - g["a"][0]) % math.pi, ang))
                      < math.radians(3)]
            near_breaks = [g for g in breaks if g[0] - 0.4 / k <= target <= g[1] + 0.4 / k]
            if near_breaks:
                a, b = min(near_breaks, key=lambda g: 0 if g[0] <= target <= g[1] else
                           min(abs(g[0] - target), abs(g[1] - target)))
            else:
                run = next((r for r in runs if r[0] - 0.3 / k <= target <= r[1] + 0.3 / k), None)
                if not run:
                    continue
                a, b = max(run[0], host[0]), min(run[1], host[1])
                if (b - a) > 0.6 * (host[1] - host[0]) or (b - a) * k > 6:
                    continue
            inside = True
        else:                                          # between two wall ends: the gap
            left = max((b for a, b in solid if b <= target), default=None)
            right = min((a for a, b in solid if a >= target), default=None)
            if left is None or right is None or (right - left) * k > 15:
                continue
            if covered(left, right) < 0.8 * (right - left):
                continue
            a, b = left, right
            inside = False
        length = (b - a) * k
        if not 0.3 <= length <= 15:
            continue
        score = abs(off) + (0 if a <= target <= b else min(abs(a - target), abs(b - target)))
        if best is None or score < best[0]:
            mid_off = _perp(((w["p"][0] + w["q"][0]) / 2, (w["p"][1] + w["q"][1]) / 2), w["p"], u)
            best = (score, _at(w["p"], u, a, mid_off), _at(w["p"], u, b, mid_off), w["t"], u, inside)
    return best[1:] if best else None


def _seg_dist(pt, s):
    px, py = pt
    (ax, ay), (bx, by) = s.p, s.q
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0 if L2 == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.dist(pt, (ax + t * dx, ay + t * dy))


def _nearest_wall(pt, walls, max_d):
    best = None
    for i, w in enumerate(walls):
        L = math.dist(w["p"], w["q"])
        if not L:
            continue
        u = ((w["q"][0] - w["p"][0]) / L, (w["q"][1] - w["p"][1]) / L)
        s = _project(pt, w["p"], u)
        if not -w["t"] <= s <= L + w["t"]:
            continue
        d = abs(_perp(pt, w["p"], u))
        if d <= max_d and (best is None or d < best[0]):
            best = (d, i, u, s)
    return best


# ---------------------------------------------------------------- tags -> windows
def windows_from_tags(tags, thin, walls, k, gaps=()):
    """Returns (windows, new_walls, notes). Each window: {"a", "b", "t", "code", "above",
    "confidence", "measured"}. new_walls are glazed wall segments for storefronts that fill a
    gap between walls (appended by the caller)."""
    found = []
    for code, box, above in tags:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        leader = _leader_end(box, thin)
        anchor = leader or (cx, cy)
        run = None if above else _glazing_run(anchor, thin, walls, k, 0.4 if leader else 2.0, gaps)
        found.append({"code": code, "above": above, "anchor": anchor, "leader": bool(leader), "run": run})

    # widths measured per type, for tags where the run couldn't be measured
    measured = defaultdict(list)
    for f in found:
        if f["run"]:
            measured[f["code"]].append(math.dist(f["run"][0], f["run"][1]) * k)
    # Windows of one type are one size. A type's size is the median of its measurements
    # (with only two that disagree, the smaller: wrong runs come out too long, not too short).
    type_width = {}
    for c, v in measured.items():
        v = sorted(v)
        type_width[c] = v[0] if len(v) == 2 and v[1] > 1.5 * v[0] else statistics.median(v)
    resized = 0
    for f in found:
        if not f["run"] or f["code"] not in type_width or len(measured[f["code"]]) < 2:
            continue
        a, b, t, u, inside = f["run"]
        got, want = math.dist(a, b) * k, type_width[f["code"]]
        if 0.67 <= got / want <= 1.5:
            continue
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        half = want / k / 2
        f["run"] = (_at(mid, u, -half), _at(mid, u, half), t, u, inside if got > want else True)
        f["resized"] = True
        resized += 1

    windows, new_walls, unplaced = [], [], []
    for f in found:
        if f["run"]:
            a, b, t, u, inside = f["run"]
            windows.append({"a": a, "b": b, "t": t, "code": f["code"], "above": f["above"],
                            "confidence": 0.7 if f.get("resized") else 0.95, "measured": not f.get("resized"),
                            "own_wall": not inside and not f.get("resized")})
            continue
        # no glazing lines found (a high window over a solid wall, or a plain symbol):
        # place it on the wall the leader points to, with its type's measured width
        near = _nearest_wall(f["anchor"], walls, (0.3 if f["leader"] else 1.5) / k)
        if not near:
            unplaced.append(f["code"])
            continue
        d, i, wu, s = near
        w = walls[i]
        width = type_width.get(f["code"], DEFAULT_WIDTH_M) / k
        L = math.dist(w["p"], w["q"])
        width = min(width, L)
        s0 = min(max(s - width / 2, 0), L - width)
        windows.append({"a": _at(w["p"], wu, s0), "b": _at(w["p"], wu, s0 + width), "t": w["t"],
                        "code": f["code"], "above": f["above"],
                        "confidence": 0.75 if f["code"] in type_width else 0.6, "measured": False})

    # one window per place: a tag repeated for the same window, or two tags on one long run
    windows.sort(key=lambda x: -x["confidence"])
    kept = []
    for wnd in windows:
        mid = ((wnd["a"][0] + wnd["b"][0]) / 2, (wnd["a"][1] + wnd["b"][1]) / 2)
        if any(math.dist(mid, ((o["a"][0] + o["b"][0]) / 2, (o["a"][1] + o["b"][1]) / 2)) <
               0.25 * max(math.dist(o["a"], o["b"]), 1) for o in kept):
            continue
        kept.append(wnd)
    # storefronts filling a gap between walls become their own glazed wall (only for the
    # windows kept, so a window tagged twice doesn't get two walls)
    new_walls = [{"p": w["a"], "q": w["b"], "t": max(w["t"], 0.1 / k), "faces": [], "glazed": True}
                 for w in kept if w.get("own_wall")]
    notes = []
    if tags:
        meas = sum(w["measured"] for w in kept)
        notes.append(f"{len(kept)} windows from {len(tags)} window tags ({meas} measured from their glazing lines, "
                     f"{len(kept) - meas} sized from their type)")
    if resized:
        notes.append(f"{resized} windows measured far from the other windows of their type were given the "
                     f"type's usual width (check them)")
    if unplaced:
        notes.append(f"{len(unplaced)} window tags couldn't be matched to a wall: "
                     + ", ".join(sorted(set(unplaced))[:8]))
    if any(w["above"] for w in kept):
        notes.append(f"{sum(w['above'] for w in kept)} windows are marked ABOVE (high windows over a solid "
                     f"wall); their sill is set above door height")
    return kept, new_walls, notes


# ------------------------------------------------------------------ windows named in words
HIGH_WORDS = {"TRANSOM", "CLERESTORY", "CLEARSTORY"}
LABEL_WINDOW_M = 0.9          # width when only the words say there's a window (no tag size)
TRANSOM_H = 0.6               # a transom or clerestory window's height


def windows_from_labels(words, walls, k, taken):
    """Windows the drawing names in words, "TRANSOM WINDOW" or "CLERESTORY WINDOW", beside a
    wall (their tags may be drawn as shapes no text reading can see). Each becomes a high
    window on the nearest wall within 3 m, where the label points across to it, unless a
    window is already there. taken: openings found already [{"a", "b"}]. Returns
    [{"a", "b", "t", "above", "height_m", "label"}]."""
    out = []
    ws = [w for w in words if len(w) >= 5]
    for w in ws:
        word = w[4].upper().strip(".,:")
        if word not in HIGH_WORDS:
            continue
        h = max(w[3] - w[1], 4)
        partner = next((v for v in ws if v[4].upper().strip(".,:").startswith("WINDOW")
                        and ((0 <= v[1] - w[1] <= 2.5 * h and abs((v[0] + v[2]) / 2 - (w[0] + w[2]) / 2) <= 4 * h)
                             or (abs(v[1] - w[1]) <= 0.6 * h and 0 <= v[0] - w[2] <= 2 * h))), None)
        if partner is None:
            continue
        cx = (min(w[0], partner[0]) + max(w[2], partner[2])) / 2
        cy = (min(w[1], partner[1]) + max(w[3], partner[3])) / 2
        best = None
        for wall in walls:
            if wall.get("glazed"):
                continue
            L = math.dist(wall["p"], wall["q"])
            if L * k < LABEL_WINDOW_M:
                continue
            u = ((wall["q"][0] - wall["p"][0]) / L, (wall["q"][1] - wall["p"][1]) / L)
            s = (cx - wall["p"][0]) * u[0] + (cy - wall["p"][1]) * u[1]
            d = abs((cx - wall["p"][0]) * u[1] - (cy - wall["p"][1]) * u[0])
            if 0 <= s <= L and d * k <= 3.0 and (best is None or d < best[0]):
                best = (d, wall, u, s, L)
        if best is None:
            continue
        d, wall, u, s, L = best
        half = LABEL_WINDOW_M / k / 2
        s = min(max(s, half), L - half)
        a = (wall["p"][0] + u[0] * (s - half), wall["p"][1] + u[1] * (s - half))
        b = (wall["p"][0] + u[0] * (s + half), wall["p"][1] + u[1] * (s + half))
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if any(math.dist(mid, ((o["a"][0] + o["b"][0]) / 2, (o["a"][1] + o["b"][1]) / 2)) * k < 1.0
               for o in taken + out):
            continue
        out.append({"a": a, "b": b, "t": wall["t"], "above": True, "height_m": TRANSOM_H,
                    "label": f"{word.title()} window"})
    return out
