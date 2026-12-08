"""Test harness: measures how well the pipeline reads a set of real plan PDFs.

  python -m pipeline.harness                     # PDFs in bench/pdfs, expectations in bench/expected.json
  python -m pipeline.harness --pdfs ~/plans --only casco

For every PDF it ingests (cached: a file is only split once), standardizes with the
current code, and measures:
  - floor plan sheets and levels found, against bench/expected.json if listed there
  - walls, doors, windows, rooms, named rooms
  - tag-area match: rooms whose tag prints an area, and how many of them come out
    within 10% of it (a free accuracy check the drawings provide)
  - median door width (doors with a swing arc; real doors are about 0.8-1.0 m)
  - items flagged for review, and time taken

Each run is saved in bench/runs/<date-time>/: report.md, report.json, index.html (open it
in a browser), and an overlay image of every floor. Numbers are compared with the
previous run so improvements and regressions are visible.
"""
import argparse
import hashlib
import html
import json
import statistics
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import db
from .ingest import process_incoming, upload
from .overlay import render_floor
from .standardize import standardize
from .storage import LocalStorage

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_corrections(doc_hash, storage, app_root=None):
    """Floors corrected in the app (its storage, data/buckets by default) become test data
    here: the same PDF has the same hash, so its corrections are copied over."""
    from . import settings
    root = Path(app_root or settings.LOCAL_STORAGE_ROOT)
    if not root.is_absolute():
        root = ROOT / root
    if not root.exists() or root.resolve() == Path(storage.root).resolve():
        return 0
    app = LocalStorage(str(root))
    n = 0
    for key in app.list("floorplans-output", f"corrections/{doc_hash}/"):
        storage.put_bytes("floorplans-output", key, app.get_bytes("floorplans-output", key))
        n += 1
    return n


def measure(pdf, storage, conn, expected, run_dir):
    m = {"file": pdf.name}
    t0 = time.time()
    doc_hash = sha256(pdf)
    row = db.find_document(conn, doc_hash)
    if row is None or len(db.pages_done(conn, doc_hash)) < (row["page_count"] or 0):
        r = process_incoming(upload(pdf, storage), project=pdf.stem, storage=storage, conn=conn)
        if r["status"] in ("rejected", "waiting_for_password"):
            m["error"] = f"{r['status']}: {r.get('reason')}"
            return m
        doc_hash = r["doc_hash"]
    m["ingest_s"] = round(time.time() - t0, 1)
    m["pages"] = db.find_document(conn, doc_hash)["page_count"]

    m["corrections_copied"] = copy_corrections(doc_hash, storage)
    t1 = time.time()
    result = standardize(doc_hash, storage=storage, conn=conn)
    m["standardize_s"] = round(time.time() - t1, 1)
    m["status"] = result["status"]
    m["review_items"] = len(result.get("problems") or []) + len(result.get("uncertain") or [])

    review = json.loads(storage.get_bytes("floorplans-output", f"standard/{doc_hash}.review.json"))
    m["plan_sheets"] = sorted({p["sheet_number"] or f"page {p['page_no'] + 1}"
                               for p in review["pages"] if p["content_type"] == "floor_plan"})
    try:
        building = json.loads(storage.get_bytes("floorplans-output", f"standard/{doc_hash}.json"))
    except Exception:
        building = {"floors": []}
    # Floors you corrected are measured as read (the corrections are what they're scored against)
    try:
        building = json.loads(storage.get_bytes("floorplans-output", f"standard/{doc_hash}.as_read.json"))
    except Exception:
        pass
    scores = review.get("correction_scores") or {}
    m["corrections_pct"] = round(100 * sum(s["overall"] for s in scores.values()) / len(scores)) if scores else None
    floors = building["floors"]
    by_level = {f["level"]: f for f in floors}
    real = [by_level.get(f.get("same_as"), f) for f in floors]
    m["levels"] = [f["level"] for f in floors]
    m["floors"] = len(floors)
    m["walls"] = sum(len(f["walls"]) for f in real)
    m["doors"] = sum(o["type"] == "door" for f in real for o in f["openings"])
    m["windows"] = sum(o["type"] == "window" for f in real for o in f["openings"])
    m["tagged_windows"] = sum(o["type"] == "window" and bool(o.get("type_code")) for f in real for o in f["openings"])
    rooms = [r for f in real for r in f["rooms"]]
    m["rooms"] = len(rooms)
    m["named_rooms"] = sum(r["name"] != "Unnamed room" for r in rooms)
    tagged = [r for r in rooms if r.get("tag_area_m2")]
    m["tagged_rooms"] = len(tagged)
    m["tag_matched"] = sum(0.9 <= _area(r["outline"]) / r["tag_area_m2"] <= 1.1 for r in tagged)
    m["tag_match_pct"] = round(100 * m["tag_matched"] / len(tagged)) if tagged else None
    widths = [o["width"] for f in real for o in f["openings"] if o["type"] == "door" and o["confidence"] >= 0.9]
    m["door_width_m"] = round(statistics.median(widths), 2) if widths else None

    exp = expected.get(pdf.name, {})
    if "plan_sheets" in exp:
        found, want = set(m["plan_sheets"]), set(exp["plan_sheets"])
        m["plans_found"] = f"{len(found & want)}/{len(want)}"
        m["plans_extra"] = sorted(found - want)
        m["plans_ok"] = found == want
    if "levels" in exp:
        m["levels_ok"] = sorted(m["levels"]) == sorted(exp["levels"])

    images = []
    pdf_floors = {f["level"]: f for f in floors}
    for src in review.get("floor_sources", []):
        floor = pdf_floors.get(src["level"])
        if not floor or not src.get("origin_pt"):
            continue
        name = f"{pdf.stem}__{src['level'].replace(' ', '_')}.png"
        try:
            render_floor(pdf, src, floor, dpi=45).save(run_dir / name)
            images.append(name)
        except Exception as e:                                  # an overlay failing shouldn't stop the run
            m.setdefault("warnings", []).append(f"overlay {src['level']}: {e}")
    m["images"] = images
    return m


