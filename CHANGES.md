# Changes after the review of main at 9d7efe7

This round covers the first item of the review: the unlock endpoint and the
related points on the same path. Each bug got a test first (`tests/test_security.py`);
all 18 of those failed on 9d7efe7, then pass after the fix. A 19th test guards
that a correct password within the limit still works.

## What the unlock bug actually did

Reproduced before fixing. A `text/plain` POST to `/api/unlock` with
`{"incoming_key": "../../victim.txt"}`, no session, returned 200 and the file
was **destroyed, not moved**: the quarantine copy was written through the same
escaping path onto the file itself, and then the "incoming" original (the same
file) was deleted. After the fix the same request gets 403 and the file is untouched.

## Fixes

| Review point | Fix | Tests |
|---|---|---|
| `incoming_key` from the request reaches `LocalStorage._path` | `upload()` issues keys of the form `<32 hex>.pdf`; `process_incoming()` refuses any other key (ValueError). `/api/unlock` takes an `upload_id`, checks it against `^[0-9a-f]{32}$`, and builds the key itself. | `test_unlock_cannot_reach_files_outside_the_buckets`, `test_process_incoming_refuses_keys_it_did_not_issue` |
| Defense in depth | `check_key()` in `storage.py`, used by both LocalStorage and OCIStorage: refuses `..`, `.`, empty segments, absolute paths, backslashes, control characters and bad bucket names. LocalStorage also checks the resolved path stays inside the bucket (covers symlinks). | `test_storage_refuses_keys_outside_the_bucket` (7 cases), `test_storage_refuses_bad_bucket_names` |
| No session; `get_json(force=True)` accepts posts from any page | Signed Flask session per browser (`SameSite=Strict`, `HttpOnly`). Every POST needs the session's CSRF token (header for fetch, hidden field for forms) and, when the browser sends one, a same-host `Origin`/`Referer`. `/api/unlock` requires `application/json` and an upload id issued to that session. | `test_unlock_needs_the_session_that_uploaded_the_file`, `test_unlock_refuses_cross_site_posts`, `test_upload_needs_the_csrf_token` |
| Password attempts not throttled | 5 wrong passwords per file, then a 15-minute lockout. Counted by the SHA-256 of the uploaded file, so uploading it again doesn't reset the count. The page shows tries left. | `test_password_attempts_are_limited_per_document`, `test_correct_password_within_the_limit_still_works` |
| `--password` visible in `ps` and shell history | Option removed. `--ask-password` prompts without echo, or `FLOORPLAN_PDF_PASSWORD` is read from the environment. | `test_cli_has_no_password_option`, `test_cli_reads_the_password_from_the_environment_or_a_prompt` |
| Uploads keyed by bare file name | Generated id per upload; the original name travels as object metadata and is what's recorded in `documents` and `intake`. | `test_two_files_with_the_same_name_dont_overwrite_each_other`, `test_upload_keys_are_generated_ids` |

Also: the results page forms (Save review, Run cost estimate) carry the CSRF
token; `intake` gained an `original_filename` column (old databases are migrated
on connect); a `password_attempts` table was added.

Two existing tests encoded the old behavior and were updated:
`test_not_a_pdf_and_corrupted_go_to_quarantine` now checks quarantined files by
their original-name metadata, and `test_web_upload_stops_after_standardizing`
sends the CSRF token.

## What this is not

The session proves "same browser that uploaded it", not "a signed-in user".
There is still no sign-in, so this is safe for one person on their own machine,
not for a shared server. That needs user accounts first, and then:

## Round 2: correctness, tests and design points

Tests first again, in `tests/test_correctness.py` (11 tests). 8 failed before the fixes;
3 passed already, which confirmed two things that worked but had no test (an
interrupted split resumes, the validation time limit rejects).

