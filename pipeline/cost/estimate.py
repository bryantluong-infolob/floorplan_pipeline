"""Step 12: estimate material costs from the standard building file.

Reads the standardizer's output directly (never the 3D model):
  1. Measure quantities: wall areas (minus openings), floor/ceiling areas,
     room perimeters, opening counts
  2. Turn quantities into materials with assembly recipes
  3. Add waste, round up to buyable units, multiply by unit prices
  4. Write line items: category | material | quantity | unit | unit price | total
"""
import csv
from datetime import date
import json
import math
from collections import defaultdict
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "schemas"
CONFIG = ROOT / "config"


def load_json(path):
    return json.loads(Path(path).read_text())


# ------------------------------------------------------------ geometry
def length(a, b):
    return math.hypot(b[0] - a[0], b[1] - a[1])


def polygon_area(pts):
    """Shoelace formula. Works for any simple (non-self-crossing) outline."""
    s = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def point_in_polygon(pt, pts):
    x, y = pt
    inside = False
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def polygon_perimeter(pts):
    return sum(length(a, b) for a, b in zip(pts, pts[1:] + pts[:1]))


# ------------------------------------------------------------ estimator
class Estimator:
    def __init__(self, recipes, materials, costs, labor=None, costing=None):
        self.recipes = recipes
        self.materials = {k: v for k, v in materials.items() if not k.startswith("_")}
        self.costs = costs                      # material -> row of config/costs.csv
        self.labor = labor                      # labor_rates() result, or None
        self.costing = costing or {}
        self.raw = defaultdict(float)          # material -> quantity before waste
        self.sources = defaultdict(set)        # material -> element ids it came from
        self.assumptions = []
        self.grouped = defaultdict(list)     # (what, default) -> element labels

    def add(self, recipe_amounts, multiplier, element_id):
        for material, per_unit in recipe_amounts.items():
            self.raw[material] += per_unit * multiplier
            self.sources[material].add(element_id)

    def assume(self, text):
        if text not in self.assumptions:
            self.assumptions.append(text)

    def assume_group(self, what, default, element):
        self.grouped[(what, default)].append(element)

    def grouped_assumptions(self):
        out = []
        for (what, default), elems in self.grouped.items():
            shown = ", ".join(elems[:6]) + (f" and {len(elems) - 6} more" if len(elems) > 6 else "")
            out.append(f"{len(elems)} {what}; used default {default} ({shown})")
        return out

    def finish_name(self, group, name):
        """Match a finish name to a recipe regardless of capitalisation or abbreviation."""
        if not name:
            return ""
        recipes = self.recipes[group]
        lookup = {k.lower(): k for k in recipes}
        aliases = self.recipes.get("_aliases", {})
        for canonical, alts in aliases.items():
            if canonical.startswith("_"):
                continue
            for alt in [canonical] + list(alts):
                lookup.setdefault(alt.lower(), canonical if canonical in recipes else lookup.get(canonical.lower(), canonical))
        return lookup.get(name.lower().strip(), name)

    def wall_default(self, wall, rooms):
        """Exterior or interior default: exterior walls have a room on one side only."""
        d = self.recipes["defaults"]["wall_type"]
        if isinstance(d, str):
            return d, "walls had no type"
        (x1, y1), (x2, y2) = wall["start"], wall["end"]
        L = length(wall["start"], wall["end"]) or 1
        nx, ny = -(y2 - y1) / L, (x2 - x1) / L
        off = wall["thickness"] / 2 + 0.15
        one_side = both_sides = 0
        for f in (0.2, 0.35, 0.5, 0.65, 0.8):            # several points: one may sit at a junction
            mx, my = x1 + (x2 - x1) * f, y1 + (y2 - y1) * f
            sides = [any(point_in_polygon((mx + s * nx * off, my + s * ny * off), r["outline"]) for r in rooms)
                     for s in (1, -1)]
            one_side += sides.count(True) == 1
            both_sides += sides.count(True) == 2
        if rooms and (one_side or both_sides):
            exterior = one_side > both_sides
        else:
            exterior = wall["thickness"] >= 0.15
        kind = "exterior" if exterior else "interior"
        return d[kind], f"{kind} walls had no type"

    # -- walls and openings
    def walls(self, floor, label):
        r = self.recipes
        openings_by_wall = defaultdict(list)
        for o in floor["openings"]:
            openings_by_wall[o["wall_id"]].append(o)

        for w in floor["walls"]:
            gross = length(w["start"], w["end"]) * floor["height"]
            holes = sum(o["width"] * o["height"] for o in openings_by_wall[w["id"]])
            net = max(gross - holes, 0)
            wtype = w.get("wall_type") or ""
            if wtype not in r["wall_types"]:
                default, what = self.wall_default(w, floor["rooms"])
                if wtype:
                    what = f"walls had type {wtype}, which has no recipe"
                self.assume_group(what, default, f"{label}:{w['id']}")
                wtype = default
            self.add(r["wall_types"][wtype]["per_m2"], net, f"{label}:{w['id']}")

        for o in floor["openings"]:
            code = o.get("type_code") or ""
            if code not in r["opening_types"]:
                default = r["defaults"]["opening_type"][o["type"]]
                what = f"{o['type']}s had no type" if not code else f"{o['type']}s had type {code}, which has no recipe"
                self.assume_group(what, default, f"{label}:{o['id']}")
                code = default
            recipe = r["opening_types"][code]
            if "each" in recipe:
                self.add(recipe["each"], 1, f"{label}:{o['id']}")
            if "per_m2" in recipe:                      # priced by glass area
                self.add(recipe["per_m2"], o["width"] * o["height"], f"{label}:{o['id']}")

    # -- rooms and finishes
    def rooms(self, floor, label):
        r = self.recipes
        defaults = r["defaults"]["finishes"]
        # (finish key, recipe group, quantity function, per-unit key)
        parts = [
            ("floor", "floor_finishes", lambda a, p: a, "per_m2"),
            ("ceiling", "ceiling_finishes", lambda a, p: a, "per_m2"),
            ("walls", "wall_finishes", lambda a, p: p * floor["height"], "per_m2"),
            ("base", "base_finishes", lambda a, p: p, "per_m"),
        ]
        for room in floor["rooms"]:
            area = polygon_area(room["outline"])
            perim = polygon_perimeter(room["outline"])
            finishes = room.get("finishes", {})
            for key, group, qty, per in parts:
                name = self.finish_name(group, finishes.get(key) or "")
                if name not in r[group]:
                    what = (f"rooms had no {key} finish" if not name
                            else f"rooms had {key} finish '{name}', which has no recipe")
                    self.assume_group(what, defaults[key], f"{label}:{room['name']}")
                    name = defaults[key]
                self.add(r[group][name][per], qty(area, perim), f"{label}:{room['id']}")
        if floor["rooms"]:
            self.assume("Room wall paint area = room perimeter x floor height "
                        "(openings not subtracted)")

    # -- whole building
    def run(self, building):
        floors = {f["level"]: f for f in building["floors"]}
        for f in building["floors"]:
            src = floors.get(f.get("same_as")) if f.get("same_as") else f
            if src is None:
                self.assume(f"{f['level']} is marked same as {f['same_as']}, which doesn't exist; skipped")
                continue
            # Geometry from the source floor, height from this floor
            floor = {**src, "height": f["height"]}
            self.walls(floor, f["level"])
            self.rooms(floor, f["level"])
        items = self.line_items()
        self.assumptions = self.grouped_assumptions() + self.assumptions
        return items

    def line_items(self):
        """Material = purchase quantity (with waste, whole units) x material cost.
        Labor = installed quantity x labor hours per unit x the trade's local rate
        (BLS wage x (1 + burden))."""
        burden = float(self.costing.get("labor_burden", 0.4))
        rates = (self.labor or {}).get("rates", {})
        items, no_rate = [], set()
        for material, raw_qty in sorted(self.raw.items()):
            m = self.materials.get(material)
            if m is None:
                self.assume(f"Material '{material}' is not in materials.json; left out")
                continue
            qty = raw_qty * (1 + m["waste"])
            qty = math.ceil(qty - 1e-9) if m["whole_units"] else round(qty, 2)
            c = self.costs.get(material)
            if c is None:
                self.assume(f"No cost for {m['name']} in costs.csv; priced at 0")
                c = {"material_cost": 0, "labor_hours_per_unit": 0, "trade": ""}
            unit_cost = float(c.get("material_cost") or 0)
            hours = raw_qty * float(c.get("labor_hours_per_unit") or 0)
            trade = c.get("trade") or ""
            rate = 0.0
            if hours and trade:
                if trade in rates:
                    rate = rates[trade]["hourly"] * (1 + burden)
                else:
                    no_rate.add(trade)
            material_total = round(qty * unit_cost, 2)
            labor_total = round(hours * rate, 2)
            items.append({
                "category": m["category"],
                "material": m["name"],
                "quantity": qty,
                "unit": m["unit"],
                "unit_price": round(unit_cost, 2),
                "material_total": material_total,
                "labor_hours": round(hours, 1),
                "trade": trade,
                "labor_rate": round(rate, 2),
                "labor_total": labor_total,
                "total_price": round(material_total + labor_total, 2),
                "waste_factor": m["waste"],
                "confirmed": str(c.get("confirmed", "")).lower() in ("yes", "y", "true", "1"),
                "synthetic": "SYNTHETIC" in str(c.get("material_source", "")).upper(),
                "source_elements": sorted(self.sources[material]),
            })
        if not self.labor:
            self.assume("Labor isn't priced: no project location was found or given")
        for trade in sorted(no_rate):
            self.assume(f"No labor rate for '{trade}' at this location; its labor is priced at 0")
        items.sort(key=lambda i: (i["category"], i["material"]))
        return items


