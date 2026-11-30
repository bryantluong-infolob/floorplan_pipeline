"""Labor rates by location, from free official sources.

  1. Location -> metro area: US Census geocoder (free, no key).
  2. Metro area -> hourly wage for each construction trade: BLS Occupational Employment
     and Wage Statistics (OEWS) through the BLS public API. Where a metro area has no
     figure for a trade, the state figure is used, then the national one.

Results are cached in config/labor_rates_cache.json, because the BLS API allows 25
requests a day without a key (500 with a free key: set BLS_API_KEY).
"""
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[2] / "config"
CACHE = CONFIG / "labor_rates_cache.json"
UA = {"User-Agent": "floorplan-pipeline (cost estimating)"}

# Construction trades (Standard Occupational Classification codes)
TRADES = {
    "carpenter": "472031", "drywall installer": "472081", "taper": "472082",
    "painter": "472141", "floor layer": "472042", "carpet installer": "472041",
    "tile setter": "472044", "mason": "472021", "glazier": "472121",
    "insulation worker": "472131", "laborer": "472061", "cement mason": "472051",
    "electrician": "472111", "plumber": "472152", "roofer": "472181",
}
STATES = {"AL": "01", "AK": "02", "AZ": "04", "AR": "05", "CA": "06", "CO": "08", "CT": "09", "DE": "10",
          "DC": "11", "FL": "12", "GA": "13", "HI": "15", "ID": "16", "IL": "17", "IN": "18", "IA": "19",
          "KS": "20", "KY": "21", "LA": "22", "ME": "23", "MD": "24", "MA": "25", "MI": "26", "MN": "27",
          "MS": "28", "MO": "29", "MT": "30", "NE": "31", "NV": "32", "NH": "33", "NJ": "34", "NM": "35",
          "NY": "36", "NC": "37", "ND": "38", "OH": "39", "OK": "40", "OR": "41", "PA": "42", "RI": "44",
          "SC": "45", "SD": "46", "TN": "47", "TX": "48", "UT": "49", "VT": "50", "VA": "51", "WA": "53",
          "WV": "54", "WI": "55", "WY": "56"}
CITY_STATE_RE = re.compile(r"\b([A-Z][A-Za-z.' -]{1,40}?),\s*(" + "|".join(STATES) + r")\b")
STATE_NAMES = {"ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR", "CALIFORNIA": "CA",
               "COLORADO": "CO", "CONNECTICUT": "CT", "DELAWARE": "DE", "DISTRICT OF COLUMBIA": "DC",
               "FLORIDA": "FL", "GEORGIA": "GA", "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL",
               "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS", "KENTUCKY": "KY", "LOUISIANA": "LA",
               "MAINE": "ME", "MARYLAND": "MD", "MASSACHUSETTS": "MA", "MICHIGAN": "MI", "MINNESOTA": "MN",
               "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT", "NEBRASKA": "NE", "NEVADA": "NV",
               "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM", "NEW YORK": "NY",
               "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK", "OREGON": "OR",
               "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC", "SOUTH DAKOTA": "SD",
               "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT", "VERMONT": "VT", "VIRGINIA": "VA",
               "WASHINGTON": "WA", "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY"}
CITY_STATENAME_RE = re.compile(r"\b([A-Z][A-Za-z.' -]{1,40}?),\s*(" + "|".join(sorted(STATE_NAMES, key=len, reverse=True))
                               + r")\b", re.I)


def find_location_text(texts):
    """'City, ST' of the project from the drawings' text, e.g. 'McHenry, MD'.

    texts: strings, or (text, font size) pairs. Title blocks also print the architects'
    and engineers' office addresses on every sheet, so:
      - a location must be a line of its own ('MCHENRY, MD') or written in title case;
        inside note text ('...SUPPLY REGISTER, OR...') a state code is just a word
      - full state names count too ('CITY OF BALTIMORE, MARYLAND')
      - bigger text counts more: the project's location is printed larger than the
        consultants' office addresses
      - office addresses usually carry a ZIP code, so a ZIP lowers the weight a little
    """
    from collections import Counter
    found = Counter()
    for item in texts:
        t, size = (item, 10.0) if isinstance(item, str) else (item[0], float(item[1] or 10.0))
        matches = [(m, m.group(2).upper()) for m in CITY_STATE_RE.finditer(t)]
        matches += [(m, STATE_NAMES[m.group(2).upper()]) for m in CITY_STATENAME_RE.finditer(t)]
        for m, state in matches:
            city = re.sub(r"^(CITY|TOWN|VILLAGE|COUNTY) OF\s+", "", m.group(1).strip(), flags=re.I)
            if not (2 <= len(city) <= 30) or any(ch.isdigit() for ch in city) or len(city.split()) > 3:
                continue
            rest = t[m.end(2):]
            has_zip = bool(re.match(r"\s+\d{5}", rest))
            whole_line = re.fullmatch(r"\s*(\d{5}(-\d{4})?)?\s*", rest) is not None and \
                len(t[:m.start()].split()) <= 3
            title_case = city[0].isupper() and any(c.islower() for c in city)
            if not (whole_line or title_case):
                continue
            found[f"{_title(city)}, {state}"] += size * (0.6 if has_zip else 1.0)
    return found.most_common(1)[0][0] if found else None


