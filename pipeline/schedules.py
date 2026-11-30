"""Reads schedules printed on the drawings, so the cost estimate can use the drawings'
own specification instead of defaults.

Room finish schedule: a table with one row per room (number, name, floor, base,
wall and ceiling finishes). It's found by looking for the room numbers already read
from the plans, lined up in a column on some sheet. Columns are worked out from how the
cells line up across rows, then named from the header text above them (headers are
often wrapped: "FLO" / "OR"). Finish keys ("CPT  CARPET") translate the codes.
"""
import re
from collections import Counter, defaultdict

FIELD_HINTS = [("number", ("NUMBER", "NO", "RM#", "ROOM#", "MARK")), ("name", ("NAME",)),
               ("floor", ("FLO", "FLR")), ("base", ("BAS",)), ("ceiling", ("CEIL", "CLG")),
               ("notes", ("NOTE", "REMARK", "COMMENT")), ("walls", ("WALL",))]
WALL_SIDES = {"N", "S", "E", "W", "NORTH", "SOUTH", "EAST", "WEST"}
NUM_RE = re.compile(r"^[A-Z]{0,6}\d{1,4}[A-Z]?(\.\d+)?$")


def _cx(w):
    return (w[0] + w[2]) / 2


def _rows(words, tol=3.0):
    """Group words into rows by vertical position."""
    rows = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        cy = (w[1] + w[3]) / 2
        if rows and abs(rows[-1]["cy"] - cy) <= tol:
            rows[-1]["words"].append(w)
        else:
            rows.append({"cy": cy, "words": [w]})
    for r in rows:
        r["words"].sort(key=lambda w: w[0])
    return rows


def find_finish_schedule(words, room_numbers):
    """Returns a list of rows {number, name, floor, base, walls, ceiling, notes} or [].
    Several tables can list room numbers (door schedules do too): every column of room
    numbers is tried, and the table whose headers name finishes wins."""
    numbers = {n.upper() for n in room_numbers if n}
    hits = [w for w in words if w[4].strip().upper() in numbers]
    if len(hits) < 3:
        return []
    best, best_score = [], 0
    for col, n in Counter(round(w[0] / 4) for w in hits).most_common():
        if n < 3:
            break
        known = [w for w in hits if round(w[0] / 4) == col]
        top_y, bot_y = min(w[1] for w in known), max(w[3] for w in known)
        h = max(w[3] - w[1] for w in known)
        # every number in that column starts a row, including rooms not found on the plans
        starts = sorted([w for w in words if abs(w[0] - known[0][0]) <= 4 and NUM_RE.match(w[4].upper())
                         and top_y - 30 * h <= w[1] <= bot_y + 30 * h], key=lambda w: w[1])
        rows = _read_table(words, starts)
        for r in rows:
            r["_bbox"] = [min(w[0] for w in starts), min(w[1] for w in starts) - 6 * h,
                          max(w[2] for w in words if abs(w[1] - starts[0][1]) < 2 * h) + 20 * h,
                          max(w[3] for w in starts) + 3 * h]
        score = sum(any(f in r for r in rows) for f in ("floor", "base", "walls", "ceiling"))
        if score > best_score:
            best, best_score = rows, score
    return best


