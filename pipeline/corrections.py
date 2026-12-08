"""Your corrections to a floor, kept and used two ways.

1. Kept: a corrected floor replaces the floor as read every time the set is standardized
   again, until the corrections are discarded.
2. Test data: each standardizing run compares the floor as read with your corrected
   floor, so you can see whether a change to the reader gets closer to what you drew.
   The harness reports it as "Matches corrections %".

Stored in the output bucket:
  corrections/<doc>/<level slug>.json   {"level", "saved_at", "floor", "as_read"}
"""
import json
import math
import re
from datetime import datetime, timezone

from . import settings

WALL_TOL = 0.3            # a wall matches if it lies within 30 cm
OPENING_TOL = 0.6         # a door or window matches within 60 cm, same type
ROOM_TOL = 1.5            # a room matches if its middle is within 1.5 m


def slug(level):
    return re.sub(r"[^a-z0-9]+", "-", level.lower()).strip("-") or "floor"


def key(doc_hash, level):
    return f"corrections/{doc_hash}/{slug(level)}.json"


def save(storage, doc_hash, floor, as_read):
    rec = {"level": floor["level"], "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "floor": floor, "as_read": as_read}
    storage.put_bytes(settings.OUTPUT_BUCKET, key(doc_hash, floor["level"]), json.dumps(rec).encode())
    return rec


def load(storage, doc_hash, level):
    try:
        return json.loads(storage.get_bytes(settings.OUTPUT_BUCKET, key(doc_hash, level)))
    except Exception:
        return None


def discard(storage, doc_hash, level):
    k = key(doc_hash, level)
    if storage.exists(settings.OUTPUT_BUCKET, k):
        storage.delete(settings.OUTPUT_BUCKET, k)
        return True
    return False


# ------------------------------------------------------------------ comparing
def _samples(walls, step=0.25):
    for w in walls:
        L = math.dist(w["start"], w["end"])
        n = max(int(L / step), 1)
        for i in range(n + 1):
            t = i / n
            yield (w["start"][0] + (w["end"][0] - w["start"][0]) * t,
                   w["start"][1] + (w["end"][1] - w["start"][1]) * t), L / (n + 1)


class _Segments:
    def __init__(self, walls, cell=2.0):
        self.cell, self.b = cell, {}
        for w in walls:
            (x1, y1), (x2, y2) = w["start"], w["end"]
            for cx in range(math.floor(min(x1, x2) / cell) - 1, math.floor(max(x1, x2) / cell) + 2):
                for cy in range(math.floor(min(y1, y2) / cell) - 1, math.floor(max(y1, y2) / cell) + 2):
                    self.b.setdefault((cx, cy), []).append(w)

    def near(self, p, tol):
        for w in self.b.get((math.floor(p[0] / self.cell), math.floor(p[1] / self.cell)), []):
            (x1, y1), (x2, y2) = w["start"], w["end"]
            dx, dy = x2 - x1, y2 - y1
            L2 = dx * dx + dy * dy or 1e-9
            t = max(0.0, min(1.0, ((p[0] - x1) * dx + (p[1] - y1) * dy) / L2))
            if math.dist(p, (x1 + t * dx, y1 + t * dy)) <= max(tol, w.get("thickness", 0) / 2 + 0.1):
                return True
        return False


def _covered_share(walls, other):
    idx = _Segments(other)
    total = hit = 0.0
    for p, wt in _samples(walls):
        total += wt
        if idx.near(p, WALL_TOL):
            hit += wt
    return hit / total if total else 1.0


def _opening_points(floor):
    walls = {w["id"]: w for w in floor["walls"]}
    out = []
    for o in floor["openings"]:
        w = walls.get(o["wall_id"])
        if not w:
            continue
        L = math.dist(w["start"], w["end"]) or 1
        t = (o["offset"] + o["width"] / 2) / L
        out.append((o["type"], (w["start"][0] + (w["end"][0] - w["start"][0]) * t,
                                w["start"][1] + (w["end"][1] - w["start"][1]) * t)))
    return out


def _matched(a, b, tol, same=lambda x, y: True):
    """How many of a find a partner in b (each partner used once)."""
    free = list(b)
    n = 0
    for x in a:
        best = min((y for y in free if same(x, y)), key=lambda y: math.dist(x[-1], y[-1]), default=None)
        if best is not None and math.dist(x[-1], best[-1]) <= tol:
            free.remove(best)
            n += 1
    return n


def _f1(found, n_read, n_true):
    if not n_read and not n_true:
        return 1.0
    p = found / n_read if n_read else 0.0
    r = found / n_true if n_true else 0.0
    return 2 * p * r / (p + r) if p + r else 0.0


def compare(read, corrected):
    """Agreement of a floor as read with the corrected floor, 0..1 per part (F1 score: both
    nothing missing and nothing extra), and overall."""
    out = {}
    p = _covered_share(read["walls"], corrected["walls"])
    r = _covered_share(corrected["walls"], read["walls"])
    out["walls"] = 2 * p * r / (p + r) if p + r else 0.0
    ro, co = _opening_points(read), _opening_points(corrected)
    for kind in ("door", "window"):
        a = [x for x in ro if x[0] == kind]
        b = [x for x in co if x[0] == kind]
        out[kind + "s"] = _f1(_matched(a, b, OPENING_TOL), len(a), len(b))

    def middles(f):
        return [(r_.get("name", ""), (sum(q[0] for q in r_["outline"]) / len(r_["outline"]),
                                      sum(q[1] for q in r_["outline"]) / len(r_["outline"])))
                for r_ in f["rooms"] if r_["outline"]]
    rr, cr = middles(read), middles(corrected)
    out["rooms"] = _f1(_matched(rr, cr, ROOM_TOL), len(rr), len(cr))
    named = [x for x in cr if x[0] and x[0] != "Unnamed room"]
    out["room_names"] = (_matched(named, rr, ROOM_TOL, same=lambda x, y: x[0].lower() == y[0].lower()) / len(named)
                         if named else 1.0)
    out["overall"] = sum(out.values()) / len(out)
    return {k: round(v, 3) for k, v in out.items()}


def apply(storage, doc_hash, floors, notes):
    """Replaces each floor that has corrections with the corrected one. Returns
    {level: comparison of the fresh reading with the corrections}."""
    scores = {}
    for i, f in enumerate(floors):
        rec = load(storage, doc_hash, f["level"])
        if not rec:
            continue
        scores[f["level"]] = compare(f, rec["floor"])
        kept = {k: f[k] for k in ("elevation", "height") if k in f}
        floors[i] = dict(rec["floor"], **kept, corrected=rec["saved_at"])
        notes.append(f"{f['level']} uses your corrections from {rec['saved_at'][:10]} "
                     f"(the reading agrees with them {round(scores[f['level']]['overall'] * 100)}%)")
    return scores
