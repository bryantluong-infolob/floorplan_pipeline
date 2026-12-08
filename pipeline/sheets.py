"""Reads a sheet's text lines (lines.json from the split):

  - sheet number: the largest sheet-number-like text near the outer edge
  - title block: the area around the sheet number
  - template text: title block text that repeats on most sheets of the set
    (firm name, labels like SHEET/TITLE/SCALE, revision table headers)
  - sheet title: what's left in the title block, nearest the sheet number
  - drawings ("views"): each scale label and the caption it belongs to,
    e.g. "A2 LEVEL 2" + 1/8" = 1'-0"
  - sheet index: a list of sheet numbers and titles, usually on the cover
"""
import re
from collections import Counter

SHEET_RE = re.compile(r"^([A-Z]{1,3})[-.]?(\d)(\d{0,2})(?:\.(\d{1,2}))?[A-Z]?$")
TAG_RE = re.compile(r"^\(?[A-Z]{0,2}\d{1,2}\)?\s+")          # view reference tags: "A2 ", "B1 ", "1 "
DATE_RE = re.compile(r"\b(19|20)\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")


def norm(text):
    return re.sub(r"\s+", " ", text.upper()).strip()


def center(b):
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def letters(text):
    return sum(c.isalpha() for c in text)


def is_sheet_number(text):
    t = text.strip().upper()
    return bool(SHEET_RE.match(t)) and any(c.isdigit() for c in t) and len(t) >= 3


def series(sheet):
    m = SHEET_RE.match((sheet or "").upper())
    return (m.group(1), m.group(2)) if m else (None, None)


# ---------------------------------------------------------------- sheet number
NON_ARCH = ("M", "E", "P", "S", "C", "L", "T", "K", "Q", "FP", "FA", "FS")


def is_index_page(lines):
    """A drawing list: at least 6 sheet numbers stacked in one column, each with a title beside it."""
    entries = parse_sheet_index(lines, return_lines=True)
    columns = Counter(round(l["bbox"][0] / 4) for l in entries)
    return bool(columns) and max(columns.values()) >= 6


def is_engineering(sheet):
    """Mechanical, electrical, plumbing, structural, civil, landscape, fire... sheets."""
    letter, _ = series(sheet)
    # prefixes come from config/drawing_words.json (engineering_prefixes): two-letter ones
    # (FP, FA) match exactly, one-letter ones match the first letter (M, MEP, ...)
    return bool(letter) and (letter[:2] in NON_ARCH or any(len(p) == 1 and letter[0] == p for p in NON_ARCH))


def find_sheet_number(lines, W, H):
    """Largest sheet-number-like text in the outer band (right 25% or bottom 20%),
    favouring the bottom-right corner."""
    if is_index_page(lines):
        return None, None
    best = None
    for l in lines:
        if not is_sheet_number(l["text"]):
            continue
        cx, cy = center(l["bbox"])
        outer = cx > 0.75 * W or cy > 0.80 * H
        if not outer:
            continue
        score = l["size"] * (1 + 0.5 * (cx / W) + 0.5 * (cy / H))
        if best is None or score > best[0]:
            best = (score, l)
    if not best:
        return None, None
    return best[1]["text"].strip().upper(), best[1]["bbox"]


def in_title_area(bbox, sheet_bbox, W, H):
    """The title block: near the sheet number and in the outer band."""
    cx, cy = center(bbox)
    if not (cx > 0.75 * W or cy > 0.80 * H):
        return False
    if sheet_bbox is None:
        return cx > 0.85 * W or cy > 0.88 * H
    sx0, sy0, sx1, sy1 = sheet_bbox
    if (sx0 + sx1) / 2 > 0.8 * W:                     # vertical strip on the right
        return bbox[0] >= sx0 - 0.04 * W
    return bbox[1] >= sy0 - 0.15 * H and cx >= 0.45 * W   # horizontal band at the bottom


def title_area_texts(lines, sheet_bbox, W, H):
    return {norm(l["text"]) for l in lines if in_title_area(l["bbox"], sheet_bbox, W, H)}


def template_texts(pages_area_texts, min_share=0.5):
    """Text that appears in the title block of at least half the sheets."""
    n = len(pages_area_texts)
    if n < 4:
        return set()
    counts = Counter(t for texts in pages_area_texts for t in texts)
    return {t for t, c in counts.items() if c / n >= min_share}


