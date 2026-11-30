"""Upload page.

  python -m pipeline.web          then open http://localhost:8000

Choose PDFs, press Upload. Each file runs through the same steps as the
command line: validate, store, split. Locked PDFs ask for a password.
"""
import os
import tempfile
import webbrowser
from pathlib import Path

from flask import Flask, jsonify, redirect, request
from werkzeug.utils import secure_filename

import html
import json
from urllib.parse import urlencode

from . import db, settings
from .ingest import process_incoming, upload
from .classify import parse_scale
from .standardize import estimate_document, standardize
from .storage import get_storage

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 ** 3     # 2 GB per request; per-file limit is in settings


STATUS_LABELS = {"split": "Split into pages", "standardized": "Standardized",
                 "needs_review": "Needs review", "no_floor_plans": "No floor plans found",
                 "standardize_failed": "Standardizing failed", "accepted": "Saved", "warned": "Saved"}


def _run_standardize(r):
    """After a successful save, standardize and estimate. Never breaks the upload."""
    if r["status"] not in ("accepted", "warned"):
        return r
    try:
        r["standard"] = standardize(r["doc_hash"])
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
        return ("This PDF is password protected. Enter the password to continue."
                if r["reason"] == "password protected" else "That password didn't work. Try again.")
    return s


@app.post("/api/upload")
def api_upload():
    results = []
    project = request.form.get("project") or None
    revision = request.form.get("revision") or None
    for f in request.files.getlist("files"):
        name = secure_filename(f.filename or "upload.pdf") or "upload.pdf"
        with tempfile.TemporaryDirectory() as tmp:
            local = os.path.join(tmp, name)
            f.save(local)
            key = upload(local)
        r = _run_standardize(process_incoming(key, project=project, revision=revision))
        results.append({"filename": name, "incoming_key": key, **r, "message": _message(r)})
    return jsonify(results)


@app.post("/api/unlock")
def api_unlock():
    body = request.get_json(force=True)
    r = _run_standardize(process_incoming(body["incoming_key"], password=body.get("password"),
                                          project=body.get("project") or None,
                                          revision=body.get("revision") or None))
    return jsonify({"filename": body["incoming_key"], "incoming_key": body["incoming_key"],
                    **r, "message": _message(r)})


@app.get("/api/recent")
def api_recent():
    conn = db.connect()
    rows = conn.execute(
        "SELECT doc_hash, original_filename, project, revision, page_count, status, created_at "
        "FROM documents ORDER BY created_at DESC LIMIT 20").fetchall()
    return jsonify([{**dict(r), "status_label": STATUS_LABELS.get(r["status"], r["status"])} for r in rows])


