"""Windows from window tags (pipeline/windows.py), on small hand-made drawings.
Units: page points, with k = 0.01 m per point (1 pt = 1 cm), so numbers read as cm."""
import math

import pytest

from pipeline.extract_vector import Seg
from pipeline.windows import find_tags, learn_window_codes, windows_from_tags

K = 0.01


def wall(x0, y0, x1, y1, t=20):
    return {"p": (x0, y0), "q": (x1, y1), "t": t, "faces": []}


def glass(x0, x1, y, offsets=(-4, 0, 4)):
    """Glazing drawn as thin parallel lines along a horizontal wall line at height y."""
    return [Seg((x0, y + o), (x1, y + o), 0.2, i) for i, o in enumerate(offsets)]


def word(text, x, y, w=12, h=6):
    return [x, y, x + w, y + h, text]


def test_window_codes_need_the_set_s_window_sheet():
    plan = [word("W1", 0, 0), word("W2", 0, 10), word("A2", 0, 20), word("SF3", 0, 30), word("B1", 0, 40)]
    window_sheet = ([word("W1", 0, 0), word("W2", 0, 10), word("A2", 0, 20)],
                    [{"text": "WINDOW TYPES", "bbox": [0, 0, 50, 8]}])
    elevations = ([word("A2", 0, 0), word("SF3", 0, 10)], [{"text": "BUILDING ELEVATIONS", "bbox": [0, 0, 50, 8]}])
    families, notes = learn_window_codes(plan, [window_sheet, elevations])
    assert families == {"W"}                       # A is a view label; SF isn't on the window sheet
    assert any("SF" in n and "not used" in n for n in notes)


def test_without_a_window_sheet_the_usual_prefixes_are_used():
    families, notes = learn_window_codes([word("W1", 0, 0), word("SF2", 0, 9), word("C3", 0, 20)], [])
    assert families == {"W", "SF"} and "no window schedule" in notes[0]


def test_storefront_filling_a_gap_becomes_a_glazed_wall():
    walls = [wall(0, 0, 300, 0), wall(480, 0, 800, 0)]          # 1.8 m gap from x=300 to 480
    thin = glass(300, 480, 0)
    tags = find_tags([word("SF1", 385, 60)], {"SF"})              # tag 0.6 m beside it, no leader
    wins, new_walls, notes = windows_from_tags(tags, thin, walls, K)
    assert len(wins) == 1 and wins[0]["code"] == "SF1"
    assert math.dist(wins[0]["a"], wins[0]["b"]) * K == pytest.approx(1.8, abs=0.02)
    assert len(new_walls) == 1 and new_walls[0]["glazed"]


def test_window_inside_a_wall_uses_the_break_in_the_heavy_lines():
    walls = [wall(0, 0, 800, 0)]                                  # joined across the window
    gaps = [{"a": (200, 0), "b": (290, 0), "t": 20}]              # heavy lines break for 0.9 m
    thin = glass(0, 800, 0, offsets=(-6, 6)) + glass(200, 290, 0, offsets=(-2, 2))   # face lines run long
    leader = [Seg((245, 50), (245, 2), 0.2, 99)]                  # leader from the tag down to the wall
    tags = find_tags([word("W4", 239, 52)], {"W"})
    wins, new_walls, _ = windows_from_tags(tags, thin + leader, walls, K, gaps)
    assert len(wins) == 1 and not new_walls
    assert math.dist(wins[0]["a"], wins[0]["b"]) * K == pytest.approx(0.9, abs=0.02)


def test_above_windows_sit_on_a_solid_wall_with_their_type_width():
    walls = [wall(0, 0, 800, 0), wall(0, 300, 300, 300), wall(480, 300, 800, 300)]
    thin = glass(300, 480, 300) + [Seg((400, 198), (400, 2), 0.2, 98)]     # leader from the tag to the wall
    words = [word("W3", 385, 330), word("W3", 394, 200), word("ABOVE", 410, 200, w=24)]
    wins, _, notes = windows_from_tags(find_tags(words, {"W"}), thin, walls, K)
    high = [w for w in wins if w["above"]]
    assert len(high) == 1
    assert math.dist(high[0]["a"], high[0]["b"]) * K == pytest.approx(1.8, abs=0.02)   # from the measured W3
    assert any("ABOVE" in n for n in notes)


