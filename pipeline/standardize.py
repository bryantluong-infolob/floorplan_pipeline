"""The standardizer: steps 5, 7, 9 and 10. The cost estimate (step 12) is separate.

  standardize(doc_hash) runs:
    5.  classify every page
    7.  extract each floor plan page (vector pages for now)
    9.  assemble floors into one building (order, heights, repeated floors)
    10. check the standard file (schema, geometry, confidence)
  and stores the result. It does not estimate costs.

  estimate_document(doc_hash) runs step 12 on the stored standard file,
  only when asked.

Outputs go to the output bucket:
    standard/{doc_hash}.json        the standard building file
    standard/{doc_hash}.review.json what needs a person to look at it
    estimates/{doc_hash}/estimate.json|txt   (only after estimate_document)
"""
import json
import re
import math
from pathlib import Path

import jsonschema

from . import db, settings
from .classify import classify_document, load_room_words
from .cost.estimate import estimate, format_table
from .extract_vector import clip_page, drawing_regions, extract_floor, region_for_caption
from .ingest import get_json, open_raw, page_drawings
from .ocr import load_text
from .storage import get_storage

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "floor_plan_schema.json"


# ---------------------------------------------------------------- step 9
def signature(floor):
    """Rounded description of a floor, used to spot identical repeated floors."""
    walls = sorted((tuple(round(c, 1) for c in w["start"] + w["end"]), round(w["thickness"], 2)) for w in floor["walls"])
    opens = sorted((o["type"], round(o["width"], 2)) for o in floor["openings"])
    rooms = sorted((r["name"], round(_area(r["outline"]), 0)) for r in floor["rooms"])
    return walls, opens, rooms


def _area(pts):
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2


ELEV_RE = re.compile(r"^(?:EL\.?|ELEV\.?|T\.?O\.?\w*\.?)?\s*[+]?\s*(\d{1,4})\s*'\s*-?\s*(\d{1,2})?(?:\s+(\d)/(\d{1,2}))?\s*\"?$"
                     r"|^[+]?\s*0\s*\"$", re.I)
LEVEL_HEAD_RE = re.compile(r"^(LEVEL\s*\d{1,2}|(?:FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|GROUND|MAIN|LOWER|BASEMENT)"
                           r"(?:\s+FLOOR)?|ROOF|T\.?O\.?\s*ROOF|TOP OF ROOF)$", re.I)


def parse_elevation(text):
    """"12' - 0"" / "EL. 112'-6"" / "0"" -> metres."""
    t = text.strip().replace("’", "'").replace("”", '"')
    m = ELEV_RE.match(t)
    if not m:
        return None
    if m.group(1) is None:
        return 0.0
    feet, inches = int(m.group(1)), int(m.group(2) or 0)
    frac = int(m.group(3)) / int(m.group(4)) if m.group(3) else 0
    return (feet * 12 + inches + frac) * 0.0254 if inches < 12 else None


def read_level_heights(doc_hash, storage, page_count, sheet_numbers=None):
    """Level heads on elevations and sections ("LEVEL 2" over "12' - 0"") -> {level: metres}.
    Levels are named like the floors ("Level 2"); "Roof" is kept for the top floor's height."""
    from collections import Counter, defaultdict
    from .classify import parse_level
    from .sheets import is_engineering
    seen = defaultdict(Counter)
    sheet_numbers = sheet_numbers or {}
    for i in range(page_count):
        # architectural sheets carry the finished floor levels; structural ones often give
        # top of steel instead, so they count much less
        page_weight = 0.2 if is_engineering(sheet_numbers.get(i)) else 1.0
        try:
            lines = get_json(storage, settings.PAGES_BUCKET, f"pages/{doc_hash}/{i:04d}/lines.json")
        except Exception:
            continue
        for l in lines:
            name = l["text"].strip().upper()
            if not LEVEL_HEAD_RE.match(name):
                continue
            size = l.get("size") or 8
            x0, y0, x1, y1 = l["bbox"]
            for o in lines:                                  # the height printed just below the name
                ox0, oy0 = o["bbox"][0], o["bbox"][1]
                if o is l or not (-0.5 * size <= oy0 - y1 <= 2.5 * size) or abs(ox0 - x0) > 6 * size:
                    continue
                v = parse_elevation(o["text"])
                if v is not None:
                    key = "Roof" if "ROOF" in name else (parse_level(name)[0] or name.title())
                    name_weight = 1.0 if name.startswith("LEVEL") or "ROOF" in name else 0.5
                    seen[key][round(v, 3)] += page_weight * name_weight
                    break
    heights = {k: c.most_common(1)[0][0] for k, c in seen.items()}
    if heights and "Level 1" not in heights and any(k.startswith("Level ") for k in heights):
        heights["Level 1"] = 0.0                     # ground floor at zero when only upper levels are marked
    return heights


