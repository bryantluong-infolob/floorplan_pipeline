# Door-swing scale check on sheets with two printed scales

Reproduces the study written up for the review (December 2026). Run from the project
folder, after the bench has ingested the sets (`python -m pipeline.harness`):

```bash
# current decide_scale(): each drawing at every scale printed on its sheet, and half-size
python -I tools/scale_study/current_check.py '[["casco_bay_hs_bidset_2018.pdf",5],["holabird.pdf",41],["set.pdf",3]]'
# prototype: leafed door swings scored against standard door widths
python -I tools/scale_study/prototype.py '[["casco_bay_hs_bidset_2018.pdf",5],["casco_bay_hs_bidset_2018.pdf",4],["holabird.pdf",41],["holabird.pdf",46],["set.pdf",3]]'
```

Arguments are `[file name, page index from 0]` pairs. Each prints one JSON line per drawing
(and one for the whole sheet).