def load_costs(path=None):
    import csv as _csv
    path = Path(path) if path else CONFIG / "costs.csv"
    with open(path, newline="") as f:
        return {row["material"]: row for row in _csv.DictReader(f)}


SCOPE = "Partial takeoff: walls, openings and room finishes measured from the drawings"


def estimate(building, recipes=None, materials=None, costs=None, labor=None, costing=None,
             building_type="general", project_type="new"):
    """Returns a cost estimate dict that matches cost_estimate_schema.json.
    labor: result of location.labor_rates(place), or None to leave labor unpriced.
    The measured takeoff (grand_total) covers walls, openings and finishes only; the
    order_of_magnitude section adds rough per-square-foot allowances for the rest."""
    from .allowances import compute, gross_area
    jsonschema.validate(building, load_json(SCHEMAS / "floor_plan_schema.json"))
    costing = costing or (load_json(CONFIG / "costing.json") if (CONFIG / "costing.json").exists() else {})
    est = Estimator(recipes or load_json(CONFIG / "recipes.json"),
                    materials or load_json(CONFIG / "materials.json"),
                    costs if costs is not None else load_costs(), labor, costing)
    items = est.run(building)

    subtotals = defaultdict(float)
    for i in items:
        subtotals[i["category"]] += i["total_price"]
    material_total = round(sum(i["material_total"] for i in items), 2)
    labor_total = round(sum(i["labor_total"] for i in items), 2)
    subtotal = round(material_total + labor_total, 2)
    op_pct = float(costing.get("overhead_and_profit", 0))
    op = round(subtotal * op_pct, 2)
    synthetic = any(i["synthetic"] for i in items)
    if synthetic:
        est.assume("Material costs are SYNTHETIC test values (pipeline.cost.synthetic), not real prices")
    unconfirmed = sorted({i["material"] for i in items if not i["confirmed"]})
    if unconfirmed:
        est.assume(f"{len(unconfirmed)} materials have unconfirmed costs or labor hours in costs.csv "
                   f"(placeholders until replaced)")
    result = {
        "schema_version": "1.1",
        "project": building["project"],
        "revision": building["revision"],
        "source_pdf_hash": building["source_pdf_hash"],
        "currency": "USD",
        "price_list": "config/costs.csv" + (" (synthetic material costs)" if synthetic else ""),
        "material_cost_data": "synthetic" if synthetic else "entered",
        "price_date": date.today().isoformat(),
        "location": (labor or {}).get("location", {}).get("place"),
        "labor_area": (labor or {}).get("location", {}).get("metro_name") or (labor or {}).get("location", {}).get("state_name"),
        "labor_rates": {t: {"hourly_wage": r["hourly"], "source": r["source"]}
                        for t, r in (labor or {}).get("rates", {}).items()
                        if any(i["trade"] == t for i in items)},
        "labor_burden": float(costing.get("labor_burden", 0.4)),
        "line_items": items,
        "category_subtotals": [{"category": c, "subtotal": round(s, 2)}
                               for c, s in sorted(subtotals.items())],
        "material_total": material_total,
        "labor_total": labor_total,
        "subtotal": subtotal,
        "overhead_and_profit": {"rate": op_pct, "amount": op},
        "grand_total": round(subtotal + op, 2),
        "scope": SCOPE,
        "assumptions": est.assumptions,
    }
    areas = gross_area(building)
    result["areas"] = areas
    if areas["gross_sf"]:
        result["measured_per_sf"] = round(result["grand_total"] / areas["gross_sf"], 2)
        result["order_of_magnitude"] = compute(areas["gross_sf"], building_type, project_type,
                                               result["grand_total"])
    jsonschema.validate(result, load_json(SCHEMAS / "cost_estimate_schema.json"))
    return result


