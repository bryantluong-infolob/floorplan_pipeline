"""What to check on a floor, in plain words.

The reader gives every wall, door, window and room a confidence score. Anything under
REVIEW_CONFIDENCE (0.7) is worth a look. This module turns those into items a person can
act on: what it is ("Door, 0.91 m wide"), where it is ("between Hall 106 and Bedroom 104"),
and why it was flagged ("no door swing is drawn"), instead of an id like d-9fd2dec513.

  floor_items(floor) -> [{"id", "kind", "what", "where", "why"}]
"""
import math

from shapely.geometry import Point, Polygon

from . import settings


def _room_polys(floor):
    out = []
    for r in floor["rooms"]:
        try:
            poly = Polygon(r["outline"])
            if not poly.is_valid:
                poly = poly.buffer(0)
            if not poly.is_empty:
                out.append((r, poly))
        except Exception:
            continue
    return out


def _room_label(r):
    name = r.get("name") or "Unnamed room"
    if name == "Unnamed room":
        return "an unnamed room"
    return f"{name} {r['number']}" if r.get("number") and r["number"] not in name else name


def _rooms_at(pt, polys, reach=0.0):
    p = Point(pt)
    return [r for r, poly in polys if (poly.contains(p) if reach == 0 else poly.distance(p) <= reach)]


def _where_on_wall(a, b, polys, t):
    """Rooms on either side of a stretch of wall (a to b, metres)."""
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    L = math.dist(a, b) or 1.0
    n = (-(b[1] - a[1]) / L, (b[0] - a[0]) / L)
    off = max(t, 0.1) / 2 + 0.3
    sides = []
    for sgn in (1, -1):
        found = _rooms_at((mid[0] + sgn * n[0] * off, mid[1] + sgn * n[1] * off), polys)
        sides.append(_room_label(found[0]) if found else None)
    names = [s for s in sides if s]
    if len(names) == 2 and names[0] != names[1]:
        return f"between {names[0]} and {names[1]}"
    if names:
        return f"in the wall of {names[0]}" + ("" if None not in sides else ", on the outside")
    return "on an outside wall"


def _opening_points(o, wall):
    L = math.dist(wall["start"], wall["end"]) or 1.0
    u = ((wall["end"][0] - wall["start"][0]) / L, (wall["end"][1] - wall["start"][1]) / L)
    a = (wall["start"][0] + u[0] * o["offset"], wall["start"][1] + u[1] * o["offset"])
    b = (a[0] + u[0] * o["width"], a[1] + u[1] * o["width"])
    return a, b


def _why_opening(o):
    c = o["confidence"]
    if o["type"] == "door":
        if c <= 0.5:
            return "a gap in the wall with no door swing drawn: it may be a plain opening, or a sliding door"
        return "found from the drawing's lines, but nothing else confirms it"
    if o["width"] > 2.6 and c <= 0.6:
        return "a wide opening between two walls with no tag: it could be a run of glass or a large door"
    if c <= 0.6:
        return "glass read from thin lines in the wall: no window tag or schedule confirms it"
    return "the window's size is a guess (its tag gave no size the schedule could match)"


def _why_wall(w):
    t = w.get("thickness", 0)
    if t < 0.08:
        return f"only {t * 100:.0f} cm thick: it may be casework, furring or a heavy line rather than a wall"
    if t > 0.65:
        return f"{t * 100:.0f} cm thick, unusually thick for a wall"
    return "the lines it was read from don't fully agree"


def _why_room(r, area):
    if r.get("tag_area_m2") and abs(area - r["tag_area_m2"]) > 0.1 * r["tag_area_m2"]:
        return (f"its outline measures {area:.0f} m² but its tag says {r['tag_area_m2']:.0f} m²: "
                f"a wall may be missing or extra")
    if (r.get("name") or "Unnamed room") == "Unnamed room":
        return "no room name was found inside it"
    return "its outline was pieced together and may be incomplete"


def floor_items(floor, threshold=None):
    """Items to check on one floor, in reading order (rooms, then doors, windows, walls)."""
    thr = settings.REVIEW_CONFIDENCE if threshold is None else threshold
    polys = _room_polys(floor)
    walls = {w["id"]: w for w in floor["walls"]}
    items = []
    for r, poly in polys:
        if r["confidence"] >= thr:
            continue
        area = poly.area
        label = _room_label(r)
        what = f"Unnamed room, {area:.0f} m²" if label == "an unnamed room" else f"Room “{label}”, {area:.0f} m²"
        items.append({"id": r["id"], "kind": "room", "what": what, "where": "", "why": _why_room(r, area)})
    for kind in ("door", "window"):
        for o in floor["openings"]:
            if o["type"] != kind or o["confidence"] >= thr or o["wall_id"] not in walls:
                continue
            w = walls[o["wall_id"]]
            a, b = _opening_points(o, w)
            items.append({"id": o["id"], "kind": kind, "what": f"{kind.title()}, {o['width']:.2f} m wide",
                          "where": _where_on_wall(a, b, polys, w.get("thickness", 0.15)), "why": _why_opening(o)})
    for w in floor["walls"]:
        if w["confidence"] >= thr:
            continue
        items.append({"id": w["id"], "kind": "wall", "what": f"Wall, {math.dist(w['start'], w['end']):.1f} m long",
                      "where": _where_on_wall(w["start"], w["end"], polys, w.get("thickness", 0.15)),
                      "why": _why_wall(w)})
    # problems: an opening that points to a wall that isn't there
    for o in floor["openings"]:
        if o["wall_id"] not in walls:
            items.append({"id": o["id"], "kind": o["type"], "what": f"{o['type'].title()}, {o['width']:.2f} m wide",
                          "where": "", "why": "its wall is missing: it can't be placed"})
    return items
