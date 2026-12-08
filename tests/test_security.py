"""Tests for the unlock / upload path (review of main at 9d7efe7).

Each test was written before its fix and failed on that commit:
  1. storage keys could escape the bucket folder ("../../x")
  2. /api/unlock accepted any key, so a crafted key reached files outside the buckets
     and a non-PDF there was moved to quarantine (deleted from its place)
  3. /api/unlock worked without a session: any browser, or a page on another site
     (get_json(force=True) accepts text/plain posts), could call it
  4. password attempts weren't limited
  5. uploads were keyed by file name, so two files called set.pdf overwrote each other
  6. the CLI took the password as --password, visible in `ps` and shell history
"""
import json
import shutil
import sys
from pathlib import Path

import pytest

from pipeline import db
from pipeline.ingest import process_incoming, upload
from pipeline.storage import LocalStorage, StorageError

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def env(tmp_path):
    return LocalStorage(tmp_path / "buckets"), db.connect(str(tmp_path / "test.db"))


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    """The Flask app wired to a temporary storage and database; nothing standardizes."""
    from pipeline import web
    storage, conn = LocalStorage(tmp_path / "buckets"), db.connect(str(tmp_path / "w.db"))
    monkeypatch.setattr(web, "upload", lambda p, **kw: upload(p, storage=storage, **kw))
    monkeypatch.setattr(web, "process_incoming",
                        lambda k, **kw: process_incoming(k, storage=storage, conn=conn, **kw))
    monkeypatch.setattr(web, "_run_standardize", lambda r, progress=None: r)
    monkeypatch.setattr(web, "get_storage", lambda: storage)
    monkeypatch.setattr(web.jobs, "INLINE", True)
    return web, storage, conn, tmp_path


def csrf_token(client):
    """The page hands each browser session a token; API calls must send it back."""
    page = client.get("/").get_data(as_text=True)
    marker = 'name="csrf-token" content="'
    assert marker in page, "the upload page should carry a CSRF token"
    return page.split(marker, 1)[1].split('"', 1)[0]


def upload_via_web(client, path, name=None):
    token = csrf_token(client)
    data = {"files": (open(path, "rb"), name or Path(path).name)}
    r = client.post("/api/upload", data=data, content_type="multipart/form-data",
                    headers={"X-CSRF-Token": token})
    assert r.status_code == 200, r.get_data(as_text=True)
    job = r.get_json()[0]
    return client.get(f"/api/jobs/{job['job_id']}").get_json()["result"], token


# ------------------------------------------------------------------ 1. storage keys
@pytest.mark.parametrize("key", ["../outside.txt", "../../outside.txt", "/etc/passwd",
                                 "a/../../outside.txt", "a\\..\\..\\outside.txt", "", "a//b"])
def test_storage_refuses_keys_outside_the_bucket(tmp_path, key):
    s = LocalStorage(tmp_path / "buckets")
    (tmp_path / "outside.txt").write_text("not yours")
    for call in (lambda: s.exists("floorplans-incoming", key),
                 lambda: s.get_bytes("floorplans-incoming", key),
                 lambda: s.delete("floorplans-incoming", key),
                 lambda: s.put_bytes("floorplans-incoming", key, b"x")):
        with pytest.raises(StorageError):
            call()
    assert (tmp_path / "outside.txt").read_text() == "not yours"


def test_storage_refuses_bad_bucket_names(tmp_path):
    s = LocalStorage(tmp_path / "buckets")
    with pytest.raises(StorageError):
        s.put_bytes("../elsewhere", "x.json", b"x")


# ------------------------------------------------------------------ 2. traversal via unlock
def test_unlock_cannot_reach_files_outside_the_buckets(web_env):
    web, storage, conn, tmp_path = web_env
    victim = tmp_path / "victim.txt"                       # not a PDF: would be "quarantined"
    victim.write_text("important")
    client = web.app.test_client()
    _, token = upload_via_web(client, FIX / "locked.pdf")
    for bad in ("../../victim.txt", "../victim.txt", "/etc/passwd", "a/b", "0" * 31, "Z" * 32):
        r = client.post("/api/unlock", json={"upload_id": bad, "incoming_key": bad, "password": "x"},
                        headers={"X-CSRF-Token": token})
        assert r.status_code in (400, 403, 404), (bad, r.status_code)
    assert victim.read_text() == "important"
    assert storage.list("floorplans-quarantine") == []


