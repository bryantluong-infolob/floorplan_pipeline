"""Synthetic material costs, for testing the estimator without real price data.

  python -m pipeline.cost.synthetic            # midpoint of each range (repeatable)
  python -m pipeline.cost.synthetic --seed 7   # random prices within each range

Writes the material_cost column of config/costs.csv (labor hours and trades are kept)
and labels every row as synthetic, so estimates say they aren't real prices. The ranges
are rough US price levels for 2025 meant only to make the numbers look realistic;
replace them with supplier quotes before using an estimate for anything real.
"""
import argparse
import csv
import random
from datetime import date
from pathlib import Path

COSTS = Path(__file__).resolve().parents[2] / "config" / "costs.csv"

# material: (low, high) cost per unit in USD, unit as in config/materials.json
RANGES = {
    "drywall_sheet": (14, 20),          # sheet 1.2 x 2.4 m (4 x 8 ft)
    "stud": (4, 8),                     # piece 2.4 m
    "insulation_batt_bag": (45, 70),    # bag ~7 m2
    "drywall_screws_box": (20, 35),     # box of 1000
    "joint_compound": (15, 25),         # bucket
    "cmu_block": (2.5, 4.0),            # block 190 mm
    "mortar_bag": (9, 14),              # bag
    "paint_gallon": (30, 55),           # gallon
    "ceramic_tile": (20, 60),           # m2
    "tile_adhesive_bag": (18, 30),      # bag ~5 m2
    "carpet": (20, 50),                 # m2
    "vinyl_plank": (25, 55),            # m2
    "rubber_base": (3, 6),              # m
    "door_d1": (400, 900),              # each: door, frame and hardware
    "door_d2": (900, 1800),             # each: exterior door, frame and hardware
    "window_wn1": (450, 900),           # each 1200 x 1200 mm
    "window_glazing": (300, 650),       # m2 of window or storefront, frame and glass
    "vct": (15, 30),                    # m2
    "entry_mat": (150, 300),            # m2
    "vinyl_wallcovering": (20, 45),     # m2
    "rubber_flooring": (50, 90),        # m2
}
LABEL = "SYNTHETIC test value - not a real price"


def generate(seed=None, path=COSTS):
    rng = random.Random(seed)
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
        fields = list(rows[0].keys()) if rows else []
    for col in ("material_source", "material_date"):
        if col not in fields:
            fields.append(col)
    known = {r["material"] for r in rows}
    for material in RANGES:
        if material not in known:
            rows.append({"material": material, "labor_hours_per_unit": "0", "trade": "",
                         "labor_hours_source": "", "confirmed": "no"})
    for r in rows:
        lo, hi = RANGES.get(r["material"], (None, None))
        if lo is None:
            continue
        price = (lo + hi) / 2 if seed is None else rng.uniform(lo, hi)
        r["material_cost"] = f"{price:.2f}"
        r["material_source"] = LABEL + (f" (seed {seed})" if seed is not None else " (midpoint)")
        r["material_date"] = date.today().isoformat()
        r["confirmed"] = "no"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return rows


def main():
    ap = argparse.ArgumentParser(prog="pipeline.cost.synthetic")
    ap.add_argument("--seed", type=int, help="random prices within each range (default: midpoints)")
    args = ap.parse_args()
    rows = generate(args.seed)
    print(f"Wrote synthetic material costs for {sum(r['material'] in RANGES for r in rows)} materials to {COSTS}")


if __name__ == "__main__":
    main()
