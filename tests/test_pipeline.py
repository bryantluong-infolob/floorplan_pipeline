"""Run with:  python tests/make_fixtures.py && pytest -q"""
import copy
import json
from pathlib import Path

import pytest

from pipeline import db
from pipeline.cost.estimate import compare, estimate, polygon_area
from pipeline.ingest import process_incoming, upload
from pipeline.standardize import estimate_document, standardize
from pipeline.storage import LocalStorage, StorageError

FIX = Path(__file__).parent / "fixtures"
SAMPLE = Path(__file__).parents[1] / "samples" / "standard_building_example.json"


@pytest.fixture
def env(tmp_path):
    return LocalStorage(tmp_path / "buckets"), db.connect(str(tmp_path / "test.db"))


def ingest(env, name, **kw):
    storage, conn = env
    key = upload(FIX / name, storage=storage)
    return process_incoming(key, storage=storage, conn=conn, **kw)


# ---------------------------------------------------------------- ingestion
def test_good_pdf_is_stored_and_split(env):
    r = ingest(env, "plan_set.pdf", project="P", revision="Rev 1")
    assert r["status"] == "accepted" and r["page_count"] == 5
    storage, conn = env
    assert storage.exists("floorplans-raw", f"raw/{r['doc_hash']}.pdf")
    assert len(db.pages_done(conn, r["doc_hash"])) == 5
    assert storage.list("floorplans-incoming") == []


def test_not_a_pdf_and_corrupted_go_to_quarantine(env):
    assert ingest(env, "not_a_pdf.pdf")["status"] == "rejected"
    assert ingest(env, "corrupted.pdf")["status"] == "rejected"
    storage = env[0]
    keys = storage.list("floorplans-quarantine")
    names = {storage.get_metadata("floorplans-quarantine", k)["original-filename"] for k in keys}
    assert names == {"not_a_pdf.pdf", "corrupted.pdf"}          # keyed by upload id, name kept


def test_duplicate_is_skipped(env):
    first = ingest(env, "plan_set.pdf")
    second = ingest(env, "plan_set.pdf")
    assert second == {"status": "duplicate", "doc_hash": first["doc_hash"]}


def test_locked_pdf_waits_for_password(env):
    assert ingest(env, "locked.pdf")["status"] == "waiting_for_password"
    assert ingest(env, "locked.pdf", password="wrong")["status"] == "waiting_for_password"
    assert ingest(env, "locked.pdf", password="secret")["status"] == "accepted"
    # the same locked file again is caught as a duplicate
    assert ingest(env, "locked.pdf", password="secret")["status"] == "duplicate"


def test_scanned_page_clues(env):
    r = ingest(env, "scanned.pdf")
    row = env[1].execute("SELECT * FROM pages WHERE doc_hash = ?", (r["doc_hash"],)).fetchone()
    assert row["img_coverage"] > 0.9 and row["n_words"] == 0


def test_raw_bucket_is_locked(env):
    storage, _ = env
    r = ingest(env, "plan_set.pdf")
    with pytest.raises(StorageError):
        storage.delete("floorplans-raw", f"raw/{r['doc_hash']}.pdf")


# ---------------------------------------------------------------- cost estimator
def building():
    return json.loads(SAMPLE.read_text())


def item(result, material_prefix):
    return next(i for i in result["line_items"] if i["material"].startswith(material_prefix))


def test_floor_areas_include_waste_and_repeated_floor():
    r = estimate(building())
    # Living 6 x 8 = 48 m2, +10% waste, 2 floors (Level 2 is same as Level 1)
    assert item(r, "Carpet")["quantity"] == pytest.approx(105.6)
    assert item(r, "Ceramic")["quantity"] == pytest.approx(70.4)


def test_wall_area_subtracts_openings():
    r = estimate(building())
    # Exterior: 36 m x 3 m = 108 m2, minus door 1.89 and window 1.44 = 104.67 m2 per floor
    # x 12.5 blocks/m2 x 2 floors x 1.05 waste = 2747.6 -> 2748
    assert item(r, "Concrete block")["quantity"] == 2748


def test_missing_types_use_defaults_and_are_listed():
    r = estimate(building())
    assert item(r, "Interior door")["quantity"] == 2
    assert any("doors had no type" in a and "Level 1:d2" in a for a in r["assumptions"])