def _read_table(words, starts):
    x0 = min(w[0] for w in starts) - 5
    top, bottom = starts[0][1], starts[-1][3]
    line_h = statistics_median([w[3] - w[1] for w in starts])
    # rows run from one number to the next; continuation lines belong to the row above
    table = [w for w in words if w[0] >= x0 and top - 2 <= w[1] <= bottom + 3 * line_h]
    right = _table_right_edge(table, starts, line_h)
    table = [w for w in table if w[0] <= right]
    # columns: cluster the left edges of cells across the number rows
    first_row_words = defaultdict(list)
    for s in starts:
        for w in table:
            if abs((w[1] + w[3]) / 2 - (s[1] + s[3]) / 2) <= 0.5 * line_h:
                first_row_words[id(s)].append(w)
    lefts = sorted(round(w[0]) for ws in first_row_words.values() for w in ws)
    cols = []
    for x in lefts:
        if not cols or x - cols[-1][-1] > 6:
            cols.append([x])
        else:
            cols[-1].append(x)
    col_x = [sum(c) / len(c) for c in cols if len(c) >= max(2, len(starts) // 4)]
    if len(col_x) < 3:
        return []
    names = _column_names(words, col_x, top, line_h)

    def column_of(w):
        return min(range(len(col_x)), key=lambda i: abs(w[0] - col_x[i]) if w[0] >= col_x[i] - 6 else 1e9)

    out = []
    for i, s in enumerate(starts):
        y_end = starts[i + 1][1] - 1 if i + 1 < len(starts) else bottom + 3 * line_h
        cells = defaultdict(list)
        for w in table:
            if s[1] - 2 <= w[1] < y_end:
                cells[column_of(w)].append(w)
        row = {}
        for ci, ws in cells.items():
            field = names[ci]
            text = " ".join(w[4] for w in sorted(ws, key=lambda w: (round(w[1] / 3), w[0])))
            row.setdefault(field, []).append(text)
        rec = {"number": s[4].strip().upper()}
        for f, vals in row.items():
            if f == "number":
                continue
            if f.startswith("wall_"):
                rec.setdefault("wall_sides", {})[f[5:]] = " ".join(vals)
            else:
                rec[f] = " ".join(vals)
        if "wall_sides" in rec:
            if "walls" in rec:                      # the column under the "WALLS" heading is a side too
                missing = [s for s in "NSEW" if s not in rec["wall_sides"]]
                rec["wall_sides"][missing[0] if missing else "X"] = rec.pop("walls")
            # the room's wall finish = the one most of its walls have
            rec["walls"] = Counter(rec["wall_sides"].values()).most_common(1)[0][0]
        out.append(rec)
    return out


def _table_right_edge(table, starts, line_h):
    """Cells of a schedule row sit close together; stop at the first big empty gap."""
    xs = sorted(w[2] for w in table)
    right = xs[-1] if xs else 0
    lefts = sorted({round(w[0]) for w in table})
    prev = None
    for x in lefts:
        if prev is not None and x - prev > 25 * line_h:
            return prev + 20 * line_h
        prev = x
    return right


def _column_names(words, col_x, top, line_h):
    """Header text above each column (joined top to bottom, e.g. 'FLO'+'OR' -> 'FLOOR')."""
    names = []
    header = [w for w in words if top - 10 * line_h <= w[1] < top - 0.3 * line_h]
    for i, x in enumerate(col_x):
        nxt = col_x[i + 1] if i + 1 < len(col_x) else x + 60
        ws = [w for w in header if x - 6 <= _cx(w) < nxt - 2]
        text = "".join(w[4] for w in sorted(ws, key=lambda w: (w[1], w[0]))).upper()
        field = None
        for f, keys in FIELD_HINTS:                    # "BAS"+"E" is base, not the east wall
            if any(k in text for k in keys) and f != "walls":
                field = f
                break
        if field is None:
            single = [w[4].upper() for w in ws if w[4].upper() in WALL_SIDES]
            if single and len(text) <= 5:
                field = "wall_" + single[-1][0]
            elif "WALL" in text:
                field = "walls"
        names.append(field or ("number" if i == 0 else "name" if i == 1 else f"col{i}"))
    return names


def statistics_median(vals):
    vals = sorted(vals)
    return vals[len(vals) // 2] if vals else 10.0


def find_finish_key(words, codes, skip=None):
    """Descriptions for finish codes used in the schedule ('CPT' -> 'Carpet'), from a key
    or legend where each code is printed with words beside it. Only codes that actually
    appear in the schedule are looked up."""
    key = {}
    if skip:
        words = [w for w in words if not (skip[0] <= w[0] <= skip[2] and skip[1] <= w[1] <= skip[3])]
    rows = [r for r in _rows(words) if len(r["words"]) <= 8]          # key rows are short
    for code in codes:
        found = []
        for r in rows:
            ws = r["words"]
            for i, w in enumerate(ws):
                if w[4].upper() != code:
                    continue
                h = w[3] - w[1]
                desc = []
                last = w
                for nxt in ws[i + 1:]:
                    if nxt[0] - last[2] > 8 * h:
                        break
                    desc.append(nxt[4])
                    last = nxt
                text = " ".join(desc)
                if 1 <= len(desc) <= 5 and sum(c.isalpha() for c in text) >= 4 and text.upper() == text:
                    found.append(text.title())
        if found:
            key[code] = Counter(found).most_common(1)[0][0]
    return key


def describe(code_text, key):
    """Finish code(s) from a schedule cell -> a finish name the estimator knows."""
    if not code_text:
        return None
    toks = code_text.upper().replace("/", " ").split()
    if toks and toks[0] in ("EXG", "EXIST", "EXISTING", "E"):
        return "Existing"
    names = [key.get(t, t.title()) for t in toks if len(t) >= 2]
    return names[0] if names else None


def read_room_finishes(pages, room_numbers):
    """pages: [(words, lines)] for every sheet. Returns ({room number: finishes}, key, notes).
    finishes use names from the drawings' finish key: {"floor": "Carpet", "base": ...}."""
    best = []
    best_page = None
    for words, _ in pages:
        rows = find_finish_schedule(words, room_numbers)
        if len(rows) > len(best):
            best, best_page = rows, words
    if not best:
        return {}, {}, []
    codes = {t for r in best for f in ("floor", "base", "walls", "ceiling")
             for t in (r.get(f) or "").upper().replace("/", " ").split()}
    key = {}
    for words, _ in [(best_page, None)] + list(pages):         # the schedule's own sheet first
        for code, desc in find_finish_key(words, codes, best[0].get("_bbox") if words is best_page else None).items():
            key.setdefault(code, desc)
    out = {}
    for r in best:
        fin = {}
        for f in ("floor", "base", "walls", "ceiling"):
            name = describe(r.get(f), key)
            if name:
                fin[f] = name
        out[r["number"]] = {"name": r.get("name"), "finishes": fin, "codes": {f: r.get(f) for f in fin}}
    unknown = sorted(c for c in codes if c not in key and len(c) >= 2 and c not in ("EXG",))
    notes = [f"finishes read from the room finish schedule for {len(out)} rooms"]
    if unknown:
        notes.append(f"finish codes not explained by a finish key: {', '.join(unknown)}")
    return out, key, notes
