"""Step 5: classify each page.

Reads the per-page files saved by the split (text.json, meta.json) and decides:
  - kind: vector, scanned, hybrid, or blank
  - content type: floor_plan, elevation, section, details, schedules, title_sheet, other
  - sheet number, title, level, scale, room words, confidence

Pass 1 uses general rules on every page. Pages where several clues agree
become "anchors"; the set's profile is learned from them. Pass 2 re-checks
uncertain pages using the profile. Anything still uncertain is flagged for
review (a vision model can be plugged in here later).
"""
import json
import re
from collections import Counter
from pathlib import Path
from statistics import median

from . import db, settings, sheets
from .ingest import get_json
from .ocr import load_text
from .storage import get_storage

CONFIG = Path(__file__).resolve().parents[1] / "config"

# ---------------------------------------------------------------- vocabulary
# Built-in defaults; config/drawing_words.json overrides them so a new firm's
# conventions can be added without changing code.
# ---------------------------------------------------------------- vocabulary
_DEFAULT_TYPE_WORDS = [
    ("title_sheet", ["COVER", "TITLE SHEET", "SHEET INDEX", "DRAWING INDEX", "DRAWING LIST", "INDEX OF DRAWINGS"]),
    ("schedules", ["SCHEDULE"]),
    ("details", ["DETAIL"]),
    ("section", ["SECTION"]),
    ("elevation", ["ELEVATION"]),
    ("floor_plan", ["PLAN"]),
]
# Plans that are not floor plans
_DEFAULT_NOT_FLOOR_PLAN = ["REFLECTED", "CEILING", "RCP", "DEMO", "DEMOLITION", "ENLARGED", "FURNITURE",
                  "ROOF", "SITE", "FOUNDATION", "FRAMING", "ELECTRICAL", "LIGHTING", "POWER",
                  "PLUMBING", "MECHANICAL", "HVAC", "FIRE", "LIFE SAFETY", "KEY PLAN", "PARTIAL",
                  "PHASING", "EQUIPMENT", "FOOD SERVICE", "SIGNAGE", "FINISH", "EGRESS", "CODE",
                  "GRADING", "LANDSCAPE", "UTILITY", "PAVING", "STORMWATER", "EROSION", "SURVEY",
                  "TOPOGRAPHIC", "LAYOUT PLAN", "PARKING"]
_DEFAULT_SERIES = {"0": "title_sheet", "1": "floor_plan", "2": "elevation", "3": "section",
          "4": "enlarged", "5": "details", "6": "schedules"}
_DEFAULT_ORDINALS = {"BASEMENT": -1, "CELLAR": -1, "LOWER": 0, "GROUND": 1, "FIRST": 1, "MAIN": 1,
            "SECOND": 2, "THIRD": 3, "FOURTH": 4, "FIFTH": 5, "SIXTH": 6, "SEVENTH": 7,
            "EIGHTH": 8, "NINTH": 9, "TENTH": 10}

_DEFAULT_LEVEL_PATTERNS = [r"\b(?:LEVEL|FLOOR|LVL)\s*(\d{1,2})\b"]


def _load_words():
    path = CONFIG / "drawing_words.json"
    cfg = json.loads(path.read_text()) if path.exists() else {}
    type_words = cfg.get("type_words")
    return {
        "type_words": [(k, [w.upper() for w in v]) for k, v in type_words.items()] if type_words
        else _DEFAULT_TYPE_WORDS,
        "not_floor_plan": [w.upper() for w in cfg.get("not_floor_plan", _DEFAULT_NOT_FLOOR_PLAN)],
        "series": cfg.get("sheet_series", _DEFAULT_SERIES),
        "ordinals": {k.upper(): int(v) for k, v in cfg.get("level_ordinals", _DEFAULT_ORDINALS).items()},
        "level_patterns": [re.compile(p, re.I) for p in cfg.get("level_patterns", _DEFAULT_LEVEL_PATTERNS)],
        "engineering_prefixes": tuple(cfg.get("engineering_prefixes", sheets.NON_ARCH)),
    }


_WORDS = _load_words()
TYPE_WORDS = _WORDS["type_words"]
NOT_FLOOR_PLAN = _WORDS["not_floor_plan"]
SERIES = _WORDS["series"]
ORDINALS = _WORDS["ordinals"]
LEVEL_PATTERNS = _WORDS["level_patterns"]
sheets.NON_ARCH = _WORDS["engineering_prefixes"]

