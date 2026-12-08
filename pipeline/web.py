"""Upload page.

  python -m pipeline.web          then open http://localhost:8000

Choose PDFs, press Upload. Each file runs through the same steps as the
command line: validate, store, split. Locked PDFs ask for a password.
"""
import hashlib
import hmac
import os
import secrets
import tempfile
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, redirect, request, session
from werkzeug.utils import secure_filename

import html
import json
import re
from urllib.parse import urlencode

from . import db, jobs, settings, ui
from .ingest import incoming_key_for, process_incoming, upload
from .classify import parse_scale
from .standardize import estimate_document, standardize
from .storage import get_storage

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 ** 3     # 2 GB per request; per-file limit is in settings
# Sessions: each browser gets a signed cookie holding its CSRF token and the upload ids it was
# issued. Set FLOORPLAN_SECRET_KEY to keep sessions across restarts; otherwise a new key is made
# each start (pending password prompts then need the file uploaded again).
app.secret_key = os.getenv("FLOORPLAN_SECRET_KEY") or secrets.token_hex(32)
if os.getenv("FLOORPLAN_DEV") == "1" and not os.getenv("FLOORPLAN_SECRET_KEY"):
    # dev mode restarts on every save: keep one key so you stay signed in across restarts
    _dev_key = Path(settings.DB_PATH).parent / ".dev_secret_key"
    _dev_key.parent.mkdir(parents=True, exist_ok=True)
    if not _dev_key.exists():
        _dev_key.write_text(secrets.token_hex(32))
        _dev_key.chmod(0o600)
    app.secret_key = _dev_key.read_text().strip()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict")
MAX_SESSION_UPLOADS = 200


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(32)
    return session["csrf"]


def csrf_input():
    return f'<input type="hidden" name="csrf_token" value="{csrf_token()}">'


# Dev mode (python -m pipeline.web --dev): saving a .py file restarts the app, and open pages
# reload themselves when it's back, so a change to the HTML or CSS shows up on its own.
DEV = os.getenv("FLOORPLAN_DEV") == "1"
BOOT_ID = secrets.token_hex(8)                      # changes every time the app starts
DEV_RELOAD = """<script>
(() => { let boot = null;
  const check = async () => {
    try { const id = await (await fetch("/__dev/boot", {cache: "no-store"})).text();
          if (boot && id !== boot) return location.reload(); boot = id; } catch (e) {}
    setTimeout(check, 800);
  };
  check(); })();
</script>"""


def render_page(html_text):
    html_text = html_text.replace("__CSRF_TOKEN__", csrf_token())
    if DEV:
        html_text = html_text.replace("</body>", DEV_RELOAD + "</body>", 1)
    return html_text


@app.get("/__dev/boot")
def dev_boot():
    if not DEV:
        abort(404)
    return app.response_class(BOOT_ID, mimetype="text/plain", headers={"Cache-Control": "no-store"})


@app.before_request
def protect_posts():
    """Every POST must come from this app's own pages: same origin, and carrying the
    session's CSRF token (header for fetch calls, hidden field for forms)."""
    if request.method != "POST":
        return None
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if origin and urlsplit(origin).netloc != request.host:
        abort(403, "cross-site request refused")
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
    expected = session.get("csrf")
    if not expected or not hmac.compare_digest(sent, expected):
        abort(403, "missing or wrong CSRF token; reload the page")
    return None


STATUS_LABELS = {"split": "Split into pages", "standardized": "Standardized",
                 "needs_review": "Needs review", "no_floor_plans": "No floor plans found",
                 "standardize_failed": "Standardizing failed", "accepted": "Saved", "warned": "Saved"}


def _run_standardize(r, progress=None):
    """After a successful save, read the floor plans. Never breaks the upload."""
    if r["status"] not in ("accepted", "warned"):
        return r
    try:
        r["standard"] = standardize(r["doc_hash"], progress=progress)
    except Exception as e:                       # keep the upload, report the failure
        db.set_document_status(db.connect(), r["doc_hash"], "standardize_failed")
        r["standard"] = {"status": "standardize_failed", "notes": [f"{type(e).__name__}: {e}"]}
    return r


def _standard_message(s):
    st, sm = s["status"], s.get("summary", {})
    if st == "standardize_failed":
        return "Standardizing failed: " + "; ".join(s["notes"])
    if st == "no_floor_plans":
        return "No floor plan pages were found."
    if sm.get("floors", 0) == 0 and sm.get("scanned_pages"):
        n, total = sm["scanned_pages"], sm.get("pages", 0)
        return (f"{n} of {total} page{'s' if total != 1 else ''} {'are' if n != 1 else 'is'} scanned. "
                f"Reading scanned plans isn't built yet, so no estimate was made.")
    parts = [f"Standardized and stored: {sm.get('floor_plan_pages', 0)} floor plan page(s), "
             f"{sm.get('floors', 0)} floors, {sm.get('walls', 0)} walls, {sm.get('doors', 0)} doors, "
             f"{sm.get('windows', 0)} windows, {sm.get('rooms', 0)} rooms."]
    if st == "needs_review":
        n = len(s.get("problems", [])) + len(s.get("uncertain", []))
        parts.append(f"Needs review ({n} item{'s' if n != 1 else ''})." if n else "Needs review.")
    return " ".join(parts)


def _message(r):
    s = r["status"]
    if s in ("accepted", "warned"):
        text = f"Saved {r['page_count']} page{'s' if r['page_count'] != 1 else ''}."
        if r.get("warnings"):
            text += " Check: " + "; ".join(r["warnings"]) + "."
        if r.get("standard"):
            text += " " + _standard_message(r["standard"])
        return text
    if s == "duplicate":
        return "Already uploaded. Nothing new was saved."
    if s == "rejected":
        return f"Not saved: {r['reason']}. Moved to quarantine."
    if s == "waiting_for_password":
        if r["reason"] == "password protected":
            return "This PDF is password protected. Enter the password to continue."
        left = r.get("attempts_left")
        return "That password didn't work." + (f" {left} tr{'y' if left == 1 else 'ies'} left." if left is not None else
                                                 " Try again.")
    if s == "too_many_attempts":
        return f"Too many wrong passwords for this file: {r['reason'].split('; ', 1)[-1]}."
    return s


def _remember(key, value, limit=MAX_SESSION_UPLOADS):
    session[key] = (session.get(key, []) + [value])[-limit:]


@app.post("/api/upload")
def api_upload():
    """Saves each file to the incoming bucket and starts a background job to read it.
    Returns at once: [{job_id, upload_id, filename}]; poll /api/jobs/<job_id> for progress."""
    started = []
    project = request.form.get("project") or None
    revision = request.form.get("revision") or None
    for f in request.files.getlist("files"):
        name = secure_filename(f.filename or "upload.pdf") or "upload.pdf"
        with tempfile.TemporaryDirectory() as tmp:
            local = os.path.join(tmp, "upload.pdf")
            f.save(local)
            key = upload(local, original_filename=name)
        upload_id = key[:-len(".pdf")]
        _remember("uploads", upload_id)              # only this session may send its password

        def work(progress, key=key, name=name, upload_id=upload_id):
            r = _run_standardize(process_incoming(key, project=project, revision=revision, progress=progress),
                                 progress)
            return {"filename": name, "upload_id": upload_id, **r, "message": _message(r)}
        job_id = jobs.start(name, work)
        _remember("jobs", job_id)
        started.append({"job_id": job_id, "upload_id": upload_id, "filename": name})
    return jsonify(started)


@app.get("/api/jobs/<job_id>")
def api_job(job_id):
    """Progress of a job this browser session started."""
    if job_id not in session.get("jobs", []):
        abort(404)
    job = db.get_job(db.connect(), job_id)
    if job is None:
        abort(404)
    return jsonify({"job_id": job_id, "filename": job["filename"], "status": job["status"],
                    "stage": job["stage"], "step": job["step"], "steps": job["steps"],
                    "percent": jobs.percent(job), "result": job["result"]})


@app.get("/api/jobs")
def api_jobs():
    """Jobs this session started that are still running (to pick them up after a reload)."""
    conn = db.connect()
    out = []
    for job_id in session.get("jobs", [])[-20:]:
        job = db.get_job(conn, job_id)
        if job and job["status"] == "running":
            out.append({"job_id": job_id, "filename": job["filename"]})
    return jsonify(out)


