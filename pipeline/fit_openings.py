"""Doors and windows fit inside their walls.

A designer drew every door in a wall, so an opening that runs past its wall's end is a
reading slip (the door width snapped up to a standard size, or the wall read in pieces
with the door straddling two of them), not a door hanging in the air. Each one is fixed,
in this order:
  1. slid along its wall so it fits, if the wall is long enough;
  2. moved to the wall piece in line with it that it actually sits in, if one fits it;
  3. otherwise the wall is lengthened just enough, at the end the opening runs past.
"""
import math


def _unit(w):
    L = math.dist(w["start"], w["end"]) or 1.0
    return (w["end"][0] - w["start"][0]) / L, (w["end"][1] - w["start"][1]) / L, L


def _centre(o, w):
    ux, uy, _ = _unit(w)
    s = o["offset"] + o["width"] / 2
    return (w["start"][0] + ux * s, w["start"][1] + uy * s)


def _in_line(w, pt, tol):
    """(distance along w, distance across) of pt."""
    ux, uy, _ = _unit(w)
    dx, dy = pt[0] - w["start"][0], pt[1] - w["start"][1]
    return dx * ux + dy * uy, abs(dx * uy - dy * ux)


def fit_openings(floor, slack=0.01):
    """Fixes openings that don't fit their walls. Returns (slid, moved, lengthened)."""
    walls = {w["id"]: w for w in floor["walls"]}
    slid = moved = lengthened = 0
    for o in floor["openings"]:
        w = walls.get(o["wall_id"])
        if w is None:
            continue
        L = math.dist(w["start"], w["end"])
        if o["offset"] >= -slack and o["offset"] + o["width"] <= L + slack:
            continue
        if o["width"] <= L:                                         # 1. slide
            o["offset"] = round(min(max(o["offset"], 0.0), L - o["width"]), 3)
            slid += 1
            continue
        c = _centre(o, w)
        ux, uy, _ = _unit(w)
        host = None
        for x in floor["walls"]:                                    # 2. the piece it sits in
            if x is w:
                continue
            xu, xv, XL = _unit(x)
            if abs(xu * ux + xv * uy) < 0.995 or XL < o["width"]:
                continue
            s, across = _in_line(x, c, 0)
            if across <= max(x.get("thickness", 0.2), w.get("thickness", 0.2)) and -0.05 <= s <= XL + 0.05:
                host = (x, s, XL)
                break
        if host:
            x, s, XL = host
            o["wall_id"] = x["id"]
            o["offset"] = round(min(max(s - o["width"] / 2, 0.0), XL - o["width"]), 3)
            moved += 1
            continue
        # 3. lengthen the wall at the end the opening runs past (keeping the opening centred)
        start_s = o["offset"] + o["width"] / 2 - o["width"] / 2
        end_s = start_s + o["width"]
        if start_s < 0:                                            # runs past the start
            w["start"] = [round(w["start"][0] + ux * start_s, 3), round(w["start"][1] + uy * start_s, 3)]
            shift = -start_s
            for p in floor["openings"]:
                if p["wall_id"] == w["id"]:
                    p["offset"] = round(p["offset"] + shift, 3)
            end_s += shift
            L += shift
        if end_s > L:                                              # runs past the end
            w["end"] = [round(w["start"][0] + ux * end_s, 3), round(w["start"][1] + uy * end_s, 3)]
        o["offset"] = round(max(o["offset"], 0.0), 3)
        lengthened += 1
    return slid, moved, lengthened
