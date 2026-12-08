"""Command line:

  python -m pipeline.cli ingest plans.pdf --project "Sample House" --revision "Rev 1"
  python -m pipeline.cli ingest locked.pdf --ask-password      (prompts; nothing echoed)
  python -m pipeline.cli set-delete-password                   (the password the app asks before deleting)
  python -m pipeline.cli delete <doc_hash>
  FLOORPLAN_PDF_PASSWORD=... python -m pipeline.cli ingest locked.pdf
  python -m pipeline.cli standardize <doc_hash>     (re-run steps 5-10 on a stored PDF)
  python -m pipeline.cli estimate-doc <doc_hash>    (cost estimate from its stored standard file)
  python -m pipeline.cli status
  python -m pipeline.cli estimate samples/standard_building_example.json --out out/rev1
  python -m pipeline.cli compare out/rev1/estimate.json out/rev2/estimate.json
"""
import argparse
import getpass
import json
import os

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
    # No --password option: a password on the command line shows up in `ps` and shell history.
    i.add_argument("--ask-password", action="store_true",
                   help="prompt for the password of a locked PDF (or set FLOORPLAN_PDF_PASSWORD); never stored")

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

    sub.add_parser("set-delete-password", help="set the password the app asks for before deleting a set")
    dl = sub.add_parser("delete", help="delete a drawing set (asks for the delete password)")
    dl.add_argument("doc_hash")

    args = p.parse_args()

    if args.cmd == "ingest":
        key = upload(args.pdf)
        password = os.environ.get("FLOORPLAN_PDF_PASSWORD") or None
        if args.ask_password and password is None:
            password = getpass.getpass("PDF password: ")
        result = process_incoming(key, project=args.project, revision=args.revision,
                                  supersedes=args.supersedes, password=password)
        print(json.dumps(result, indent=2))
        if result["status"] == "waiting_for_password":
            print("This PDF is password protected. Run again with --ask-password "
                  "(or set FLOORPLAN_PDF_PASSWORD).")
        if result["status"] in ("accepted", "warned") and not args.no_standardize:
            print(json.dumps(standardize(result["doc_hash"]), indent=2))

    elif args.cmd == "set-delete-password":
        from . import admin, db
        conn = db.connect()
        if admin.has_password(conn) and not admin.check_password(conn, getpass.getpass("Current delete password: ")):
            raise SystemExit("Wrong password; not changed.")
        new = getpass.getpass("New delete password: ")
        if new != getpass.getpass("Type it again: "):
            raise SystemExit("The two didn't match; not changed.")
        try:
            admin.set_password(conn, new)
        except ValueError as e:
            raise SystemExit(f"Not changed: {e}.")
        print("Delete password set.")

    elif args.cmd == "delete":
        from . import admin, db
        from .storage import get_storage
        conn = db.connect()
        doc = db.get_document(conn, args.doc_hash)
        if not doc:
            raise SystemExit("No set with that id.")
        if not admin.has_password(conn):
            raise SystemExit("No delete password yet: run  python -m pipeline.cli set-delete-password")
        try:
            ok = admin.check_password(conn, getpass.getpass(f"Delete password for {doc['original_filename']}: "))
        except PermissionError as e:
            raise SystemExit(str(e).capitalize() + ".")
        if not ok:
            raise SystemExit("Wrong password; nothing deleted.")
        n = admin.delete_set(conn, get_storage(), args.doc_hash)
        print(f"Deleted {doc['original_filename']} ({n} stored files).")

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