def test_odd_measurement_gets_its_type_size():
    walls = [wall(0, 0, 300, 0), wall(480, 0, 1000, 0), wall(1180, 0, 1500, 0), wall(1680, 0, 1700, 0),
             wall(0, 500, 200, 500), wall(800, 500, 900, 500)]
    thin = glass(300, 480, 0) + glass(1000, 1180, 0) + glass(1500, 1680, 0) + glass(200, 800, 500)
    words = [word("SF3", 385, 60), word("SF3", 1085, 60), word("SF3", 1585, 60), word("SF3", 495, 560)]
    wins, _, notes = windows_from_tags(find_tags(words, {"SF"}), thin, walls, K)
    widths = sorted(round(math.dist(w["a"], w["b"]) * K, 2) for w in wins)
    assert widths == [1.8, 1.8, 1.8, 1.8]                         # the 6 m one was resized
    assert any("usual width" in n for n in notes)


# ------------------------------------------------------------------ walls drawn as solid fills
from shapely.geometry import box as _box

from pipeline.extract_vector import walls_from_fills


def test_filled_wall_becomes_a_wall_along_its_long_axis():
    walls, openings = walls_from_fills([(_box(0, 0, 500, 20), True, 0)], 5 / K * K, 65, 30)
    assert len(walls) == 1 and not openings
    w = walls[0]
    assert w["t"] == pytest.approx(20) and math.dist(w["p"], w["q"]) == pytest.approx(500)


def test_white_painted_over_a_filled_wall_is_an_opening():
    """CAD exports fill the whole wall, then paint each window white on top."""
    fills = [(_box(0, 0, 500, 20), True, 0), (_box(200, 0, 300, 20), False, 1)]
    walls, openings = walls_from_fills(fills, 5, 65, 30)
    assert len(walls) == 2                                          # the wall either side of the window
    assert len(openings) == 1 and math.dist(openings[0]["a"], openings[0]["b"]) == pytest.approx(100)


def test_white_painted_before_the_wall_does_not_cut_it():
    fills = [(_box(200, 0, 300, 20), False, 0), (_box(0, 0, 500, 20), True, 1)]
    walls, openings = walls_from_fills(fills, 5, 65, 30)
    assert len(walls) == 1 and not openings


def test_columns_and_shaded_areas_are_not_walls():
    fills = [(_box(0, 0, 30, 30), True, 0), (_box(100, 100, 600, 400), True, 1)]   # a column, a shaded room
    walls, openings = walls_from_fills(fills, 5, 65, 30)
    assert walls == [] and openings == []


# ------------------------------------------------------------------ heights from schedules
from pipeline.opening_heights import apply_heights, read_page


def _line(text, x, y, w=30, h=8):
    return {"text": text, "bbox": [x, y, x + w, y + h], "size": h}


def test_schedule_rows_are_read_by_column():
    lines = [_line("DOOR SCHEDULE", 0, 0, 80), _line("WIDTH", 100, 30), _line("HEIGHT", 140, 30)]
    words = [[100, 30, 130, 38, "WIDTH"], [140, 30, 170, 38, "HEIGHT"]]
    for i, (w, h) in enumerate([("3'-0\"", "7'-0\""), ("6'-0\"", "7'-0\""), ("3'-0\"", "8'-0\"")]):
        lines += [_line(w, 100, 50 + 14 * i), _line(h, 140, 50 + 14 * i)]
    rows = read_page(words, lines)
    assert [(k, round(w, 2), round(h, 2)) for k, w, h in rows] == \
        [("door", 0.91, 2.13), ("door", 1.83, 2.13), ("door", 0.91, 2.44)]


def test_openings_take_the_commonest_height_for_their_width():
    floor = {"openings": [{"type": "door", "width": 0.914, "height": 2.1},
                          {"type": "door", "width": 1.5, "height": 2.1},
                          {"type": "window", "width": 5.08, "height": 1.2}]}
    sizes = {"door": [(0.914, 2.134), (0.914, 2.134), (0.914, 2.438)], "window": [(5.08, 2.032)]}
    notes = apply_heights([floor], sizes, 2.1, 1.2)
    d, odd, win = floor["openings"]
    assert d["height"] == 2.134 and d["height_source"] == "door schedule"
    assert odd["height"] == 2.1 and "height_source" not in odd               # no row that wide
    assert win["height"] == 2.032
    assert any("1 of 2 doors" in n for n in notes)