def assemble(floors, notes, level_heights=None):
    """floors: list of (level_order, floor dict, confidence). Returns floors in order with elevations.
    level_heights: {level name: elevation in metres} read from elevations/sections."""
    # one floor per level: keep the most confident page
    by_level = {}
    for order, floor, conf in floors:
        key = floor["level"]
        if key in by_level:
            notes.append(f"two floor plans found for {key}; kept sheet "
                         f"{(floor if conf > by_level[key][2] else by_level[key][1])['source_sheet']}")
            if conf <= by_level[key][2]:
                continue
        by_level[key] = (order, floor, conf)
    ordered = sorted(by_level.values(), key=lambda f: (f[0] is None, f[0] if f[0] is not None else 0))

    out, seen, elevation = [], [], 0.0
    below_ground = sum(1 for order, _, _ in ordered if order is not None and order < 1)
    elevation = -settings.DEFAULT_FLOOR_HEIGHT_M * below_ground
    lh = level_heights or {}
    known = sorted(v for v in lh.values())
    base = lh.get(ordered[0][1]["level"]) if ordered else None
    from_drawings = 0
    for order, floor, _ in ordered:
        mine = lh.get(floor["level"])
        above = min((v for v in known if mine is not None and v > mine + 0.5), default=None)
        if mine is not None and base is not None and above is not None:
            floor["elevation"] = round(mine - base, 3) + 0.0
            floor["height"] = round(above - mine, 3)
            from_drawings += 1
        else:
            floor["elevation"] = round(elevation, 3) + 0.0
            floor["height"] = settings.DEFAULT_FLOOR_HEIGHT_M
        elevation = floor["elevation"] + floor["height"]
        sig = signature(floor)
        match = next((lvl for s, lvl in seen if s == sig), None)
        if match:
            floor.update(same_as=match, walls=[], openings=[], rooms=[], junctions=[])
        else:
            seen.append((sig, floor["level"]))
        out.append(floor)
    if out and from_drawings:
        notes.append(f"floor heights read from the elevations/sections for {from_drawings} of {len(out)} floors"
                     + ("" if from_drawings == len(out) else f"; the rest use the {settings.DEFAULT_FLOOR_HEIGHT_M} m default"))
    elif out:
        notes.append(f"floor-to-floor height {settings.DEFAULT_FLOOR_HEIGHT_M} m is a default "
                     f"(no level heights found on elevations or sections)")
        if len(out) > 1:
            notes.append("floors are aligned by their lower-left corners (column grid alignment isn't built yet)")
    return out


# ---------------------------------------------------------------- step 10
def check(building):
    """Returns a list of problems. Empty list = passed."""
    problems = []
    try:
        jsonschema.validate(building, json.loads(SCHEMA.read_text()))
    except jsonschema.ValidationError as e:
        return [f"format: {e.message} at {'/'.join(map(str, e.absolute_path))}"]

    tops = []
    for f in building["floors"]:
        tops.append((f["elevation"], f["elevation"] + f["height"], f["level"]))
        walls = {w["id"]: w for w in f["walls"]}
        for w in f["walls"]:
            if math.dist(w["start"], w["end"]) <= 0:
                problems.append(f"{f['level']} wall {w['id']} has no length")
        for o in f["openings"]:
            w = walls.get(o["wall_id"])
            if w is None:
                problems.append(f"{f['level']} {o['type']} {o['id']} points to missing wall {o['wall_id']}")
            elif o["offset"] + o["width"] > math.dist(w["start"], w["end"]) + 0.01:
                problems.append(f"{f['level']} {o['type']} {o['id']} doesn't fit inside wall {w['id']}")
        if f.get("same_as") is None and not f["walls"]:
            problems.append(f"{f['level']} has no walls")
    tops.sort()
    for (a0, a1, la), (b0, b1, lb) in zip(tops, tops[1:]):
        if b0 < a1 - 0.01:
            problems.append(f"{la} and {lb} overlap in height")
    return problems


