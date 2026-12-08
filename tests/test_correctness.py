"""Correctness and robustness tests from the review of 9d7efe7, written before the fixes:
  - ingest must be safe to re-run after stopping between storing the raw PDF and recording it
  - an interrupted split resumes
  - the validation time limit and size cap reject files
  - OCR failures are reported, not swallowed
  - the scale is decided (and its source recorded) before walls and gaps are measured
  - element ids are stable when nothing about the element changed
  - lengths are metres only
"""
import json
import random
import re
from pathlib import Path

import pytest

from pipeline import db, settings
from pipeline.ingest import process_incoming, upload
from pipeline.storage import LocalStorage

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def env(tmp_path):
    return LocalStorage(tmp_path / "buckets"), db.connect(str(tmp_path / "test.db"))


# ------------------------------------------------------------------ re-running ingest
def test_ingest_can_rerun_after_stopping_between_store_and_record(env, monkeypatch):
    storage, conn = env
    key = upload(FIX / "plan_set.pdf", storage=storage)
    real_insert = db.insert_document

    def crash(*a, **kw):
        raise RuntimeError("power cut")
    monkeypatch.setattr(db, "insert_document", crash)
    with pytest.raises(RuntimeError):
        process_incoming(key, storage=storage, conn=conn)
    assert storage.list("floorplans-raw")                       # raw stored, but not recorded
    monkeypatch.setattr(db, "insert_document", real_insert)
    r = process_incoming(key, storage=storage, conn=conn)       # the retry
    assert r["status"] == "accepted" and len(db.pages_done(conn, r["doc_hash"])) == 5


def test_interrupted_split_resumes(env, monkeypatch):
    storage, conn = env
    from pipeline import ingest
    real = ingest._title_ocr
    calls = {"n": 0}

    def stop_on_third_page(page, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 3:
            raise KeyboardInterrupt("stopped")
        return real(page, *a, **kw)
    monkeypatch.setattr(ingest, "_title_ocr", stop_on_third_page)
    key = upload(FIX / "plan_set.pdf", storage=storage)
    with pytest.raises(KeyboardInterrupt):
        process_incoming(key, storage=storage, conn=conn)
    doc = conn.execute("SELECT doc_hash FROM documents").fetchone()["doc_hash"]
    assert len(db.pages_done(conn, doc)) == 2
    monkeypatch.setattr(ingest, "_title_ocr", real)
    r = process_incoming(upload(FIX / "plan_set.pdf", storage=storage), storage=storage, conn=conn)
    assert r["status"] == "duplicate" and len(db.pages_done(conn, doc)) == 5


# ------------------------------------------------------------------ validation limits
def test_validation_time_limit_rejects(env, monkeypatch):
    from pipeline import validate as v
    r = v.validate(str(FIX / "plan_set.pdf"), timeout=0.001)    # a worker can't even start that fast
    assert r.status == "rejected" and "timed out" in r.reason


def test_size_cap_rejects(env, monkeypatch):
    storage, conn = env
    monkeypatch.setattr(settings, "MAX_FILE_MB", 0)
    r = process_incoming(upload(FIX / "plan_set.pdf", storage=storage), storage=storage, conn=conn)
    assert r["status"] == "rejected" and "larger than" in r["reason"]


# ------------------------------------------------------------------ OCR failures
def test_ocr_failure_is_reported(env, monkeypatch):
    storage, conn = env
    from pipeline import ocr
    from pipeline.standardize import standardize
    monkeypatch.setattr(ocr, "needs_title_ocr", lambda meta: True)
    monkeypatch.setattr(ocr, "ocr_page", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("model missing")))
    r = process_incoming(upload(FIX / "plan_set.pdf", storage=storage), storage=storage, conn=conn)
    assert r["status"] == "accepted"
    assert any("OCR" in w and "model missing" in w for w in r.get("warnings", [])), r.get("warnings")
    out = standardize(r["doc_hash"], storage=storage, conn=conn)
    assert any("OCR" in n and "model missing" in n for n in out["notes"]), out["notes"]