@app.post("/api/unlock")
def api_unlock():
    """Password for a locked upload. Only accepts an upload id this session was issued;
    the id is turned into a storage key here, never taken from the request as a path.
    Reading then runs as a background job like an upload: returns {job_id}."""
    if not request.is_json:
        abort(415, "send JSON")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, "bad request")
    upload_id = body.get("upload_id")
    try:
        key = incoming_key_for(upload_id)
    except ValueError:
        abort(400, "not a valid upload id")
    if upload_id not in session.get("uploads", []):
        abort(403, "this upload wasn't made from this browser session")
    storage = get_storage()
    if not storage.exists(settings.INCOMING_BUCKET, key):
        abort(404, "that upload is no longer waiting for a password")
    password = body.get("password")
    if not isinstance(password, str):
        abort(400, "bad request")
    name = body.get("filename") if isinstance(body.get("filename"), str) else "Upload"
    project, revision = body.get("project") or None, body.get("revision") or None

    def work(progress):
        r = _run_standardize(process_incoming(key, password=password, project=project, revision=revision,
                                              progress=progress), progress)
        return {"filename": name, "upload_id": upload_id, **r, "message": _message(r)}
    job_id = jobs.start(name, work)
    _remember("jobs", job_id)
    return jsonify({"job_id": job_id, "upload_id": upload_id, "filename": name})


