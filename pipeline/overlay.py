"""Draws a standardized floor on top of the sheet it came from:
walls red, doors blue, windows green, named rooms yellow (tag-verified rooms with a
darker outline), unnamed rooms grey. Used by the test harness and for review."""
import math

import pymupdf
from PIL import Image, ImageDraw

WALL = (220, 0, 0, 255)
DOOR = (0, 90, 255, 255)
WINDOW = (0, 160, 60, 255)
ROOM = (255, 200, 0, 70)
ROOM_OK = (255, 170, 0, 90)
ROOM_UNNAMED = (150, 150, 150, 45)
TEXT = (100, 45, 0, 255)


def sheet_crop(pdf, source, floor, dpi=40, render=True):
    """The part of the sheet a floor sits on, as an image, and how to place metres on it:
    (image, {"x0", "y0", "scale", "ox", "oy", "k"}) where a point in metres (x, y) is at pixel
    ((x / k + ox - x0) * scale, (oy - y / k - y0) * scale)."""
    doc = pdf if isinstance(pdf, pymupdf.Document) else pymupdf.open(pdf)
    page = doc[source["page_no"]]
    ox, oy = source["origin_pt"]
    k = source["m_per_pt"]

    def to_pt(m):
        return (m[0] / k + ox, oy - m[1] / k)

    pts = [to_pt(p) for w in floor["walls"] for p in (w["start"], w["end"])] or [(0, 0)]
    walls_box = [min(p[0] for p in pts) - 30, min(p[1] for p in pts) - 30,
                 max(p[0] for p in pts) + 30, max(p[1] for p in pts) + 30]
    box = source.get("box") or walls_box             # whole-sheet floor: crop to its walls
    if source.get("box"):                            # stitched floors can reach past the drawing's box
        box = [min(box[0], walls_box[0]), min(box[1], walls_box[1]), max(box[2], walls_box[2]), max(box[3], walls_box[3])]
    clip = pymupdf.Rect(box) & page.rect
    tf = {"x0": clip.x0, "y0": clip.y0, "scale": int(dpi) / 72, "ox": ox, "oy": oy, "k": k}
    if not render:
        tf.update(width=round(clip.width * tf["scale"]), height=round(clip.height * tf["scale"]))
        return None, tf
    pix = page.get_pixmap(dpi=int(dpi), clip=clip)
    tf.update(width=pix.width, height=pix.height)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples), tf


def render_floor(pdf, source, floor, dpi=40):
    """pdf: a path or an open PyMuPDF document. source: an entry of review['floor_sources']
    (page, area box, origin, metres per point)."""
    img, tf = sheet_crop(pdf, source, floor, dpi)
    img = img.convert("RGBA")
    ox, oy, k = tf["ox"], tf["oy"], tf["k"]

    def to_pt(m):
        return (m[0] / k + ox, oy - m[1] / k)

    clip = pymupdf.Rect(tf["x0"], tf["y0"], tf["x0"] + 1, tf["y0"] + 1)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    s = dpi / 72

    def P(m):
        x, y = to_pt(m)
        return ((x - clip.x0) * s, (y - clip.y0) * s)

    for r in floor["rooms"]:
        named = r["name"] != "Unnamed room"
        verified = r.get("tag_area_m2") and r["confidence"] >= 0.9
        fill = ROOM_OK if verified else ROOM if named else ROOM_UNNAMED
        d.polygon([P(q) for q in r["outline"]], fill=fill, outline=(190, 130, 0, 255) if named else None)
    walls = {w["id"]: w for w in floor["walls"]}
    width = max(2, int(dpi / 14))
    for w in floor["walls"]:
        d.line([P(w["start"]), P(w["end"])], fill=WALL, width=width)
    for o in floor["openings"]:
        w = walls.get(o["wall_id"])
        if not w:
            continue
        L = math.dist(w["start"], w["end"]) or 1
        ux, uy = (w["end"][0] - w["start"][0]) / L, (w["end"][1] - w["start"][1]) / L
        a = [w["start"][0] + ux * o["offset"], w["start"][1] + uy * o["offset"]]
        b = [a[0] + ux * o["width"], a[1] + uy * o["width"]]
        d.line([P(a), P(b)], fill=DOOR if o["type"] == "door" else WINDOW, width=width * 2)
    for r in floor["rooms"]:
        if r["name"] == "Unnamed room":
            continue
        xs = [q[0] for q in r["outline"]]
        ys = [q[1] for q in r["outline"]]
        d.text(P([sum(xs) / len(xs), sum(ys) / len(ys)]), r["name"][:20], fill=TEXT)
    return Image.alpha_composite(img, layer).convert("RGB")