@app.get("/view/<doc_hash>")
def view(doc_hash):
    """Results for one document: the cost estimate, what needs review, and every page's class."""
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
    estimate_txt = read(f"estimates/{doc_hash}/estimate.txt")
    review = json.loads(read(f"standard/{doc_hash}.review.json") or "{}")
    standard_raw = read(f"standard/{doc_hash}.json")
    building = json.loads(standard_raw) if standard_raw else None
    esc = html.escape

    from .cost.allowances import load_config
    types = load_config()["building_types"]

    def type_select(rv):
        cur = rv.get("building_type") or "general"
        opts = "".join(f'<option value="{k}"{" selected" if k == cur else ""}>{esc(v["label"])}</option>'
                       for k, v in types.items())
        return f'<label>Building type <select name="building_type">{opts}</select></label> '

    def project_select(rv):
        cur = rv.get("project_type") or "new"
        opts = "".join(f'<option value="{k}"{" selected" if k == cur else ""}>{lab}</option>'
                       for k, lab in (("new", "New construction"), ("renovation", "Renovation")))
        return f'<label>Project <select name="project_type">{opts}</select></label> '

    def area(pts):
        return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2

    floors_html = '<p class="empty">No standard file: no floors could be extracted.</p>'
    if building:
        by_level = {f["level"]: f for f in building["floors"]}
        frows, rrows = "", ""
        for f in building["floors"]:
            src = by_level.get(f.get("same_as"), f)
            same = f" (same as {esc(f['same_as'])})" if f.get("same_as") else ""
            doors = sum(o["type"] == "door" for o in src["openings"])
            windows = sum(o["type"] == "window" for o in src["openings"])
            frows += (f"<tr><td>{esc(f['level'])}{same}</td><td>{esc(f.get('source_sheet', ''))}</td>"
                      f"<td>{f['elevation']:.2f} m</td><td>{f['height']:.2f} m</td><td>{len(src['walls'])}</td>"
                      f"<td>{doors}</td><td>{windows}</td><td>{len(src['rooms'])}</td></tr>")
            for r in ([] if f.get("same_as") else f["rooms"]):
                rrows += (f"<tr><td>{esc(f['level'])}</td><td>{esc(r['name'])}</td><td>{esc(r.get('number', ''))}</td>"
                          f"<td>{area(r['outline']):.1f} m&sup2; ({area(r['outline']) * 10.7639:.0f} ft&sup2;)</td>"
                          f"<td>{r['confidence']}</td></tr>")
        floors_html = (
            '<div class="table-wrap"><table><thead><tr><th>Floor</th><th>Sheet</th><th>Height above ground</th>'
            '<th>Floor height</th><th>Walls</th><th>Doors</th><th>Windows</th><th>Rooms</th></tr></thead>'
            f'<tbody>{frows}</tbody></table></div>'
            '<h2>Rooms</h2><div class="table-wrap"><table><thead><tr><th>Floor</th><th>Room</th><th>Number</th>'
            f'<th>Area (to wall centerlines)</th><th>Confidence</th></tr></thead><tbody>{rrows}</tbody></table></div>')

    if estimate_txt:
        estimate_html = (f"<pre>{esc(estimate_txt)}</pre>"
                         f'<form method="post" action="/estimate/{doc_hash}" class="estimate-form">'
                         f'<label>Location <input type="text" name="location" value="{esc(review.get("location") or "")}" '
                         f'placeholder="City, ST or address"></label> '
                         f'{type_select(review)}{project_select(review)}'
                         f'<button type="submit">Re-run for this location</button></form>')
    elif building:
        estimate_html = (f'<p class="empty">Not run. Labor is priced with BLS wages for the project location; '
                         f'material costs are placeholders until config/costs.csv is filled in.</p>'
                         f'<form method="post" action="/estimate/{doc_hash}" class="estimate-form">'
                         f'<label>Location <input type="text" name="location" value="{esc(review.get("location") or "")}" '
                         f'placeholder="City, ST or address"></label> '
                         f'{type_select(review)}{project_select(review)}'
                         f'<button type="submit">Run cost estimate</button></form>')
    else:
        estimate_html = '<p class="empty">Needs a standard file first.</p>' 
    rows = "".join(
        f"<tr><td>{p['page_no'] + 1}</td><td>{esc(p['sheet_number'] or '')}</td><td>{esc(p['title'] or '')}</td>"
        f"<td>{esc(p['content_type'])}</td><td>{esc(p['kind'])}</td><td>{esc(p['level'] or '')}</td>"
        f"<td>{esc(p['scale_text'] or '')}</td><td>{p['confidence']}</td></tr>"
        for p in review.get("pages", []))
    page_rows = conn.execute("SELECT page_no FROM pages WHERE doc_hash = ? ORDER BY page_no",
                             (doc_hash,)).fetchall()
    classes = {p["page_no"]: p for p in review.get("pages", [])}
    TYPE_LABELS = {"floor_plan": "Floor plan", "elevation": "Elevation", "section": "Section",
                   "details": "Details", "schedules": "Schedules", "title_sheet": "Title sheet",
                   "other": "Other"}
    def hint(reason, read_value):
        # Only explain guesses; values read straight off the page need no note
        if not reason or (read_value and reason.startswith("from the")):
            return ""
        return f'<span class="hint">Guessed {esc(reason)}</span>'

    cards = ""
    for row in page_rows:
        n = row["page_no"]
        c = classes.get(n, {})
        label = TYPE_LABELS.get(c.get("content_type"), "Not classified")
        is_plan = " plan" if c.get("content_type") == "floor_plan" else ""
        by_you = " (set by you)" if c.get("method") == "review" else ""
        checked = " checked" if c.get("content_type") == "floor_plan" else ""
        cards += (f'<figure class="thumb{is_plan}"><a href="/thumb/{doc_hash}/{n}" target="_blank" '
                  f'aria-label="Open page {n + 1} preview"><img src="/thumb/{doc_hash}/{n}" loading="lazy" '
                  f'alt="Page {n + 1}"></a><figcaption><b>Page {n + 1}</b>'
                  f'{(" " + esc(c["sheet_number"])) if c.get("sheet_number") else ""}<br>{esc(label)}{by_you}'
                  f'</figcaption>'
                  f'<label class="check"><input type="checkbox" name="plan_{n}"{checked}> Floor plan</label>'
                  f'<div class="plan-fields">'
                  f'<label>Level <input type="text" name="level_{n}" '
                  f'value="{esc(c.get("level") or c.get("suggested_level") or "")}" placeholder="e.g. Level 2"></label>'
                  f'{hint(c.get("level_reason"), c.get("level"))}'
                  f'<label>Scale <input type="text" name="scale_{n}" '
                  f'value="{esc(c.get("scale_text") or c.get("suggested_scale") or "")}" placeholder="e.g. 1:100"></label>'
                  f'{hint(c.get("scale_reason"), c.get("scale_text"))}'
                  f'</div></figure>')
    previews_html = (f'<form method="post" action="/review/{doc_hash}"><div class="thumbs">{cards}</div>'
                     f'<button class="primary save" type="submit">Save and re-standardize</button></form>'
                     if cards else '<p class="empty">No pages.</p>')
    banner = ""
    if request.args.get("error"):
        banner = f'<p class="banner bad" role="alert">{esc(request.args["error"])}</p>'
    elif request.args.get("msg"):
        banner = f'<p class="banner ok" role="status">{esc(request.args["msg"])}</p>'
    review_items = "".join(f"<li>{esc(i)}</li>" for i in review.get("needs_review", [])) or "<li>Nothing flagged.</li>"
    notes = "".join(f"<li>{esc(n)}</li>" for n in review.get("notes", []))
    has_standard = read(f"standard/{doc_hash}.json") is not None
    body = f"""
    <p><a href="/">Back to upload</a></p>
    {banner}
    <h1>{esc(doc['original_filename'])}</h1>
    <p class="lede">{' &middot; '.join(esc(x) for x in (doc['project'], doc['revision']) if x)}
       {' &middot; ' if (doc['project'] or doc['revision']) else ''}{doc['page_count']} pages &middot;
       {esc(STATUS_LABELS.get(doc['status'], doc['status']))}
       {f' &middot; <a href="/download/{doc_hash}/standard">Standard file</a>' if has_standard else ''}
       {f' &middot; <a href="/download/{doc_hash}/estimate">Estimate (JSON)</a>' if estimate_txt else ''}</p>
    <h2>Standardized building</h2>
    {floors_html}
    <h2>Needs review</h2><ul>{review_items}</ul>
    <h2>Notes</h2><ul>{notes or '<li>None.</li>'}</ul>
    <h2>Page previews</h2>
    <p class="empty">Floor plan pages are outlined. Click a page to open it larger. If a floor plan was
      missed, tick <b>Floor plan</b> under it; its level and scale fill in automatically when they can be
      worked out (change them if they're wrong). Untick any page that isn't a floor plan. Then press
      <b>Save and re-standardize</b>.</p>
    {previews_html}
    <h2>Pages</h2>
    <div class="table-wrap"><table class="pages"><thead><tr><th>Page</th><th>Sheet</th><th>Title</th><th>Type</th>
      <th>Kind</th><th>Level</th><th>Scale</th><th>Confidence</th></tr></thead><tbody>{rows}</tbody></table></div>
    <h2>Cost estimate (optional)</h2>
    {estimate_html}"""
    return PAGE.split("<main>")[0] + "<main>" + body + "</main></body></html>"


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
        db.save_override(conn, doc_hash, n, ctype, level, scale)
    result = standardize(doc_hash)
    plans = sum(1 for c in choices if c[1] == "floor_plan")
    return redirect(f"/view/{doc_hash}?" + urlencode(
        {"msg": f"Saved. Re-standardized with {plans} floor plan page{'s' if plans != 1 else ''}: "
                + _standard_message(result)}))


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
    return PAGE


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Floor plan upload</title>
<style>
:root {
  --paper: #f3f4f1; --surface: #ffffff; --ink: #22262a; --muted: #5e666d;
  --line: #b9bec2; --redline: #c2332b; --ok: #2f6b4f; --focus: #1f5fa8;
  color-scheme: light;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #16191c; --surface: #1f2327; --ink: #e6e8ea; --muted: #9aa3aa;
    --line: #3a4046; --redline: #f06a5f; --ok: #6fbf95; --focus: #7fb0ec;
    color-scheme: dark;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--paper); color: var(--ink);
  font: 16px/1.5 "Public Sans", "Segoe UI", system-ui, -apple-system, sans-serif;
}
main { max-width: 760px; margin: 0 auto; padding: 48px 20px 64px; }
h1 { font-size: 1.75rem; font-weight: 600; letter-spacing: -0.01em; margin: 0 0 4px; }
.lede { color: var(--muted); margin: 0 0 28px; }