# ---------------------------------------------------------------- sheet title
def sheet_title(lines, sheet, sheet_bbox, W, H, template, scale_lines):
    cands = []
    for l in lines:
        t = norm(l["text"])
        if not in_title_area(l["bbox"], sheet_bbox, W, H) or t in template:
            continue
        if t == (sheet or "") or letters(t) < 3 or DATE_RE.search(t) or id(l) in scale_lines:
            continue
        cands.append(l)
    if not cands:
        return ""
    sx, sy = center(sheet_bbox) if sheet_bbox else (W, H)

    def dist(l):
        cx, cy = center(l["bbox"])
        return abs(cx - sx) * 0.5 + abs(cy - sy)

    first = min(cands, key=dist)
    # join lines stacked with it (multi-line titles such as "Reflected Ceiling" / "Plans")
    group = [first]
    added = True
    while added:                      # keep growing up and down until nothing else joins
        added = False
        for l in cands:
            if any(l is g for g in group):
                continue
            for g in group:
                same_size = abs(l["size"] - g["size"]) <= 1.5
                aligned = (abs(l["bbox"][0] - g["bbox"][0]) < 3 * g["size"] or               # left-aligned
                           abs(center(l["bbox"])[0] - center(g["bbox"])[0]) < 3 * g["size"])  # centred
                gap = max(l["bbox"][1] - g["bbox"][3], g["bbox"][1] - l["bbox"][3])
                if same_size and aligned and -2 <= gap < 1.0 * g["size"]:
                    group.append(l)
                    added = True
                    break
    group.sort(key=lambda l: l["bbox"][1])
    return " ".join(l["text"].strip() for l in group)


# ---------------------------------------------------------------- views
def find_views(lines, sheet_bbox, W, H, parse_scale):
    """Each scale label with the caption it belongs to."""
    views, scale_ids = [], set()
    for s in lines:
        n, label = parse_scale(s["text"])
        if not label or in_title_area(s["bbox"], sheet_bbox, W, H):
            continue
        scale_ids.add(id(s))
        rest = re.sub(r"SCALE\s*:?", "", s["text"], flags=re.I)
        rest = rest.replace(label, "") if label else rest
        rest = re.sub(r"\d+\s*/\s*\d+\s*\"?\s*=\s*1\s*'\s*-?\s*0\s*\"?|1\s*:\s*\d+", "", rest)
        name = rest.strip(" -:,") if letters(rest) >= 3 else ""
        caption = None
        if not name:
            size = s["size"]
            best = None
            for c in lines:
                if c is s or letters(c["text"]) < 3 or parse_scale(c["text"])[1]:
                    continue
                if c["size"] < size * 0.9 or abs(c["dir"][1]) > 0.5:
                    continue
                dy = s["bbox"][1] - c["bbox"][3]            # >0: caption above the scale
                if not (-1.2 * size <= dy <= 2.5 * size):
                    continue
                if c["bbox"][2] < s["bbox"][0] - 2 * size or c["bbox"][0] > s["bbox"][2] + 2 * size:
                    if not (c["bbox"][0] <= s["bbox"][0] <= c["bbox"][2] + 12 * size):
                        continue
                d = abs(dy) + 0.2 * abs(c["bbox"][0] - s["bbox"][0])
                if best is None or d < best[0]:
                    best = (d, c)
            if best:
                caption = best[1]
                name = caption["text"].strip()
        name = TAG_RE.sub("", name).strip()
        bbox = list(s["bbox"])
        if caption:
            bbox = [min(bbox[0], caption["bbox"][0]), min(bbox[1], caption["bbox"][1]),
                    max(bbox[2], caption["bbox"][2]), max(bbox[3], caption["bbox"][3])]
        views.append({"name": name, "scale_n": n, "scale_text": label, "bbox": bbox})
    return views, scale_ids


# ---------------------------------------------------------------- sheet index
def parse_sheet_index(lines, return_lines=False):
    """Sheet number + title pairs, whether on one line or side by side in a table."""
    index, used = {}, []
    for l in lines:
        parts = l["text"].split(maxsplit=1)
        if not parts or not is_sheet_number(parts[0]):
            continue
        num = parts[0].upper()
        if len(parts) == 2 and letters(parts[1]) >= 3:
            index[num] = parts[1].strip()
            used.append(l)
            continue
        cy = center(l["bbox"])[1]
        right = [o for o in lines if o is not l and abs(center(o["bbox"])[1] - cy) < 0.6 * max(l["size"], o["size"])
                 and l["bbox"][2] - 2 < o["bbox"][0] < l["bbox"][2] + 40 * l["size"] and letters(o["text"]) >= 3]
        if right:
            index[num] = min(right, key=lambda o: o["bbox"][0])["text"].strip()
            used.append(l)
    if return_lines:
        return used
    return index if len(index) >= 3 else {}
