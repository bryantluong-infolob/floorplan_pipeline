"""Partial plans placed on the overall plan and merged."""
from pipeline.stitch import register, stitch


def _w(i, a, b, page=1):
    return {"id": f"w{page}-{i}", "start": list(a), "end": list(b), "thickness": 0.2,
            "confidence": 0.9, "source": {"page": page, "bbox": [0, 0, 1, 1]}}


def _building():
    """Two wings of rooms along a corridor, 40 x 12 m, irregular so the fit is unique."""
    ws = [((0, 0), (40, 0)), ((0, 12), (40, 12)), ((0, 0), (0, 12)), ((40, 0), (40, 12)),
          ((0, 5), (40, 5)), ((0, 7), (40, 7))]
    x = 0
    for i, width in enumerate([4, 6, 3.5, 5, 7, 4.5, 6]):
        x += width
        ws += [((x, 0), (x, 5)), ((x + 0.5 * (i % 3), 7), (x + 0.5 * (i % 3), 12))]
    return ws


def _floor(walls, sheet, page, shift=(0, 0), keep=lambda a, b: True):
    out = [_w(i, (a[0] + shift[0], a[1] + shift[1]), (b[0] + shift[0], b[1] + shift[1]), page)
           for i, (a, b) in enumerate(walls) if keep(a, b)]
    return {"level": "Level 1", "elevation": 0, "height": 3, "source_sheet": sheet, "walls": out,
            "junctions": [], "openings": [], "rooms": [], "scale": {"n": 96}}


def _clip(x0, x1):
    def keep(a, b):
        return x0 <= min(a[0], b[0]) and max(a[0], b[0]) <= x1
    return keep


def _crop(walls, x0, x1):
    """The part of each wall between x0 and x1 (a partial plan shows only its area)."""
    out = []
    for a, b in walls:
        lo, hi = max(min(a[0], b[0]), x0), min(max(a[0], b[0]), x1)
        if a[1] == b[1] and hi > lo:
            out.append(((lo, a[1]), (hi, a[1])))
        elif a[0] == b[0] and x0 <= a[0] <= x1:
            out.append((a, b))
    return out


def test_a_partial_plan_is_placed_where_its_walls_match():
    walls = _building()
    base = _floor(walls, "A-0.5", 7)
    part = _floor(_crop(walls, 0, 22), "A-1.1", 10, shift=(3.0, 8.4))   # its own frame
    dx, dy, fit = register(part["walls"], base["walls"])
    assert abs(dx + 3.0) < 0.15 and abs(dy + 8.4) < 0.15 and fit > 0.9


def test_two_partials_and_the_overall_plan_make_one_floor():
    walls = _building()
    base = _floor(walls, "A-0.5", 7)
    a = _floor(_crop(walls, 0, 22), "A-1.1", 10, shift=(5, 1))
    b = _floor(_crop(walls, 18, 40), "A-1.2", 11, shift=(-18, 2))      # overlaps A by 4 m
    a["openings"] = [{"id": "d1", "type": "door", "wall_id": a["walls"][-1]["id"], "offset": 1.0, "width": 0.9}]
    floor, notes = stitch([a, b], base)
    assert floor and floor["placed_on"] == "A-0.5"
    assert any("2 partial plans stitched" in n for n in notes)
    # the long corridor walls appear once per piece, not twice where the pieces overlap
    on_y0 = [w for w in floor["walls"] if w["start"][1] == w["end"][1] and abs(w["start"][1]) < 0.01]
    assert sum(abs(w["end"][0] - w["start"][0]) for w in on_y0) < 40 + 4.5
    assert len(floor["openings"]) == 1


def test_without_an_overall_plan_pieces_are_placed_right_or_not_at_all():
    """A small overlap of a repetitive building is easy to place wrongly; a wrong placement
    is worse than leaving the piece out (it's then flagged)."""
    walls = _building()
    for a_end, b_start in ((24, 16), (26, 14), (28, 12), (40, 0)):
        a = _floor(_crop(walls, 0, a_end), "A-1.1", 10)
        b = _floor(_crop(walls, b_start, 40), "A-1.2", 11, shift=(-b_start, 0))
        floor, notes = stitch([a, b])
        if floor is None:
            assert any("couldn't place partial plan A-1.2" in n for n in notes)
            continue
        xs = [p[0] for w in floor["walls"] for p in (w["start"], w["end"])]
        assert abs(max(xs) - min(xs) - 40) < 0.2


def test_a_piece_that_doesnt_fit_is_left_out():
    walls = _building()
    base = _floor(walls, "A-0.5", 7)
    odd = _floor([((0, 0), (3, 0)), ((0, 0), (0, 2.2))], "A-1.9", 12)
    floor, notes = stitch([odd], base)
    assert floor is None and any("couldn't place" in n for n in notes)


def test_walls_on_both_the_partial_and_the_overall_plan_are_trusted_more():
    walls = _building()
    base = _floor(walls, "A-0.5", 7)
    part = _floor(_crop(walls, 0, 22), "A-1.1", 10, shift=(5, 1))
    for w in part["walls"]:
        w["confidence"] = 0.75
    floor, notes = stitch([part], base)
    from_part = [w for w in floor["walls"] if w["source"]["page"] == 10]
    assert from_part and all(w["confidence"] == 0.95 for w in from_part)