/* The sheet: a drawing border with a title block in the corner */
.sheet {
  position: relative; background: var(--surface);
  border: 2px solid var(--ink); outline: 1px solid var(--ink); outline-offset: 5px;
  margin: 6px; padding: 40px 28px 92px; text-align: center;
  transition: background .15s;
}
.sheet.drag { background: color-mix(in srgb, var(--focus) 8%, var(--surface)); }
.sheet p { margin: 0 0 20px; color: var(--muted); }
.titleblock {
  position: absolute; right: 0; bottom: 0; min-width: 220px; text-align: left;
  border-top: 2px solid var(--ink); border-left: 2px solid var(--ink);
  font-size: .8125rem;
}
.titleblock div { padding: 4px 10px; border-bottom: 1px solid var(--line); }
.titleblock div:last-child { border-bottom: 0; font-weight: 600; font-size: .9375rem; }
.titleblock span { color: var(--muted); margin-right: 6px; }

.buttons { display: flex; gap: 12px; justify-content: center; flex-wrap: wrap; }
button, .choose {
  font: inherit; font-weight: 600; padding: 10px 22px; cursor: pointer;
  border: 2px solid var(--ink); background: var(--surface); color: var(--ink);
}
button.primary { background: var(--ink); color: var(--surface); }
button:disabled { opacity: .45; cursor: not-allowed; }
button:focus-visible, .choose:focus-within, input:focus-visible {
  outline: 3px solid var(--focus); outline-offset: 2px;
}
input[type=file] { position: absolute; opacity: 0; width: 1px; height: 1px; }

