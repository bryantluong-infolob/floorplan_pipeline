"""Correcting a floor by hand: checking and cleaning what the edit page sends back.

The edit page (web.py, /edit/<doc>/<floor>) draws the floor over its sheet and lets you
add, move and delete walls, doors and windows, and draw, rename and delete rooms. Saving
sends the whole floor back; this module checks it, keeps what can't be edited (heights,
scale, finishes) and stores it as your correction (corrections.py).
"""
import math
import re

ID_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")
MAX_ITEMS = 20000


class EditError(ValueError):
    pass


def _num(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise EditError(f"{what} must be a number from {lo} to {hi}")
    return round(float(v), 3)


def _point(p, what):
    if not isinstance(p, (list, tuple)) or len(p) != 2:
        raise EditError(f"{what} must be a point [x, y]")
    return [_num(p[0], -1e5, 1e5, what), _num(p[1], -1e5, 1e5, what)]


def _id(v, what):
    if not isinstance(v, str) or not ID_RE.fullmatch(v):
        raise EditError(f"{what} has an id that isn't allowed")
    return v


def _text(v, what, limit=80):
    if v is None:
        return None
    if not isinstance(v, str):
        raise EditError(f"{what} must be text")
    v = " ".join(v.split())
    return v[:limit]


def _source(s, page_no, bbox_from):
    """A source from the reader is kept as it was; anything drawn or changed by hand is
    marked as yours."""
    if isinstance(s, dict) and isinstance(s.get("page"), int) and isinstance(s.get("bbox"), list) \
            and len(s["bbox"]) == 4 and all(isinstance(v, (int, float)) for v in s["bbox"]) and not s.get("by"):
        return {"page": s["page"], "bbox": [round(float(v), 1) for v in s["bbox"]]}
    return {"page": page_no, "bbox": bbox_from, "by": "user"}


def clean_floor(sent, old, page_no, to_pt):
    """sent: the floor as the edit page sends it. old: the floor before editing. to_pt:
    metres -> sheet points, for the source box of new items. Returns the new floor."""
    if not isinstance(sent, dict):
        raise EditError("expected a floor")
    for key in ("walls", "openings", "rooms"):
        if not isinstance(sent.get(key), list) or len(sent[key]) > MAX_ITEMS:
            raise EditError(f"{key} must be a list")
    old_by_id = {e["id"]: e for key in ("walls", "openings", "rooms") for e in old[key]}

    def box(pts):
        ps = [to_pt(p) for p in pts]
        return [round(min(p[0] for p in ps), 1), round(min(p[1] for p in ps), 1),
                round(max(p[0] for p in ps), 1), round(max(p[1] for p in ps), 1)]

    def changed(e, keys):
        o = old_by_id.get(e["id"])
        return o is None or any(o.get(k) != e.get(k) for k in keys)

    walls, seen = [], set()
    for w in sent["walls"]:
        wid = _id(w.get("id"), "a wall")
        if wid in seen:
            raise EditError(f"two walls share the id {wid}")
        seen.add(wid)
        a, b = _point(w.get("start"), "a wall's start"), _point(w.get("end"), "a wall's end")
        if math.dist(a, b) < 0.05:
            continue                                    # a click, not a wall
        out = {"id": wid, "start": a, "end": b, "thickness": _num(w.get("thickness"), 0.02, 2.0, "wall thickness"),
               "confidence": 1.0 if changed({"id": wid, "start": a, "end": b}, ("start", "end")) else
               _num(w.get("confidence", 1.0), 0, 1, "confidence")}
        out["source"] = (_source(None, page_no, box([a, b])) if changed(out, ("start", "end"))
                         else _source(w.get("source"), page_no, box([a, b])))
        if isinstance(w.get("wall_type"), str):
            out["wall_type"] = _text(w["wall_type"], "wall type", 40)
        walls.append(out)
    by_id = {w["id"]: w for w in walls}

    openings, seen = [], set()
    for o in sent["openings"]:
        oid = _id(o.get("id"), "a door or window")
        if oid in seen:
            raise EditError(f"two openings share the id {oid}")
        seen.add(oid)
        w = by_id.get(o.get("wall_id"))
        if w is None:
            continue                                    # its wall was deleted
        if o.get("type") not in ("door", "window"):
            raise EditError("an opening must be a door or a window")
        L = math.dist(w["start"], w["end"])
        width = _num(o.get("width"), 0.2, 30, "opening width")
        width = min(width, round(L, 3))
        offset = min(max(_num(o.get("offset"), -1e5, 1e5, "opening offset"), 0.0), max(L - width, 0.0))
        out = {"id": oid, "type": o["type"], "wall_id": w["id"], "offset": round(offset, 3), "width": width,
               "height": _num(o.get("height"), 0.3, 8, "opening height")}
        if o["type"] == "window" and o.get("sill_height") is not None:
            out["sill_height"] = _num(o["sill_height"], 0, 6, "sill height")
        for k in ("type_code", "height_source"):
            if isinstance(o.get(k), str) and o[k]:
                out[k] = _text(o[k], k, 40)
        u = ((w["end"][0] - w["start"][0]) / (L or 1), (w["end"][1] - w["start"][1]) / (L or 1))
        a = [w["start"][0] + u[0] * offset, w["start"][1] + u[1] * offset]
        b = [a[0] + u[0] * width, a[1] + u[1] * width]
        moved = changed(out, ("type", "wall_id", "offset", "width", "height", "sill_height"))
        out["confidence"] = 1.0 if moved else _num(o.get("confidence", 1.0), 0, 1, "confidence")
        out["source"] = _source(None if moved else o.get("source"), page_no, box([a, b]))
        openings.append(out)

    rooms, seen = [], set()
    for r in sent["rooms"]:
        rid = _id(r.get("id"), "a room")
        if rid in seen:
            raise EditError(f"two rooms share the id {rid}")
        seen.add(rid)
        if not isinstance(r.get("outline"), list) or not 3 <= len(r["outline"]) <= 5000:
            raise EditError("a room needs an outline of at least 3 points")
        outline = [_point(p, "a room corner") for p in r["outline"]]
        out = {"id": rid, "name": _text(r.get("name"), "room name") or "Unnamed room", "outline": outline}
        if r.get("number"):
            out["number"] = _text(str(r["number"]), "room number", 20)
        o = old_by_id.get(rid)
        for k in ("finishes", "tag_area_m2"):              # not editable here: kept as read
            if o and k in o:
                out[k] = o[k]
        moved = changed(out, ("name", "number", "outline"))
        out["confidence"] = 1.0 if moved else _num(r.get("confidence", 1.0), 0, 1, "confidence")
        out["source"] = _source(None if moved else r.get("source"), page_no, box(outline))
        rooms.append(out)

    floor = {k: v for k, v in old.items() if k not in ("walls", "openings", "rooms", "junctions")}
    floor.update(walls=walls, openings=openings, rooms=rooms)
    floor["junctions"] = [j for j in old.get("junctions", [])
                          if all(i in by_id for i in j["walls"])
                          and all(any(math.dist(j["point"], p) < 0.05 for p in (by_id[i]["start"], by_id[i]["end"]))
                                  or _on(j["point"], by_id[i]) for i in j["walls"])]
    return floor


def _on(pt, w, tol=0.05):
    (x1, y1), (x2, y2) = w["start"], w["end"]
    dx, dy = x2 - x1, y2 - y1
    L2 = dx * dx + dy * dy or 1e-9
    t = max(0.0, min(1.0, ((pt[0] - x1) * dx + (pt[1] - y1) * dy) / L2))
    return math.dist(pt, (x1 + t * dx, y1 + t * dy)) <= tol
