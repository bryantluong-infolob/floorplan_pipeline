"""Correcting a floor by hand: what the edit page sends is checked, kept across re-reads,
and scored against as test data."""
import json
from pathlib import Path

import pytest

from pipeline import corrections
from pipeline.editor import EditError, clean_floor

FIX = Path(__file__).parent / "fixtures"


def _floor():
    return {"level": "Level 1", "elevation": 0.0, "height": 3.0, "source_sheet": "A-101", "scale": {"n": 48},
            "walls": [{"id": "w-a", "start": [0, 0], "end": [10, 0], "thickness": 0.2, "confidence": 0.7,
                       "source": {"page": 3, "bbox": [0, 0, 1, 1]}},
                      {"id": "w-b", "start": [10, 0], "end": [10, 8], "thickness": 0.2, "confidence": 0.9,
                       "source": {"page": 3, "bbox": [0, 0, 1, 1]}}],
            "openings": [{"id": "d-1", "type": "door", "wall_id": "w-b", "offset": 2, "width": 0.9, "height": 2.1,
                          "confidence": 0.9, "source": {"page": 3, "bbox": [0, 0, 1, 1]}}],
            "rooms": [{"id": "r-1", "name": "Office", "number": "101", "outline": [[0, 0], [10, 0], [10, 8], [0, 8]],
                       "confidence": 0.8, "source": {"page": 3, "bbox": [0, 0, 1, 1]},
                       "finishes": {"floor": "CPT"}}],
            "junctions": [{"point": [10, 0], "walls": ["w-a", "w-b"]}]}


def _pt(m):
    return (m[0] * 10, -m[1] * 10)


def _sent(f):
    return {k: json.loads(json.dumps(f[k])) for k in ("walls", "openings", "rooms")}


def test_untouched_items_keep_their_source_and_new_ones_are_marked_as_yours():
    old = _floor()
    sent = _sent(old)
    sent["walls"].append({"id": "w-u1", "start": [0, 8], "end": [10, 8], "thickness": 0.15})
    new = clean_floor(sent, old, 3, _pt)
    a, b, mine = new["walls"]
    assert a["source"] == {"page": 3, "bbox": [0, 0, 1, 1]} and a["confidence"] == 0.7
    assert mine["source"]["by"] == "user" and mine["confidence"] == 1.0 and mine["source"]["bbox"] == [0, -80, 100, -80]
    assert new["scale"] == {"n": 48} and new["height"] == 3.0          # what can't be edited is kept
    assert new["rooms"][0]["finishes"] == {"floor": "CPT"}


def test_moving_a_wall_end_makes_it_yours_and_deleting_a_wall_drops_its_door():
    old = _floor()
    sent = _sent(old)
    sent["walls"][0]["end"] = [10, 0.5]
    del sent["walls"][1]
    new = clean_floor(sent, old, 3, _pt)
    assert new["walls"][0]["source"]["by"] == "user"
    assert new["openings"] == [] and new["junctions"] == []


def test_a_door_is_kept_on_its_wall():
    old = _floor()
    sent = _sent(old)
    sent["openings"][0].update(offset=7.5, width=1.0)       # past the wall's end (8 m)
    new = clean_floor(sent, old, 3, _pt)
    assert new["openings"][0]["offset"] == 7.0 and new["openings"][0]["source"]["by"] == "user"


@pytest.mark.parametrize("bad", [
    {"walls": "x", "openings": [], "rooms": []},
    {"walls": [{"id": "../x", "start": [0, 0], "end": [1, 0], "thickness": 0.2}], "openings": [], "rooms": []},
    {"walls": [{"id": "w", "start": [0, "a"], "end": [1, 0], "thickness": 0.2}], "openings": [], "rooms": []},
    {"walls": [{"id": "w", "start": [0, 0], "end": [1, 0], "thickness": float("nan")}], "openings": [], "rooms": []},
    {"walls": [], "openings": [], "rooms": [{"id": "r", "name": "A", "outline": [[0, 0], [1, 1]]}]},
])
def test_bad_edits_are_refused(bad):
    with pytest.raises(EditError):
        clean_floor(bad, _floor(), 3, _pt)


def test_a_reading_is_scored_against_the_corrected_floor():
    f = _floor()
    assert corrections.compare(f, f)["overall"] == 1.0
    worse = json.loads(json.dumps(f))
    worse["openings"] = []
    worse["rooms"][0]["name"] = "Unnamed room"
    s = corrections.compare(worse, f)
    assert s["doors"] == 0.0 and s["room_names"] == 0.0 and s["walls"] == 1.0 and s["overall"] < 1.0