details { margin: 18px 0 0; text-align: left; color: var(--muted); font-size: .9375rem; }
details label { display: block; margin-top: 8px; }
input[type=text], input[type=password] {
  font: inherit; width: 100%; max-width: 320px; padding: 6px 8px;
  border: 1px solid var(--line); background: var(--paper); color: var(--ink);
}

.results { list-style: none; padding: 0; margin: 32px 0 0; }
.results li {
  border-left: 4px solid var(--line); background: var(--surface);
  padding: 12px 16px; margin-bottom: 10px;
}
.results li.ok { border-left-color: var(--ok); }
.results li.bad { border-left-color: var(--redline); }
.results strong { display: block; }
.results .msg { color: var(--muted); }
.results li.bad .msg { color: var(--redline); }
.unlock { display: flex; gap: 8px; margin-top: 8px; flex-wrap: wrap; }

h2 { font-size: 1.125rem; font-weight: 600; margin: 40px 0 8px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .9375rem; }
th, td { text-align: left; padding: 6px 10px 6px 0; border-bottom: 1px solid var(--line); }
th { color: var(--muted); font-weight: 600; }
th, td { white-space: nowrap; }
table.pages td:nth-child(3) { white-space: normal; }
form { margin: 8px 0 0; }
.thumbs { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 14px; }
.thumb { margin: 0; background: var(--surface); border: 1px solid var(--line); padding: 8px; }
.thumb.plan { border: 2px solid var(--ok); }
.thumb img { display: block; width: 100%; height: auto; background: #fff; }
.thumb a:focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; display: block; }
.thumb figcaption { font-size: .8125rem; color: var(--muted); margin-top: 6px; line-height: 1.35; }
.thumb figcaption b { color: var(--ink); }
.thumb:has(input[type=checkbox]:checked) { border: 2px solid var(--ok); }
.thumb .check { display: flex; gap: 6px; align-items: center; margin-top: 8px; font-size: .875rem; font-weight: 600; }
.thumb .plan-fields { display: none; margin-top: 6px; }
.thumb:has(input[type=checkbox]:checked) .plan-fields { display: block; }
.thumb .plan-fields label { display: block; font-size: .8125rem; color: var(--muted); margin-top: 4px; }
.thumb .plan-fields input { width: 100%; font-size: .8125rem; padding: 4px 6px; }
.thumb .hint { display: block; font-size: .75rem; color: var(--muted); margin-top: 2px; }
button.save { margin-top: 16px; }
.estimate-form { display: flex; gap: 10px; align-items: end; flex-wrap: wrap; margin-top: 10px; }
.estimate-form label { display: flex; flex-direction: column; font-size: .875rem; color: var(--muted); }
.estimate-form input { min-width: 260px; }
.estimate-form select { font: inherit; padding: 6px 8px; border: 1px solid var(--line); background: var(--paper); color: var(--ink); }
.banner { padding: 10px 14px; border-left: 4px solid var(--line); background: var(--surface); }
.banner.ok { border-left-color: var(--ok); }
.banner.bad { border-left-color: var(--redline); color: var(--redline); }
.empty { color: var(--muted); }
pre { background: var(--surface); border: 1px solid var(--line); padding: 14px; overflow-x: auto;
      font-size: .8125rem; line-height: 1.45; }
