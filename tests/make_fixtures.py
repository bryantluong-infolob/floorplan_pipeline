"""Creates small test PDFs in tests/fixtures/."""
from pathlib import Path
import pymupdf

OUT = Path(__file__).parent / "fixtures"
OUT.mkdir(exist_ok=True)
ARCH_D = (36 * 72, 24 * 72)   # 36 x 24 in, landscape, in points


def vector_set(path, pages=5):
    doc = pymupdf.open()
    titles = ["COVER SHEET", "FIRST FLOOR PLAN", "SECOND FLOOR PLAN", "ELEVATIONS", "DETAILS"]
    for n in range(pages):
        page = doc.new_page(width=ARCH_D[0], height=ARCH_D[1])
        if "PLAN" in titles[n]:
            # outer walls as double lines, an interior wall, a door swing
            for off in (0, 10):
                page.draw_rect(pymupdf.Rect(200 + off, 200 + off, 1800 - off, 1400 - off), width=2)
            page.draw_line((1100, 210), (1100, 1390), width=2)
            page.draw_line((1110, 210), (1110, 1390), width=2)
            page.draw_circle((1105, 600), 60, width=0.5)
            page.insert_text((500, 800), "LIVING", fontsize=24)
            page.insert_text((1400, 800), "KITCHEN", fontsize=24)
        page.insert_text((2200, 1600), titles[n], fontsize=18)
        page.insert_text((2200, 1660), f"A-{100 + n}", fontsize=36)
        page.insert_text((2200, 1700), 'SCALE: 1/4" = 1\'-0"', fontsize=12)
    doc.save(path)


def scanned_page(path):
    """A page that is just one image, like a scan."""
    src = pymupdf.open()
    p = src.new_page(width=ARCH_D[0], height=ARCH_D[1])
    p.draw_rect(pymupdf.Rect(200, 200, 1800, 1400), width=4)
    p.insert_text((500, 800), "BEDROOM", fontsize=24)
    pix = p.get_pixmap(dpi=50)
    doc = pymupdf.open()
    page = doc.new_page(width=ARCH_D[0], height=ARCH_D[1])
    page.insert_image(page.rect, stream=pix.tobytes("png"))
    doc.save(path)


def locked(src, path, password="secret"):
    pymupdf.open(src).save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                           user_pw=password, owner_pw=password)


if __name__ == "__main__":
    vector_set(OUT / "plan_set.pdf")
    scanned_page(OUT / "scanned.pdf")
    locked(OUT / "plan_set.pdf", OUT / "locked.pdf")
    (OUT / "not_a_pdf.pdf").write_bytes(b"<html>error page</html>")
    data = (OUT / "plan_set.pdf").read_bytes()
    (OUT / "corrupted.pdf").write_bytes(data[:300])
    print("fixtures created")


# ---------------------------------------------------------------- realistic vector set
# 1/4" = 1'-0": 1 ft = 18 pt. Building centerlines: 39'-4" x 29'-4".
FT = 18
EXT_T, INT_T = 12, 6.75        # 8" exterior, 4.5" interior walls
WALL_PEN, THIN_PEN = 1.5, 0.5


def _wall(shape, a, b, fixed, t, horizontal, gaps=(), ext_a=0.0, ext_b=0.0):
    """Double-line wall along x (horizontal) or y, centerline at `fixed`,
    from a to b, broken at gaps [(g0, g1)], ends extended by ext_a/ext_b."""
    for side in (-1, 1):
        off = fixed + side * t / 2
        cuts = [a - ext_a] + [v for g in gaps for v in g] + [b + ext_b]
        for s0, s1 in zip(cuts[::2], cuts[1::2]):
            p, q = ((s0, off), (s1, off)) if horizontal else ((off, s0), (off, s1))
            shape.draw_line(p, q)
    shape.finish(width=WALL_PEN, color=(0, 0, 0))


def _window(shape, s0, s1, fixed, t, horizontal):
    for off in (-t / 2, 0, t / 2):
        p, q = ((s0, fixed + off), (s1, fixed + off)) if horizontal else ((fixed + off, s0), (fixed + off, s1))
        shape.draw_line(p, q)
    shape.finish(width=THIN_PEN, color=(0, 0, 0))


def _door(shape, hinge, leaf_end, closed_end):
    shape.draw_line(hinge, leaf_end)
    c = (closed_end[0] - hinge[0], closed_end[1] - hinge[1])
    l = (leaf_end[0] - hinge[0], leaf_end[1] - hinge[1])
    shape.draw_sector(hinge, closed_end, 90 if c[0] * l[1] - c[1] * l[0] < 0 else -90, fullSector=False)
    shape.finish(width=THIN_PEN, color=(0, 0, 0))