SHEET_RE = sheets.SHEET_RE


def load_room_words():
    data = json.loads((CONFIG / "room_keywords.json").read_text())
    return {w for k, words in data.items() if not k.startswith("_") for w in words}


# ---------------------------------------------------------------- text helpers
def group_lines(words):
    """Group words [x0, y0, x1, y1, text] into lines of text, left to right."""
    words = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines = []
    for w in words:
        h = max(w[3] - w[1], 1)
        yc = (w[1] + w[3]) / 2
        for line in lines:
            lh = line["y1"] - line["y0"]
            if abs(yc - (line["y0"] + line["y1"]) / 2) < 0.5 * max(h, lh) and 0 <= w[0] - line["x1"] < 2.5 * h:
                line["words"].append(w)
                line["x1"] = max(line["x1"], w[2])
                line["y0"], line["y1"] = min(line["y0"], w[1]), max(line["y1"], w[3])
                break
        else:
            lines.append({"words": [w], "x0": w[0], "y0": w[1], "x1": w[2], "y1": w[3]})
    for line in lines:
        line["text"] = " ".join(w[4] for w in sorted(line["words"], key=lambda w: w[0]))
        line["height"] = median(w[3] - w[1] for w in line["words"])
    return lines


def parse_scale(text):
    """Returns (N, label) where real size = drawn size x N, or (None, label) for NTS."""
    t = text.upper().replace("\u2019", "'").replace("\u201d", '"').replace("\u2032", "'").replace("\u2033", '"')
    if re.search(r"\bN\.?T\.?S\.?\b|NOT TO SCALE", t):
        return None, "NTS"
    if "FULL SIZE" in t:
        return 1.0, "FULL SIZE"
    if "HALF SIZE" in t:
        return 2.0, "HALF SIZE"
    m = re.search(r"\b1\s*:\s*(\d{1,4})\b", t)
    if m:
        return float(m.group(1)), f"1:{m.group(1)}"
    # imperial: 1/4" = 1'-0", 1-1/2" = 1'-0", 3" = 1'-0"
    # inch/foot marks: OCR often reads " as ' * or °, and = as -
    m = re.search(r"(\d+)?(?:[-\s]?(\d+)/(\d+))?\s*[\"'*°]?\s*[=\-–]\s*1\s*['*°]\s*-?\s*0\s*['\"*°]?", t)
    if m and (m.group(1) or m.group(2)):
        inches = float(m.group(1) or 0)
        if m.group(2):
            inches += float(m.group(2)) / float(m.group(3))
        if inches > 0:
            return 12.0 / inches, m.group(0).strip()
    return None, None


def parse_level(title):
    t = title.upper().strip()
    if re.fullmatch(r"\d{1,2}", t):
        return f"Level {int(t)}", int(t)
    for pat in LEVEL_PATTERNS:
        m = pat.search(t)
        if m:
            n = int(m.group(1))
            return f"Level {n}", n
    for word, n in ORDINALS.items():
        if re.search(rf"\b{word}\b", t):
            name = {-1: "Basement", 0: "Lower Level"}.get(n, f"Level {n}")
            return name, n
    return None, None


def sheet_series(sheet_number):
    return sheets.series(sheet_number)


def content_from_title(title):
    t = title.upper()
    for ctype, words in TYPE_WORDS:
        if any(re.search(rf"\b{re.escape(w)}S?\b", t) for w in words):
            if ctype == "floor_plan" and any(re.search(rf"\b{re.escape(w)}\b", t) for w in NOT_FLOOR_PLAN):
                return "other_plan"
            return ctype
    return None


# ---------------------------------------------------------------- pass 1
def page_kind(meta):
    if meta["n_paths"] == 0 and meta["n_words"] == 0 and meta["img_coverage"] < 0.05:
        return "blank"
    if meta["img_coverage"] > 0.8 and meta["n_paths"] < 50:
        return "scanned"
    if meta["img_coverage"] > 0.3 and meta["n_paths"] < 2000:
        return "hybrid"
    return "vector"