a { color: var(--focus); }
.results a { display: inline-block; margin-top: 6px; font-weight: 600; }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
</style>
</head>
<body>
<main>
  <h1>Floor plan upload</h1>
  <p class="lede">Each PDF is checked and saved, and its floor plans are read into the standard format and stored.</p>

  <section class="sheet" id="sheet">
    <p>Drop PDFs here, or choose them from your computer.</p>
    <div class="buttons">
      <label class="choose">Choose PDFs
        <input type="file" id="files" accept="application/pdf,.pdf" multiple>
      </label>
      <button class="primary" id="go" disabled>Upload</button>
    </div>
    <details>
      <summary>Project and revision (optional)</summary>
      <label>Project <input type="text" id="project" placeholder="e.g. Sample House"></label>
      <label>Revision <input type="text" id="revision" placeholder="e.g. Rev 1"></label>
    </details>
    <div class="titleblock" aria-live="polite">
      <div><span>Files</span><b id="count">None chosen</b></div>
      <div id="names">&nbsp;</div>
    </div>
  </section>

  <ul class="results" id="results" aria-live="polite"></ul>

  <h2>Recent uploads</h2>
  <div class="table-wrap"><table>
    <thead><tr><th>File</th><th>Project</th><th>Revision</th><th>Pages</th><th>Status</th></tr></thead>
    <tbody id="recent"><tr><td colspan="5" class="empty">Nothing uploaded yet.</td></tr></tbody>
  </table></div>
