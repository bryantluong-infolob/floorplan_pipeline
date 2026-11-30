"""OCR for pages whose text isn't stored as real text: scans, and CAD exports that draw
their text as shapes (AutoCAD SHX fonts). Uses RapidOCR (PaddleOCR models on ONNX,
installed with pip; no system packages). Works with the current `rapidocr` package
(any Python version; downloads its models, ~15 MB, the first time it runs) and the
older `rapidocr_onnxruntime` (Python up to 3.12).

OCR is slow (~10-15 s per full sheet), so it only runs where text is missing:
  - title block edge of pages with (almost) no real text, during ingestion, so sheet
    numbers and titles can be read
  - the whole page, for floor plan pages that are missing their scale or room labels,
    during standardizing
Results are saved next to the page (ocr_words.json, ocr_lines.json) and merged with the
page's real text by load_text(); OCR text that duplicates real text is dropped.
"""
import re

import numpy as np

from . import settings
from .ingest import get_json, put_json

_engine = None
OCR_DPI = 100


def engine():
    global _engine
    if _engine is None:
        try:
            import logging
            from rapidocr import RapidOCR                    # current package, any Python
            logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        except ImportError:
            from rapidocr_onnxruntime import RapidOCR        # older package, Python <= 3.12
        _engine = RapidOCR()
    return _engine


def _run(img):
    """[(box, text, score)] from either RapidOCR version."""
    out = engine()(img)
    if isinstance(out, tuple):                                # rapidocr_onnxruntime: (result, timings)
        return out[0] or []
    if getattr(out, "txts", None) is None:                     # rapidocr >= 2: RapidOCROutput
        return []
    return list(zip([b.tolist() for b in out.boxes], out.txts, [float(s) for s in out.scores]))


def clean(text):
    """Common OCR confusions in drawings: primes and stars for feet/inch marks."""
    t = text.replace("′", "'").replace("’", "'").replace("‘", "'").replace("″", '"').replace("−", "-")
    t = t.replace("“", '"').replace("”", '"')
    t = re.sub(r"(\d)\*", r'\1"', t)                 # 3/16* -> 3/16"
    t = re.sub(r"(\d)°", r'\1"', t)                  # 1'0° -> 1'0"
    return t.strip()


def ocr_page(page, clip=None, dpi=OCR_DPI):
    """OCR a PyMuPDF page (optionally a displayed-coordinate rectangle of it).
    Returns (words, lines) in displayed PDF points, same format as text.json/lines.json."""
    import pymupdf
    rect = pymupdf.Rect(clip) if clip else page.rect
    pix = page.get_pixmap(dpi=dpi, clip=rect)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    result = _run(np.ascontiguousarray(img))
    s = 72.0 / dpi
    words, lines = [], []
    for box, text, score in result:
        if score < 0.5 or not text.strip():
            continue
        text = clean(text)
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        x0, y0 = rect.x0 + min(xs) * s, rect.y0 + min(ys) * s
        x1, y1 = rect.x0 + max(xs) * s, rect.y0 + max(ys) * s
        vertical = (y1 - y0) > 2.5 * (x1 - x0) and len(text) > 2
        lines.append({"text": text, "bbox": [x0, y0, x1, y1], "size": round(((x1 - x0) if vertical else (y1 - y0)) * 0.8, 1),
                      "dir": [0, -1] if vertical else [1, 0], "ocr": True})
        # split the line into words, giving each a share of the box by its length
        parts = text.split()
        total = sum(len(p) for p in parts) + max(len(parts) - 1, 0)
        pos = 0
        for p in parts:
            a, b = pos / total, (pos + len(p)) / total
            if vertical:
                words.append([x0, y1 - b * (y1 - y0), x1, y1 - a * (y1 - y0), p])
            else:
                words.append([x0 + a * (x1 - x0), y0, x0 + b * (x1 - x0), y1, p])
            pos += len(p) + 1
    return words, lines


def needs_title_ocr(meta):
    """A page with (almost) no real text: a scan, or text drawn as shapes."""
    return meta.get("n_words", 0) < 20 and (meta.get("n_paths", 0) > 200 or meta.get("img_coverage", 0) > 0.5)


def title_band(meta):
    """The outer band where title blocks sit: right 22% and bottom 18% of the sheet."""
    W, H = meta["width_pt"], meta["height_pt"]
    return [[0.78 * W, 0, W, H], [0, 0.82 * H, 0.78 * W, H]]


def save(storage, doc_hash, page_no, words, lines, scope):
    prefix = f"pages/{doc_hash}/{page_no:04d}"
    put_json(storage, settings.PAGES_BUCKET, f"{prefix}/ocr_words.json", words)
    put_json(storage, settings.PAGES_BUCKET, f"{prefix}/ocr_lines.json", lines)
    put_json(storage, settings.PAGES_BUCKET, f"{prefix}/ocr_scope.json", {"scope": scope})


def ocr_scope(storage, doc_hash, page_no):
    try:
        return get_json(storage, settings.PAGES_BUCKET, f"pages/{doc_hash}/{page_no:04d}/ocr_scope.json")["scope"]
    except Exception:
        return None


def _inside(b, boxes):
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return any(o[0] - 1 <= cx <= o[2] + 1 and o[1] - 1 <= cy <= o[3] + 1 for o in boxes)


def load_text(storage, doc_hash, page_no):
    """A page's words and lines: real text plus any OCR text that doesn't duplicate it."""
    prefix = f"pages/{doc_hash}/{page_no:04d}"
    words = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/text.json")
    try:
        lines = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/lines.json")
    except Exception:
        lines = None
    try:
        o_words = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/ocr_words.json")
        o_lines = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/ocr_lines.json")
    except Exception:
        return words, lines
    real = [w[:4] for w in words]
    words = words + [w for w in o_words if not _inside(w, real)]
    if lines is not None:
        real_l = [l["bbox"] for l in lines]
        lines = lines + [l for l in o_lines if not _inside(l["bbox"], real_l)]
    return words, lines