def find_sheet_number(lines_or_words, width, height, region=None):
    """Kept for callers that pass word lists; uses sheets.find_sheet_number."""
    lines = [l if isinstance(l, dict) else {"text": l[4], "bbox": l[:4], "size": l[3] - l[1], "dir": [1, 0]}
             for l in lines_or_words]
    sheet, bbox = sheets.find_sheet_number(lines, width, height)
    return (sheet, [sheets.center(bbox)[0] / width, sheets.center(bbox)[1] / height]) if bbox else (None, None)


def is_plan_view(view):
    """A drawing on the sheet that is a floor plan: named as a plan or after a level."""
    kind = content_from_title(view["name"]) if view["name"] else None
    if kind == "other_plan":
        return False
    level, _ = parse_level(view["name"]) if view["name"] else (None, None)
    if kind not in (None, "floor_plan"):
        return False
    if kind is None and level is None:
        return False
    return bool(view["scale_n"]) and 40 <= view["scale_n"] <= 500


def classify_page(meta, words, lines, room_words, index, template, profile=None):
    W, H = meta["width_pt"], meta["height_pt"]
    notes = []
    kind = page_kind(meta)

    sheet, sheet_bbox = sheets.find_sheet_number(lines, W, H)
    views, scale_ids = sheets.find_views(lines, sheet_bbox, W, H, parse_scale)
    title = sheets.sheet_title(lines, sheet, sheet_bbox, W, H, template, scale_ids)
    if not title and sheet and sheet in index:
        title = index[sheet]
    from_title = content_from_title(title) if title else None
    from_index = content_from_title(index[sheet]) if sheet and sheet in index else None

    plan_views = [v for v in views if is_plan_view(v)]
    for v in plan_views:
        v["level"], v["level_order"] = parse_level(v["name"])

    found_rooms = sorted({wd[4].strip(".,:").upper() for wd in words} & room_words)
    room_numbers = [wd[4] for wd in words if re.fullmatch(r"\d{3}[A-Z]?", wd[4])]
    letter, digit = sheets.series(sheet)

    # Score the floor plan decision from independent clues
    score, clues = 0.0, []
    if from_title == "floor_plan":
        score += 0.5; clues.append(f"title '{title}' says floor plan")
    if from_title == "other_plan":
        notes.append(f"plan, but not a floor plan: '{title}'")
    if from_index == "floor_plan":
        score += 0.2; clues.append("sheet index lists it as a floor plan")
    if plan_views:
        score += 0.2; clues.append("drawings: " + ", ".join(f"{v['name']} ({v['scale_text']})" for v in plan_views))
    if len(found_rooms) >= 2:
        score += 0.1; clues.append(f"room names: {', '.join(found_rooms[:5])}")
    series_hint = (profile or {}).get("plan_series")
    if series_hint and [letter, digit] == list(series_hint):
        score += 0.1; clues.append(f"sheet {sheet} is in this set's floor plan series")

    engineering = sheets.is_engineering(sheet) and not re.search(r"\bFLOOR PLANS?\b", title.upper())
    if engineering and score > 0:
        notes.append(f"sheet {sheet} is an engineering discipline sheet, not an architectural floor plan")
    if sheets.is_index_page(lines):
        content = "title_sheet"
    elif from_title == "other_plan" or from_index == "other_plan" and from_title is None or engineering:
        content = "other"
    elif from_title and from_title != "floor_plan":
        content = from_title
    elif score >= 0.5:
        content = "floor_plan"
    elif from_index and from_index != "floor_plan":
        content = from_index
    else:
        content = "other"

    if content == "floor_plan":
        confidence = min(1.0, score)
    else:
        confidence = 0.9 if from_title else 0.7 if from_index else 0.4

    # Level and scale for the page: from its floor plan drawings, else the title
    level = level_order = scale_n = scale_text = None
    if plan_views:
        main = max(plan_views, key=lambda v: (v["level"] is not None, -v["scale_n"]))
        level, level_order = main["level"], main["level_order"]
        scale_n, scale_text = main["scale_n"], main["scale_text"]
    if level is None and title:
        level, level_order = parse_level(title)
    if scale_n is None:
        plan_sized = [v for v in views if v["scale_n"] and 40 <= v["scale_n"] <= 500]
        if plan_sized:
            scale_n, scale_text = plan_sized[0]["scale_n"], plan_sized[0]["scale_text"]
        elif any(v["scale_text"] == "NTS" for v in views):
            scale_text = "NTS"

    if content == "floor_plan":
        if not plan_views:
            notes.append("no captioned floor plan drawing found; using the whole sheet")
        if level is None:
            notes.append("floor plan with no level in its title")
        if scale_n is None:
            notes.append("no scale found" if scale_text != "NTS" else "drawing is not to scale")
    if kind in ("scanned", "hybrid"):
        notes.append(f"{kind} page: text and lines may be missing until OCR/image extraction is built")

    return {
        "kind": kind, "content_type": content, "sheet_number": sheet, "title": title,
        "level": level, "level_order": level_order, "scale_text": scale_text, "scale_n": scale_n,
        "room_words": found_rooms, "room_numbers": room_numbers, "confidence": round(confidence, 2),
        "is_anchor": int(content == "floor_plan" and len(clues) >= 3), "clues": clues, "notes": notes,
        "views": [{k: v[k] for k in ("name", "level", "level_order", "scale_n", "scale_text", "bbox")}
                  for v in plan_views] if content == "floor_plan" else [],
        "captions": [v["bbox"] for v in views],
        "title_block": _title_block_box(lines, sheet_bbox, W, H),
        "_sheet_bbox": sheet_bbox, "_title_block": [sheet_bbox, W, H],
    }