# ------------------------------------------------------------------ scale before pairing
def _house_plan(env):
    """The house fixture's first floor plan: drawings, words and meta, read from storage."""
    storage, conn = env
    from pipeline.classify import classify_document
    from pipeline.ingest import get_json, page_drawings
    r = process_incoming(upload(FIX / "house_set.pdf", storage=storage), storage=storage, conn=conn)
    pages = classify_document(r["doc_hash"], storage=storage, conn=conn)["pages"]
    p = next(x for x in pages if x["content_type"] == "floor_plan")
    pre = f"pages/{r['doc_hash']}/{p['page_no']:04d}"
    meta = get_json(storage, "floorplans-pages", f"{pre}/meta.json")
    words = get_json(storage, "floorplans-pages", f"{pre}/text.json")
    return page_drawings(r["doc_hash"], p["page_no"], storage), words, meta, p


DIM = re.compile(r"\d+'")


def test_half_size_print_is_corrected_before_walls_and_openings_are_measured(env):
    from pipeline.classify import load_room_words
    from pipeline.extract_vector import extract_floor
    drawings, words, meta, p = _house_plan(env)
    words = [w for w in words if not DIM.search(w[4])]            # no dimensions: only doors can tell
    right, _, _ = extract_floor(drawings, words, meta, p["scale_n"], "Level 1", "A-101", load_room_words())
    # the same sheet printed at half size: everything measures half as long at the stated scale
    half, notes, stats = extract_floor(drawings, words, meta, p["scale_n"] / 2, "Level 1", "A-101",
                                       load_room_words())
    assert stats["scale_source"] == "door swings", notes
    assert sorted(o["type"] for o in half["openings"]) == sorted(o["type"] for o in right["openings"])
    assert sorted(round(o["width"], 2) for o in half["openings"]) == \
        sorted(round(o["width"], 2) for o in right["openings"])
    assert len(half["walls"]) == len(right["walls"])


def test_scale_source_is_recorded(env):
    from pipeline.classify import load_room_words
    from pipeline.extract_vector import extract_floor
    drawings, words, meta, p = _house_plan(env)
    floor, notes, stats = extract_floor(drawings, words, meta, p["scale_n"], "Level 1", "A-101",
                                        load_room_words())
    assert floor["scale"]["source"] in ("scale label", "dimension check", "door swings")
    assert floor["scale"]["n"] == pytest.approx(p["scale_n"], rel=0.02)
    assert floor["scale"]["stated_n"] == p["scale_n"]


# ------------------------------------------------------------------ stable ids
def test_element_ids_dont_depend_on_drawing_order(env):
    from pipeline.classify import load_room_words
    from pipeline.extract_vector import extract_floor
    drawings, words, meta, p = _house_plan(env)
    a, _, _ = extract_floor(drawings, words, meta, p["scale_n"], "Level 1", "A-101", load_room_words())
    shuffled = list(drawings)
    random.Random(4).shuffle(shuffled)
    b, _, _ = extract_floor(shuffled, words, meta, p["scale_n"], "Level 1", "A-101", load_room_words())

    def by_geometry(floor):
        walls = {w["id"]: w for w in floor["walls"]}
        out = {}
        for w in floor["walls"]:
            out[("wall", tuple(sorted([tuple(round(c, 2) for c in w["start"]),
                                       tuple(round(c, 2) for c in w["end"])])))] = w["id"]
        for o in floor["openings"]:
            out[("opening", o["type"], round(o["width"], 2), walls[o["wall_id"]]["id"])] = o["id"]
        for r in floor["rooms"]:
            out[("room", r["name"])] = r["id"]
        return out
    assert by_geometry(a) == by_geometry(b)