# ------------------------------------------------------------------ 3. session and CSRF
def test_unlock_needs_the_session_that_uploaded_the_file(web_env):
    web, storage, conn, _ = web_env
    owner = web.app.test_client()
    r, _ = upload_via_web(owner, FIX / "locked.pdf")
    assert r["status"] == "waiting_for_password"
    upload_id = r["upload_id"]

    stranger = web.app.test_client()                       # a different browser
    token = csrf_token(stranger)
    res = stranger.post("/api/unlock", json={"upload_id": upload_id, "password": "secret"},
                        headers={"X-CSRF-Token": token})
    assert res.status_code == 403
    assert db.find_document(conn, upload_id) is None
    assert any(k.startswith(upload_id) for k in storage.list("floorplans-incoming"))


def test_unlock_refuses_cross_site_posts(web_env):
    web, storage, conn, _ = web_env
    client = web.app.test_client()
    r, token = upload_via_web(client, FIX / "locked.pdf")
    body = json.dumps({"upload_id": r["upload_id"], "password": "secret"})
    # a form on another site can only send "simple" content types and no custom header
    res = client.post("/api/unlock", data=body, content_type="text/plain")
    assert res.status_code in (400, 403, 415)
    # right content type but no token
    res = client.post("/api/unlock", json={"upload_id": r["upload_id"], "password": "secret"})
    assert res.status_code == 403
    # a token, but the request says it came from another site
    res = client.post("/api/unlock", json={"upload_id": r["upload_id"], "password": "secret"},
                      headers={"X-CSRF-Token": token, "Origin": "https://evil.example"})
    assert res.status_code == 403
    # the real page: works
    res = client.post("/api/unlock", json={"upload_id": r["upload_id"], "password": "secret"},
                      headers={"X-CSRF-Token": token})
    assert res.status_code == 200
    job = client.get(f"/api/jobs/{res.get_json()['job_id']}").get_json()
    assert job["status"] == "done" and job["result"]["status"] == "accepted" and job["percent"] == 100


def test_upload_needs_the_csrf_token(web_env):
    web, storage, conn, _ = web_env
    client = web.app.test_client()
    data = {"files": (open(FIX / "plan_set.pdf", "rb"), "plan_set.pdf")}
    res = client.post("/api/upload", data=data, content_type="multipart/form-data")
    assert res.status_code == 403
    assert storage.list("floorplans-incoming") == [] and storage.list("floorplans-raw") == []


# ------------------------------------------------------------------ 4. throttling
def test_password_attempts_are_limited_per_document(env):
    storage, conn = env
    from pipeline import settings
    key = upload(FIX / "locked.pdf", storage=storage)
    for _ in range(settings.MAX_PASSWORD_ATTEMPTS):
        assert process_incoming(key, password="wrong", storage=storage, conn=conn)["status"] == \
            "waiting_for_password"
    blocked = process_incoming(key, password="secret", storage=storage, conn=conn)
    assert blocked["status"] == "too_many_attempts"
    # a fresh upload of the same file doesn't reset the count
    key2 = upload(FIX / "locked.pdf", storage=storage)
    assert process_incoming(key2, password="secret", storage=storage, conn=conn)["status"] == \
        "too_many_attempts"


def test_correct_password_within_the_limit_still_works(env):
    storage, conn = env
    key = upload(FIX / "locked.pdf", storage=storage)
    process_incoming(key, password="wrong", storage=storage, conn=conn)
    assert process_incoming(key, password="secret", storage=storage, conn=conn)["status"] == "accepted"


# ------------------------------------------------------------------ 5. same file name
def test_two_files_with_the_same_name_dont_overwrite_each_other(env, tmp_path):
    storage, conn = env
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    shutil.copy(FIX / "locked.pdf", a / "set.pdf")          # waits for a password
    shutil.copy(FIX / "plan_set.pdf", b / "set.pdf")        # a different drawing set, same name
    k1 = upload(a / "set.pdf", storage=storage)
    assert process_incoming(k1, storage=storage, conn=conn)["status"] == "waiting_for_password"
    k2 = upload(b / "set.pdf", storage=storage)
    assert k1 != k2
    r2 = process_incoming(k2, storage=storage, conn=conn)
    r1 = process_incoming(k1, password="secret", storage=storage, conn=conn)
    assert r1["status"] == r2["status"] == "accepted"
    assert r1["doc_hash"] != r2["doc_hash"]
    names = {row["original_filename"] for row in conn.execute("SELECT original_filename FROM documents")}
    assert names == {"set.pdf"}                               # the name people see is kept


def test_upload_keys_are_generated_ids(env):
    storage, _ = env
    import re
    key = upload(FIX / "plan_set.pdf", storage=storage)
    assert re.fullmatch(r"[0-9a-f]{32}\.pdf", key)


def test_process_incoming_refuses_keys_it_did_not_issue(env):
    storage, conn = env
    with pytest.raises(ValueError):
        process_incoming("../../etc/passwd", storage=storage, conn=conn)