def test_totals_add_up():
    r = estimate(building())
    for i in r["line_items"]:
        assert i["material_total"] == pytest.approx(i["quantity"] * i["unit_price"], abs=0.01)
        assert i["total_price"] == pytest.approx(i["material_total"] + i["labor_total"], abs=0.01)
    assert r["subtotal"] == pytest.approx(sum(s["subtotal"] for s in r["category_subtotals"]), abs=0.05)
    assert r["grand_total"] == pytest.approx(r["subtotal"] + r["overhead_and_profit"]["amount"], abs=0.01)


def test_labor_priced_from_rates():
    labor = {"location": {"place": "Testville, ME", "metro_name": "Test Metro"},
             "rates": {t: {"hourly": 30.0, "year": "2025", "area": "Test", "source": "test"}
                       for t in ("drywall installer", "carpenter", "painter", "floor layer", "carpet installer",
                                 "tile setter", "mason", "glazier", "insulation worker")}}
    costing = {"labor_burden": 0.5, "overhead_and_profit": 0.1}
    r = estimate(building(), labor=labor, costing=costing)
    dry = item(r, "Drywall sheet")
    assert dry["labor_rate"] == pytest.approx(45.0)                       # 30 x 1.5 burden
    assert dry["labor_total"] == pytest.approx(dry["labor_hours"] * 45.0, rel=0.01)
    assert r["overhead_and_profit"]["amount"] == pytest.approx(0.1 * r["subtotal"], abs=0.01)


def test_location_found_in_title_block_text():
    from pipeline.cost.location import find_location_text
    assert find_location_text(["CASCO BAY HIGH SCHOOL", "196 Allen Avenue", "Portland, ME"]) == "Portland, ME"


def test_compare_revisions():
    b2 = building()
    b2["revision"] = "Rev 2"
    door = copy.deepcopy(b2["floors"][0]["openings"][0])
    door.update(id="d3", wall_id="w3", offset=7.0)
    b2["floors"][0]["openings"].append(door)
    diff = compare(estimate(building()), estimate(b2))
    change = next(c for c in diff["changes"] if c["material"].startswith("Exterior door"))
    assert change["quantity_change"] == 2          # one per floor


def test_bad_standard_file_is_rejected():
    b = building()
    del b["floors"][0]["walls"][0]["thickness"]
    with pytest.raises(Exception):
        estimate(b)


def test_polygon_area():
    assert polygon_area([[0, 0], [4, 0], [4, 3], [0, 3]]) == 12


# ---------------------------------------------------------------- standardizer
def standardize_fixture(env, name):
    storage, conn = env
    r = ingest(env, name, project="Sample House", revision="Rev 1")
    out = standardize(r["doc_hash"], storage=storage, conn=conn)
    building = json.loads(storage.get_bytes("floorplans-output", f"standard/{r['doc_hash']}.json"))
    return r, out, building


def test_classifier_finds_only_floor_plans(env):
    r, out, _ = standardize_fixture(env, "house_set.pdf")
    rows = {row["sheet_number"]: row["content_type"] for row in
            env[1].execute("SELECT sheet_number, content_type FROM page_classes WHERE doc_hash = ?", (r["doc_hash"],))}
    # the cover lists every sheet, so it's read as an index page with no sheet number of its own
    assert rows == {None: "title_sheet", "A-101": "floor_plan", "A-102": "floor_plan",
                    "A-111": "other", "A-201": "elevation", "A-501": "details"}


def test_extracted_floor_matches_drawing(env):
    _, out, b = standardize_fixture(env, "house_set.pdf")
    assert out["status"] == "standardized"
    f = b["floors"][0]
    assert f["level"] == "Level 1" and b["floors"][1]["level"] == "Level 2"
    assert len(f["walls"]) == 5
    assert sorted(o["type"] for o in f["openings"]) == ["door", "door", "window", "window", "window"]
    xs = [c[0] for w in f["walls"] for c in (w["start"], w["end"])]
    assert max(xs) - min(xs) == pytest.approx(39.333 * 0.3048, abs=0.02)        # 39'-4"
    thick = sorted({round(w["thickness"], 3) for w in f["walls"]})
    assert thick == [pytest.approx(4.5 * 0.0254, abs=0.005), pytest.approx(8 * 0.0254, abs=0.005)]
    assert all(o["width"] == pytest.approx(0.914, abs=0.01) for o in f["openings"] if o["type"] == "door")
    rooms = {r["name"]: polygon_area(r["outline"]) for r in f["rooms"]}
    assert set(rooms) == {"Living Room", "Kitchen"}
    # rooms are measured to the inside face of the walls (clear floor area):
    # (39'-4" - 8"/2... ) kitchen clear size 19'-1.4" x 28'-8" = 50.98 m2
    assert rooms["Kitchen"] == pytest.approx(50.98, rel=0.04)