def _title(city):
    """'MCHENRY' / 'McHenry' -> 'McHenry'; keeps mixed case as written."""
    return city if any(c.islower() for c in city) else city.title()


def _get_json(url, data=None):
    req = urllib.request.Request(url, data=data, headers={**UA, **({"Content-type": "application/json"} if data else {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def geocode(place):
    """'196 Allen Avenue, Portland, ME' or 'Portland, ME' -> metro area and state."""
    tries = [place]
    m = CITY_STATE_RE.search(place)
    if m:
        tries.append(f"100 Main Street, {m.group(1).strip()}, {m.group(2)}")   # city only: any address in it
    for q in tries:
        url = ("https://geocoding.geo.census.gov/geocoder/geographies/onelineaddress?" +
               urllib.parse.urlencode({"address": q, "benchmark": "Public_AR_Current", "vintage": "Current_Current",
                                       "layers": "Metropolitan Statistical Areas,States", "format": "json"}))
        try:
            matches = _get_json(url)["result"]["addressMatches"]
        except Exception:
            continue
        if matches:
            g = matches[0]["geographies"]
            metro = (g.get("Metropolitan Statistical Areas") or [{}])[0]
            state = (g.get("States") or [{}])[0]
            return {"place": place, "metro_code": metro.get("CBSA") or metro.get("GEOID"),
                    "metro_name": metro.get("NAME"), "state_fips": state.get("STATE") or state.get("GEOID"),
                    "state_name": state.get("NAME")}
    if m:                                                    # couldn't geocode: state only
        return {"place": place, "metro_code": None, "metro_name": None,
                "state_fips": STATES[m.group(2)], "state_name": m.group(2)}
    return None


def _series(area_type, area_code, soc):
    return f"OEU{area_type}{area_code}000000{soc}03"              # 03 = mean hourly wage


def _fetch(series_ids):
    body = {"seriesid": series_ids, "latest": True}
    if os.getenv("BLS_API_KEY"):
        body["registrationkey"] = os.environ["BLS_API_KEY"]
    out = {}
    for i in range(0, len(series_ids), 25):
        body["seriesid"] = series_ids[i:i + 25]
        res = _get_json("https://api.bls.gov/publicAPI/v2/timeseries/data/", json.dumps(body).encode())
        if res.get("status") != "REQUEST_SUCCEEDED":
            raise RuntimeError("BLS API: " + "; ".join(res.get("message", [])))
        for s in res["Results"]["series"]:
            if s["data"]:
                d = s["data"][0]
                try:
                    out[s["seriesID"]] = (float(d["value"]), d["year"])
                except ValueError:
                    pass                                          # suppressed figures ('-', '*')
    return out


def labor_rates(place):
    """Hourly wage per trade for a place, with where each figure came from."""
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    if place in cache:
        return cache[place]
    loc = geocode(place)
    if loc is None:
        raise ValueError(f"couldn't find '{place}'; use 'City, ST' or a street address")
    levels = []
    if loc["metro_code"]:
        levels.append(("M", f"00{loc['metro_code']}", loc["metro_name"]))
    levels.append(("S", f"{loc['state_fips']}00000", loc["state_name"]))
    levels.append(("N", "0000000", "United States"))
    ids = [_series(t, a, soc) for t, a, _ in levels for soc in TRADES.values()]
    values = _fetch(ids)
    rates = {}
    for trade, soc in TRADES.items():
        for t, a, name in levels:
            v = values.get(_series(t, a, soc))
            if v:
                rates[trade] = {"hourly": v[0], "year": v[1], "area": name,
                                "source": f"BLS OEWS {v[1]}, {name}, mean hourly wage"}
                break
    result = {"location": loc, "rates": rates, "fetched": date.today().isoformat()}
    cache[place] = result
    CACHE.write_text(json.dumps(cache, indent=2))
    return result