# ------------------------------------------------------------------ 6. CLI password
def test_cli_has_no_password_option(monkeypatch):
    from pipeline import cli
    monkeypatch.setattr(sys, "argv", ["pipeline", "ingest", str(FIX / "locked.pdf"), "--password", "secret"])
    with pytest.raises(SystemExit):
        cli.main()


def test_cli_reads_the_password_from_the_environment_or_a_prompt(monkeypatch):
    from pipeline import cli
    seen = {}
    monkeypatch.setattr(cli, "upload", lambda p: "0" * 32 + ".pdf")

    def fake_process(key, **kw):
        seen["password"] = kw.get("password")
        return {"status": "accepted", "doc_hash": "h", "page_count": 1}
    monkeypatch.setattr(cli, "process_incoming", fake_process)
    argv = ["pipeline", "ingest", str(FIX / "locked.pdf"), "--no-standardize"]

    monkeypatch.setenv("FLOORPLAN_PDF_PASSWORD", "from-env")
    monkeypatch.setattr(sys, "argv", argv)
    cli.main()
    assert seen["password"] == "from-env"

    monkeypatch.delenv("FLOORPLAN_PDF_PASSWORD")
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "typed")
    monkeypatch.setattr(sys, "argv", argv + ["--ask-password"])
    cli.main()
    assert seen["password"] == "typed"


def test_results_page_shows_each_floor_drawn_as_read(env, tmp_path, monkeypatch):
    """The results page draws each floor over its sheet; the picture route serves a PNG
    and refuses anything that isn't a document id."""
    from pipeline import web
    from pipeline.standardize import standardize
    storage, conn = env
    r = process_incoming(upload(FIX / "house_set.pdf", storage=storage), storage=storage, conn=conn)
    standardize(r["doc_hash"], storage=storage, conn=conn)
    monkeypatch.setattr(web, "get_storage", lambda: storage)
    monkeypatch.setattr(web.db, "connect", lambda *a, **k: conn)
    import pipeline.ingest as ingest
    monkeypatch.setattr(ingest, "get_storage", lambda: storage)
    c = web.app.test_client()
    page = c.get(f"/view/{r['doc_hash']}").get_data(as_text=True)
    assert f'/overlay/{r["doc_hash"]}/0' in page and "Level 1" in page
    # the floor is drawn live over its sheet, from the saved data, at the saved version
    assert 'class="drawing live"' in page and f'/sheet/{r["doc_hash"]}/0?v=' in page
    data = json.loads(page.split('<script type="application/json">', 1)[1].split("</script>", 1)[0].replace("<\\/", "</"))
    assert data["walls"] and data["rooms"] and data["w"] > 0
    img = c.get(f"/overlay/{r['doc_hash']}/0")
    assert img.status_code == 200 and img.data[:8] == b"\x89PNG\r\n\x1a\n"
    assert c.get("/overlay/../../etc/0").status_code == 404
    assert c.get(f"/overlay/{r['doc_hash']}/99").status_code == 404



def test_jobs_report_progress_and_belong_to_their_session(web_env):
    web, storage, conn, _ = web_env
    client = web.app.test_client()
    token = csrf_token(client)
    data = {"files": (open(FIX / "plan_set.pdf", "rb"), "plan_set.pdf")}
    started = client.post("/api/upload", data=data, content_type="multipart/form-data",
                          headers={"X-CSRF-Token": token}).get_json()
    assert set(started[0]) == {"job_id", "upload_id", "filename"}        # returns before reading
    job = client.get(f"/api/jobs/{started[0]['job_id']}").get_json()
    assert job["status"] == "done" and job["percent"] == 100 and job["result"]["page_count"] == 5
    assert web.app.test_client().get(f"/api/jobs/{started[0]['job_id']}").status_code == 404   # another browser


def test_progress_is_reported_while_reading(env):
    """process_incoming and standardize call progress with stages and page counts."""
    from pipeline.standardize import standardize
    storage, conn = env
    seen = []
    r = process_incoming(upload(FIX / "house_set.pdf", storage=storage), storage=storage, conn=conn,
                         progress=lambda stage, step=None, steps=None, phase=None: seen.append((phase, step, steps)))
    standardize(r["doc_hash"], storage=storage, conn=conn,
                progress=lambda stage, step=None, steps=None, phase=None: seen.append((phase, step, steps)))
    phases = [p for p, _, _ in seen]
    assert phases.index("check") < phases.index("split") < phases.index("classify") < phases.index("read") \
        < phases.index("finish")
    splits = [(s, n) for p, s, n in seen if p == "split"]
    assert splits[-1][0] == splits[-1][1] == r["page_count"]