def low_confidence(building):
    items = []
    for f in building["floors"]:
        # on a corrected floor, what you marked fine or changed has confidence 1.0; the rest is
        # still unchecked
        for group in ("walls", "openings", "rooms"):
            for e in f[group]:
                if e["confidence"] < settings.REVIEW_CONFIDENCE:
                    label = e.get("name") or e.get("type") or "wall"
                    items.append(f"{f['level']} {label} {e['id']} (confidence {e['confidence']})")
    return items


# ---------------------------------------------------------------- run
def standardize(doc_hash, storage=None, conn=None, progress=None):
    storage = storage or get_storage()
    conn = conn or db.connect()
    doc = db.get_document(conn, doc_hash)
    notes, floors, sources = [], [], []
    room_words = load_room_words()

    # OCR failures from splitting (title blocks of pages without real text)
    for page_no in range(len(db.pages_done(conn, doc_hash))):
        key = f"pages/{doc_hash}/{page_no:04d}/ocr_error.json"
        if storage.exists(settings.PAGES_BUCKET, key):
            err = get_json(storage, settings.PAGES_BUCKET, key)
            notes.append(f"page {page_no + 1}: OCR of the title block failed ({err['error']}), so its "
                         f"sheet number and title may be missing")

    progress = progress or (lambda *a, **kw: None)
    # Step 5
    progress("Finding the floor plans", phase="classify")
    classes = classify_document(doc_hash, storage=storage, conn=conn)
    # Floor plans whose scale or room labels are missing are usually drawn with text as
    # shapes (or scanned): read them with OCR, then classify again with that text.
    if _ocr_floor_plans(doc_hash, classes, storage, notes):
        classes = classify_document(doc_hash, storage=storage, conn=conn)
    plan_pages = [p for p in classes["pages"] if p["content_type"] == "floor_plan"]
    window_families = _learn_window_codes(doc_hash, storage, classes, plan_pages, notes)
    possibly_missed = missed_plan_candidates(classes)
    partials = partial_plan_pages(classes)
    n_read = len(plan_pages) + len(partials)

    # Step 7
    for n_plan, p in enumerate(plan_pages, 1):
        progress(f"Reading floor plan {p.get('sheet_number') or 'page ' + str(p['page_no'] + 1)}",
                 n_plan, n_read, phase="read")
        page = f"page {p['page_no'] + 1} ({p['sheet_number'] or 'no sheet number'})"
        if p["kind"] != "vector":
            notes.append(f"{page} is {p['kind']}; scanned extraction isn't built yet, so it was skipped")
            continue
        if not p["scale_n"]:
            notes.append(f"{page} has no usable scale; skipped")
            continue
        prefix = f"pages/{doc_hash}/{p['page_no']:04d}"
        meta = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/meta.json")
        words, page_lines = load_text(storage, doc_hash, p["page_no"])
        from .classify import parse_scale
        sheet_scales = sorted({v for v in (parse_scale(l["text"])[0] for l in (page_lines or [])) if v and 4 <= v <= 400})
        drawings = page_drawings(doc_hash, p["page_no"], storage=storage)
        views = [v for v in p.get("views", []) if v.get("scale_n")]
        if views:
            # Several drawings can share a sheet (often at different scales): read each one
            # inside its own area.
            # Two ways of finding each drawing's area: leaving long lines out of the grouping
            # (they often bridge neighbouring drawings) or keeping them (a clean drawing's
            # long exterior walls). Each drawing keeps whichever area gives more walls.
            region_sets = [drawing_regions(drawings, meta["width_pt"], meta["height_pt"],
                                           exclude=p.get("title_block"), captions=p.get("captions", []),
                                           max_len_frac=f) for f in (0.18, 0.6)]
            for v in views:
                label = f"{page} drawing '{v['name']}'"
                level = v["level"] or p["level"] or f"Unknown level (sheet {p['sheet_number'] or p['page_no'] + 1})"
                boxes = []
                for regions in region_sets:
                    box = region_for_caption(regions, v["bbox"])
                    if box and box not in boxes:
                        boxes.append(box)
                if not boxes:
                    notes.append(f"{label}: couldn't find where this drawing is on the sheet; skipped")
                    continue
                best, best_box = None, None
                for box in boxes:
                    d_clip, w_clip = clip_page(drawings, words, box)
                    l_clip = [l for l in (page_lines or []) if box[0] - 8 <= (l["bbox"][0] + l["bbox"][2]) / 2 <= box[2] + 8
                              and box[1] - 8 <= (l["bbox"][1] + l["bbox"][3]) / 2 <= box[3] + 8]
                    result = extract_floor(d_clip, w_clip, meta, v["scale_n"], level, p["sheet_number"], room_words,
                                           lines=l_clip, window_families=window_families, sheet_scales=sheet_scales)
                    if best is None or (result[0] and (not best[0] or len(result[0]["walls"]) > len(best[0]["walls"]))):
                        best, best_box = result, box
                floor, fnotes, stats = best
                if floor:
                    sources.append(_source(floor, p, stats, best_box, v["name"]))
                notes += [f"{label}: {n}" for n in fnotes]
                if floor:
                    floor["source_view"] = v["name"]
                    floors.append((v["level_order"], floor, p["confidence"]))
            continue
        level = p["level"] or f"Unknown level (sheet {p['sheet_number'] or p['page_no'] + 1})"
        floor, fnotes, stats = extract_floor(drawings, words, meta, p["scale_n"], level,
                                             p["sheet_number"], room_words, exclude=p.get("title_block"),
                                             lines=page_lines, scale_from=p.get("scale_from"),
                                             window_families=window_families, sheet_scales=sheet_scales)
        notes += [f"{page}: {n}" for n in fnotes]
        if floor:
            floors.append((p["level_order"], floor, p["confidence"]))
            sources.append(_source(floor, p, stats, None, None))

    # Partial plans (AREA A, B, C) carry more detail than the overall plan: read them and
    # stitch each level's pieces together, placed on that level's overall plan.
    if partials:
        _stitch_partials(doc_hash, storage, partials, floors, sources, notes, room_words,
                         window_families, progress, len(plan_pages), n_read)

    summary = {"pages": len(classes["pages"]), "floor_plan_pages": len(plan_pages) + len(partials),
               "floors": 0, "walls": 0, "doors": 0, "windows": 0, "rooms": 0}
    summary["scanned_pages"] = sum(p["kind"] in ("scanned", "hybrid") for p in classes["pages"])
    if not floors:
        if possibly_missed:
            notes += possibly_missed
        if summary["scanned_pages"]:
            status = "needs_review"
            notes.append(f"{summary['scanned_pages']} of {summary['pages']} pages are scanned; reading "
                         f"scanned plans isn't built yet")
        elif plan_pages:
            status = "needs_review"
            notes.append("no floors could be extracted")
        else:
            status = "no_floor_plans"
            notes.append("no floor plan pages found")
        db.set_document_status(conn, doc_hash, status)
        _save_review(storage, doc_hash, status, notes, [], classes, sources)
        return {"status": status, "summary": summary, "notes": notes}

    location = detect_location(doc_hash, storage)
    if location:
        notes.append(f"project location read from the drawings: {location}")
    building_type, project_type = detect_project(doc_hash, storage, classes, floors)
    notes.append(f"building type read from the drawings: {building_type}; project: {project_type}")

    # Every door and window was drawn in a wall: make sure each one fits inside its wall
    from .fit_openings import fit_openings
    for _, f, _ in floors:
        slid, moved, longer = fit_openings(f)
        if slid + moved + longer:
            notes.append(f"{f['level']}: doors and windows that ran past their wall's end were fitted "
                         f"({slid} slid along their wall, {moved} moved to the wall piece they sit in, "
                         f"{longer} walls lengthened slightly to hold them)")

    # Finishes from the room finish schedule, matched to rooms by number (or name)
    _apply_finish_schedule(doc_hash, storage, floors, notes)
    _apply_opening_heights(doc_hash, storage, floors, notes, classes)

    # A set with a single floor plan and no level written on it: that floor is Level 1
    if len(floors) == 1 and floors[0][1]["level"].startswith("Unknown level"):
        floors[0][1]["level"] = "Level 1"
        floors[0] = (1, floors[0][1], floors[0][2])
        notes.append("only one floor plan and no level shown on it, so it's taken as Level 1")
        for s_ in sources:
            s_["level"] = "Level 1"

    # Step 9
    progress("Checking the standard file", phase="finish")
    building = {"schema_version": "1.2", "project": doc["project"] or doc["original_filename"],
                "revision": doc["revision"] or "Unspecified", "source_pdf_hash": doc_hash,
                "units": "m", "floors": assemble(floors, notes, read_level_heights(
                    doc_hash, storage, len(classes["pages"]),
                    {p["page_no"]: p["sheet_number"] for p in classes["pages"]}))}
    # Floors you corrected on the edit page: your version replaces the reading (and the
    # reading is scored against it, as test data for the reader)
    from .corrections import apply as apply_corrections
    as_read = json.loads(json.dumps(building["floors"]))
    correction_scores = apply_corrections(storage, doc_hash, building["floors"], notes)
    as_read_key = f"standard/{doc_hash}.as_read.json"     # the reading itself, for the test harness
    if correction_scores:
        storage.put_bytes(settings.OUTPUT_BUCKET, as_read_key, json.dumps({"floors": as_read}).encode())
    elif storage.exists(settings.OUTPUT_BUCKET, as_read_key):
        storage.delete(settings.OUTPUT_BUCKET, as_read_key)
    for f in building["floors"]:
        src = next((g for g in building["floors"] if g["level"] == f.get("same_as")), f)
        summary["floors"] += 1
        summary["walls"] += len(src["walls"])
        summary["doors"] += sum(o["type"] == "door" for o in src["openings"])
        summary["windows"] += sum(o["type"] == "window" for o in src["openings"])
        summary["rooms"] += len(src["rooms"])

    # Step 10
    problems = check(building)
    uncertain = low_confidence(building)

    # Store the standard file. Any old estimate was based on the previous
    # version, so remove it; estimating is a separate step now.
    storage.put_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.json",
                      json.dumps(building, indent=2).encode())
    _remove_estimate(storage, doc_hash)

    status = "needs_review" if (problems or uncertain or possibly_missed) else "standardized"
    db.set_document_status(conn, doc_hash, status)
    _save_review(storage, doc_hash, status, notes, possibly_missed + problems + uncertain, classes, sources,
                 location, building_type, project_type, correction_scores)
    return {"status": status, "summary": summary, "notes": notes,
            "problems": possibly_missed + problems, "uncertain": uncertain}