def _area(pts):
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2


COLUMNS = [("file", "File"), ("pages", "Pages"), ("plans_found", "Plans"), ("levels_ok", "Levels OK"),
           ("floors", "Floors"), ("walls", "Walls"), ("doors", "Doors"), ("windows", "Windows"), ("tagged_windows", "Tagged"),
           ("rooms", "Rooms"), ("named_rooms", "Named"), ("tag_match_pct", "Tag match %"),
           ("door_width_m", "Door m"), ("corrections_pct", "Matches corrections %"), ("review_items", "Review"),
           ("standardize_s", "Seconds")]
HIGHER_IS_BETTER = {"floors", "walls", "doors", "windows", "tagged_windows", "rooms", "named_rooms", "tag_match_pct",
                    "corrections_pct"}


def fmt(v):
    if v is True:
        return "yes"
    if v is False:
        return "NO"
    return "-" if v is None else str(v)


def delta(key, now, before):
    if before is None or not isinstance(now, (int, float)) or not isinstance(before, (int, float)) \
            or isinstance(now, bool) or now == before:
        return ""
    d = now - before
    sign = "+" if d > 0 else ""
    if key in HIGHER_IS_BETTER:
        mark = " ▲" if d > 0 else " ▼"
    elif key in ("review_items", "standardize_s"):
        mark = " ▲" if d < 0 else " ▼"
    else:
        mark = ""
    return f" ({sign}{round(d, 2)}{mark})"


def previous_run(runs_dir, current):
    """Each file's most recent earlier result (runs can cover different files)."""
    latest = {}
    for report in sorted(p for p in runs_dir.glob("*/report.json") if p.parent != current):
        for m in json.loads(report.read_text())["results"]:
            if "error" not in m:
                latest[m["file"]] = m
    return latest