def draw_house(page, labels=("LIVING ROOM", "KITCHEN"), numbers=("101", "102"), with_rooms=True):
    x0, x1, y0, y1, xi = 306, 1014, 306, 834, 660
    sh = page.new_shape()
    h = EXT_T / 2
    # exterior: outer face reaches the outer corner, inner face stops at the inner corner
    for fixed, horiz, a, b, gaps in [
        (y0, True, x0, x1, [(480, 552)]),                 # top wall, window
        (y1, True, x0, x1, [(400, 454), (800, 872)]),     # bottom wall, front door + window
        (x0, False, y0, y1, []),                          # left wall
        (x1, False, y0, y1, [(450, 522)]),                # right wall, window
    ]:
        outer = -1 if fixed in (y0, x0) else 1
        for side in (-1, 1):
            off = fixed + side * h
            ext = h if side == outer else -h
            cuts = [a - ext] + [v for g in gaps for v in g] + [b + ext]
            for s0, s1 in zip(cuts[::2], cuts[1::2]):
                shape_p, shape_q = ((s0, off), (s1, off)) if horiz else ((off, s0), (off, s1))
                sh.draw_line(shape_p, shape_q)
    sh.finish(width=WALL_PEN, color=(0, 0, 0))
    # interior wall with a door, stopping at the exterior inner faces
    _wall(sh, y0, y1, xi, INT_T, False, gaps=[(500, 554)], ext_a=-h, ext_b=-h)
    # windows
    _window(sh, 480, 552, y0, EXT_T, True)
    _window(sh, 800, 872, y1, EXT_T, True)
    _window(sh, 450, 522, x1, EXT_T, False)
    # doors: front door swings in; interior door swings into the kitchen
    _door(sh, (400, y1 - h), (400, y1 - h - 54), (454, y1 - h))
    _door(sh, (xi + INT_T / 2, 500), (xi + INT_T / 2 + 54, 500), (xi + INT_T / 2, 554))
    # dimension line (thin) and text
    sh.draw_line((x0, 270), (x1, 270)); sh.draw_line((x0, 262), (x0, 278)); sh.draw_line((x1, 262), (x1, 278))
    sh.finish(width=0.25, color=(0, 0, 0))
    sh.commit()
    page.insert_text((640, 265), "39'-4\"", fontsize=10)
    if with_rooms:
        page.insert_text((420, 560), labels[0], fontsize=14)
        page.insert_text((455, 580), numbers[0], fontsize=10)
        page.insert_text((800, 560), labels[1], fontsize=14)
        page.insert_text((820, 580), numbers[1], fontsize=10)


def sheet_frame(page, number, title, firm="ACME ARCHITECTS", project="SAMPLE HOUSE"):
    W, H = page.rect.width, page.rect.height
    sh = page.new_shape()
    sh.draw_rect(pymupdf.Rect(36, 36, W - 36, H - 36))
    sh.finish(width=2, color=(0, 0, 0))
    sh.draw_line((W - 360, 36), (W - 360, H - 36))
    sh.draw_line((W - 360, H - 200), (W - 36, H - 200))
    sh.finish(width=1, color=(0, 0, 0))
    sh.commit()
    page.insert_text((W - 340, 120), firm, fontsize=16)
    page.insert_text((W - 340, 160), project, fontsize=12)
    page.insert_text((W - 340, H - 160), title, fontsize=12)
    page.insert_text((W - 340, H - 70), number, fontsize=36)


def drawing_title(page, title, scale):
    page.insert_text((306, 920), title, fontsize=20)
    page.insert_text((306, 945), f"SCALE: {scale}", fontsize=11)


def realistic_set(path, second_floor_labels=("BEDROOM", "BATHROOM"), second=("A-102", "SECOND FLOOR PLAN"),
                  second_scale=True):
    sheets = [("G-001", "COVER SHEET"), ("A-101", "FIRST FLOOR PLAN"), second,
              ("A-111", "FIRST FLOOR REFLECTED CEILING PLAN"), ("A-201", "EXTERIOR ELEVATIONS"),
              ("A-501", "WALL DETAILS")]
    doc = pymupdf.open()
    quarter = '1/4" = 1\'-0"'
    for number, title in sheets:
        page = doc.new_page(width=ARCH_D[0], height=ARCH_D[1])
        sheet_frame(page, number, title)
        if number == "G-001":
            page.insert_text((306, 300), "COVER SHEET", fontsize=28)
            page.insert_text((306, 380), "SHEET INDEX", fontsize=14)
            for i, (n, t) in enumerate(sheets):
                page.insert_text((306, 410 + i * 22), f"{n}   {t}", fontsize=12)
        elif number == "A-101":
            draw_house(page)
            drawing_title(page, title, quarter)
        elif number == second[0]:
            draw_house(page, labels=second_floor_labels, numbers=("201", "202"))
            if second_scale:
                drawing_title(page, title, quarter)
            else:
                page.insert_text((306, 920), title, fontsize=20)
        elif number == "A-111":
            draw_house(page)
            drawing_title(page, title, quarter)
        elif number == "A-201":
            sh = page.new_shape()
            sh.draw_rect(pymupdf.Rect(306, 300, 1014, 700)); sh.draw_rect(pymupdf.Rect(400, 500, 454, 700))
            sh.finish(width=1, color=(0, 0, 0)); sh.commit()
            drawing_title(page, "SOUTH ELEVATION", quarter)
        elif number == "A-501":
            sh = page.new_shape()
            sh.draw_rect(pymupdf.Rect(306, 300, 500, 800)); sh.finish(width=1, color=(0, 0, 0)); sh.commit()
            drawing_title(page, "TYPICAL WALL DETAIL", '3" = 1\'-0"')
    doc.save(path)


if __name__ == "__main__":
    realistic_set(OUT / "house_set.pdf")
    realistic_set(OUT / "house_set_same_floors.pdf", second_floor_labels=("LIVING ROOM", "KITCHEN"))
    # A floor plan the rules miss: odd title, no standard sheet number, no scale label
    realistic_set(OUT / "house_set_missed_plan.pdf", second=("UP-2", "UPPER LAYOUT"), second_scale=False)
    print("realistic set created")