def _title_block_box(lines, sheet_bbox, W, H):
    """Area to leave out when reading drawings: the title block strip or band."""
    if not sheet_bbox:
        return None
    sx0, sy0, sx1, sy1 = sheet_bbox
    if (sx0 + sx1) / 2 > 0.8 * W:
        return [sx0 - 0.04 * W, 0, W, H]
    return [0.45 * W, sy0 - 0.15 * H, W, H]


# ---------------------------------------------------------------- suggestions
def level_from_room_numbers(numbers):
    """Rooms 201, 202, 215 -> Level 2. Needs at least two rooms agreeing."""
    digits = Counter(n[0] for n in numbers if n[0] != "0")
    if not digits:
        return None
    digit, count = digits.most_common(1)[0]
    if count >= 2 and count / sum(digits.values()) >= 0.6:
        return int(digit)
    return None


def level_from_sheet(sheet):
    """A-101 -> Level 1, A-102 -> Level 2 (common, not universal)."""
    m = re.match(r"^[A-Z]{1,2}[-.]?1\.?(\d{2})$", sheet or "")
    if m and 1 <= int(m.group(1)) <= 20:
        return int(m.group(1))
    return None


def add_suggestions(results):
    """Fill suggested_level / suggested_scale for every page, with the reason."""
    plan_scales = Counter((r["scale_text"], r["scale_n"]) for r in results
                          if r["content_type"] == "floor_plan" and r["scale_n"])
    any_plan_scales = Counter((r["scale_text"], r["scale_n"]) for r in results
                              if r["scale_n"] and 48 <= r["scale_n"] <= 200)
    common = (plan_scales or any_plan_scales).most_common(1)
    for r in results:
        if r["level"]:
            r["suggested_level"], r["level_reason"] = r["level"], "from the drawing title"
        elif (n := level_from_room_numbers(r["room_numbers"])):
            nums = ", ".join(sorted(set(r["room_numbers"]))[:3])
            r["suggested_level"], r["level_reason"] = f"Level {n}", f"from room numbers {nums}"
        elif (n := level_from_sheet(r["sheet_number"])):
            r["suggested_level"], r["level_reason"] = f"Level {n}", f"from sheet number {r['sheet_number']}"
        else:
            r["suggested_level"], r["level_reason"] = None, None

        if r["scale_n"]:
            r["suggested_scale"], r["scale_reason"] = r["scale_text"], "from the scale label"
        elif common:
            r["suggested_scale"] = common[0][0][0]
            r["scale_reason"] = "same scale as the other floor plans" if plan_scales else "most common plan scale in the set"
        else:
            r["suggested_scale"], r["scale_reason"] = None, None


# ---------------------------------------------------------------- profile
def learn_profile(results):
    """Patterns from pages the rules were sure about: the set's floor plan series."""
    anchors = [r for r in results if r["is_anchor"]]
    if not anchors:
        return None
    profile = {}
    series = Counter(tuple(sheets.series(r["sheet_number"])) for r in anchors if r["sheet_number"])
    if series:
        profile["plan_series"] = list(series.most_common(1)[0][0])
    scales = Counter(r["scale_n"] for r in anchors if r["scale_n"])
    if scales:
        profile["plan_scale_n"] = scales.most_common(1)[0][0]
    return profile