def partial_plan_pages(classes):
    """Partial floor plans ("PARTIAL FIRST FLOOR PLAN - AREA A"): plans that would be floor
    plans but for the word PARTIAL, with a level and a scale, read from vector drawings."""
    from .classify import NOT_FLOOR_PLAN
    others = [w for w in NOT_FLOOR_PLAN if w != "PARTIAL"]
    out = []
    for p in classes["pages"]:
        t = (p.get("title") or "").upper()
        if (p["content_type"] != "floor_plan" and re.search(r"\bPARTIAL\b", t) and re.search(r"\bPLANS?\b", t)
                and not any(re.search(rf"\b{re.escape(w)}\b", t) for w in others)
                and p.get("level") and p.get("scale_n") and p["kind"] == "vector"):
            out.append(p)
    return out


def _stitch_partials(doc_hash, storage, partials, floors, sources, notes, room_words, window_families,
                     progress, done, total):
    from .classify import parse_scale
    from .stitch import stitch
    by_level = {}
    for i, p in enumerate(partials, 1):
        progress(f"Reading partial plan {p.get('sheet_number') or 'page ' + str(p['page_no'] + 1)}",
                 done + i, total, phase="read")
        meta = get_json(storage, settings.PAGES_BUCKET, f"pages/{doc_hash}/{p['page_no']:04d}/meta.json")
        words, page_lines = load_text(storage, doc_hash, p["page_no"])
        sheet_scales = sorted({v for v in (parse_scale(l["text"])[0] for l in (page_lines or [])) if v and 4 <= v <= 400})
        try:
            floor, fnotes, stats = extract_floor(page_drawings(doc_hash, p["page_no"], storage=storage), words, meta,
                                                 p["scale_n"], p["level"], p["sheet_number"], room_words,
                                                 exclude=p.get("title_block"), lines=page_lines,
                                                 window_families=window_families, sheet_scales=sheet_scales)
        except Exception as e:                           # one bad sheet shouldn't stop the set
            notes.append(f"partial plan {p['sheet_number']}: couldn't be read ({e})")
            continue
        if floor:
            by_level.setdefault(p["level"], []).append((p, floor, stats))
    for level, pieces in by_level.items():
        at = next((i for i, f in enumerate(floors) if f[1]["level"] == level), None)
        base = floors[at][1] if at is not None else None
        stitched, snotes = stitch([f for _, f, _ in pieces], base)
        notes += snotes
        if stitched is None:
            continue
        stitched["level"] = level
        if at is not None:
            floors[at] = (floors[at][0], stitched, floors[at][2])
            stitched["source_sheet"] = f"{stitched['source_sheet']} on {base['source_sheet']}"
        else:
            p, _, stats = pieces[0]
            floors.append((p.get("level_order"), stitched, p["confidence"]))
            sources.append(_source(stitched, p, stats, None, None))


