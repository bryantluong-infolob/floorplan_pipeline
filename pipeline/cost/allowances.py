"""Order-of-magnitude completion of a partial takeoff.

The takeoff measures what the floor plans show (walls, doors, windows, room finishes).
Everything else a building costs (structure, envelope and roof, mechanical, plumbing,
electrical, fire protection, elevators, casework and equipment, ceilings and specialties,
site work) is added as an allowance per square foot of gross floor area, by building
type, from config/allowances.json, plus general conditions and a design contingency.

The allowance rates are rough rule-of-thumb figures: the result is an order-of-magnitude
total, clearly separated from the measured part.
"""
import json
import re
from pathlib import Path

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

CONFIG = Path(__file__).resolve().parents[2] / "config"
SF_PER_M2 = 10.7639

TYPE_WORDS = {
    "higher_ed_science": ["COLLEGE", "UNIVERSITY", "SCIENCE", "STEM", "CHEMISTRY", "BIOLOGY", "PHYSICS",
                          "LABORATORY", "LAB", "MICROBIOLOGY", "PREP"],
    "k12_school": ["HIGH SCHOOL", "MIDDLE SCHOOL", "ELEMENTARY", "SCHOOL", "CLASSROOM", "GRADE", "GYMNASIUM",
                   "CAFETERIA", "PRINCIPAL", "MEDIA CENTER", "KINDERGARTEN"],
    "public_safety": ["FIRE STATION", "AMBULANCE", "EMS", "APPARATUS", "POLICE", "PUBLIC SAFETY", "BASE STATION"],
    "office": ["OFFICE BUILDING", "OPEN OFFICE", "WORKSTATION", "TENANT"],
    "residential": ["RESIDENCE", "APARTMENT", "DWELLING", "BEDROOM", "LIVING ROOM", "CONDOMINIUM"],
}


def load_config():
    return json.loads((CONFIG / "allowances.json").read_text())


def detect_building_type(texts):
    """Building type from the drawings' text (project title, room names). Project-level
    phrases (on title blocks and the cover, so repeated) weigh in naturally."""
    blob = " " + " ".join(t.upper() for t in texts) + " "
    scores = {}
    for btype, words in TYPE_WORDS.items():
        scores[btype] = sum(len(re.findall(r"\b" + re.escape(w) + r"\b", blob)) * (3 if " " in w else 1)
                            for w in words)
    # a college with science labs beats generic "classroom" counts
    if scores["higher_ed_science"] and re.search(r"\b(COLLEGE|UNIVERSITY)\b", blob):
        scores["higher_ed_science"] *= 2
    best = max(scores, key=scores.get)
    return (best, scores) if scores[best] >= 3 else ("general", scores)


def floor_area_m2(floor):
    """Gross area of one floor: the footprint covered by its walls and rooms, with gaps
    in the outer walls (storefronts, openings up to ~3 m) bridged and holes filled."""
    shapes = [LineString([w["start"], w["end"]]).buffer(w["thickness"] / 2) for w in floor.get("walls", [])]
    shapes += [Polygon(r["outline"]).buffer(0.05) for r in floor.get("rooms", []) if len(r["outline"]) >= 3]
    if not shapes:
        return 0.0
    bridge = 1.5
    closed = unary_union(shapes).buffer(bridge, join_style=2)
    parts = getattr(closed, "geoms", [closed])
    filled = unary_union([Polygon(p.exterior) for p in parts if p.geom_type == "Polygon"])
    footprint = filled.buffer(-bridge, join_style=2)
    # ignore stray bits (a detached wall far away): keep pieces of a real size
    pieces = [g for g in getattr(footprint, "geoms", [footprint]) if g.area >= 10]
    return sum(g.area for g in pieces)


def _poly_area(pts):
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2


def gross_area(building):
    by_level = {f["level"]: f for f in building["floors"]}
    total = 0.0
    for f in building["floors"]:
        src = by_level.get(f.get("same_as"), f)
        total += floor_area_m2(src)
    net = sum(_poly_area(r["outline"]) for f in building["floors"]
              for r in by_level.get(f.get("same_as"), f)["rooms"])
    return {"gross_m2": round(total, 1), "gross_sf": round(total * SF_PER_M2), "net_room_m2": round(net, 1)}


def compute(gross_sf, building_type, project_type, measured_total, cfg=None):
    cfg = cfg or load_config()
    bt = cfg["building_types"].get(building_type) or cfg["building_types"]["general"]
    reno = cfg["renovation_factors"] if project_type == "renovation" else {}
    items = []
    for system, rate in bt["per_sf"].items():
        factor = reno.get(system, 1.0)
        amount = round(gross_sf * rate * factor, 2)
        if amount:
            items.append({"system": system, "description": cfg["systems"].get(system, system),
                          "rate_per_sf": round(rate * factor, 2), "amount": amount})
    allowance_total = round(sum(i["amount"] for i in items), 2)
    before = measured_total + allowance_total
    gc = round(before * cfg["general_conditions"], 2)
    contingency = round((before + gc) * cfg["contingency"], 2)
    total = round(before + gc + contingency, 2)
    return {
        "building_type": building_type if building_type in cfg["building_types"] else "general",
        "building_type_label": bt["label"],
        "project_type": project_type,
        "items": items,
        "allowance_total": allowance_total,
        "general_conditions": {"rate": cfg["general_conditions"], "amount": gc},
        "contingency": {"rate": cfg["contingency"], "amount": contingency},
        "total": total,
        "total_per_sf": round(total / gross_sf, 2) if gross_sf else None,
        "typical_total_per_sf": bt["typical_total_per_sf"],
        "basis": "rough rule-of-thumb allowances per square foot (config/allowances.json), not sourced prices",
    }