def words_to_lines(words):
    """For pages split before lines.json existed: rebuild lines from words."""
    return [{"text": l["text"], "bbox": [l["x0"], l["y0"], l["x1"], l["y1"]], "size": l["height"], "dir": [1, 0]}
            for l in group_lines(words)]


# ---------------------------------------------------------------- run
def classify_document(doc_hash, storage=None, conn=None):
    storage = storage or get_storage()
    conn = conn or db.connect()
    room_words = load_room_words()
    pages = conn.execute("SELECT page_no FROM pages WHERE doc_hash = ? ORDER BY page_no",
                         (doc_hash,)).fetchall()

    loaded = []
    for row in pages:
        prefix = f"pages/{doc_hash}/{row['page_no']:04d}"
        meta = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/meta.json")
        words, lines = load_text(storage, doc_hash, row["page_no"])     # real text + any OCR text
        if lines is None:
            lines = words_to_lines(words)
        loaded.append((meta, words, lines))

    # Sheet index from whichever page has the longest one (usually the cover)
    index = {}
    for _, _, lines in loaded:
        found = sheets.parse_sheet_index(lines)
        if len(found) > len(index):
            index = found

    # Title block template: text repeated in the title block of most sheets
    area_texts = []
    for meta, _, lines in loaded:
        W, H = meta["width_pt"], meta["height_pt"]
        _, sbox = sheets.find_sheet_number(lines, W, H)
        area_texts.append(sheets.title_area_texts(lines, sbox, W, H))
    template = sheets.template_texts(area_texts)

    # Pass 1
    results = [classify_page(m, w, l, room_words, index, template) for m, w, l in loaded]
    for r in results:
        r["method"] = "rules"

    # Learn the set's profile, then pass 2 on uncertain pages
    profile = learn_profile(results)
    if profile:
        for i, r in enumerate(results):
            if r["confidence"] < settings.REVIEW_CONFIDENCE:
                again = classify_page(*loaded[i], room_words, index, template, profile)
                if again["confidence"] > r["confidence"]:
                    again["method"] = "profile"
                    results[i] = again

    add_suggestions(results)

    # Manual review choices win over the rules; blank level/scale use the suggestions
    overrides = db.get_overrides(conn, doc_hash)
    for (meta, _, _), r in zip(loaded, results):
        o = overrides.get(meta["page_no"])
        if not o:
            continue
        r["content_type"] = o["content_type"]
        r["method"] = "review"
        r["confidence"] = 1.0
        r["clues"] = ["set by manual review"]
        r["notes"] = [n for n in r["notes"] if "needs review" not in n]
        if o["content_type"] == "floor_plan":
            r["views"] = []                 # reviewed pages are read as one whole-sheet drawing
            level = o["level"] or r["suggested_level"]
            if level:
                name, order = parse_level(level)
                r["level"], r["level_order"] = (name or level.strip()), order
            scale = o["scale_text"] or (None if r["scale_n"] else r["suggested_scale"])
            if scale:
                n, label = parse_scale(scale)
                r["scale_n"], r["scale_text"] = n, label or scale
                r["scale_from"] = "user" if o["scale_text"] else "other plans"

    out = []
    for (meta, _, _), r in zip(loaded, results):
        if r["confidence"] < settings.REVIEW_CONFIDENCE and r["content_type"] in ("floor_plan", "other"):
            r["notes"].append("uncertain: needs review")
        db.save_page_class(
            conn, doc_hash=doc_hash, page_no=meta["page_no"], kind=r["kind"],
            content_type=r["content_type"], sheet_number=r["sheet_number"], title=r["title"],
            level=r["level"], level_order=r["level_order"], scale_text=r["scale_text"],
            scale_n=r["scale_n"], room_words=r["room_words"], confidence=r["confidence"],
            is_anchor=r["is_anchor"], method=r["method"], notes=r["clues"] + r["notes"])
        out.append({"page_no": meta["page_no"], **{k: v for k, v in r.items() if not k.startswith("_")}})
    return {"pages": out, "profile": profile, "sheet_index": index,
            "title_blocks": {meta["page_no"]: r["_title_block"] for (meta, _, _), r in zip(loaded, results)}}