NOT_A_PLAN_TITLE = re.compile(
    r"\b(SCHEDULES?|NOTES|LEGENDS?|CODE|STUDY|WALL TYPES|TYPES|DIAGRAMS?|COVER|DETAILS?|ELEVATIONS?|SECTIONS?|"
    r"ASSEMBLIES|PANELBOARD|CASEWORK|SPECIFICATIONS?|ABBREVIATIONS|INDEX|RISER|ONE[- ]LINE)\b", re.I)


def missed_plan_candidates(classes):
    """Pages that look like floor plans but weren't recognized as one. A page needs room
    names, a scale or a plan-like title (PLAN, LAYOUT, FLOOR, LEVEL), and a title that doesn't say
    it's something else (schedules, notes, code study, ceiling plan...)."""
    from .classify import NOT_FLOOR_PLAN
    from .sheets import is_engineering
    found = {p["sheet_number"] for p in classes["pages"] if p["content_type"] == "floor_plan"}
    pages = []
    for p in classes["pages"]:
        if p["content_type"] == "floor_plan" or p.get("method") == "review":
            continue
        excluded = any("not a floor plan" in n or "detail size" in n or "engineering discipline" in n
                       for n in p["notes"])
        title = (p.get("title") or "").upper()
        if (excluded or is_engineering(p["sheet_number"]) or p["kind"] != "vector"
                or p["content_type"] not in ("other", "title_sheet")
                or not (p.get("scale_n") or re.search(r"\b(PLAN|LAYOUT|FLOOR|LEVEL)\b", title))
                or len(p["room_words"]) < 2 or NOT_A_PLAN_TITLE.search(title)
                or any(re.search(rf"\b{re.escape(w)}\b", title) for w in NOT_FLOOR_PLAN)):
            continue
        pages.append(p)
    out = [f"page {p['page_no'] + 1}{' (' + p['sheet_number'] + ')' if p['sheet_number'] else ''} "
           f"might be a floor plan: it has room names ({', '.join(p['room_words'][:4])}) but "
           f"wasn't recognized. If it is, tick Floor plan under its preview (level and scale fill in "
           f"automatically)." for p in pages]
    for sheet, title in classes.get("sheet_index", {}).items():
        from .classify import content_from_title
        if is_engineering(sheet) or any(re.search(rf"\b{re.escape(w)}\b", title.upper()) for w in NOT_FLOOR_PLAN):
            continue                                   # telecom, civil, landscape... sheets aren't floor plans
        if content_from_title(title) == "floor_plan" and sheet not in found:
            out.append(f"the sheet index lists {sheet} {title}, but no page was recognized as that floor plan")
    return out


