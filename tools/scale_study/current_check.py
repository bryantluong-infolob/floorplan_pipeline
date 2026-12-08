"""Door-swing scale check on sheets with two printed scales: for each drawing, what the
door swings and printed dimensions say at each scale on the sheet, and what decide_scale()
concludes when given the right scale, the sheet's other scale, or a half-size print."""
import sys, json, statistics
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
from pipeline import db
from pipeline.storage import LocalStorage
from pipeline.ingest import get_json, page_drawings
from pipeline.ocr import load_text
from pipeline.classify import classify_document, parse_scale
from pipeline import extract_vector as ev
M = 0.0254 / 72

def analyse(dr, words, lines, meta, n):
    segs, curves = ev.collect(dr, meta["width_pt"], meta["height_pt"], None, chains := [])
    segs = ev._drop_text_strokes(segs, words)
    _, thin, _ = ev.heavy_lines(segs)
    k = n * M
    short = [(s.p, s.q) for s in thin if 0.01 <= s.length * k < 0.35]
    sw = ev.find_door_swings(curves, k, chains, short, min_r=0.25)
    radii = sorted(x["radius"] * k for x in sw)
    factor, n_dims = ev.dimension_scale_check(words, segs, k, lines)
    notes = []
    k2, rec = ev.decide_scale(n, words, lines, segs, curves, chains, thin, notes)
    return {"swings": len(radii), "door_mid": statistics.median(radii) if radii else None,
            "dim_factor": factor, "n_dims": n_dims, "decided_n": rec["n"], "source": rec["source"]}

def main():
    cases = json.loads(sys.argv[1])
    s = LocalStorage("bench/data/buckets"); c = db.connect("bench/data/bench.db")
    docs = {r["original_filename"]: r["doc_hash"] for r in c.execute("select doc_hash, original_filename from documents")}
    out = []
    for fname, page in cases:
        h = docs[fname]
        p = next(x for x in classify_document(h, storage=s, conn=c)["pages"] if x["page_no"] == page)
        meta = get_json(s, "floorplans-pages", f"pages/{h}/{page:04d}/meta.json")
        words, lines = load_text(s, h, page)
        dr = page_drawings(h, page, s)
        printed = sorted({v for v in (parse_scale(l["text"])[0] for l in lines or []) if v and 4 <= v <= 400})
        views = [v for v in p.get("views", []) if v.get("scale_n")]
        regions = ev.drawing_regions(dr, meta["width_pt"], meta["height_pt"], exclude=p.get("title_block"),
                                     captions=p.get("captions"), max_len_frac=0.18)
        targets = []
        for v in views:
            box = ev.region_for_caption(regions, v["bbox"])
            if box:
                d2, w2 = ev.clip_page(dr, words, box)
                l2 = [l for l in lines or [] if box[0] <= (l["bbox"][0]+l["bbox"][2])/2 <= box[2] and box[1] <= (l["bbox"][1]+l["bbox"][3])/2 <= box[3]]
                targets.append((v["name"], v["scale_n"], d2, w2, l2))
        tb = p.get("title_block")
        whole = [d for d in dr] if not tb else dr
        targets.append(("WHOLE SHEET", None, whole, words, lines or []))
        for name, own, d2, w2, l2 in targets:
            row = {"set": fname.split("_")[0].split(".")[0], "sheet": p["sheet_number"], "drawing": name, "own": own,
                   "printed": printed, "at": {}}
            for n in printed:
                row["at"][n] = analyse(d2, w2, l2, meta, n)
            if own:
                row["half"] = analyse(d2, w2, l2, meta, own / 2)
            out.append(row)
            print(json.dumps(row), flush=True)

if __name__ == "__main__":
    main()