def test_repeated_floor_is_marked_same_as(env):
    _, out, b = standardize_fixture(env, "house_set_same_floors.pdf")
    assert b["floors"][1]["same_as"] == "Level 1"
    assert b["floors"][1]["elevation"] == pytest.approx(3.0)


def test_standardize_stores_file_but_does_not_estimate(env):
    r, out, b = standardize_fixture(env, "house_set.pdf")
    assert env[0].exists("floorplans-output", f"standard/{r['doc_hash']}.json")
    assert not env[0].exists("floorplans-output", f"estimates/{r['doc_hash']}/estimate.json")


def test_exterior_walls_priced_as_exterior(env):
    r, out, b = standardize_fixture(env, "house_set.pdf")
    estimate_document(r["doc_hash"], storage=env[0])
    est = json.loads(env[0].get_bytes("floorplans-output", f"estimates/{r['doc_hash']}/estimate.json"))
    assert any(i["material"].startswith("Concrete block") for i in est["line_items"])
    assert any(a.startswith("8 exterior walls had no type; used default W2") for a in est["assumptions"])


def test_scanned_pages_are_skipped_with_a_note(env):
    r = ingest(env, "scanned.pdf")
    out = standardize(r["doc_hash"], storage=env[0], conn=env[1])
    assert out["status"] in ("no_floor_plans", "needs_review")


def test_web_upload_stops_after_standardizing(tmp_path, monkeypatch):
    from pipeline import web
    storage, conn = LocalStorage(tmp_path / "buckets"), db.connect(str(tmp_path / "w.db"))
    monkeypatch.setattr(web, "upload", lambda p, **kw: upload(p, storage=storage, **kw))
    monkeypatch.setattr(web, "process_incoming", lambda k, **kw: process_incoming(k, storage=storage, conn=conn, **kw))
    monkeypatch.setattr(web, "standardize", lambda h, **kw: standardize(h, storage=storage, conn=conn, **kw))
    monkeypatch.setattr(web.jobs, "INLINE", True)
    c = web.app.test_client()
    page = c.get("/").get_data(as_text=True)
    token = page.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]
    data = {"files": (open(FIX / "house_set.pdf", "rb"), "house_set.pdf")}
    job = c.post("/api/upload", data=data, content_type="multipart/form-data",
                 headers={"X-CSRF-Token": token}).get_json()[0]
    r = c.get(f"/api/jobs/{job['job_id']}").get_json()["result"]
    assert r["standard"]["status"] == "standardized"
    assert "Standardized and stored" in r["message"] and "$" not in r["message"]
    assert not storage.exists("floorplans-output", f"estimates/{r['doc_hash']}/estimate.json")


def test_manual_review_adds_a_missed_floor_plan(env):
    storage, conn = env
    r, out, b = standardize_fixture(env, "house_set_missed_plan.pdf")
    assert [f["level"] for f in b["floors"]] == ["Level 1"]           # page 3 was missed
    assert out["status"] == "needs_review"
    assert any("page 3" in p and "might be a floor plan" in p for p in out["problems"])
    # Reviewer ticks page 3 as a floor plan and gives its level and scale
    current = {row["page_no"]: row["content_type"] for row in conn.execute(
        "SELECT page_no, content_type FROM page_classes WHERE doc_hash = ?", (r["doc_hash"],))}
    for n, ctype in current.items():
        if n == 2:
            db.save_override(conn, r["doc_hash"], n, "floor_plan", "Level 2", '1/4" = 1\'-0"')
        else:
            db.save_override(conn, r["doc_hash"], n, ctype)
    out2 = standardize(r["doc_hash"], storage=storage, conn=conn)
    b2 = json.loads(storage.get_bytes("floorplans-output", f"standard/{r['doc_hash']}.json"))
    assert [f["level"] for f in b2["floors"]] == ["Level 1", "Level 2"]
    assert {room["name"] for room in b2["floors"][1]["rooms"]} == {"Bedroom", "Bathroom"}
    assert out2["status"] == "standardized"                            # nothing left to flag
    row = conn.execute("SELECT method FROM page_classes WHERE doc_hash = ? AND page_no = 2",
                       (r["doc_hash"],)).fetchone()
    assert row["method"] == "review"


