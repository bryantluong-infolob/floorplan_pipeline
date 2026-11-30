# Floor Plan Pipeline: PDF ingestion → standardizer → cost estimator

Upload a vector PDF plan set and it is checked, saved, standardized, and stored. The cost estimate is a separate step you run when you want it.

| Strategy step | Status | Code |
|---|---|---|
| 1. Upload | Built | `pipeline/web.py` (upload page), `pipeline/ingest.py` → `upload()` |
| 2. Validate | Built | `pipeline/validate.py` |
| 3. Store raw PDF | Built | `pipeline/ingest.py` → `process_incoming()` |
| 4. Split into pages | Built | `pipeline/ingest.py` → `split_document()` |
| 5. Classify pages | Built (rules + set profile; vision model fallback later) | `pipeline/classify.py` |
| 6. Clear images of scans | Not yet | |
| 7. Extract floor plan | Built for **vector** pages; scanned pages not yet | `pipeline/extract_vector.py` |
| 8. Manual review | Pick floor plan pages, level and scale on the results page (editing walls/rooms not yet) | `pipeline/web.py` → `/review` |
| 9. Assemble floors | Built (default heights, corner alignment) | `pipeline/standardize.py` |
| 10. Check standard file | Built | `pipeline/standardize.py` → `check()` |
| 12. Estimate material costs | Built; runs only when asked | `pipeline/cost/estimate.py`, `estimate_document()` |

`samples/standard_building_example.json` is a hand-written standard file
you can still run the estimator on directly.

## What's been tested on real plan sets

| Set | Floor plans found | Notes |
|---|---|---|
| Casco Bay HS (28 pages, Revit, pages stored rotated) | A101: Level 2 (1/8") and Level 1 (1/4") on one sheet | 2 floors, 146 walls, 18 named rooms (11 match their tag area within 10%) |
| Garrett College (113 pages) | A-1.1 Level 1 | 137 walls, 48 named rooms; sideways sheet titles |
| Holabird (96 pages) | A-0.5 Level 1, A-0.6 Level 2 (overall plans, 1/16") | 859 walls, 212 named rooms; "Partial ... Area A/B/C" plans not used yet |
| set.pdf (47 pages, AutoCAD) | A2.1 Level 1 | text drawn as shapes (SHX fonts), read with OCR: 309 walls, 35 doors, 18 rooms |

## How the standardizer reads a vector plan (first version)

1. **Classify** every page from its text lines (`pipeline/sheets.py`): the
   sheet number (largest sheet-number text near the edge), the title block
   around it, the set's title block template (text repeated on most sheets,
   which is ignored), the sheet title, every drawing's caption and scale
   (one sheet can hold several drawings at different scales), and the
   cover's sheet index. Engineering sheets (M, E, P, S, C, L, K...) are
   never floor plans. Reflected ceiling,
   demolition, enlarged, roof and site plans are excluded. Pages where
   several clues agree become anchors; the set's profile (title block
   location, plan sheet series, usual scale) is learned from them and used
   to re-check uncertain pages.
2. **Find each drawing's area** on the sheet by grouping linework (dashed
   grid lines and long leaders that bridge drawings are left out), then
   cutting groups apart between captions.
3. **Extract** each floor plan drawing: keep the heaviest pen lines (walls),
   pair parallel lines a wall's thickness apart into wall centerlines, join
   wall pieces that line up (the gap between them is a door if there's a
   swing arc, a window if there are thin lines across it), extend wall ends
   to meet. Rooms grow out from their labels until they hit walls or the
   building footprint; labels sharing one open area split it at its
   narrowest points. When the tag prints an area ("988 SF") the result is
   checked against it; open rooms pieced together to match it are flagged. A
   door-width check catches half-size prints.
4. **Assemble** floors in level order with default heights; identical
   floors are marked "same as".
5. **Check** the file against the schema plus geometry checks, flag
   anything below the confidence threshold, and **store** it in the output
   bucket as `standard/{doc_hash}.json`. Re-standardizing removes any old
   estimate, since it was based on the previous version.

What it can't do yet: scanned pages, walls drawn as solid fills or single
lines, reading wall types/finishes from legends and schedules, reading
floor heights from sections, aligning floors on the column grid.
Everything it assumed is listed on the results page.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run `source .venv/bin/activate` again in each new terminal.

## Upload page (easiest)

```bash
python -m pipeline.web
```

Your browser opens to http://localhost:8000. Press **Choose PDFs**, then
**Upload**. You can also drag PDFs onto the page. Each file is checked,
saved, split, standardized, and stored, and the result shows below:

- **Saved … Standardized and stored: N floor plan pages, …**: done;
  press **View results** to see every floor and room it found, what needs
  review, previews of every page (floor plan pages outlined; click one to
  open it larger), how every page was classified, and a download of the
  standard file. The cost estimate is optional: press **Run cost estimate** there.