| Review point | Fix | Tests |
|---|---|---|
| Ingest not safe to re-run after stopping between storing raw and recording it | If `raw/<sha256>.pdf` already exists it is used as is (the key is the content hash, so it's the same file); the write-once bucket is no longer written twice. | `test_ingest_can_rerun_after_stopping_between_store_and_record` |
| Half-size check doubled the scale after walls and gaps were paired | New `decide_scale()` runs before anything is measured: printed dimensions first (they decide when enough agree), door swings only when dimensions can't, otherwise the label. Walls, gaps and doors are then found once, at the final scale. | `test_half_size_print_is_corrected_before_walls_and_openings_are_measured` |
| Record where each scale came from | Every floor carries `scale: {n, stated_n, source, evidence}`; `source` is `scale label`, `dimension check`, `door swings`, `user` (typed on the review page) or `other plans`. A typed scale is kept; checks only add notes. | `test_scale_source_is_recorded` |
| Positional ids (`d1`, `d2`) | Ids are a hash of the sheet number, element type and geometry on a 2 pt page grid (`w-3f9a1c0b2e`); openings hash their wall id and position along it; rooms their name and number. Duplicates get `-2`. | `test_element_ids_dont_depend_on_drawing_order`, `test_ids_are_not_positional` |
| OCR exception swallowed (`_title_ocr`) | Logged, saved next to the page (`ocr_error.json`), added to the document's warnings (shown after upload) and to the standardizing notes (shown on the results page). | `test_ocr_failure_is_reported` |
| No tests for validation timeout, size cap, interrupted split | Added. Writing the size-cap test found that since validation moved to a spawned process, the cap was read in that new process (only the environment variable worked, and only after starting it). The size is now checked first, in the calling process. | `test_validation_time_limit_rejects`, `test_size_cap_rejects`, `test_interrupted_split_resumes` |
| Metres only | The schema's `units` is now `["m"]` only (the code already only wrote metres). | `test_schema_is_metres_only` |
| Word lists in config | `config/drawing_words.json`: content-type words, not-floor-plan words, sheet series, engineering prefixes, level patterns and level words. Built-in defaults are used if the file is missing. | `test_drawing_word_lists_live_in_config` |
| Pin dependency versions | `requirements.txt` pins exact versions (the set running on Python 3.14 on the Mac), installed and tested here too. Pinning `rapidocr` fixes its OCR model versions. | full suite and harness on the pinned set |

### What the scale-order bug did on a real set

Casco Bay A101 Level 2 run with its scale halved (as a half-size print reads),
compared with the correct scale. Casco Bay has too few readable dimensions for the
dimension check to decide, so the door swings have to catch it:

| | Walls | Doors | Windows | Named rooms | Scale decided by |
|---|---|---|---|---|---|
| Correct scale | 120 | 44 | 13 | 16 | scale label |
| Half size, old order | 99 | 40 | 18 | 17 | (doubled after measuring) |
| Half size, new order | 120 | 44 | 13 | 16 | door swings |

The old order lost 21 walls and 4 doors and mis-typed openings, because thin walls
and openings were tested against metre limits at half their real size. On the
small test house both orders agree: its walls and openings are large enough to
pass the limits either way, so the house alone wouldn't have shown the bug.

## Still open from the review

1. **Per-customer dedupe** and **sign-in**: need user accounts first.
2. **Keep the source dimension string as evidence** next to each value (only the
   scale's evidence is recorded so far).
3. **Licence file**: needs a decision on which licence (or "proprietary, Infolob").
4. ~~**Write-up:** how the door-swing scale check behaves on sets with two printed scales.~~ Done: shared as a doc; scripts in `tools/scale_study/`. The current check was right in 6 of 9 cases; a prototype (leafed swings scored against standard door widths) in 9 of 9.


## Round 3: windows from window tags (not from the review)

Windows were the weakest element (set.pdf found none; many were false openings).
They're now read from the drawings' own window tags; see README, "Windows from
window tags". New module `pipeline/windows.py`, tests in `tests/test_windows.py` (6).

| Set | Windows before | Windows now | From tags |
|---|---|---|---|
| Casco Bay | 13 | 18 | 9 (W1-W5) |
| Garrett | 28 | 40 | 27 (SF, CW) |
| Holabird | 50 | 50 | 0 (overall plans carry no tags) |
| set.pdf | 0 | 0 | 0 (tags unreadable by OCR) |

Checks against the drawings: Casco W1 measures 5.08 m, the 16'-8" its window
schedule lists; Garrett SF3 measures 1.85 m, the 6'-1" its dimension strings show.

Known limits: a row of windows split by narrow piers drawn with thin lines can come
out as one long storefront (Garrett's angled north wall); window heights are still
defaults (schedules aren't read for heights yet; done in round 4).

## Round 4: heights, partial plans, correcting by hand, progress

- **Door and window heights from schedules** (`pipeline/opening_heights.py`): Casco 42 of 45
  doors and 9 of 30 windows, Garrett 29 of 33 doors, Holabird 152 of 212 doors.
- **Partial plans stitched into floors** (`pipeline/stitch.py`): Holabird now reads its six
  1/8" partial plans placed on the 1/16" overall plans (walls 853 to 1033, doors 169 to 212).
- **Correction editor** (`/edit/<doc>/<floor>`, `pipeline/editor.py`, `pipeline/corrections.py`):
  add, move and delete walls, doors, windows and rooms; corrections persist across re-reads
  and score the reader ("Matches corrections %" in the harness).
- **Background processing with a progress bar** (`pipeline/jobs.py`), done earlier in this round.
- Also from round 3's list: walls drawn as solid fills, and the door-swing scale check.

Tests: 89 (was 73).

## Round 5: confidence

Review items went from 39 / 25 / 57 / 7 (Casco / Garrett / Holabird / set.pdf) to 7 / 4 / 8 / 1.
- Doors and windows always fit inside their walls (`pipeline/fit_openings.py`): slid along the
  wall, moved to the wall piece they sit in, or the wall lengthened slightly.
- "Might be a floor plan" only for pages with room names, a scale or plan-like title, and a
  title that doesn't say it's something else; the sheet-index check skips telecom, civil,
  landscape and site sheets.
- Areas closed off by walls on every side keep confidence 0.8 without a label (their outline
  is sure; only the name is missing); wall cavities under 0.5 m² are left out.
- Cross-checks raise confidence: doors and windows whose width the schedule lists, walls shown
  on both a partial and the overall plan, wall thickness up to 0.65 m (old masonry).
What's left in review is real: door openings with no swing drawn, rooms whose outline doesn't
match their tag area, windows sized from their type rather than measured.