@app.get("/api/recent")
def api_recent():
    conn = db.connect()
    rows = conn.execute(
        "SELECT doc_hash, original_filename, project, revision, page_count, status, created_at "
        "FROM documents ORDER BY created_at DESC LIMIT 20").fetchall()
    storage = get_storage()
    out = []
    for r in rows:
        row = {**dict(r), "status_label": STATUS_LABELS.get(r["status"], r["status"]), "floors": None, "review": None}
        try:
            review = json.loads(storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{r['doc_hash']}.review.json"))
            row["floors"] = len(review.get("floor_sources", []))
            row["review"] = len(review.get("needs_review", []))
        except Exception:
            pass
        out.append(row)
    return jsonify(out)


@app.get("/view/<doc_hash>")
def view(doc_hash):
    """Results for one set: each floor as read (drawn over its sheet), what needs review,
    every page with its floor-plan choice, and the cost estimate."""
    storage = get_storage()
    conn = db.connect()
    doc = db.get_document(conn, doc_hash)
    if doc is None:
        return "Document not found", 404

    def read(key):
        try:
            return storage.get_bytes(settings.OUTPUT_BUCKET, key).decode()
        except Exception:
            return None
    review = json.loads(read(f"standard/{doc_hash}.review.json") or "{}")
    standard_raw = read(f"standard/{doc_hash}.json")
    building = json.loads(standard_raw) if standard_raw else None
    estimate_raw = read(f"estimates/{doc_hash}/estimate.json")
    est = json.loads(estimate_raw) if estimate_raw else None
    esc = html.escape

    from .cost.allowances import load_config
    types = load_config()["building_types"]

    def area(pts):
        return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2

    def money(v):
        return f"${v:,.0f}"

    # ---------------------------------------------------------------- header
    floors = building["floors"] if building else []
    by_level = {f["level"]: f for f in floors}
    real = [by_level.get(f.get("same_as"), f) for f in floors]
    tally = [("Floors", len(floors)), ("Walls", sum(len(f["walls"]) for f in real)),
             ("Doors", sum(o["type"] == "door" for f in real for o in f["openings"])),
             ("Windows", sum(o["type"] == "window" for f in real for o in f["openings"])),
             ("Rooms", sum(len(f["rooms"]) for f in real))] if building else []
    tally_html = "".join(f'<div class="{k.lower()}"><dt>{k}</dt><dd>{v:,}</dd></div>' for k, v in tally)
    review_items = review.get("needs_review", [])
    status = doc["status"]
    downloads = ""
    if building:
        downloads += f'<a class="btn" href="/download/{doc_hash}/standard">{ui.ICONS["download"]}Standard file</a>'
    if est:
        downloads += f'<a class="btn" href="/download/{doc_hash}/estimate">{ui.ICONS["download"]}Estimate</a>'
    meta_bits = [esc(x) for x in (doc["project"], doc["revision"]) if x] + [f"{doc['page_count']} pages"]
    banner = ""
    if request.args.get("error"):
        banner = f'<p class="banner bad" role="alert">{esc(request.args["error"])}</p>'
    elif request.args.get("msg"):
        banner = f'<p class="banner ok" role="status">{esc(request.args["msg"])}</p>'

    # ---------------------------------------------------------------- floors
    ARCH = {12: '1" = 1\'-0"', 16: '3/4" = 1\'-0"', 24: '1/2" = 1\'-0"', 32: '3/8" = 1\'-0"',
            48: '1/4" = 1\'-0"', 64: '3/16" = 1\'-0"', 96: '1/8" = 1\'-0"', 128: '3/32" = 1\'-0"',
            192: '1/16" = 1\'-0"'}

    def scale_text(sc):
        if not sc:
            return "", ""
        n = sc.get("n")
        label = ARCH.get(round(n)) if n and abs(n - round(n)) < 0.01 else None
        return (label or f"1:{n:g}"), {"scale label": "printed on the drawing", "dimension check":
                                       "confirmed by printed dimensions", "door swings": "corrected from door swings",
                                       "user": "entered by you", "other plans": "taken from the other floor plans"
                                       }.get(sc.get("source"), sc.get("source", ""))

    sources = {s["level"]: s for s in review.get("floor_sources", [])}
    import hashlib
    raw_bytes = standard_raw.encode() if isinstance(standard_raw, str) else (standard_raw or b"")
    version = hashlib.sha1(raw_bytes).hexdigest()[:12]                       # changes with every save
    pdf_cache = {}
    floor_html = ""
    track_rows = []
    for i, f in enumerate(floors):
        if f.get("same_as"):
            track_rows.append(f'<div class="tr" role="row"><span class="n">{i + 1}</span><span class="ttl"><span></span>'
                              f'<span><a href="#floor-{i}">{esc(f["level"])}</a><small>Same as {esc(f["same_as"])}</small></span></span>'
                              f'<span class="sc"></span><span class="num">-</span><span class="num">-</span><span class="num">-</span>'
                              f'<span class="num">-</span><span></span></div>')
            floor_html += (f'<article class="floor same" id="floor-{i}"><h3 class="level">{esc(f["level"])}</h3>'
                           f'<p>Same as {esc(f["same_as"])}, so it is built from that floor\'s drawing.</p></article>')
            continue
        doors = sum(o["type"] == "door" for o in f["openings"])
        windows = sum(o["type"] == "window" for o in f["openings"])
        tagged = sum(o["type"] == "window" and bool(o.get("type_code")) for o in f["openings"])
        sc_label, sc_why = scale_text(f.get("scale"))
        named = sorted((r for r in f["rooms"] if r["name"] != "Unnamed room"), key=lambda r: r["name"])
        unnamed = [r for r in f["rooms"] if r["name"] == "Unnamed room"]
        rrows = "".join(
            f'<tr{" class=low" if r["confidence"] < settings.REVIEW_CONFIDENCE else ""}><td>{esc(r["name"])}</td>'
            f'<td>{esc(r.get("number", ""))}</td><td class="num">{area(r["outline"]):,.1f}</td>'
            f'<td class="num">{area(r["outline"]) * 10.7639:,.0f}</td>'
            f'<td class="num">{r["confidence"]:.2f}</td></tr>' for r in named + unnamed)
        box = (sources.get(f["level"]) or {}).get("box")
        ratio = (f' style="aspect-ratio: {box[2] - box[0]:.0f} / {box[3] - box[1]:.0f}"'
                 if box and box[2] > box[0] and box[3] > box[1] else "")
        live = _live_drawing(doc_hash, i, f, sources.get(f["level"]), version, pdf_cache)
        picture = live or (f'<figure class="drawing"><a href="/overlay/{doc_hash}/{i}?v={version}" target="_blank" '
                   f'data-loading="Drawing {esc(f["level"])} over its sheet…">'
                   f'<img src="/overlay/{doc_hash}/{i}?v={version}"{ratio} onload="this.closest(\'.drawing\').classList.add(\'loaded\')" '
                   f'onerror="this.closest(\'.drawing\').classList.add(\'loaded\')" '
                   f'alt="{esc(f["level"])} as read, drawn over sheet {esc(f.get("source_sheet") or "")}"></a>'
                   f'<figcaption class="legend"><span class="k wall">Walls</span><span class="k door">Doors</span>'
                   f'<span class="k window">Windows</span><span class="k room">Named rooms</span>'
                   f'<span class="k unnamed">Unnamed rooms</span></figcaption></figure>'
                   if f["level"] in sources and sources[f["level"]].get("origin_pt") else
                   '<div class="drawing missing">No picture for this floor.</div>')
        can_edit = f["level"] in sources and sources[f["level"]].get("origin_pt")
        edit_link = ((f'<p class="corrected">Corrected by hand on {esc(f["corrected"][:10])}</p>' if f.get("corrected") else "")
                     + (f'<a class="btn edit" href="/edit/{doc_hash}/{i}">{"Keep correcting" if f.get("corrected") else "Correct this floor"}</a>'
                        if can_edit else ""))
        has_pic = f["level"] in sources and sources[f["level"]].get("origin_pt")
        track_rows.append(
            f'<div class="tr" role="row"><span class="n">{i + 1}</span><span class="ttl">'
            + (f'<img src="/overlay/{doc_hash}/{i}?v={version}" alt="" loading="lazy">' if has_pic else '<span></span>')
            + f'<span><a href="#floor-{i}">{esc(f["level"])}</a><small>{esc(f.get("source_sheet") or "")}'
            + (' · <span class="mine">Corrected</span>' if f.get("corrected") else "") + '</small></span></span>'
            f'<span class="sc">{esc(sc_label)}</span><span class="num">{len(f["walls"]):,}</span><span class="num">{doors}</span>'
            f'<span class="num">{windows}</span><span class="num">{len(f["rooms"])}</span>'
            + (f'<a class="btn go" href="/edit/{doc_hash}/{i}">Correct</a>' if can_edit else "<span></span>") + '</div>')
        floor_html += f'''
        <article class="floor" id="floor-{i}">
          {picture}
          <aside class="titleblock" aria-label="{esc(f["level"])} details">
            <h3 class="level">{esc(f["level"])}</h3>
            <dl>
              <div><dt>Sheet</dt><dd class="sheetno">{esc(f.get("source_sheet") or "")}</dd></div>
              <div><dt>Scale</dt><dd>{esc(sc_label)}<small>{esc(sc_why)}</small></dd></div>
              <div><dt>Height above ground</dt><dd>{f["elevation"]:.2f} m</dd></div>
              <div><dt>Floor to floor</dt><dd>{f["height"]:.2f} m</dd></div>
            </dl>
            <dl class="counts">
              <div><dt>Walls</dt><dd>{len(f["walls"])}</dd></div>
              <div><dt>Doors</dt><dd>{doors}</dd></div>
              <div><dt>Windows</dt><dd>{windows}{f"<small>{tagged} from tags</small>" if tagged else ""}</dd></div>
              <div><dt>Rooms</dt><dd>{len(f["rooms"])}<small>{len(named)} named</small></dd></div>
            </dl>
            {edit_link}
          </aside>
          <details class="rooms">
            <summary>Rooms on {esc(f["level"])} ({len(f["rooms"])})</summary>
            <div class="table-wrap"><table>
              <thead><tr><th>Room</th><th>Number</th><th class="num">m²</th><th class="num">ft²</th>
              <th class="num">Confidence</th></tr></thead><tbody>{rrows}</tbody></table></div>
            <p class="fine">Areas are measured to wall centrelines. Rows in red are below the review threshold.</p>
          </details>
        </article>'''
    if not floors:
        floor_html = ('<p class="empty">No floors were read from this set. Tick the floor plan pages under '
                      '<a href="#pages">Pages</a> and save to try again.</p>')

    # ---------------------------------------------------------------- review
    notes = review.get("notes", [])
    # Three kinds of review item, each with its own action: pages that may be missed floor
    # plans (tick them under Pages), geometry problems, and low-confidence elements (summed up
    # per floor from the building itself, instead of listing their ids).
    missed = []
    for i in review_items:
        m = re.match(r"page (\d+)(?: \(([^)]*)\))? might be a floor plan: it has room names \(([^)]*)\)", i)
        if m:
            missed.append((int(m.group(1)), m.group(2), m.group(3)))
    problems = [i for i in review_items if "might be a floor plan" not in i and "(confidence" not in i]
    # Low-confidence items, in plain words, each with a Show button that opens the editor on it
    from .review_items import floor_items
    low_html = ""
    for i, f in enumerate(floors):
        if f.get("same_as"):
            continue
        items = floor_items(f)             # on a corrected floor: what's still unchecked
        if not items:
            continue
        can_edit = (sources.get(f["level"]) or {}).get("origin_pt")
        shown = items[:8]
        lis = "".join(
            f'<li><span class="ri-what">{esc(it["what"])}</span>'
            f'<span class="ri-why">{esc((it["where"] + ": " if it["where"] else "") + it["why"])}</span>'
            + (f'<a class="btn ri-show" href="/edit/{doc_hash}/{i}?focus={esc(it["id"])}">Show</a>' if can_edit else "")
            + '</li>' for it in shown)
        more = (f'<p class="ri-more">{len(items) - len(shown)} more on {esc(f["level"])}. '
                f'<a href="/edit/{doc_hash}/{i}?review=1">Check them one by one in the editor</a></p>'
                if len(items) > len(shown) and can_edit else "")
        start = (f'<a class="btn primary" href="/edit/{doc_hash}/{i}?review=1">Check {esc(f["level"])} one by one</a>'
                 if can_edit else "")
        low_html += (f'<div class="ri-floor"><div class="ri-head"><h4>{esc(f["level"])} · {len(items)} to check</h4>{start}</div>'
                     f'<ol class="redlines review-items">{lis}</ol>{more}</div>')
    parts = []
    if missed:
        lis = "".join(f'<li><a href="#page-{n}">Page {n}{" · " + esc(s) if s else ""}</a>'
                      f'<span>room names {esc(w.title())}</span></li>' for n, s, w in missed)
        parts.append(f'<div class="rv"><h3>Pages that may be floor plans</h3><p class="lead">They show room names '
                     f'but weren\'t read as floor plans. If one is, tick it under Pages and save.</p>'
                     f'<ul class="redlines pages-missed">{lis}</ul></div>')
    if problems:
        parts.append('<div class="rv"><h3>Problems in the standard file</h3><ol class="redlines">'
                     + "".join(f"<li>{esc(i)}</li>" for i in problems) + "</ol></div>")
    if low_html:
        parts.append(f'<div class="rv"><h3>Worth a second look</h3><p class="lead">The reader wasn\'t sure about these. '
                     f'Show opens the drawing on one; mark it fine, fix it or delete it there.</p>{low_html}</div>')
    review_html = "".join(parts) or '<p class="clear">Nothing flagged for review.</p>'
    notes_html = (f'<details class="notes"><summary>How the set was read ({len(notes)} notes)</summary>'
                  f'<ul>{"".join(f"<li>{esc(n)}</li>" for n in notes)}</ul></details>' if notes else "")

    # ---------------------------------------------------------------- pages
    page_rows = conn.execute("SELECT page_no, width_pt, height_pt FROM pages WHERE doc_hash = ? ORDER BY page_no",
                             (doc_hash,)).fetchall()
    classes = {p["page_no"]: p for p in review.get("pages", [])}
    TYPE_LABELS = {"floor_plan": "Floor plan", "elevation": "Elevation", "section": "Section",
                   "details": "Details", "schedules": "Schedules", "title_sheet": "Title sheet",
                   "other": "Other", "other_plan": "Other plan"}

    def hint(reason, read_value):
        if not reason or (read_value and reason.startswith("from the")):
            return ""
        return f'<span class="hint">Guessed {esc(reason)}</span>'

    # partial plans stitched into a floor ("A-1.1, A-1.2 on A-0.5"): say so on their pages
    stitched = {}
    for f in floors:
        if f.get("placed_on") or " on " in (f.get("source_sheet") or ""):
            for s_ in (f.get("source_sheet") or "").split(" on ")[0].split(","):
                stitched[s_.strip()] = f["level"]
    cards = ""
    for row in page_rows:
        n = row["page_no"]
        c = classes.get(n, {})
        label = TYPE_LABELS.get(c.get("content_type"), "Not classified")
        if c.get("sheet_number") in stitched and c.get("content_type") != "floor_plan":
            label = f"Partial plan, part of {stitched[c['sheet_number']]}"
        is_plan = " plan" if c.get("content_type") == "floor_plan" else ""
        by_you = " · set by you" if c.get("method") == "review" else ""
        checked = " checked" if c.get("content_type") == "floor_plan" else ""
        sheet_no = esc(c.get("sheet_number") or f"p{n + 1}")
        cards += (f'<figure class="thumb{is_plan}" id="page-{n + 1}"><a href="/thumb/{doc_hash}/{n}" target="_blank" '
                  f'aria-label="Open page {n + 1} larger"><img src="/thumb/{doc_hash}/{n}" loading="lazy" '
                  f'width="{round(row["width_pt"] or 0)}" height="{round(row["height_pt"] or 0)}" '
                  f'alt="Page {n + 1}"></a><figcaption><span class="sheetno">{sheet_no}</span>'
                  f'<span class="type">{esc(label)}{by_you}</span><span class="pg">Page {n + 1}</span></figcaption>'
                  f'<label class="check"><input type="checkbox" name="plan_{n}"{checked}> Floor plan</label>'
                  f'<div class="plan-fields">'
                  f'<label>Level <input type="text" name="level_{n}" '
                  f'value="{esc(c.get("level") or c.get("suggested_level") or "")}" placeholder="Level 2"></label>'
                  f'{hint(c.get("level_reason"), c.get("level"))}'
                  f'<label>Scale <input type="text" name="scale_{n}" '
                  f'value="{esc(c.get("scale_text") or c.get("suggested_scale") or "")}" placeholder="1/4&quot; = 1&apos;-0&quot;"></label>'
                  f'{hint(c.get("scale_reason"), c.get("scale_text"))}'
                  f'</div></figure>')
    n_plans = sum(1 for c in classes.values() if c.get("content_type") == "floor_plan")
    rows = "".join(
        f"<tr><td class=num>{p['page_no'] + 1}</td><td>{esc(p['sheet_number'] or '')}</td><td class=wrap>{esc(p['title'] or '')}</td>"
        f"<td>{esc(TYPE_LABELS.get(p['content_type'], p['content_type']))}</td><td>{esc(p['kind'])}</td>"
        f"<td>{esc(p['level'] or '')}</td><td>{esc(p['scale_text'] or '')}</td><td class=num>{p['confidence']}</td></tr>"
        for p in review.get("pages", []))
    pages_html = (f'<form method="post" action="/review/{doc_hash}">{csrf_input()}<div class="thumbs">{cards}</div>'
                  f'<div class="savebar"><p>Tick every floor plan, untick anything that isn\'t one, then save. '
                  f'Level and scale fill in when they can be worked out.</p>'
                  f'<button class="primary" type="submit" data-busy="Saving…">Save and re-read floor plans</button></div></form>'
                  f'<details class="pagetable"><summary>All pages as a table</summary><div class="table-wrap">'
                  f'<table><thead><tr><th class=num>Page</th><th>Sheet</th><th>Title</th><th>Type</th><th>Kind</th>'
                  f'<th>Level</th><th>Scale</th><th class=num>Confidence</th></tr></thead><tbody>{rows}</tbody>'
                  f'</table></div></details>' if cards else '<p class="empty">No pages.</p>')

    # ---------------------------------------------------------------- cost estimate
    def select(name, current, options):
        return (f'<select name="{name}">' + "".join(
            f'<option value="{k}"{" selected" if k == current else ""}>{esc(v)}</option>' for k, v in options)
            + "</select>")
    form = (f'<form method="post" action="/estimate/{doc_hash}" class="estimate-form">{csrf_input()}'
            f'<label>Location<input type="text" name="location" value="{esc(review.get("location") or "")}" '
            f'placeholder="City, ST or address"></label>'
            f'<label>Building type{select("building_type", review.get("building_type") or "general", [(k, v["label"]) for k, v in types.items()])}</label>'
            f'<label>Project{select("project_type", review.get("project_type") or "new", [("new", "New construction"), ("renovation", "Renovation")])}</label>'
            f'<button class="primary" type="submit" data-busy="Pricing the set…">{"Run the estimate again" if est else "Run cost estimate"}</button></form>')
    if est:
        warns = ""
        if est.get("material_cost_data") == "synthetic":
            warns += '<p class="warn">Material prices are synthetic test values, not real prices.</p>'
        if est.get("labor_total", 0) == 0 and any(i.get("labor_hours") for i in est["line_items"]):
            warns += f'<p class="warn">Labor isn\'t priced: {esc(est.get("labor_note") or "no project location was found or given")}.</p>'
        om = est.get("order_of_magnitude")
        areas = est.get("areas") or {}
        head = ""
        if om:
            lo, hi = om["typical_total_per_sf"]
            head = (f'<div class="totals"><div class="big"><span>Order-of-magnitude total</span>'
                    f'<strong>{money(om["total"])}</strong><small>${om["total_per_sf"]:,.0f}/sf for '
                    f'{areas.get("gross_sf", 0):,} sf. Typical for {esc(om["building_type_label"])}, '
                    f'{esc(om["project_type"])}: ${lo}–{hi}/sf</small></div>'
                    f'<div><span>Measured from the drawings</span><strong>{money(est["grand_total"])}</strong>'
                    f'<small>walls, doors, windows and room finishes</small></div></div>')
        cats = "".join(f'<tr><td>{esc(c["category"])}</td><td class="num">{money(c["subtotal"])}</td></tr>'
                       for c in est["category_subtotals"])
        op = est.get("overhead_and_profit") or {"rate": 0, "amount": 0}
        measured = (f'<h3>Measured takeoff</h3><div class="table-wrap"><table class="money"><tbody>{cats}'
                    f'<tr class="sub"><td>Material</td><td class="num">{money(est.get("material_total", 0))}</td></tr>'
                    f'<tr class="sub"><td>Labor{" (" + esc(est["labor_area"]) + " wages)" if est.get("labor_area") else ""}</td>'
                    f'<td class="num">{money(est.get("labor_total", 0))}</td></tr>'
                    f'<tr class="sub"><td>Overhead and profit ({op["rate"]:.0%})</td><td class="num">{money(op["amount"])}</td></tr>'
                    f'<tr class="total"><td>Measured takeoff</td><td class="num">{money(est["grand_total"])}</td></tr>'
                    f'</tbody></table></div>')
        allowances = ""
        if om:
            arows = "".join(f'<tr><td>{esc(i["description"])}</td><td class="num">${i["rate_per_sf"]:,.2f}</td>'
                            f'<td class="num">{money(i["amount"])}</td></tr>' for i in om["items"])
            allowances = (f'<h3>Allowances for what plans don\'t show</h3><div class="table-wrap"><table class="money">'
                          f'<thead><tr><th>System</th><th class="num">$/sf</th><th class="num">Amount</th></tr></thead>'
                          f'<tbody>{arows}<tr class="sub"><td>General conditions ({om["general_conditions"]["rate"]:.0%})</td><td></td>'
                          f'<td class="num">{money(om["general_conditions"]["amount"])}</td></tr>'
                          f'<tr class="sub"><td>Design contingency ({om["contingency"]["rate"]:.0%})</td><td></td>'
                          f'<td class="num">{money(om["contingency"]["amount"])}</td></tr>'
                          f'<tr class="total"><td>Order-of-magnitude total</td><td></td><td class="num">{money(om["total"])}</td></tr>'
                          f'</tbody></table></div><p class="fine">Allowances are rough rule-of-thumb rates per square foot '
                          f'(config/allowances.json), not sourced prices.</p>')
        lrows = "".join(
            f'<tr><td>{esc(i["category"])}</td><td>{esc(i["material"])}{"" if i.get("confirmed") else " <span class=unconf title=Unconfirmed>*</span>"}</td>'
            f'<td class="num">{i["quantity"]:,g}</td><td>{esc(i["unit"])}</td><td class="num">{money(i["material_total"])}</td>'
            f'<td class="num">{i.get("labor_hours", 0):,g}</td><td class="num">{money(i.get("labor_total", 0))}</td>'
            f'<td class="num">{money(i["total_price"])}</td></tr>' for i in est["line_items"])
        lines = (f'<details><summary>Every material ({len(est["line_items"])} lines)</summary><div class="table-wrap">'
                 f'<table class="money"><thead><tr><th>Category</th><th>Material</th><th class="num">Qty</th><th>Unit</th>'
                 f'<th class="num">Material</th><th class="num">Labor h</th><th class="num">Labor</th><th class="num">Total</th>'
                 f'</tr></thead><tbody>{lrows}</tbody></table></div><p class="fine">* cost or labor hours not confirmed yet '
                 f'in config/costs.csv.</p></details>')
        assumptions = (f'<details><summary>Assumptions ({len(est["assumptions"])})</summary><ul>'
                       + "".join(f"<li>{esc(a)}</li>" for a in est["assumptions"]) + "</ul></details>")
        cost_html = f'{warns}{head}<div class="cost-grid"><div>{measured}</div><div>{allowances}</div></div>{lines}{assumptions}{form}'
    elif building:
        cost_html = (f'<p class="empty">Not run yet. Labor uses BLS wages for the location below; material prices '
                     f'are synthetic until config/costs.csv is filled in.</p>{form}')
    else:
        cost_html = '<p class="empty">An estimate needs at least one floor read from the set.</p>'

    nav = (f'<nav class="sections" aria-label="Sections"><a href="#floors">Floors</a>'
           f'<a href="#review">Review{f" <span class=count>{len(review_items)}</span>" if review_items else ""}</a>'
           f'<a href="#pages">Pages <span class="count quiet">{len(page_rows)}</span></a>'
           f'<a href="#cost">Cost estimate</a></nav>')
    tracks = ""
    if track_rows:
        tracks = ('<div class="tracks" role="table" aria-label="Floors"><div class="tr head" role="row"><span class="n">#</span>'
                  '<span>Floor</span><span class="sc">Scale</span><span class="num">Walls</span><span class="num">Doors</span>'
                  '<span class="num">Windows</span><span class="num">Rooms</span><span></span></div>'
                  + "".join(track_rows) + '</div>')
    first_edit = next((i for i, f in enumerate(floors) if not f.get("same_as")
                       and (sources.get(f["level"]) or {}).get("origin_pt")), None)
    edit_btn = (f'<a class="btn primary" href="/edit/{doc_hash}/{first_edit}">{ui.ICONS["pencil"]}'
                f'Correct {esc(floors[first_edit]["level"])}</a>' if first_edit is not None else "")
    meta = [f"<b>{esc(doc['project'])}</b>" if doc["project"] else "", esc(doc["revision"] or ""),
            f"{doc['page_count']} pages", f"{len(floors)} floor{'s' if len(floors) != 1 else ''} read" if floors else "",
            f'<span class="status s-{esc(status)}">{esc(STATUS_LABELS.get(status, status))}</span>']
    body = f"""
    <header class="sethead">
      <img class="cover" src="/cover/{doc_hash}" alt="">
      <div class="info">
        <h1>{esc(doc['original_filename'])}</h1>
        <p class="meta">{"".join(f"<span>{b}</span>" for b in meta if b)}</p>
        <div class="actions">{edit_btn}{downloads}<button type="button" class="btn danger" id="delete-set">{ui.ICONS["trash"]}Delete</button></div>
      </div>
    </header>
    {f'<dl class="tally">{tally_html}</dl>' if tally_html else ''}
    {banner}
    {nav}
    <section class="part" id="floors"><h2>Floors</h2>{tracks}{floor_html}</section>
    <section class="part" id="review"><h2>Review</h2>{review_html}{notes_html}</section>
    <section class="part" id="pages"><h2>Pages</h2><p class="lead">{n_plans} of {len(page_rows)} pages {"is" if n_plans == 1 else "are"} read as {"a floor plan" if n_plans == 1 else "floor plans"},
      outlined in yellow. Click a page to open it larger.</p>{pages_html}</section>
    <section class="part" id="cost"><h2>Cost estimate</h2>{cost_html}</section>"""
    from . import admin
    first = not admin.has_password(db.connect())
    body += f"""
    <dialog class="confirm" id="delete-dialog" aria-labelledby="del-h">
      <form method="dialog" id="delete-form">
        <h2 id="del-h">Delete {esc(doc['original_filename'])}?</h2>
        <p>This removes the set, its floors, corrections and cost estimate from the app. It can't be undone.</p>
        {'<p class="fine">No delete password has been set yet. Choose one now; it will be asked for every time a set is deleted.</p>' if first else ''}
        <label>{'Choose a delete password' if first else 'Delete password'}
          <input type="password" id="del-pw" autocomplete="{'new-password' if first else 'current-password'}" required minlength="{8 if first else 1}"></label>
        {'<label>Type it again<input type="password" id="del-pw2" autocomplete="new-password" required></label>' if first else ''}
        <p class="err" id="del-err" role="alert"></p>
        <div class="buttons"><button type="button" id="del-cancel">Keep it</button>
          <button type="submit" class="danger solid" id="del-go">Delete set</button></div>
      </form>
    </dialog>
    <script>
    (() => {{
      const dlg = document.getElementById("delete-dialog"), err = document.getElementById("del-err"), go = document.getElementById("del-go");
      const CSRF = document.querySelector('meta[name="csrf-token"]').content;
      document.getElementById("delete-set").onclick = () => {{ err.textContent = ""; dlg.showModal(); document.getElementById("del-pw").focus(); }};
      document.getElementById("del-cancel").onclick = () => dlg.close();
      document.getElementById("delete-form").addEventListener("submit", async ev => {{
        ev.preventDefault(); ev.stopPropagation();
        go.disabled = true; go.innerHTML = '<span class="spin" aria-hidden="true"></span>Deleting…'; err.textContent = "";
        const pw2 = document.getElementById("del-pw2");
        try {{
          const r = await fetch("/api/delete/{doc_hash}", {{method: "POST", headers: {{"Content-Type": "application/json", "X-CSRF-Token": CSRF}},
            body: JSON.stringify({{password: document.getElementById("del-pw").value, confirm: pw2 ? pw2.value : undefined}})}});
          const j = await r.json().catch(() => ({{}}));
          if (!r.ok) throw new Error(j.error || `Deleting failed (${{r.status}}).`);
          location.href = "/?msg=" + encodeURIComponent(j.message);
        }} catch (e) {{
          err.textContent = e.message; go.disabled = false; go.textContent = "Delete set";
          document.getElementById("del-pw").select();
        }}
      }}, true);
    }})();
    </script>"""
    from .live_drawing import LIVE_CSS, LIVE_JS
    return render_page(ui.page(doc["original_filename"], LIVE_CSS + body + LIVE_JS, active=doc_hash))


@app.get("/overlay/<doc_hash>/<int:index>")
def overlay(doc_hash, index):
    """A floor as read: its walls, doors, windows and rooms drawn over its sheet. Cached per
    version of the standard file, so a re-standardized floor gets a fresh picture."""
    import hashlib
    import io
    from .ingest import INCOMING_KEY_RE  # noqa: F401  (keeps imports grouped)
    from .ingest import open_raw
    from .overlay import render_floor
    if not re.fullmatch(r"[0-9a-f]{64}", doc_hash):
        abort(404)
    storage = get_storage()
    try:
        raw = storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.json")
        review = json.loads(storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.review.json"))
    except Exception:
        abort(404)
    version = hashlib.sha1(raw).hexdigest()[:12]
    key = f"overlays/{doc_hash}/{version}-{index}.png"
    try:
        data = storage.get_bytes(settings.OUTPUT_BUCKET, key)
    except Exception:
        building = json.loads(raw)
        if not 0 <= index < len(building["floors"]):
            abort(404)
        floor = building["floors"][index]
        src = next((s for s in review.get("floor_sources", []) if s["level"] == floor["level"]), None)
        if not src or not src.get("origin_pt"):
            abort(404)
        buf = io.BytesIO()
        render_floor(open_raw(doc_hash, storage), src, floor, dpi=60).save(buf, "PNG", optimize=True)
        data = buf.getvalue()
        storage.put_bytes(settings.OUTPUT_BUCKET, key, data)
    return app.response_class(data, mimetype="image/png", headers={"Cache-Control": "max-age=3600"})


def _live_drawing(doc_hash, i, floor, src, version, pdf_cache):
    """A floor drawn live in the browser over its sheet picture, or None (no sheet to draw on)."""
    from .ingest import open_raw
    from .live_drawing import payload
    from .overlay import sheet_crop
    if not src or not src.get("origin_pt") or floor.get("same_as"):
        return None
    try:
        if "pdf" not in pdf_cache:
            pdf_cache["pdf"] = open_raw(doc_hash, get_storage())
        _, tf = sheet_crop(pdf_cache["pdf"], src, floor, dpi=EDIT_DPI, render=False)
    except Exception:
        return None
    data = json.dumps(payload(floor, tf, settings.REVIEW_CONFIDENCE)).replace("</", "<\\/")
    esc = html.escape
    chips = "".join(f'<button type="button" class="chip" data-k="{k}" aria-pressed="true">{label}</button>'
                    for k, label in (("walls", "Walls"), ("doors", "Doors"), ("windows", "Windows"),
                                     ("rooms", "Rooms"), ("check", "To check")))
    zoom = ('<button type="button" class="zb zout" title="Zoom out" aria-label="Zoom out"><svg viewBox="0 0 24 24" fill="none" '
            'stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M5 12h14"/></svg></button>'
            '<button type="button" class="zb zin" title="Zoom in (or Ctrl + scroll)" aria-label="Zoom in"><svg viewBox="0 0 24 24" '
            'fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></button>'
            '<button type="button" class="zb zfit" title="Whole floor" aria-label="Whole floor"><svg viewBox="0 0 24 24" fill="none" '
            'stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/></svg></button>')
    return (f'<figure class="drawing live" data-edit="/edit/{doc_hash}/{i}">'
            f'<div class="ld-bar">{chips}<span class="grow"></span><span class="hint">Hover to see, click to correct</span>{zoom}</div>'
            f'<div class="ld-stage"><svg viewBox="0 0 {tf["width"]} {tf["height"]}" role="img" '
            f'aria-label="{esc(floor["level"])} as read, drawn over sheet {esc(floor.get("source_sheet") or "")}">'
            f'<image href="/sheet/{doc_hash}/{i}?v={version}" x="0" y="0" width="{tf["width"]}" height="{tf["height"]}"/></svg>'
            f'<div class="ld-tip" hidden></div></div>'
            f'<script type="application/json">{data}</script></figure>')


def _floor_context(doc_hash, index):
    """(storage, raw standard file, building, review, floor, its source) or abort 404."""
    if not re.fullmatch(r"[0-9a-f]{64}", doc_hash):
        abort(404)
    storage = get_storage()
    try:
        raw = storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.json")
        review = json.loads(storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.review.json"))
    except Exception:
        abort(404)
    building = json.loads(raw)
    if not 0 <= index < len(building["floors"]):
        abort(404)
    floor = building["floors"][index]
    src = next((s for s in review.get("floor_sources", []) if s["level"] == floor["level"]), None)
    return storage, raw, building, review, floor, src


EDIT_DPI = 100


@app.get("/sheet/<doc_hash>/<int:index>")
def sheet(doc_hash, index):
    """The part of the sheet a floor sits on, with nothing drawn over it (the edit page's background)."""
    import hashlib
    import io
    from .ingest import open_raw
    from .overlay import sheet_crop
    storage, raw, building, review, floor, src = _floor_context(doc_hash, index)
    if not src or not src.get("origin_pt"):
        abort(404)
    key = f"overlays/{doc_hash}/sheet-{hashlib.sha1(raw).hexdigest()[:12]}-{index}.png"
    try:
        data = storage.get_bytes(settings.OUTPUT_BUCKET, key)
    except Exception:
        buf = io.BytesIO()
        sheet_crop(open_raw(doc_hash, storage), src, floor, dpi=EDIT_DPI)[0].save(buf, "PNG", optimize=True)
        data = buf.getvalue()
        storage.put_bytes(settings.OUTPUT_BUCKET, key, data)
    return app.response_class(data, mimetype="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/edit/<doc_hash>/<int:index>")
def edit_floor(doc_hash, index):
    """Correct a floor by hand: add, move and delete walls, doors, windows and rooms."""
    from .editor_page import EDITOR_BODY, EDITOR_CSS, EDITOR_JS
    from .ingest import open_raw
    from .overlay import sheet_crop
    storage, raw, building, review, floor, src = _floor_context(doc_hash, index)
    doc = db.get_document(db.connect(), doc_hash)
    esc = html.escape
    if floor.get("same_as"):
        return redirect(f"/view/{doc_hash}?" + urlencode({"error": f"{floor['level']} is the same as {floor['same_as']}; correct that floor instead."}))
    if not src or not src.get("origin_pt"):
        return redirect(f"/view/{doc_hash}?" + urlencode({"error": f"{floor['level']} has no sheet to draw on, so it can't be corrected here."}))
    _, tf = sheet_crop(open_raw(doc_hash, storage), src, floor, dpi=EDIT_DPI, render=False)
    from .review_items import floor_items
    focus = request.args.get("focus") or ""
    data = {"doc": doc_hash, "floor": {k: floor[k] for k in ("walls", "openings", "rooms")}, "transform": tf,
            "saveUrl": f"/api/edit/{doc_hash}/{index}", "discardUrl": f"/api/edit/{doc_hash}/{index}/discard",
            "review": floor_items(floor), "threshold": settings.REVIEW_CONFIDENCE,
            "focus": focus if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", focus) else "",
            "reviewMode": request.args.get("review") == "1"}
    payload = json.dumps(data).replace("</", "<\\/")
    discard = ('<button type="button" id="discard" class="danger">Discard my corrections</button>'
               if floor.get("corrected") else "")
    body = (EDITOR_BODY.replace("__DOC__", doc_hash).replace("__INDEX__", str(index))
            .replace("__LEVEL__", esc(floor["level"])).replace("__SHEET__", esc(floor.get("source_sheet") or ""))
            .replace("__W__", str(tf["width"])).replace("__H__", str(tf["height"]))
            .replace("__DISCARD__", discard).replace("__DATA__", payload)
            .replace("__V__", hashlib.sha1(raw).hexdigest()[:12]))
    head = ui.head(f"Correct {floor['level']} · {doc['original_filename'] if doc else ''}", EDITOR_CSS) + "<body>\n"
    return render_page(head + '<main class="editor-page">' + body + "</main>" + EDITOR_JS + "</body></html>")


@app.post("/api/edit/<doc_hash>/<int:index>")
def api_edit(doc_hash, index):
    """Save a corrected floor: checked, stored as your correction, and written into the standard file."""
    from . import corrections
    from .editor import EditError, clean_floor
    from .standardize import _remove_estimate, check
    storage, raw, building, review, floor, src = _floor_context(doc_hash, index)
    if floor.get("same_as"):
        return jsonify(error="This floor is the same as another; correct that one."), 400
    sent = (request.get_json(silent=True) or {}).get("floor")
    k, ox, oy = (src or {}).get("m_per_pt") or 1.0, *((src or {}).get("origin_pt") or (0.0, 0.0))

    def to_pt(m):
        return (m[0] / k + ox, oy - m[1] / k)
    try:
        new = clean_floor(sent, floor, (src or {}).get("page_no", 0), to_pt)
    except EditError as e:
        return jsonify(error=f"Not saved: {e}."), 400
    rec = corrections.load(storage, doc_hash, floor["level"])
    as_read = rec["as_read"] if rec else {key: v for key, v in floor.items() if key != "corrected"}
    rec = corrections.save(storage, doc_hash, {key: v for key, v in new.items() if key != "corrected"}, as_read)
    new["corrected"] = rec["saved_at"]
    building["floors"][index] = new
    problems = [p for p in check(building) if p.startswith("format:")]
    if problems:
        corrections.discard(storage, doc_hash, floor["level"]) if not floor.get("corrected") else None
        return jsonify(error="Not saved: " + "; ".join(problems)), 400
    storage.put_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.json", json.dumps(building, indent=2).encode())
    had_estimate = storage.exists(settings.OUTPUT_BUCKET, f"estimates/{doc_hash}/estimate.json")
    _remove_estimate(storage, doc_hash)
    score = corrections.compare(as_read, new)
    return jsonify(floor={key: new[key] for key in ("walls", "openings", "rooms")},
                   message=f"Saved. The reading matched {round(score['overall'] * 100)}% of your corrected floor."
                           + (" Run the cost estimate again to price the corrected floor." if had_estimate else ""))


@app.post("/api/edit/<doc_hash>/<int:index>/discard")
def api_edit_discard(doc_hash, index):
    """Throw away your corrections: the floor goes back to how it was read."""
    from . import corrections
    from .standardize import _remove_estimate
    storage, raw, building, review, floor, src = _floor_context(doc_hash, index)
    rec = corrections.load(storage, doc_hash, floor["level"])
    if not rec:
        return jsonify(error="This floor has no corrections."), 400
    kept = {key: floor[key] for key in ("elevation", "height") if key in floor}
    building["floors"][index] = dict(rec["as_read"], **kept)
    building["floors"][index].pop("corrected", None)
    corrections.discard(storage, doc_hash, floor["level"])
    storage.put_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.json", json.dumps(building, indent=2).encode())
    _remove_estimate(storage, doc_hash)
    return jsonify(message=f"Your corrections to {floor['level']} were discarded; it's back to how it was read.")


@app.post("/api/delete/<doc_hash>")
def api_delete(doc_hash):
    """Delete a set. Needs the delete password (or, the first time, chooses it)."""
    from . import admin
    if not re.fullmatch(r"[0-9a-f]{64}", doc_hash):
        abort(404)
    conn = db.connect()
    doc = db.get_document(conn, doc_hash)
    if not doc:
        return jsonify(error="That set is already gone."), 404
    body = request.get_json(silent=True) or {}
    password = body.get("password") or ""
    if not isinstance(password, str) or len(password) > 200:
        return jsonify(error="That isn't a password."), 400
    if not admin.has_password(conn):
        if password != (body.get("confirm") or ""):
            return jsonify(error="The two passwords don't match.", first=True), 400
        try:
            admin.set_password(conn, password)
        except ValueError as e:
            return jsonify(error=f"Not deleted: {e}.", first=True), 400
    else:
        try:
            if not admin.check_password(conn, password):
                return jsonify(error="Wrong password. Nothing was deleted."), 403
        except PermissionError as e:
            return jsonify(error=f"{str(e).capitalize()}. Nothing was deleted."), 429
    admin.delete_set(conn, get_storage(), doc_hash)
    return jsonify(message=f"Deleted {doc['original_filename']}.")


@app.get("/cover/<doc_hash>")
def cover(doc_hash):
    """A set's cover: the thumbnail of its first floor plan (or its first page)."""
    if not re.fullmatch(r"[0-9a-f]{64}", doc_hash):
        abort(404)
    storage = get_storage()
    page_no = 0
    try:
        review = json.loads(storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.review.json"))
        plans = [s["page_no"] for s in review.get("floor_sources", [])] or \
                [p["page_no"] for p in review.get("pages", []) if p.get("content_type") == "floor_plan"]
        page_no = plans[0] if plans else 0
    except Exception:
        pass
    try:
        data = storage.get_bytes(settings.PAGES_BUCKET, f"pages/{doc_hash}/{page_no:04d}/thumb.png")
    except Exception:
        abort(404)
    return app.response_class(data, mimetype="image/png", headers={"Cache-Control": "max-age=600"})


@app.get("/thumb/<doc_hash>/<int:page_no>")
def thumb(doc_hash, page_no):
    try:
        data = get_storage().get_bytes(settings.PAGES_BUCKET, f"pages/{doc_hash}/{page_no:04d}/thumb.png")
    except Exception:
        return "Not found", 404
    return app.response_class(data, mimetype="image/png",
                              headers={"Cache-Control": "max-age=3600"})


@app.post("/review/<doc_hash>")
def save_review(doc_hash):
    """Save which pages are floor plans (with level and scale), then re-standardize."""
    conn = db.connect()
    if db.get_document(conn, doc_hash) is None:
        return "Document not found", 404
    current = {r["page_no"]: dict(r) for r in conn.execute(
        "SELECT page_no, content_type FROM page_classes WHERE doc_hash = ?", (doc_hash,))}
    try:
        review = json.loads(get_storage().get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.review.json"))
        suggest = {p["page_no"]: p for p in review.get("pages", [])}
    except Exception:
        suggest = {}
    pages = [r["page_no"] for r in conn.execute(
        "SELECT page_no FROM pages WHERE doc_hash = ? ORDER BY page_no", (doc_hash,))]

    choices, errors = [], []
    for n in pages:
        if request.form.get(f"plan_{n}"):
            level = (request.form.get(f"level_{n}") or "").strip()
            scale = (request.form.get(f"scale_{n}") or "").strip()
            s = suggest.get(n, {})
            if not level and not s.get("suggested_level"):
                errors.append(f"page {n + 1}: its level couldn't be worked out, so enter it (for example Level 2 or Basement)")
            if scale:
                if not parse_scale(scale)[0]:
                    errors.append(f"page {n + 1}: '{scale}' isn't a scale it can measure with; "
                                  f"use something like 1/4\" = 1'-0\" or 1:100")
            elif not s.get("suggested_scale"):
                errors.append(f"page {n + 1}: its scale couldn't be worked out, so enter it "
                              f"(for example 1/4\" = 1'-0\" or 1:100)")
            choices.append((n, "floor_plan", level, scale))
        else:
            auto = (current.get(n) or {}).get("content_type") or "other"
            choices.append((n, "other" if auto == "floor_plan" else auto, None, None))
    if errors:
        return redirect(f"/view/{doc_hash}?" + urlencode({"error": "Not saved. " + "; ".join(errors) + "."}))

    for n, ctype, level, scale in choices:
        # A page left as it was read isn't overridden: saving without changes must not change
        # how the set is read (an override reads a drawing's whole sheet at the scale given)
        s = suggest.get(n, {})
        as_read = (s.get("content_type") or (current.get(n) or {}).get("content_type") or "other")
        if ctype == "floor_plan" and as_read == "floor_plan" and s.get("method") != "review" \
                and (level or "") == (s.get("level") or "") and (scale or "") == (s.get("scale_text") or ""):
            continue
        if ctype != "floor_plan" and as_read != "floor_plan" and s.get("method") != "review":
            continue
        db.save_override(conn, doc_hash, n, ctype, level, scale)
    plans = sum(1 for c in choices if c[1] == "floor_plan")
    doc = db.get_document(conn, doc_hash)

    # Reading again takes from seconds to a couple of minutes: it runs in the background and
    # the bar along the bottom shows it, reopening this page when it's done
    def work(progress):
        result = standardize(doc_hash, progress=progress)
        return {"doc_hash": doc_hash, "status": "accepted", "reload": True,
                "message": f"Saved. Read again with {plans} floor plan page{'s' if plans != 1 else ''}: "
                           + _standard_message(result)}
    job_id = jobs.start(doc["original_filename"], work)
    _remember("jobs", job_id)
    return redirect(f"/view/{doc_hash}?" + urlencode({"msg": "Saved. Reading the set again; progress shows in the "
                                                             "corner and this page refreshes when it's done."}))


@app.post("/estimate/<doc_hash>")
def run_estimate(doc_hash):
    location = (request.form.get("location") or "").strip() or None
    try:
        estimate_document(doc_hash, location=location,
                          building_type=request.form.get("building_type") or None,
                          project_type=request.form.get("project_type") or None)
    except Exception as e:
        return redirect(f"/view/{doc_hash}?" + urlencode({"error": f"Estimate failed: {e}"}))
    return redirect(f"/view/{doc_hash}?" + urlencode({"msg": "Cost estimate updated."}))


@app.get("/download/<doc_hash>/<what>")
def download(doc_hash, what):
    key = {"standard": f"standard/{doc_hash}.json", "estimate": f"estimates/{doc_hash}/estimate.json"}.get(what)
    if not key:
        return "Not found", 404
    data = get_storage().get_bytes(settings.OUTPUT_BUCKET, key)
    return app.response_class(data, mimetype="application/json",
                              headers={"Content-Disposition": f"attachment; filename={what}_{doc_hash[:12]}.json"})


@app.get("/")
def index():
    return render_page(ui.page("Plan reader", HOME_MAIN.replace("__UPLOAD_ICON__", ui.ICONS["upload"]),
                               home=True, scripts=HOME_JS))


HOME_MAIN = """
<p class="banner" id="home-msg" hidden></p>
<header class="pagehead">
  <h1>Drawing Sets</h1>
  <p>Upload a plan set and its floor plans are found and read into a standard building file you can check,
     correct and price.</p>
</header>
<section class="upload" id="sheet" aria-label="Upload drawing sets">
  <div class="field" id="upload">
    __UPLOAD_ICON__
    <p class="prompt">Drop PDFs here, or choose them</p>
    <p class="sub">Any size, one set per file. Password-protected PDFs ask for their password.</p>
    <div class="buttons">
      <label class="choose">Choose PDFs<input type="file" id="files" accept="application/pdf,.pdf" multiple></label>
      <button class="primary" id="go" disabled>Upload and read</button>
    </div>
  </div>
  <div class="fields">
    <label>Project (optional)<input type="text" id="project" placeholder="Sample House"></label>
    <label>Revision (optional)<input type="text" id="revision" placeholder="Rev 1"></label>
    <div class="chosen" aria-live="polite"><b id="count">No files chosen</b><div id="names"></div></div>
  </div>
</section>
<ul class="results" id="results" aria-live="polite"></ul>
<section class="sets" aria-labelledby="sets-h">
  <h2 id="sets-h">Your sets</h2>
  <div class="setgrid" id="setgrid"><p class="empty">Nothing read yet. Your sets will appear here.</p></div>
</section>
"""

HOME_JS = r"""<script>
const $ = id => document.getElementById(id);
const filesInput = $("files"), go = $("go"), sheet = $("sheet");
let chosen = [];

function setFiles(list) {
  chosen = [...list].filter(f => f.name.toLowerCase().endsWith(".pdf") || f.type === "application/pdf");
  $("count").textContent = chosen.length ? `${chosen.length} PDF${chosen.length > 1 ? "s" : ""}` : "No files chosen";
  $("names").textContent = chosen.map(f => f.name).join(", ");
  go.disabled = chosen.length === 0;
}
filesInput.addEventListener("change", () => setFiles(filesInput.files));
["dragenter", "dragover"].forEach(e => sheet.addEventListener(e, ev => { ev.preventDefault(); sheet.classList.add("drag"); }));
["dragleave", "drop"].forEach(e => sheet.addEventListener(e, ev => { ev.preventDefault(); sheet.classList.remove("drag"); }));
sheet.addEventListener("drop", ev => setFiles(ev.dataTransfer.files));

const CSRF = document.querySelector('meta[name="csrf-token"]').content;

function showResult(r, li) {
  li = li || document.createElement("li");
  const good = ["accepted", "warned", "duplicate"].includes(r.status);
  li.className = good ? "ok" : (r.status === "waiting_for_password" ? "" : "bad");
  li.innerHTML = "";
  const name = document.createElement("strong"); name.textContent = r.filename;
  const msg = document.createElement("div"); msg.className = "msg"; msg.textContent = r.message;
  li.append(name, msg);
  if (r.doc_hash && r.status !== "rejected") {
    const a = document.createElement("a"); a.href = `/view/${r.doc_hash}`; a.textContent = "Open results";
    li.append(a);
  }
  if (r.standard && r.standard.status !== "standardized") li.className = "";
  if (r.status === "waiting_for_password") {
    const row = document.createElement("div"); row.className = "unlock";
    const pw = document.createElement("input"); pw.type = "password"; pw.placeholder = "Password";
    pw.setAttribute("aria-label", `Password for ${r.filename}`);
    const btn = document.createElement("button"); btn.textContent = "Unlock";
    const unlock = async () => {
      btn.disabled = true; btn.textContent = "Unlocking…";
      const res = await fetch("/api/unlock", { method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF },
        body: JSON.stringify({ upload_id: r.upload_id, filename: r.filename, password: pw.value,
                               project: $("project").value, revision: $("revision").value }) });
      if (!res.ok) {
        showResult({ ...r, status: "rejected", message: `Unlock refused (${res.status}). Upload the file again.` }, li);
        return;
      }
      const job = await res.json();
      follow(job.job_id, r.filename, li);
    };
    btn.addEventListener("click", unlock);
    pw.addEventListener("keydown", e => { if (e.key === "Enter") unlock(); });
    row.append(pw, btn); li.append(row);
  }
  return li;
}

// A file being read: its name, what it's doing now, and a progress bar
function jobItem(filename, li) {
  li = li || document.createElement("li");
  li.className = "running"; li.innerHTML = "";
  const name = document.createElement("strong"); name.textContent = filename;
  const stage = document.createElement("div"); stage.className = "msg stage"; stage.textContent = "Waiting to start";
  const bar = document.createElement("div"); bar.className = "bar";
  bar.setAttribute("role", "progressbar"); bar.setAttribute("aria-valuemin", "0"); bar.setAttribute("aria-valuemax", "100");
  bar.setAttribute("aria-label", `Reading ${filename}`);
  const fill = document.createElement("span"); bar.append(fill);
  li.append(name, stage, bar);
  return li;
}

async function follow(jobId, filename, li) {
  li = jobItem(filename, li);
  if (!li.isConnected) $("results").prepend(li);
  const stage = li.querySelector(".stage"), bar = li.querySelector(".bar"), fill = bar.querySelector("span");
  for (;;) {
    let job;
    try { job = await (await fetch(`/api/jobs/${jobId}`)).json(); }
    catch (e) { await new Promise(r => setTimeout(r, 2000)); continue; }
    const steps = job.steps ? ` (${job.step} of ${job.steps})` : "";
    stage.textContent = job.status === "running" ? `${job.stage}${steps}` : job.stage;
    fill.style.width = `${job.percent}%`; bar.setAttribute("aria-valuenow", job.percent);
    if (job.status === "done") { showResult(job.result, li); refreshLibrary(); return; }
    if (job.status === "failed") {
      showResult({ filename, status: "rejected", message: (job.result && job.result.message) || "Reading failed." }, li);
      refreshLibrary(); return;
    }
    await new Promise(r => setTimeout(r, 700));
  }
}

// Upload with progress: big sets take a while to send, so show how much has gone
function send(form, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", "/api/upload"); x.setRequestHeader("X-CSRF-Token", CSRF); x.responseType = "json";
    x.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded, e.total);
    x.onload = () => x.status === 200 ? resolve(x.response) : reject(new Error(`Upload failed (${x.status}). Reload the page and try again.`));
    x.onerror = () => reject(new Error("Upload failed: the connection dropped. Try again."));
    x.send(form);
  });
}
const mb = n => n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(n / 1e6, .1).toFixed(1)} MB`;
go.addEventListener("click", async () => {
  go.disabled = true; go.innerHTML = '<span class="spin" aria-hidden="true"></span>Uploading…';
  const form = new FormData();
  chosen.forEach(f => form.append("files", f));
  form.append("project", $("project").value);
  form.append("revision", $("revision").value);
  const label = chosen.length === 1 ? chosen[0].name : `${chosen.length} sets`;
  const li = jobItem(label); $("results").prepend(li);
  const stage = li.querySelector(".stage"), fill = li.querySelector(".bar span");
  try {
    const jobsStarted = await send(form, (done, total) => {
      const pct = Math.round(100 * done / total);
      stage.textContent = done < total ? `Uploading: ${mb(done)} of ${mb(total)}` : "Uploaded. Checking the file…";
      fill.style.width = `${pct}%`;
      window.trayShow && trayShow(`Uploading ${label}`, `${mb(done)} of ${mb(total)}`, pct, "busy");
    });
    li.remove();
    for (const j of jobsStarted) { follow(j.job_id, j.filename); window.playerFollow && playerFollow(j.job_id, j.filename); }
  } catch (err) {
    showResult({ filename: label, status: "rejected", message: err.message }, li);
  }
  go.textContent = "Upload and read"; filesInput.value = ""; setFiles([]);
});

// Files still being read when the page was reloaded (the bar along the bottom follows them too)
fetch("/api/jobs").then(r => r.json()).then(list => list.forEach(j => follow(j.job_id, j.filename))).catch(() => {});

// A message passed along (e.g. after deleting a set)
const homeMsg = new URLSearchParams(location.search).get("msg");
if (homeMsg) { $("home-msg").textContent = homeMsg; $("home-msg").hidden = false; history.replaceState(null, "", "/"); }

// Every set as a card
document.addEventListener("sets", ev => {
  const rows = ev.detail, box = $("setgrid");
  const e = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  if (!rows.length) { box.innerHTML = '<p class="empty">Nothing read yet. Your sets will appear here.</p>'; return; }
  box.innerHTML = rows.map(r => {
    const good = ["standardized", "accepted", "warned"].includes(r.status);
    const facts = [r.floors != null ? `${r.floors} floor${r.floors === 1 ? "" : "s"}` : "", `${r.page_count} pages`,
      r.review ? `<span class="check">${r.review} to review</span>` : (good ? '<span class="good">Ready</span>' : e(r.status_label))];
    return `<a class="setcard" href="/view/${r.doc_hash}"><img src="/cover/${r.doc_hash}" alt="" loading="lazy">
      <div class="body"><b>${e(r.original_filename)}</b><div class="facts">${facts.filter(Boolean).map(f => `<span>${f}</span>`).join("")}</div></div></a>`;
  }).join("");
});
// Drop a set anywhere on the page
["dragenter", "dragover"].forEach(e => document.addEventListener(e, ev => { ev.preventDefault(); sheet.classList.add("drag"); }));
document.addEventListener("drop", ev => { ev.preventDefault(); sheet.classList.remove("drag"); if (ev.dataTransfer.files.length) setFiles(ev.dataTransfer.files); });
</script>"""


def main():
    import sys
    port = int(os.getenv("PORT", "8000"))
    dev = "--dev" in sys.argv[1:]
    if dev:
        # the restarted app reads this, so the reloaded pages know they're in dev mode
        os.environ["FLOORPLAN_DEV"] = "1"
    if dev:
        import logging

        class _QuietDevChecks(logging.Filter):               # the pages' reload checks would flood the log
            def filter(self, record):
                return "/__dev/boot" not in record.getMessage()
        logging.getLogger("werkzeug").addFilter(_QuietDevChecks())
        print("Dev mode: save a .py or config file and open pages reload by themselves.")
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":       # open the browser once, not on every restart
        webbrowser.open(f"http://localhost:{port}")
    # Only the reloader, never Flask's debugger (that would let a web page run code here)
    app.run(host="127.0.0.1", port=port, threaded=True, debug=False, use_reloader=dev,
            extra_files=[str(p) for p in (Path(__file__).resolve().parents[1] / "config").glob("*.json")] if dev else None)


if __name__ == "__main__":
    main()