- **Already uploaded**: a duplicate; nothing new saved
- **Not saved**: rejected (with the reason) and moved to quarantine
- **Password protected**: a password box appears; enter it and press
  **Unlock** (the password is never stored)

Project and revision are optional, under "Project and revision".
The page works the same with local folders or OCI buckets (`STORAGE=oci`).

## When a file needs review

The results page lists why under **Needs review**. If a floor plan was
missed (it flags pages that have room names but weren't recognized), or a
page was wrongly picked:

1. Under **Page previews**, tick **Floor plan** under every page that is a
   floor plan, and untick any that isn't. Click a preview to see it larger.
2. Level and scale fill in automatically. Level comes from the drawing
   title, or else the room numbers (201, 202 → Level 2), or else the sheet
   number (A-102 → Level 2). Scale comes from the scale label, or else the
   scale the other floor plans use. A note under each box says when it was
   guessed; change it if it's wrong. You're only asked to type one in when
   it can't be worked out.
3. Press **Save and re-standardize**.

Your choices are saved and win over the automatic classification every
time that file is standardized again (the page shows "set by you").

## Run it from the command line

```bash
# Ingest a PDF (validate, store, split, standardize, store the standard file)
python -m pipeline.cli ingest plans.pdf --project "Sample House" --revision "Rev 1"

# Re-run standardizing on a stored PDF (after changing settings or code)
python -m pipeline.cli standardize <doc_hash>

# Cost estimate from a stored PDF's standard file (optional)
python -m pipeline.cli estimate-doc <doc_hash>

# Password-protected PDF (the password is never stored)
python -m pipeline.cli ingest locked.pdf --password secret

# See documents and what happened to every upload
python -m pipeline.cli status

# Cost estimate from a standard building file
python -m pipeline.cli estimate samples/standard_building_example.json --out out/rev1

# Cost changes between two revisions
python -m pipeline.cli estimate samples/standard_building_example_rev2.json --out out/rev2
python -m pipeline.cli compare out/rev1/estimate.json out/rev2/estimate.json
```

The estimate is saved three ways: `estimate.json` (matches
`schemas/cost_estimate_schema.json`), `estimate.csv` (for Excel), and
`estimate.txt` (readable table).

## Test harness (measuring accuracy on real plan sets)

```bash
python -m pipeline.harness              # every PDF in bench/pdfs
python -m pipeline.harness --only casco # just one
```

Put your test PDFs in `bench/pdfs/` and list what each should produce in
`bench/expected.json` (floor plan sheets and levels). Each run reports, per
PDF: floor plan sheets and levels found vs expected, walls, doors,
windows, rooms, named rooms, **tag match %** (rooms whose outline is within
10% of the area printed on their tag), median door width (real doors are
about 0.8-1.0 m), review items and time. It's saved in
`bench/runs/<date-time>/` as `report.md`, `report.json` and `index.html`
(open it in a browser to see an overlay of every floor), with changes
since the previous run marked ▲ better / ▼ worse. Ingestion is cached in
`bench/data`, so after the first run only standardizing is repeated.

## Tests

```bash
python tests/make_fixtures.py   # creates test PDFs, including a 6-sheet vector plan set
pytest -q
```

Covers: good PDFs stored and split, fake and corrupted PDFs quarantined,
duplicates skipped, locked PDFs waiting for a password, scanned-page clues,
the locked raw bucket, the estimator's math (areas, openings, waste,
repeated floors, defaults, totals, revision comparison), page
classification, and extraction accuracy against a drawing with known
dimensions (wall lengths and thicknesses, door widths, room areas).

## Storage: local or OCI

By default everything runs locally. Buckets are folders under `data/buckets/`
and the database is SQLite at `data/pipeline.db`. The raw bucket refuses
overwrites and deletes, like the OCI retention rule.

To use OCI Object Storage instead:

```bash
export STORAGE=oci                       # uses ~/.oci/config
export OCI_AUTH=instance_principal       # optional, when running on an OCI VM
export INCOMING_BUCKET=floorplans-incoming RAW_BUCKET=floorplans-raw \
       PAGES_BUCKET=floorplans-pages QUARANTINE_BUCKET=floorplans-quarantine \
       OUTPUT_BUCKET=floorplans-output
```

Create those five buckets first, and add the retention rule to the raw
bucket in the OCI console. All settings are in `pipeline/settings.py`.

## What's saved per page (for classification, step 5)

`pages/{doc_hash}/{page_no}/` holds `thumb.png` (72 DPI), `text.json`
(every word with its position), `lines.json` (text lines with font size
and direction) and `meta.json`, all in the page's displayed orientation
(many plan sets are stored rotated 90 degrees). The heavy linework
(`drawings.json`, compressed) is only read for pages picked as floor plans,
the first time they're standardized. The `pages` table
also stores three clues for vector vs. scanned: number of paths, number of
words, and how much of the page is covered by images.

