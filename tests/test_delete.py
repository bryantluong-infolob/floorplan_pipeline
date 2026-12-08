"""Deleting a set: only with the delete password, and it removes the set everywhere."""
import json
from pathlib import Path

from pipeline import admin, db, settings
from pipeline.ingest import process_incoming, upload
from pipeline.standardize import standardize
from pipeline.storage import LocalStorage

FIX = Path(__file__).parent / "fixtures"


def _set(tmp_path):
    storage, conn = LocalStorage(tmp_path / "b"), db.connect(str(tmp_path / "t.db"))
    h = process_incoming(upload(FIX / "house_set.pdf", storage=storage), storage=storage, conn=conn)["doc_hash"]
    standardize(h, storage=storage, conn=conn)
    return storage, conn, h


def test_the_password_is_stored_hashed_and_checked(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOORPLAN_DELETE_PASSWORD", raising=False)
    conn = db.connect(str(tmp_path / "t.db"))
    assert not admin.has_password(conn)
    admin.set_password(conn, "correct horse")
    stored = conn.execute("SELECT value FROM app_settings").fetchone()["value"]
    assert "correct horse" not in stored and stored.startswith("pbkdf2_sha256$")
    assert admin.check_password(conn, "correct horse") and not admin.check_password(conn, "wrong one")


def test_too_many_wrong_passwords_lock_deleting(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MAX_PASSWORD_ATTEMPTS", 3)
    conn = db.connect(str(tmp_path / "t.db"))
    admin.set_password(conn, "correct horse")
    for _ in range(3):
        assert not admin.check_password(conn, "nope")
    try:
        admin.check_password(conn, "correct horse")
        raise AssertionError("should be locked")
    except PermissionError:
        pass


def test_deleting_through_the_app(tmp_path, monkeypatch):
    from pipeline import web
    monkeypatch.delenv("FLOORPLAN_DELETE_PASSWORD", raising=False)
    storage, conn, h = _set(tmp_path)
    monkeypatch.setattr(web, "get_storage", lambda: storage)
    monkeypatch.setattr(web.db, "connect", lambda *a, **k: conn)
    import pipeline.ingest as ingest
    monkeypatch.setattr(ingest, "get_storage", lambda: storage)
    c = web.app.test_client()
    page = c.get(f"/view/{h}").get_data(as_text=True)
    assert 'id="delete-dialog"' in page and "Choose a delete password" in page
    token = page.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]
    hdr = {"X-CSRF-Token": token}

    assert c.post(f"/api/delete/{h}", json={"password": "longenough"}).status_code == 403        # no CSRF token
    r = c.post(f"/api/delete/{h}", json={"password": "longenough", "confirm": "different"}, headers=hdr)
    assert r.status_code == 400 and r.get_json()["first"]                                     # first time: must match
    r = c.post(f"/api/delete/{h}", json={"password": "short", "confirm": "short"}, headers=hdr)
    assert r.status_code == 400                                                                 # too short
    assert db.get_document(conn, h)

    # choose it... then it's needed: wrong one deletes nothing
    admin.set_password(conn, "longenough")
    assert c.post(f"/api/delete/{h}", json={"password": "wrong!!!"}, headers=hdr).status_code == 403
    assert db.get_document(conn, h)
    assert storage.list(settings.OUTPUT_BUCKET, f"standard/{h}.")

    r = c.post(f"/api/delete/{h}", json={"password": "longenough"}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert db.get_document(conn, h) is None
    assert not conn.execute("SELECT 1 FROM pages WHERE doc_hash = ?", (h,)).fetchone()
    assert not storage.list(settings.OUTPUT_BUCKET, f"standard/{h}.")
    assert not storage.list(settings.PAGES_BUCKET, f"pages/{h}/")
    assert c.get(f"/view/{h}").status_code == 404
    assert h not in json.dumps(c.get("/api/recent").get_json())