def test_ids_are_not_positional(env):
    from pipeline.classify import load_room_words
    from pipeline.extract_vector import extract_floor
    drawings, words, meta, p = _house_plan(env)
    f, _, _ = extract_floor(drawings, words, meta, p["scale_n"], "Level 1", "A-101", load_room_words())
    ids = [w["id"] for w in f["walls"]] + [o["id"] for o in f["openings"]] + [r["id"] for r in f["rooms"]]
    assert len(set(ids)) == len(ids)
    assert not any(re.fullmatch(r"[wdnr]\d+", i) for i in ids), ids


# ------------------------------------------------------------------ units
def test_schema_is_metres_only():
    schema = json.loads((Path(__file__).parents[1] / "schemas" / "floor_plan_schema.json").read_text())
    assert schema["properties"]["units"]["enum"] == ["m"]


# ------------------------------------------------------------------ word lists in config
def test_drawing_word_lists_live_in_config():
    path = Path(__file__).parents[1] / "config" / "drawing_words.json"
    words = json.loads(path.read_text())
    assert "not_floor_plan" in words and "level_patterns" in words


def test_double_scale_is_corrected_by_door_swings(env):
    """A drawing given twice its real scale (the other scale on a two-scale sheet): the old
    check could only halve-correct; door swings on standard widths now fix both directions."""
    from pipeline.classify import load_room_words
    from pipeline.extract_vector import extract_floor
    drawings, words, meta, p = _house_plan(env)
    words = [w for w in words if not DIM.search(w[4])]            # no dimensions: only doors can tell
    right, _, _ = extract_floor(drawings, words, meta, p["scale_n"], "Level 1", "A-101", load_room_words())
    double, notes, stats = extract_floor(drawings, words, meta, p["scale_n"] * 2, "Level 1", "A-101",
                                         load_room_words())
    assert stats["scale_source"] == "door swings", notes
    assert double["scale"]["n"] == pytest.approx(p["scale_n"])
    assert len(double["walls"]) == len(right["walls"])


def test_other_scale_on_the_sheet_is_a_candidate(env):
    """A sheet printing 1/4" and 1" scales: given the wrong one (1"), the doors still pick 1/4"."""
    from pipeline.classify import load_room_words
    from pipeline.extract_vector import extract_floor
    drawings, words, meta, p = _house_plan(env)
    words = [w for w in words if not DIM.search(w[4])]
    floor, notes, stats = extract_floor(drawings, words, meta, 12, "Level 1", "A-101", load_room_words(),
                                        sheet_scales=[12, p["scale_n"]])
    assert floor["scale"]["n"] == pytest.approx(p["scale_n"]), notes


# ------------------------------------------------------------------ walls in their own colour
def test_walls_drawn_in_a_colour_of_their_own_are_the_only_walls_trusted():
    """set.pdf draws walls as brown fills and fixtures, note boxes and dimensions in black.
    Wall-shaped black outlines (a TV, a note box) must not count when the walls have a colour."""
    from pipeline.extract_vector import on_colour, wall_colour
    brown = (0.82, 0.58, 0.5)

    def fill(x0, y0, x1, y1, c):
        return {"color": None, "fill": c, "items": [("re", (x0, y0, x1, y1))]}
    drawings = [fill(0, 0, 400, 8, brown), fill(0, 0, 8, 300, brown), fill(392, 0, 400, 300, brown),
                fill(0, 292, 400, 300, brown),
                {"color": (0, 0, 0), "fill": None, "width": 1.0,
                 "items": [("l", (100, 100), (220, 100)), ("l", (100, 106), (220, 106))]}]    # a TV outline
    name, length, area = wall_colour(drawings, 3, 20)
    assert name == "#cc9980" and length > 1000
    assert on_colour({"p": (0, 4), "q": (400, 4)}, area)              # a brown wall
    assert not on_colour({"p": (100, 103), "q": (220, 103)}, area)    # the black outline
    grey = [fill(0, 0, 400, 8, (0.5, 0.5, 0.5))]
    assert wall_colour(grey, 3, 20) is None                            # black and grey say nothing