def write_reports(results, prev, run_dir, started):
    lines = [f"# Benchmark {started}", "", "| " + " | ".join(c[1] for c in COLUMNS) + " |",
             "|" + "---|" * len(COLUMNS)]
    for m in results:
        before = prev.get(m["file"], {})
        if "error" in m:
            lines.append(f"| {m['file']} | ERROR: {m['error']} |")
            continue
        lines.append("| " + " | ".join(fmt(m.get(k)) + delta(k, m.get(k), before.get(k)) for k, _ in COLUMNS) + " |")
    lines += ["", "Tag match % = rooms whose drawn outline is within 10% of the area printed on their tag.",
              "Matches corrections % = how closely the reading agrees with floors you corrected on the edit page "
              "(walls, doors, windows, rooms and room names; - = no corrections).",
              "Door m = median width of doors with a swing arc (real doors are about 0.8-1.0 m).",
              "▲ better than the last run, ▼ worse."]
    for m in results:
        if m.get("plans_extra"):
            lines.append(f"- {m['file']}: also picked as floor plans: {', '.join(m['plans_extra'])}")
        for w in m.get("warnings", []):
            lines.append(f"- {m['file']}: {w}")
    (run_dir / "report.md").write_text("\n".join(lines) + "\n")
    (run_dir / "report.json").write_text(json.dumps({"started": started, "results": results}, indent=2))

    rows = "".join(
        "<tr>" + "".join(f"<td>{html.escape(fmt(m.get(k)) + delta(k, m.get(k), prev.get(m['file'], {}).get(k)))}</td>"
                         for k, _ in COLUMNS) + "</tr>" for m in results if "error" not in m)
    imgs = "".join(f"<figure><figcaption>{html.escape(i)}</figcaption><a href='{i}'><img src='{i}'></a></figure>"
                   for m in results for i in m.get("images", []))
    (run_dir / "index.html").write_text(f"""<!doctype html><meta charset="utf-8"><title>Benchmark {started}</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;color:#222}}table{{border-collapse:collapse}}
td,th{{border-bottom:1px solid #ccc;padding:4px 10px;text-align:left;white-space:nowrap}}
img{{max-width:100%;border:1px solid #ccc}}figure{{margin:24px 0}}</style>
<h1>Benchmark {started}</h1><table><tr>{''.join(f'<th>{c[1]}</th>' for c in COLUMNS)}</tr>{rows}</table>
<p>Red walls, blue doors, green windows, yellow named rooms (darker = matches its tag area), grey unnamed.</p>
{imgs}""")


def main():
    ap = argparse.ArgumentParser(prog="pipeline.harness")
    ap.add_argument("--pdfs", default=str(BENCH / "pdfs"), help="folder of test PDFs")
    ap.add_argument("--expected", default=str(BENCH / "expected.json"))
    ap.add_argument("--only", help="run only files whose name contains this text")
    args = ap.parse_args()

    pdfs = sorted(Path(args.pdfs).expanduser().glob("*.pdf"))
    if args.only:
        pdfs = [p for p in pdfs if args.only.lower() in p.name.lower()]
    if not pdfs:
        print(f"No PDFs found in {args.pdfs}. Put your test plan sets there.")
        return
    expected = json.loads(Path(args.expected).read_text()) if Path(args.expected).exists() else {}
    expected = {k: v for k, v in expected.items() if not k.startswith("_")}

    storage = LocalStorage(BENCH / "data" / "buckets")         # separate from your normal uploads
    conn = db.connect(str(BENCH / "data" / "bench.db"))
    started = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    runs_dir = BENCH / "runs"
    run_dir = runs_dir / started
    run_dir.mkdir(parents=True, exist_ok=True)
    prev = previous_run(runs_dir, run_dir)

    results = []
    for pdf in pdfs:
        print(f"→ {pdf.name}", flush=True)
        try:
            m = measure(pdf, storage, conn, expected, run_dir)
        except Exception as e:
            m = {"file": pdf.name, "error": f"{type(e).__name__}: {e}"}
            traceback.print_exc()
        results.append(m)
        if "error" in m:
            print(f"   ERROR {m['error']}")
        else:
            print(f"   {m['floors']} floors, {m['walls']} walls, {m['named_rooms']} named rooms, "
                  f"tag match {fmt(m['tag_match_pct'])}%, plans {fmt(m.get('plans_found'))}, "
                  f"{m['standardize_s']}s", flush=True)
    write_reports(results, prev, run_dir, started)
    print(f"\nReport: {run_dir / 'report.md'}\nOpen in a browser: {run_dir / 'index.html'}")
    print((run_dir / "report.md").read_text())


if __name__ == "__main__":
    main()