def _learn_window_codes(doc_hash, storage, classes, plan_pages, notes):
    """Which tag families (W, SF, CW...) are windows in this set; see pipeline/windows.py."""
    from .windows import learn_window_codes
    if not plan_pages:
        return set()
    pages = []
    for p in classes["pages"]:
        try:
            pages.append(load_text(storage, doc_hash, p["page_no"]))
        except Exception:
            pages.append(([], []))
    plan_words = [w for p in plan_pages for w in pages[p["page_no"]][0]] if len(pages) == len(classes["pages"]) else []
    families, wnotes = learn_window_codes(plan_words, pages)
    notes += wnotes
    return families


def _ocr_floor_plans(doc_hash, classes, storage, notes):
    """Full-page OCR for floor plan pages with no scale or no room labels. Returns True
    if any page was read."""
    from . import ocr
    done = 0
    for p in classes["pages"]:
        if p["content_type"] != "floor_plan" or p["kind"] == "blank":
            continue
        if p["scale_n"] and len(p["room_words"]) >= 2:
            continue
        if ocr.ocr_scope(storage, doc_hash, p["page_no"]) == "page":
            continue
        try:
            page = open_raw(doc_hash, storage)[p["page_no"]]
            words, lines = ocr.ocr_page(page)
        except Exception as e:
            notes.append(f"page {p['page_no'] + 1}: OCR failed ({type(e).__name__}: {e})")
            continue
        ocr.save(storage, doc_hash, p["page_no"], words, lines, "page")
        done += 1
        notes.append(f"page {p['page_no'] + 1} ({p['sheet_number'] or 'no sheet number'}): its text is drawn "
                     f"as shapes or scanned, so it was read with OCR ({len(lines)} pieces of text)")
    return done > 0