def test_manual_review_can_remove_a_floor_plan(env):
    storage, conn = env
    r, _, _ = standardize_fixture(env, "house_set.pdf")
    db.save_override(conn, r["doc_hash"], 2, "other")
    standardize(r["doc_hash"], storage=storage, conn=conn)
    b = json.loads(storage.get_bytes("floorplans-output", f"standard/{r['doc_hash']}.json"))
    assert [f["level"] for f in b["floors"]] == ["Level 1"]


def test_level_and_scale_are_worked_out_for_a_missed_plan(env):
    storage, conn = env
    r, _, _ = standardize_fixture(env, "house_set_missed_plan.pdf")
    review = json.loads(storage.get_bytes("floorplans-output", f"standard/{r['doc_hash']}.review.json"))
    page3 = next(p for p in review["pages"] if p["page_no"] == 2)
    assert page3["suggested_level"] == "Level 2" and "room numbers" in page3["level_reason"]
    assert page3["suggested_scale"] == '1/4" = 1\'-0"' and "other floor plans" in page3["scale_reason"]
    # Ticking the page with blank level and scale uses the suggestions
    db.save_override(conn, r["doc_hash"], 2, "floor_plan")
    standardize(r["doc_hash"], storage=storage, conn=conn)
    b = json.loads(storage.get_bytes("floorplans-output", f"standard/{r['doc_hash']}.json"))
    assert [f["level"] for f in b["floors"]] == ["Level 1", "Level 2"]


def test_synthetic_costs_are_labelled(tmp_path):
    import shutil
    from pipeline.cost import synthetic
    from pipeline.cost.estimate import load_costs
    path = tmp_path / "costs.csv"
    shutil.copy(synthetic.COSTS, path)
    synthetic.generate(seed=3, path=path)
    costs = load_costs(path)
    lo, hi = synthetic.RANGES["drywall_sheet"]
    assert lo <= float(costs["drywall_sheet"]["material_cost"]) <= hi
    r = estimate(building(), costs=costs)
    assert r["material_cost_data"] == "synthetic"
    assert any("SYNTHETIC" in a for a in r["assumptions"])


def test_gross_area_and_allowances():
    from pipeline.cost.allowances import compute, gross_area, detect_building_type
    a = gross_area(building())
    # two 10 x 8 m floors measured to the outside of 0.19 m walls: about 2 x 83.5 m2
    assert a["gross_m2"] == pytest.approx(167, rel=0.05)
    assert a["gross_m2"] >= a["net_room_m2"]
    om = compute(1000, "office", "new", measured_total=50000)
    allow = sum(i["amount"] for i in om["items"])
    assert allow == pytest.approx(1000 * sum([40, 70, 45, 12, 35, 5, 8, 5, 15, 25]))
    before = 50000 + allow
    assert om["total"] == pytest.approx(before * 1.1 * 1.1, rel=1e-6)
    reno = compute(1000, "office", "renovation", measured_total=50000)
    assert reno["total"] < om["total"]
    assert detect_building_type(["GARRETT COLLEGE", "CHEMISTRY", "BIOLOGY", "CLASSROOM"])[0] == "higher_ed_science"
    assert detect_building_type(["New Base Station #2 Facility for: Lincoln County Ambulance District"])[0] == "public_safety"


def test_project_location_not_office_or_note_text():
    from pipeline.cost.location import find_location_text as f
    assert f(["PROVIDE SUPPLY REGISTER, OR GRILLE AS SCHEDULED"]) is None          # 'OR' is a word here
    assert f([("Calverton, MD 20705", 9)] * 96 + [("McHenry, MD", 12)] * 73) == "McHenry, MD"
    assert f([("Calverton, MD 20705", 9)] * 96 + [("CITY OF BALTIMORE, MARYLAND", 12)] * 96) == "Baltimore, MD"
    assert f([("Moscow Mills, Missouri 63362", 18.9), ("O'Fallon, MO 63366", 9)]) == "Moscow Mills, MO"
