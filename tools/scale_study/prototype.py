"""Prototype: score candidate scales by leafed door swings landing on standard door widths."""
import sys, json, math
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from current_check import *   # noqa
from collections import defaultdict
STD = [0.61, 0.71, 0.76, 0.81, 0.86, 0.91, 0.97, 1.02, 1.07, 1.22]

def leafed_swings(dr, words, meta):
    segs, curves = ev.collect(dr, meta["width_pt"], meta["height_pt"], None, chains := [])
    segs = ev._drop_text_strokes(segs, words)
    _, thin, _ = ev.heavy_lines(segs)
    k_wide = 1 / 200.0                       # page-unit search: radii 0.25..1.4 m at k=1/200 m/pt = 50..280 pt
    out = []
    for kk in (0.0254/72*16, 0.0254/72*48, 0.0254/72*128):      # three passes cover radii from small to large on the page
        short = [(q.p, q.q) for q in thin if 0.01 <= q.length * kk < 0.35]
        for sw in ev.find_door_swings(curves, kk, chains, short, min_r=0.25):
            out.append(sw)
    uniq = []
    for sw in out:
        if not any(math.dist(sw["hinge"], u["hinge"]) < 1 and abs(sw["radius"] - u["radius"]) < 1 for u in uniq):
            uniq.append(sw)
    grid = defaultdict(list)
    for q in segs:
        for pt in (q.p, q.q):
            grid[(int(pt[0] // 20), int(pt[1] // 20))].append(q)
    leafed = []
    for sw in uniq:
        h, r = sw["hinge"], sw["radius"]
        cand = grid.get((int(h[0] // 20), int(h[1] // 20)), []) + [q for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                                                                    for q in grid.get((int(h[0] // 20) + dx, int(h[1] // 20) + dy), [])]
        if any(min(math.dist(q.p, h), math.dist(q.q, h)) <= 0.08 * r and 0.85 * r <= q.length <= 1.1 * r for q in cand):
            leafed.append(r)
    return leafed, len(uniq)

def score(radii_pt, n):
    k = n * M
    return sum(any(abs(r * k - s) <= 0.03 for s in STD) for r in radii_pt)

def main():
    cases = json.loads(sys.argv[1])
    s = LocalStorage("bench/data/buckets"); c = db.connect("bench/data/bench.db")
    docs = {r["original_filename"]: r["doc_hash"] for r in c.execute("select doc_hash, original_filename from documents")}
    for fname, page in cases:
        h = docs[fname]
        p = next(x for x in classify_document(h, storage=s, conn=c)["pages"] if x["page_no"] == page)
        meta = get_json(s, "floorplans-pages", f"pages/{h}/{page:04d}/meta.json")
        words, lines = load_text(s, h, page); dr = page_drawings(h, page, s)
        printed = sorted({v for v in (parse_scale(l["text"])[0] for l in lines or []) if v and 4 <= v <= 400})
        regions = ev.drawing_regions(dr, meta["width_pt"], meta["height_pt"], exclude=p.get("title_block"),
                                     captions=p.get("captions"), max_len_frac=0.18)
        targets = []
        for v in [v for v in p.get("views", []) if v.get("scale_n")]:
            box = ev.region_for_caption(regions, v["bbox"])
            if box:
                d2, w2 = ev.clip_page(dr, words, box); targets.append((v["name"], v["scale_n"], d2, w2))
        targets.append(("WHOLE SHEET", None, dr, words))
        for name, own, d2, w2 in targets:
            leafed, total = leafed_swings(d2, w2, meta)
            cands = sorted(set(printed) | ({own / 2, own * 2} if own else set()) | {n / 2 for n in printed})
            sc = {n: score(leafed, n) for n in cands}
            ranked = sorted(sc.items(), key=lambda x: -x[1])
            best, second = ranked[0], ranked[1] if len(ranked) > 1 else (None, 0)
            decided = best[0] if best[1] >= 3 and best[1] >= 1.5 * max(second[1], 1) else None
            print(json.dumps({"set": fname.split("_")[0].split(".")[0], "sheet": p["sheet_number"], "drawing": name,
                              "own": own, "swings": total, "leafed": len(leafed),
                              "scores": {f"1:{n:g}": v for n, v in ranked[:4]}, "decided": decided}), flush=True)

if __name__ == "__main__":
    main()