def _apply_opening_heights(doc_hash, storage, floors, notes, classes):
    """Door and window heights from the set's schedules, matched by width."""
    from .extract_vector import DOOR_H, WINDOW_H
    from .opening_heights import TITLE_RE, apply_heights, read_size_schedules
    from .opening_heights import read_page
    from .sheets import is_engineering
    pages = []
    for p in classes["pages"]:
        try:
            words, lines = load_text(storage, doc_hash, p["page_no"])
        except Exception:
            continue
        titles = [l for l in (lines or []) if TITLE_RE.search(l["text"]) and len(l["text"]) <= 60]
        if not titles:
            continue
        # OCR only a sheet that IS a door/window schedule (its own title says so), not one that
        # just mentions it (a cover sheet's index)
        if not read_page(words, lines) and TITLE_RE.search(p.get("title") or "") \
                and not is_engineering(p.get("sheet_number")):
            # a schedule whose table is drawn as shapes: read it with OCR (once; kept with the page)
            got = _ocr_schedule(doc_hash, storage, p, titles, notes)
            if got:
                words, lines = load_text(storage, doc_hash, p["page_no"])
        pages.append((words, lines))
    notes += apply_heights([f for _, f, _ in floors], read_size_schedules(pages), DOOR_H, WINDOW_H)


def _ocr_schedule(doc_hash, storage, p, titles, notes):
    """OCR the area under a door/window schedule's title, adding to any OCR the page has."""
    from . import ocr
    from .ingest import get_json
    scope = ocr.ocr_scope(storage, doc_hash, p["page_no"])
    if scope in ("page", "schedule"):
        return False
    try:
        page = open_raw(doc_hash, storage)[p["page_no"]]
        W, H = page.rect.width, page.rect.height
        words, lines = [], []
        for t in titles:
            x0, y0 = t["bbox"][0], t["bbox"][1]
            w_, l_ = ocr.ocr_page(page, clip=(max(0, x0 - 20), max(0, y0 - 6), min(W, x0 + 0.45 * W), min(H, y0 + 0.6 * H)))
            words += w_
            lines += l_
    except Exception as e:
        notes.append(f"page {p['page_no'] + 1}: the schedule couldn't be read with OCR ({type(e).__name__}: {e})")
        return False
    prefix = f"pages/{doc_hash}/{p['page_no']:04d}"
    try:                                   # keep OCR done before (the title block's)
        words = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/ocr_words.json") + words
        lines = get_json(storage, settings.PAGES_BUCKET, f"{prefix}/ocr_lines.json") + lines
    except Exception:
        pass
    ocr.save(storage, doc_hash, p["page_no"], words, lines, "schedule")
    notes.append(f"page {p['page_no'] + 1} ({p.get('sheet_number') or 'no sheet number'}): its schedule is drawn "
                 f"as shapes, so it was read with OCR")
    return True


def _apply_finish_schedule(doc_hash, storage, floors, notes):
    from .schedules import read_room_finishes
    rooms = [r for _, f, _ in floors for r in f["rooms"]]
    numbers = [r["number"] for r in rooms if r.get("number")]
    if not numbers:
        return
    pages = []
    i = 0
    while True:
        prefix = f"pages/{doc_hash}/{i:04d}"
        try:
            words, _ = load_text(storage, doc_hash, i)
        except Exception:
            break
        pages.append((words, None))
        i += 1
    schedule, key, snotes = read_room_finishes(pages, numbers)
    if not schedule:
        return
    by_name = {(v.get("name") or "").upper(): v for v in schedule.values()}
    matched = 0
    for r in rooms:
        hit = schedule.get((r.get("number") or "").upper()) or by_name.get(r["name"].upper())
        if hit and hit["finishes"]:
            r["finishes"] = hit["finishes"]
            matched += 1
    notes.append(f"room finish schedule: finishes applied to {matched} of {len(rooms)} rooms")
    # Rooms that aren't on the schedule aren't part of the work: no new finishes
    outside = [r for r in rooms if not r.get("finishes")]
    for r in outside:
        r["finishes"] = {"floor": "Existing", "base": "Existing", "walls": "Existing", "ceiling": "Existing"}
    if outside:
        notes.append(f"{len(outside)} rooms aren't on the finish schedule, so they're treated as outside "
                     f"the project (no new finishes)")
    notes += snotes[1:]