</main>

<script>
const $ = id => document.getElementById(id);
const filesInput = $("files"), go = $("go"), sheet = $("sheet");
let chosen = [];

function setFiles(list) {
  chosen = [...list].filter(f => f.name.toLowerCase().endsWith(".pdf") || f.type === "application/pdf");
  $("count").textContent = chosen.length ? `${chosen.length} PDF${chosen.length > 1 ? "s" : ""}` : "None chosen";
  $("names").textContent = chosen.map(f => f.name).join(", ") || "\u00a0";
  go.disabled = chosen.length === 0;
}
filesInput.addEventListener("change", () => setFiles(filesInput.files));
["dragenter", "dragover"].forEach(e => sheet.addEventListener(e, ev => { ev.preventDefault(); sheet.classList.add("drag"); }));
["dragleave", "drop"].forEach(e => sheet.addEventListener(e, ev => { ev.preventDefault(); sheet.classList.remove("drag"); }));
sheet.addEventListener("drop", ev => setFiles(ev.dataTransfer.files));

function showResult(r, li) {
  li = li || document.createElement("li");
  const good = ["accepted", "warned", "duplicate"].includes(r.status);
  li.className = good ? "ok" : (r.status === "waiting_for_password" ? "" : "bad");
  li.innerHTML = "";
  const name = document.createElement("strong"); name.textContent = r.filename;
  const msg = document.createElement("div"); msg.className = "msg"; msg.textContent = r.message;
  li.append(name, msg);
  if (r.doc_hash && r.status !== "rejected") {
    const a = document.createElement("a"); a.href = `/view/${r.doc_hash}`; a.textContent = "View results";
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
      const res = await fetch("/api/unlock", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ incoming_key: r.incoming_key, password: pw.value,
                               project: $("project").value, revision: $("revision").value }) });
      showResult(await res.json(), li); loadRecent();
    };
    btn.addEventListener("click", unlock);
    pw.addEventListener("keydown", e => { if (e.key === "Enter") unlock(); });
    row.append(pw, btn); li.append(row);
  }
  return li;
}

go.addEventListener("click", async () => {
  go.disabled = true; go.textContent = "Uploading…";
  const form = new FormData();
  chosen.forEach(f => form.append("files", f));
  form.append("project", $("project").value);
  form.append("revision", $("revision").value);
  try {
    const res = await fetch("/api/upload", { method: "POST", body: form });
    if (!res.ok) throw new Error(`Upload failed (${res.status})`);
    for (const r of await res.json()) $("results").prepend(showResult(r));
  } catch (err) {
    $("results").prepend(showResult({ filename: "Upload", status: "rejected", message: err.message }));
  }
  go.textContent = "Upload"; filesInput.value = ""; setFiles([]); loadRecent();
});

async function loadRecent() {
  const rows = await (await fetch("/api/recent")).json();
  const body = $("recent"); body.innerHTML = "";
  if (!rows.length) { body.innerHTML = '<tr><td colspan="5" class="empty">Nothing uploaded yet.</td></tr>'; return; }
  for (const r of rows) {
    const tr = document.createElement("tr");
    const cells = [r.original_filename, r.project || "", r.revision || "", r.page_count, r.status_label];
    cells.forEach((v, i) => {
      const td = document.createElement("td");
      if (i === 0) { const a = document.createElement("a"); a.href = `/view/${r.doc_hash}`; a.textContent = v; td.append(a); }
      else td.textContent = v;
      tr.append(td);
    });
    body.append(tr);
  }
}
loadRecent();
</script>
</body>
</html>"""


def main():
    port = int(os.getenv("PORT", "8000"))
    webbrowser.open(f"http://localhost:{port}")
    app.run(host="127.0.0.1", port=port, threaded=True)


if __name__ == "__main__":
    main()
