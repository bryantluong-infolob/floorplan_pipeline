"""Command line:

  python -m pipeline.cli ingest plans.pdf --project "Sample House" --revision "Rev 1"
  python -m pipeline.cli ingest locked.pdf --password secret
  python -m pipeline.cli standardize <doc_hash>     (re-run steps 5-10 on a stored PDF)
  python -m pipeline.cli estimate-doc <doc_hash>    (cost estimate from its stored standard file)
  python -m pipeline.cli status
  python -m pipeline.cli estimate samples/standard_building_example.json --out out/rev1
  python -m pipeline.cli compare out/rev1/estimate.json out/rev2/estimate.json
"""
import argparse
import json

from . import db
from .cost.estimate import compare, estimate, format_table, load_json, write_outputs
from .ingest import process_incoming, upload
from .standardize import estimate_document, standardize


def main():
    p = argparse.ArgumentParser(prog="pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("ingest", help="upload, validate, store, and split a PDF")
    i.add_argument("pdf")
    i.add_argument("--project")
    i.add_argument("--revision")
    i.add_argument("--supersedes", help="doc_hash of the revision this replaces")
    i.add_argument("--password", help="for password-protected PDFs (never stored)")

    i.add_argument("--no-standardize", action="store_true", help="stop after splitting")

    s = sub.add_parser("standardize", help="classify, extract, assemble, check, and store")
    s.add_argument("doc_hash")

    ed = sub.add_parser("estimate-doc", help="cost estimate from a stored document's standard file")
    ed.add_argument("doc_hash")
    ed.add_argument("--location", help="'City, ST' or an address for labor rates (default: read from the drawings)")
    ed.add_argument("--building-type", choices=["k12_school", "higher_ed_science", "office", "residential",
                                                 "public_safety", "general"], help="default: read from the drawings")
    ed.add_argument("--project-type", choices=["new", "renovation"], help="default: read from the drawings")

    sub.add_parser("status", help="list documents and intake results")

    e = sub.add_parser("estimate", help="cost estimate from a standard building file")
    e.add_argument("standard_file")
    e.add_argument("--out", default="out")

    c = sub.add_parser("compare", help="cost changes between two estimates")
    c.add_argument("old_estimate")
    c.add_argument("new_estimate")

    args = p.parse_args()

    if args.cmd == "ingest":
        key = upload(args.pdf)
        result = process_incoming(key, project=args.project, revision=args.revision,
                                  supersedes=args.supersedes, password=args.password)
        print(json.dumps(result, indent=2))
        if result["status"] in ("accepted", "warned") and not args.no_standardize:
            print(json.dumps(standardize(result["doc_hash"]), indent=2))

    elif args.cmd == "standardize":
        print(json.dumps(standardize(args.doc_hash), indent=2))

    elif args.cmd == "estimate-doc":
        print(format_table(estimate_document(args.doc_hash, location=args.location,
                                             building_type=args.building_type, project_type=args.project_type)))

    elif args.cmd == "status":
        conn = db.connect()
        for r in conn.execute("SELECT doc_hash, original_filename, project, revision, "
                              "page_count, status, warnings FROM documents"):
            print(dict(r))
        for r in conn.execute("SELECT * FROM intake ORDER BY updated_at"):
            print(dict(r))

    elif args.cmd == "estimate":
        result = estimate(load_json(args.standard_file))
        out = write_outputs(result, args.out)
        print(format_table(result))
        print(f"Saved to {out}/estimate.json, estimate.csv, estimate.txt")

    elif args.cmd == "compare":
        print(json.dumps(compare(load_json(args.old_estimate), load_json(args.new_estimate)), indent=2))


if __name__ == "__main__":
    main()
