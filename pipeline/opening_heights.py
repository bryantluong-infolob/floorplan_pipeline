"""Door and window heights from the set's door and window schedules.

Floor plans show widths, not heights. Schedules list both, one row per door or window
(type). Tags on the plans don't always use the schedule's names (Casco Bay's window
schedule names its types by size), so openings are matched to schedule rows by width:
a door measured at 0.91 m takes the height most rows 3'-0" wide give (7'-0", say).

  read_size_schedules(pages) -> {"door": [(width m, height m)], "window": [...]}
  apply_heights(floors, sizes) -> notes
"""
import re
from collections import Counter

from .extract_vector import parse_dimension

TITLE_RE = re.compile(r"\b(DOOR|WINDOW|STOREFRONT|OPENING)S?\b.*\bSCHEDULE\b|\bSCHEDULE\b.*\b(DOOR|WINDOW)S?\b", re.I)
WIDTH_WORDS = {"WIDTH", "W", "WD", "WIDTH:"}
HEIGHT_WORDS = {"HEIGHT", "H", "HT", "HGT", "HEIGHT:"}
MATCH_M = 0.06            # an opening matches a schedule row within 6 cm of width
# confidence once the schedule confirms the width: (kind, as read) -> confirmed
CONFIRMED = {("door", 0.9): 0.95,        # swing arc + schedule
             ("door", 0.5): 0.75,        # a gap a scheduled door fits (no swing drawn: sliding, cased)
             ("window", 0.85): 0.92, ("window", 0.6): 0.75, ("window", 0.7): 0.8, ("window", 0.75): 0.85}


def _dim(text):
    t = text.strip().replace("’", "'").replace("”", '"')
    v = parse_dimension(t)
    if v:
        return v
    m = re.fullmatch(r"(\d{2,3})\"", t)                       # 84"
    if m:
        return int(m.group(1)) * 0.0254
    m = re.fullmatch(r"(\d{3,4})(?:\s*mm)?", t)               # 2100 (mm)
    if m and 300 <= int(m.group(1)) <= 4000:
        return int(m.group(1)) / 1000
    return None


def _cx(b):
    return (b[0] + b[2]) / 2


SIZE_RE = re.compile(r"^\s*(.+?)\s*[x×X]\s*(.+?)(?:\s*[x×X].*)?$")      # 3'-0" x 6'-8" x 1 3/4"


def _kind_for(head, titles):
    """door or window: from the nearest schedule title above a column header."""
    above = [t for t in titles if t["bbox"][1] <= head[1] + 2]
    title = min(above or titles, key=lambda t: (head[1] - t["bbox"][1]) if t["bbox"][1] <= head[1] else 1e9)
    return "door" if re.search(r"DOOR", title["text"], re.I) else "window"


def _size_column(lines, titles):
    """Schedules that give each row's size in one column, "DOOR SIZE": 3'-0" x 6'-8" (width
    first, then height; a third figure is the door's thickness)."""
    out = []
    heads = [l for l in lines if re.search(r"\bSIZE\b", l["text"], re.I) and len(l["text"]) <= 20]
    for head in heads:
        hb = head["bbox"]
        size = max(hb[3] - hb[1], 6)
        kind = _kind_for(hb, titles)
        cells = sorted((l for l in lines if l["bbox"][1] > hb[3] - 1 and abs(l["bbox"][0] - hb[0]) <= 3 * size
                        and SIZE_RE.match(l["text"])), key=lambda l: l["bbox"][1])
        last_y = hb[3]
        for c in cells:
            if c["bbox"][1] - last_y > 8 * size:                 # the table has ended
                break
            last_y = c["bbox"][1]
            m = SIZE_RE.match(c["text"])
            w, h = _dim(m.group(1)), _dim(m.group(2))
            if w and h and 0.3 <= w <= 15 and 0.3 <= h <= 6:
                out.append((kind, round(w, 3), round(h, 3)))
    return out


