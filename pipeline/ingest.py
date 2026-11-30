"""Steps 1, 3 and 4 of the pipeline.

  upload()            step 1: put a PDF in the incoming bucket
  process_incoming()  steps 2-4: validate, store the raw PDF, split into pages
  split_document()    step 4 on its own (resumes where it stopped)

Each function is written to become one Airflow task later.
"""
import gzip
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

import pymupdf

from . import db, settings
from .storage import get_storage
from .validate import validate


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- step 1
def upload(local_path, storage=None):
    """Put a PDF in the incoming bucket. Returns its incoming key."""
    storage = storage or get_storage()
    key = Path(local_path).name
    storage.put_file(settings.INCOMING_BUCKET, key, local_path,
                     metadata={"original-filename": key})
    return key


# ------------------------------------------------------------ steps 2-4
def process_incoming(incoming_key, project=None, revision=None, supersedes=None,
                     password=None, storage=None, conn=None):
    """Validate a file in the incoming bucket, store it, and split it.
    Returns a dict describing what happened."""
    storage = storage or get_storage()
    conn = conn or db.connect()
    work = Path(tempfile.mkdtemp(prefix="ingest_"))
    try:
        local = str(work / "original.pdf")
        storage.get_file(settings.INCOMING_BUCKET, incoming_key, local)

        # Step 2: validate
        result = validate(local, password=password, unlocked_out=str(work / "unlocked.pdf"))

        if result.status == "waiting_for_password":
            # Leave it in incoming; it is retried once a password is provided.
            db.record_intake(conn, incoming_key, result.status, result.reason)
            return {"status": result.status, "reason": result.reason}

        if result.status == "rejected":
            storage.put_file(settings.QUARANTINE_BUCKET, incoming_key, local,
                             metadata={"reason": result.reason})
            storage.delete(settings.INCOMING_BUCKET, incoming_key)
            db.record_intake(conn, incoming_key, "rejected", result.reason)
            return {"status": "rejected", "reason": result.reason}

        # Step 3: store the raw PDF (the unlocked copy, if it was locked)
        locked_hash = sha256_file(local) if result.unlocked_path else None
        stored = result.unlocked_path or local
        doc_hash = sha256_file(stored)

        existing = db.find_document(conn, doc_hash) or (
            db.find_document(conn, locked_hash) if locked_hash else None)
        if existing:
            storage.delete(settings.INCOMING_BUCKET, incoming_key)
            db.record_intake(conn, incoming_key, "duplicate", f"same as {existing['doc_hash']}")
            if len(db.pages_done(conn, existing["doc_hash"])) < (existing["page_count"] or 0):
                # an earlier split was interrupted: finish it now
                split_document(existing["doc_hash"], storage=storage, conn=conn)
            return {"status": "duplicate", "doc_hash": existing["doc_hash"]}

        raw_key = f"raw/{doc_hash}.pdf"
        storage.put_file(settings.RAW_BUCKET, raw_key, stored,
                         metadata={"original-filename": incoming_key})
        db.insert_document(
            conn, doc_hash=doc_hash, locked_hash=locked_hash,
            original_filename=incoming_key, project=project, revision=revision,
            supersedes=supersedes, page_count=result.page_count,
            status=result.status, reason=result.reason, warnings=result.warnings)
        storage.delete(settings.INCOMING_BUCKET, incoming_key)
        db.record_intake(conn, incoming_key, "stored", doc_hash)

        # Step 4: split
        split_document(doc_hash, storage=storage, conn=conn, local_pdf=stored)
        return {"status": result.status, "doc_hash": doc_hash,
                "page_count": result.page_count, "warnings": result.warnings}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- step 4
# PyMuPDF reports text and drawings in the page's UNROTATED coordinates, but
# plan sets are often stored rotated 90 degrees. Everything is converted to
# the page as it is displayed (same frame as page.rect and the thumbnail).

def _to_list(v, m):
    """PyMuPDF geometry -> plain lists in displayed coordinates."""
    if isinstance(v, pymupdf.Point):
        q = v * m
        return [round(q.x, 2), round(q.y, 2)]
    if isinstance(v, pymupdf.Rect):
        r = pymupdf.Rect(v) * m
        return [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)]
    if isinstance(v, pymupdf.Quad):
        return [_to_list(p, m) for p in (v.ul, v.ur, v.ll, v.lr)]
    if isinstance(v, (tuple, list)):
        return [_to_list(x, m) for x in v]
    if isinstance(v, float):
        return round(v, 2)
    return v


def _drawings_json(page, m):
    out = []
    for d in page.get_drawings():
        out.append({
            "items": [_to_list(item, m) for item in d.get("items", [])],
            "width": d.get("width"),
            "color": d.get("color"),
            "fill": d.get("fill"),
            "layer": d.get("layer"),        # CAD layer name, if the PDF kept them
        })
    return out