def test_a_schedule_row_of_its_width_raises_an_openings_confidence():
    floor = {"openings": [{"type": "door", "width": 0.914, "height": 2.1, "confidence": 0.9},
                          {"type": "door", "width": 0.914, "height": 2.1, "confidence": 0.5},
                          {"type": "door", "width": 1.5, "height": 2.1, "confidence": 0.5}]}
    apply_heights([floor], {"door": [(0.914, 2.134)]}, 2.1, 1.2)
    assert [o["confidence"] for o in floor["openings"]] == [0.95, 0.75, 0.5]


# ------------------------------------------------------------------ wide openings and size columns
from pipeline.extract_vector import Seg, bridged_wide_gaps


def _wall(p, q, t=8.0):
    return {"p": p, "q": q, "t": t, "faces": []}


def test_a_wide_gap_crossed_by_a_face_line_is_an_opening():
    """set.pdf's overhead doors: 12 ft between two wall ends, one thin line joining the faces."""
    k = 0.0254                                       # metres per point (1:72 at this size)
    walls = [_wall((0, 0), (60, 0)), _wall((204, 0), (300, 0))]           # gap 144 pt = 3.66 m
    face = [Seg((60, -4), (204, -4), 0.36, 0)]
    gaps = bridged_wide_gaps(walls, face, k)
    assert len(gaps) == 1 and abs(gaps[0]["a"][0] - 60) < 1e-6 and abs(gaps[0]["b"][0] - 204) < 1e-6
    assert bridged_wide_gaps(walls, [], k) == []                          # nothing across: no opening
    middle = [Seg((60, 0), (204, 0), 0.36, 0)]                            # a line down the middle only
    assert bridged_wide_gaps(walls, middle, k) == []


def test_door_sizes_in_one_column_are_read():
    lines = [_line("DOOR SCHEDULE", 0, 0, 120), _line("DOOR SIZE", 40, 30, 50)]
    lines += [_line("3'-0\" x 6'-8\" x 1 3/4\"", 40, 50, 120), _line("12'-0\" x 12'-0\"", 40, 64, 80)]
    rows = read_page([], lines)
    assert [(k, round(w, 2), round(h, 2)) for k, w, h in rows] == [("door", 0.91, 2.03), ("door", 3.66, 3.66)]


def test_a_wide_glass_opening_the_door_schedule_lists_is_a_door():
    floor = {"openings": [{"type": "window", "width": 3.93, "height": 1.2, "sill_height": 0.9, "confidence": 0.6},
                          {"type": "window", "width": 5.5, "height": 1.2, "confidence": 0.6}]}
    notes = apply_heights([floor], {"door": [(3.658, 3.658)], "window": []}, 2.1, 1.2)
    big, glass = floor["openings"]
    assert big["type"] == "door" and big["height"] == 3.658 and "sill_height" not in big and big["confidence"] >= 0.9
    assert glass["type"] == "window"                                      # no 5.5 m door on the schedule
    assert any("overhead" in n for n in notes)


def test_a_transom_window_named_in_words_goes_on_the_nearest_wall():
    from pipeline.windows import windows_from_labels
    k = 0.0254
    walls = [{"p": (100, 0), "q": (100, 400), "t": 8.0}, {"p": (100, 0), "q": (500, 0), "t": 8.0}]
    words = [[40, 150, 80, 160, "TRANSOM"], [42, 162, 80, 172, "WINDOW"]]
    got = windows_from_labels(words, walls, k, [])
    assert len(got) == 1 and got[0]["above"] and got[0]["height_m"] == 0.6
    assert got[0]["a"][0] == 100 and 120 < (got[0]["a"][1] + got[0]["b"][1]) / 2 < 180      # on the left wall, beside the words
    assert windows_from_labels([[40, 150, 80, 160, "TRANSOM"]], walls, k, []) == []        # "transom" alone isn't a window
    assert windows_from_labels(words, walls, k, [{"a": (100, 150), "b": (100, 170)}]) == []  # one is there already