def read_page(words, lines):
    """[(kind, width m, height m)] from the door/window schedules on one sheet."""
    lines = lines or []
    titles = [l for l in lines if TITLE_RE.search(l["text"]) and len(l["text"]) <= 60]
    if not titles:
        return []
    out = _size_column(lines, titles)
    ws = [w for w in words if w[4].upper() in WIDTH_WORDS]
    hs = [w for w in words if w[4].upper() in HEIGHT_WORDS]
    for wh in ws:
        hh = next((h for h in hs if abs(h[1] - wh[1]) < 4 and 0 < h[0] - wh[0] < 160), None)
        if not hh:
            continue
        kind = _kind_for(wh, titles)
        size = max(wh[3] - wh[1], 6)
        # a value belongs to the header it sits nearer (the columns can be close together)
        def column(head, other):
            return [l for l in lines if l["bbox"][1] > head[3] and _dim(l["text"])
                    and abs(_cx(l["bbox"]) - _cx(head)) <= 4 * size
                    and abs(_cx(l["bbox"]) - _cx(head)) < abs(_cx(l["bbox"]) - _cx(other))]
        col_w, col_h = column(wh, hh), column(hh, wh)
        col_w.sort(key=lambda l: l["bbox"][1])
        last_y = wh[3]
        for lw in col_w:
            if lw["bbox"][1] - last_y > 8 * size:                # the table has ended
                break
            last_y = lw["bbox"][1]
            lh = min(col_h, key=lambda l: abs(l["bbox"][1] - lw["bbox"][1]), default=None)
            if lh is None or abs(lh["bbox"][1] - lw["bbox"][1]) > 0.6 * size:
                continue
            w, h = _dim(lw["text"]), _dim(lh["text"])
            if 0.3 <= w <= 15 and 0.3 <= h <= 6:
                out.append((kind, round(w, 3), round(h, 3)))
    return out


def read_size_schedules(pages):
    sizes = {"door": [], "window": []}
    for words, lines in pages:
        for kind, w, h in read_page(words, lines):
            sizes[kind].append((w, h))
    return sizes


def apply_heights(floors, sizes, door_default, window_default):
    """Sets each opening's height from the schedule rows of its width. Returns notes."""
    done = Counter()
    total = Counter()
    became_doors = 0

    def near(w, width):            # wide openings are measured between wall ends: allow a little more
        return abs(w - width) <= max(MATCH_M, 0.07 * width if width > 2.6 else 0)
    for f in floors:
        for o in f.get("openings", []):
            # A wide opening read as glass that the door schedule lists by its size (and the
            # window schedule doesn't) is a large door: an overhead or sectional door.
            if o["type"] == "window" and o["width"] > 2.6 \
                    and any(near(w, o["width"]) for w, _ in sizes.get("door", [])) \
                    and not any(near(w, o["width"]) for w, _ in sizes.get("window", [])):
                o["type"] = "door"
                o.pop("sill_height", None)
                o["confidence"] = max(o.get("confidence", 0.6), 0.9)
                became_doors += 1
            kind = o["type"]
            total[kind] += 1
            rows = [h for w, h in sizes.get(kind, []) if near(w, o["width"])]
            if not rows:
                continue
            o["height"] = round(Counter(rows).most_common(1)[0][0], 3)
            o["height_source"] = f"{kind} schedule"
            # the schedule lists a door (window) this wide: a second piece of evidence
            if "confidence" in o:
                o["confidence"] = CONFIRMED.get((kind, o["confidence"]), o["confidence"])
            done[kind] += 1
    notes = []
    if became_doors:
        notes.append(f"{became_doors} wide openings are doors the door schedule lists by size (overhead or "
                     f"sectional doors), not glass")
    for kind, default in (("door", door_default), ("window", window_default)):
        if not total[kind]:
            continue
        if sizes.get(kind):
            notes.append(f"{kind} heights from the {kind} schedule ({len(sizes[kind])} rows) for {done[kind]} of "
                         f"{total[kind]} {kind}s, matched by width; the rest use the {default} m default")
        else:
            notes.append(f"no {kind} schedule with heights found; {kind}s use the {default} m default")
    return notes