def _lines_json(page, m):
    """Text lines with bounding box, font size and reading direction."""
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if not text:
                continue
            dx, dy = line["dir"]
            out.append({"text": text, "bbox": _to_list(pymupdf.Rect(line["bbox"]), m),
                        "size": round(max(s["size"] for s in line["spans"]), 1),
                        "dir": [round(dx * m.a + dy * m.c, 2), round(dx * m.b + dy * m.d, 2)]})
    return out


def put_json(storage, bucket, key, data, compress=False):
    raw = json.dumps(data, separators=(",", ":")).encode()
    storage.put_bytes(bucket, key, gzip.compress(raw, 5) if compress else raw)


def get_json(storage, bucket, key):
    """Reads a JSON file, compressed or not."""
    data = storage.get_bytes(bucket, key)
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return json.loads(data)


def split_document(doc_hash, storage=None, conn=None, local_pdf=None):
    """Save per-page files for every page not already done."""
    storage = storage or get_storage()
    conn = conn or db.connect()
    work = None
    if local_pdf is None:
        work = tempfile.mkdtemp(prefix="split_")
        local_pdf = storage.get_file(settings.RAW_BUCKET, f"raw/{doc_hash}.pdf",
                                     os.path.join(work, "doc.pdf"))
    try:
        done = db.pages_done(conn, doc_hash)
        doc = pymupdf.open(local_pdf)
        for page in doc:                           # one page at a time keeps memory low
            if page.number in done:
                continue
            prefix = f"pages/{doc_hash}/{page.number:04d}"
            m = page.rotation_matrix
            words = [[*_to_list(pymupdf.Rect(w[:4]), m), w[4]] for w in page.get_text("words")]
            lines = _lines_json(page, m)
            n_paths = len(page.get_cdrawings())   # just a count; the linework itself is read
                                                   # later, only for floor plan pages
            area = page.rect.width * page.rect.height
            img_area = sum(pymupdf.Rect(i["bbox"]).get_area() for i in page.get_image_info())
            meta = {
                "page_no": page.number,
                "width_pt": page.rect.width,
                "height_pt": page.rect.height,
                "rotation": page.rotation,
                "n_paths": n_paths,
                "n_words": len(words),
                "n_lines": len(lines),
                "img_coverage": round(min(img_area / area, 1.0), 4) if area else 0,
            }
            thumb = page.get_pixmap(dpi=settings.THUMB_DPI).tobytes("png")
            storage.put_bytes(settings.PAGES_BUCKET, f"{prefix}/thumb.png", thumb)
            put_json(storage, settings.PAGES_BUCKET, f"{prefix}/text.json", words)
            put_json(storage, settings.PAGES_BUCKET, f"{prefix}/lines.json", lines)
            storage.put_bytes(settings.PAGES_BUCKET, f"{prefix}/meta.json",
                              json.dumps(meta).encode())
            _title_ocr(page, meta, doc_hash, storage)
            db.upsert_page(conn, doc_hash=doc_hash, status="split",
                           **{k: v for k, v in meta.items() if k != "n_lines"})
        db.set_document_status(conn, doc_hash, "split")
    finally:
        if work:
            shutil.rmtree(work, ignore_errors=True)


def _title_ocr(page, meta, doc_hash, storage):
    """Pages with no real text (scans, text drawn as shapes): read the title block edge
    with OCR so the sheet number and title can be found. Never stops the split."""
    try:
        from . import ocr
        if not ocr.needs_title_ocr(meta):
            return
        words, lines = [], []
        for band in ocr.title_band(meta):
            w, l = ocr.ocr_page(page, clip=band)
            words += w
            lines += l
        ocr.save(storage, doc_hash, page.number, words, lines, "title")
    except Exception:
        pass


# ---------------------------------------------------------------- linework, on demand
_open_docs = {}


def open_raw(doc_hash, storage=None):
    """The stored original PDF, opened once and kept (at most one at a time)."""
    storage = storage or get_storage()
    if doc_hash not in _open_docs:
        work = tempfile.mkdtemp(prefix="raw_")
        path = storage.get_file(settings.RAW_BUCKET, f"raw/{doc_hash}.pdf", os.path.join(work, "doc.pdf"))
        _open_docs.clear()
        _open_docs[doc_hash] = pymupdf.open(path)
    return _open_docs[doc_hash]


def page_drawings(doc_hash, page_no, storage=None):
    """A page's vector linework in displayed coordinates. Read from the raw PDF the first
    time it's needed (floor plan pages only) and saved, compressed, for next time."""
    storage = storage or get_storage()
    key = f"pages/{doc_hash}/{page_no:04d}/drawings.json"
    if storage.exists(settings.PAGES_BUCKET, key):
        return get_json(storage, settings.PAGES_BUCKET, key)
    page = open_raw(doc_hash, storage)[page_no]
    drawings = _drawings_json(page, page.rotation_matrix)
    put_json(storage, settings.PAGES_BUCKET, key, drawings, compress=True)
    return drawings