def _remove_estimate(storage, doc_hash):
    for name in ("estimate.json", "estimate.txt"):
        try:
            storage.delete(settings.OUTPUT_BUCKET, f"estimates/{doc_hash}/{name}")
        except Exception:
            pass


def detect_project(doc_hash, storage, classes, floors):
    """Building type (from the cover, sheet titles and room names) and whether it's a
    renovation (the set has demolition plans) or new construction."""
    from .cost.allowances import detect_building_type
    texts = []
    try:
        texts += [l["text"] for l in get_json(storage, settings.PAGES_BUCKET, f"pages/{doc_hash}/0000/lines.json")]
    except Exception:
        pass
    texts += [p["title"] or "" for p in classes["pages"]]
    texts += [r["name"] for _, f, _ in floors for r in f["rooms"] if r["name"] != "Unnamed room"]
    btype, _ = detect_building_type(texts)
    demo = any(re.search(r"\bDEMO(LITION)?\b", (p["title"] or "").upper()) for p in classes["pages"])
    return btype, ("renovation" if demo else "new")


def detect_location(doc_hash, storage):
    """'City, ST' printed on the drawings (title blocks, cover). The cover counts more."""
    from .cost.location import find_location_text
    texts = []
    i = 0
    while True:
        try:
            lines = get_json(storage, settings.PAGES_BUCKET, f"pages/{doc_hash}/{i:04d}/lines.json")
        except Exception:
            break
        texts += [(l["text"], l.get("size")) for l in lines] * (3 if i == 0 else 1)
        i += 1
    return find_location_text(texts)


def estimate_document(doc_hash, storage=None, location=None, building_type=None, project_type=None):
    """Step 12, on request: cost estimate from the stored standard file. Labor is priced
    for `location` ('City, ST' or an address), else the location read from the drawings,
    else config/costing.json's default_location."""
    from .cost.location import labor_rates
    storage = storage or get_storage()
    building = json.loads(storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.json"))
    if any(p.startswith("format:") for p in check(building)):
        raise ValueError("the standard file doesn't match the format; fix it before estimating")
    try:
        review = json.loads(storage.get_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.review.json"))
    except Exception:
        review = {}
    costing_path = Path(__file__).resolve().parents[1] / "config" / "costing.json"
    default = json.loads(costing_path.read_text()).get("default_location") if costing_path.exists() else None
    place = location or review.get("location") or default
    labor = None
    if place:
        try:
            labor = labor_rates(place)
        except Exception as e:                        # offline, API limit, unknown place
            labor = None
            place_error = f"labor rates for '{place}' couldn't be looked up ({e})"
    result = estimate(building, labor=labor,
                      building_type=building_type or review.get("building_type") or "general",
                      project_type=project_type or review.get("project_type") or "new")
    if place and labor is None:
        result["assumptions"].insert(0, place_error)
        result["location"] = place
        result["labor_note"] = place_error
    base = f"estimates/{doc_hash}"
    storage.put_bytes(settings.OUTPUT_BUCKET, f"{base}/estimate.json", json.dumps(result, indent=2).encode())
    storage.put_bytes(settings.OUTPUT_BUCKET, f"{base}/estimate.txt", format_table(result).encode())
    return result


def _source(floor, page, stats, box, view):
    """Where a floor came from on its sheet, and how to map it back (for overlays/review)."""
    return {"level": floor["level"], "page_no": page["page_no"], "sheet": page["sheet_number"],
            "view": view, "box": box, "origin_pt": stats.get("origin_pt"), "m_per_pt": stats.get("m_per_pt")}


def _save_review(storage, doc_hash, status, notes, items, classes, sources=(), location=None,
                 building_type=None, project_type=None, correction_scores=None):
    review = {"status": status, "notes": notes, "needs_review": items, "floor_sources": list(sources),
              "correction_scores": correction_scores or {},
              "location": location, "building_type": building_type, "project_type": project_type,
              "pages": [{k: p[k] for k in ("page_no", "kind", "content_type", "sheet_number", "title",
                                            "level", "scale_text", "confidence", "method", "notes",
                                            "suggested_level", "level_reason", "suggested_scale",
                                            "scale_reason")}
                        for p in classes["pages"]],
              "profile": classes["profile"]}
    storage.put_bytes(settings.OUTPUT_BUCKET, f"standard/{doc_hash}.review.json",
                      json.dumps(review, indent=2).encode())