## OCR (text drawn as shapes, scanned pages)

Some PDFs don't store their text as text: AutoCAD exports often draw it as shapes
(SHX fonts), and scans are pictures. Those pages are read with OCR (RapidOCR,
installed with pip). OCR takes 10-15 seconds per sheet, so it only runs where
text is missing:

- while splitting, the title block edge of pages with almost no real text, so
  sheet numbers and titles can be found
- while standardizing, the whole sheet for floor plans that are missing their
  scale or room labels; the sheet is then classified again with that text

OCR results are saved next to the page (`ocr_words.json`, `ocr_lines.json`) and
merged with any real text. Letters drawn as shapes are kept out of wall finding,
using the text positions OCR reports. The scale reader accepts OCR's usual
mix-ups (`3/16* - 1'0°` reads as 3/16" = 1'-0").

Scanned pages can now be classified, but their walls can't be traced yet: that
needs image-based wall finding.

## How costs are priced

Installed cost = **material + labor**, plus overhead and profit:

- **Material** = purchase quantity (with waste, rounded up to whole sheets, bags,
  pieces) x material cost from `config/costs.csv`.
- **Labor** = installed quantity x labor hours per unit (`config/costs.csv`) x the
  trade's hourly wage at the project location x (1 + burden).
- **Wages** come from the BLS Occupational Employment and Wage Statistics (free,
  official) for the project's metro area, falling back to the state, then the US,
  for trades a metro area has no figure for. The location is found with the US
  Census geocoder. Results are cached in `config/labor_rates_cache.json` (the free
  BLS API allows 25 requests a day; set `BLS_API_KEY` for 500).
- **Location** is read from the drawings (the project's "City, ST" in the title
  blocks; office addresses with ZIP codes are ignored), or typed on the results
  page / passed with `estimate-doc <doc_hash> --location "City, ST"`.
- **Burden and overhead/profit** are in `config/costing.json` (40% and 15% by
  default).

`config/costs.csv` is the sheet to fill in: one row per material with its material
cost, labor hours per unit, the trade, and the source and date of each number. Rows
start as placeholders (`confirmed = no`) and are marked with * in estimates until
someone confirms them.

## Partial takeoff vs. order-of-magnitude total

The measured estimate is a **partial takeoff**: only walls, doors, windows and room
finishes, which is what floor plans show. Every estimate is labelled that way and
shows its cost per square foot of gross floor area (measured from each floor's
walls and rooms).

Underneath, an **order-of-magnitude total** adds rough per-square-foot allowances
for what isn't measured (structure, envelope and roof, HVAC, plumbing, electrical,
fire protection, elevators, casework and equipment, ceilings and specialties, site
work), plus general conditions (10%) and a design contingency (10%), and compares
the result with the typical range for the building type.

- **Building type** (K-12 school, college science/lab, office, residential, public
  safety, general) is read from the drawings (project title, room names).
- **New vs. renovation**: a set with demolition plans is taken as a renovation, which
  keeps only part of the structure, envelope and site allowances.
- Both can be changed on the results page or with `estimate-doc --building-type ...
  --project-type ...`.
- The rates in `config/allowances.json` are **rough rule-of-thumb figures**, not
  sourced prices; replace them with your own.

## Cost estimator settings (`config/`)

All three files hold **placeholder numbers**. Replace them before trusting
any estimate.

- `materials.json`: every material, its category, unit, waste factor, and
  whether it's bought in whole units (sheets, bags) or by measure (m2, m)
- `recipes.json`: what each wall type, finish, and door/window type is made
  of, plus the defaults used when the plans don't say
- `costs.csv`: material cost, labor hours per unit and trade for each material, with sources. Fill it with synthetic test prices with `python -m pipeline.cost.synthetic` (midpoints) or `--seed N` (random within plausible ranges); estimates then say the material costs are synthetic
- `costing.json`: labor burden, overhead and profit, default location
- `allowances.json`: rough $/sf allowances by building type for unmeasured systems, renovation factors, general conditions and contingency
- `price_list.json`: the old material-only prices (kept for reference; no longer used)
- `room_keywords.json`: words that mark room labels (add your own)

Anything the estimator had to assume (a wall with no type, a room with no
finish) is listed under "Assumptions" in every estimate.

## Known limits

- Plans don't name wall types, so walls get a default: exterior walls
  (room on one side only) use W2, interior walls use W1. Change these
  under `defaults` in `config/recipes.json`.

- Wall areas use centerline lengths, so corners are counted slightly twice.
  Fine for a takeoff; refine later if needed.
- Room wall paint area is perimeter × height without subtracting openings
  (listed as an assumption).
- Floor plans don't show structure, foundations, roofing, plumbing,
  electrical, or HVAC. This is a takeoff of what the plans show.