def test_corrections_survive_reading_the_set_again(tmp_path, monkeypatch):
    """Saved through the edit page, kept when the set is standardized again, and the
    reading is scored against them; discarding brings the reading back."""
    from pipeline import db, web
    from pipeline.ingest import process_incoming, upload
    from pipeline.standardize import standardize
    from pipeline.storage import LocalStorage
    import pipeline.ingest as ingest
    storage, conn = LocalStorage(tmp_path / "b"), db.connect(str(tmp_path / "t.db"))
    r = process_incoming(upload(FIX / "house_set.pdf", storage=storage), storage=storage, conn=conn)
    h = r["doc_hash"]
    standardize(h, storage=storage, conn=conn)
    monkeypatch.setattr(web, "get_storage", lambda: storage)
    monkeypatch.setattr(web.db, "connect", lambda *a, **k: conn)
    monkeypatch.setattr(ingest, "get_storage", lambda: storage)
    c = web.app.test_client()
    page = c.get(f"/edit/{h}/0").get_data(as_text=True)
    assert 'id="data"' in page and "Correct Level 1" in page
    assert c.get(f"/sheet/{h}/0").data[:8] == b"\x89PNG\r\n\x1a\n"
    token = page.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]
    floor = json.loads(storage.get_bytes("floorplans-output", f"standard/{h}.json"))["floors"][0]
    sent = _sent(floor)
    sent["rooms"][0]["name"] = "Studio"
    n_walls = len(sent["walls"])
    sent["walls"].append({"id": "w-u1", "start": [0, -3], "end": [4, -3], "thickness": 0.15})

    assert c.post(f"/api/edit/{h}/0", json={"floor": sent}).status_code == 403          # no CSRF token
    res = c.post(f"/api/edit/{h}/0", json={"floor": sent}, headers={"X-CSRF-Token": token})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert c.post(f"/api/edit/{h}/0", json={"floor": {"walls": 1}},
                  headers={"X-CSRF-Token": token}).status_code == 400

    standardize(h, storage=storage, conn=conn)                    # read again: corrections kept
    b = json.loads(storage.get_bytes("floorplans-output", f"standard/{h}.json"))
    assert len(b["floors"][0]["walls"]) == n_walls + 1 and b["floors"][0]["corrected"]
    rv = json.loads(storage.get_bytes("floorplans-output", f"standard/{h}.review.json"))
    assert 0 < rv["correction_scores"]["Level 1"]["overall"] < 1
    assert "Keep correcting" in c.get(f"/view/{h}").get_data(as_text=True)

    res = c.post(f"/api/edit/{h}/0/discard", headers={"X-CSRF-Token": token})
    assert res.status_code == 200
    b = json.loads(storage.get_bytes("floorplans-output", f"standard/{h}.json"))
    assert len(b["floors"][0]["walls"]) == n_walls and "corrected" not in b["floors"][0]


# ------------------------------------------------------------------ openings fit their walls
from pipeline.fit_openings import fit_openings


def _wall(i, a, b):
    return {"id": i, "start": list(a), "end": list(b), "thickness": 0.2}


def test_a_door_past_its_walls_end_is_slid_back_in():
    f = {"walls": [_wall("w1", (0, 0), (5, 0))], "openings": [{"id": "d", "wall_id": "w1", "offset": 4.5, "width": 0.91}]}
    assert fit_openings(f) == (1, 0, 0) and f["openings"][0]["offset"] == 4.09


def test_a_door_on_a_short_piece_moves_to_the_wall_it_sits_in():
    f = {"walls": [_wall("w1", (0, 0), (0.5, 0)), _wall("w2", (0.4, 0), (6, 0))],
         "openings": [{"id": "d", "wall_id": "w1", "offset": 0.0, "width": 0.91}]}
    assert fit_openings(f) == (0, 1, 0)
    o = f["openings"][0]
    assert o["wall_id"] == "w2" and 0 <= o["offset"] and o["offset"] + o["width"] <= 5.6


def test_otherwise_the_wall_is_lengthened_to_hold_it():
    f = {"walls": [_wall("w1", (0, 0), (0.8, 0))], "openings": [{"id": "d", "wall_id": "w1", "offset": 0.0, "width": 0.91}]}
    assert fit_openings(f) == (0, 0, 1)
    w, o = f["walls"][0], f["openings"][0]
    assert w["end"][0] >= 0.91 and o["offset"] + o["width"] <= w["end"][0] + 1e-9


# ------------------------------------------------------------------ things to check, in plain words
def test_review_items_say_what_where_and_why_without_ids():
    from pipeline.review_items import floor_items
    f = _floor()
    f["openings"][0]["confidence"] = 0.5                    # a gap with no swing
    f["rooms"][0]["confidence"] = 0.6
    f["rooms"][0]["tag_area_m2"] = 40
    items = floor_items(f)
    door = next(i for i in items if i["kind"] == "door")
    assert door["what"] == "Door, 0.90 m wide" and "no door swing" in door["why"]
    assert "Office" in door["where"]                        # the room beside it
    room = next(i for i in items if i["kind"] == "room")
    assert "80 m²" in room["what"] and "tag says 40" in room["why"]
    assert all("d-1" not in (i["what"] + i["where"] + i["why"]) for i in items)


def test_marking_an_item_fine_is_kept_when_saved():
    old = _floor()
    old["openings"][0]["confidence"] = 0.5
    sent = _sent(old)
    sent["openings"][0]["confidence"] = 1.0                  # "It's fine" in the editor
    new = clean_floor(sent, old, 3, _pt)
    assert new["openings"][0]["confidence"] == 1.0
    assert new["openings"][0]["source"] == {"page": 3, "bbox": [0, 0, 1, 1]}    # not moved: still the reader's