# ------------------------------------------------------------ output
def write_outputs(result, out_dir):
    """Writes estimate.json, estimate.csv, and a readable estimate.txt table."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "estimate.json").write_text(json.dumps(result, indent=2))

    cols = ["category", "material", "quantity", "unit", "unit_price", "material_total",
            "labor_hours", "trade", "labor_rate", "labor_total", "total_price", "confirmed"]
    with open(out / "estimate.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(result["line_items"])

    (out / "estimate.txt").write_text(format_table(result))
    return out


def format_table(result):
    def money(v):
        return f"${v:,.2f}"
    lines = [f"Cost estimate: {result['project']} ({result['revision']})",
             f"PARTIAL TAKEOFF: {result.get('scope', SCOPE).split(': ', 1)[-1]}"]
    if result.get("material_cost_data") == "synthetic":
        lines.append("*** MATERIAL COSTS ARE SYNTHETIC TEST VALUES, NOT REAL PRICES ***")
    if result.get("labor_total", 0) == 0 and any(i.get("labor_hours") for i in result["line_items"]):
        why = result.get("labor_note") or "no project location was found or given"
        lines.append(f"*** LABOR NOT PRICED: {why} ***")
    if result.get("location") and result.get("labor_area"):
        lines.append(f"Location: {result['location']}. Labor: BLS wages for {result.get('labor_area')}, "
                     f"plus {result.get('labor_burden', 0):.0%} burden")
    elif result.get("location"):
        lines.append(f"Location: {result['location']}")
    lines.append(f"Costs: {result['price_list']} ({result['price_date']})")
    lines.append("")
    header = (f"{'Category':<10} {'Material':<32} {'Qty':>9} {'Unit':<7} {'Material':>12} "
              f"{'Labor h':>8} {'Labor':>11} {'Total':>12}")
    lines += [header, "-" * len(header)]
    for i in result["line_items"]:
        mark = "" if i.get("confirmed") else "*"
        lines.append(f"{i['category']:<10} {(i['material'] + mark)[:32]:<32} {i['quantity']:>9g} {i['unit']:<7} "
                     f"{money(i['material_total']):>12} {i['labor_hours']:>8g} {money(i['labor_total']):>11} "
                     f"{money(i['total_price']):>12}")
    lines.append("-" * len(header))
    w = len(header) - 13
    for s in result["category_subtotals"]:
        lines.append(f"{s['category'] + ':':>{w}} {money(s['subtotal']):>12}")
    lines.append("")
    lines.append(f"{'Material:':>{w}} {money(result['material_total']):>12}")
    lines.append(f"{'Labor:':>{w}} {money(result['labor_total']):>12}")
    op = result["overhead_and_profit"]
    label = f"Overhead and profit ({op['rate']:.0%}):"
    lines.append(f"{label:>{w}} {money(op['amount']):>12}")
    lines.append(f"{'MEASURED TAKEOFF TOTAL:':>{w}} {money(result['grand_total']):>12}")
    areas = result.get("areas") or {}
    if areas.get("gross_sf"):
        lines.append(f"{'':>{w}} {'':>12}")
        lines.append(f"Gross floor area: {areas['gross_sf']:,} sf ({areas['gross_m2']:,} m2), "
                     f"net room area {areas['net_room_m2']:,} m2. "
                     f"Measured takeoff = ${result['measured_per_sf']:,.2f}/sf")
    om = result.get("order_of_magnitude")
    if om:
        lines += ["", f"ORDER-OF-MAGNITUDE TOTAL: measured takeoff + rough allowances "
                      f"({om['building_type_label']}, {om['project_type']})",
                  f"{'System':<52} {'$/sf':>8} {'Amount':>14}", "-" * 76,
                  f"{'Measured takeoff (above)':<52} {'':>8} {money(result['grand_total']):>14}"]
        for i in om["items"]:
            lines.append(f"{i['description'][:52]:<52} {i['rate_per_sf']:>8.2f} {money(i['amount']):>14}")
        gc, cont = om["general_conditions"], om["contingency"]
        lines.append(f"{'General conditions (' + format(gc['rate'], '.0%') + ')':<52} {'':>8} {money(gc['amount']):>14}")
        lines.append(f"{'Design contingency (' + format(cont['rate'], '.0%') + ')':<52} {'':>8} {money(cont['amount']):>14}")
        lines.append("-" * 76)
        lo, hi = om["typical_total_per_sf"]
        lines.append(f"{'ORDER-OF-MAGNITUDE TOTAL':<52} {om['total_per_sf']:>8.2f} {money(om['total']):>14}")
        lines.append(f"Typical for this building type: ${lo}-{hi}/sf. Allowances are {om['basis']}.")
    lines.append("")
    lines.append("* cost or labor hours not confirmed yet (placeholder in config/costs.csv)")
    if result.get("labor_rates"):
        lines += ["", "Labor rates (hourly wage before burden):"]
        lines += [f"  {t}: ${r['hourly_wage']:.2f} ({r['source']})" for t, r in result["labor_rates"].items()]
    if result["assumptions"]:
        lines += ["", "Assumptions:"] + [f"  - {a}" for a in result["assumptions"]]
    return "\n".join(lines) + "\n"


def compare(old, new):
    """Cost changes between two revisions, per material."""
    def by_material(r):
        return {i["material"]: i for i in r["line_items"]}
    a, b = by_material(old), by_material(new)
    changes = []
    for name in sorted(set(a) | set(b)):
        qa = a.get(name, {}).get("quantity", 0)
        qb = b.get(name, {}).get("quantity", 0)
        ta = a.get(name, {}).get("total_price", 0)
        tb = b.get(name, {}).get("total_price", 0)
        if qa != qb or ta != tb:
            changes.append({"material": name, "quantity_change": round(qb - qa, 2),
                            "cost_change": round(tb - ta, 2)})
    return {"from": old["revision"], "to": new["revision"],
            "total_change": round(new["grand_total"] - old["grand_total"], 2),
            "changes": changes}
