"""Background jobs: reading a drawing set takes from seconds to a few minutes, so uploads
return at once and the work runs in a worker thread, reporting progress as it goes.

  job_id = jobs.start(filename, work)    work(progress) -> result dict
  db.get_job(conn, job_id)               status, stage, step/steps, phase, result

Progress maps onto one bar: checking 0-5%, splitting pages 5-60%, finding floor plans 60-65%,
reading floor plans 65-95%, checking the result 95-100%.
"""
import os
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import db

PHASES = {"queued": (0, 0), "check": (0, 5), "split": (5, 60), "classify": (60, 65),
          "read": (65, 95), "finish": (95, 99), "done": (100, 100)}
_executor = ThreadPoolExecutor(max_workers=int(os.getenv("WORKERS", "2")), thread_name_prefix="job")
INLINE = False            # tests: run jobs in the calling thread


def percent(job):
    lo, hi = PHASES.get(job.get("phase") or "queued", (0, 0))
    if job.get("steps"):
        return round(lo + (hi - lo) * min(job["step"] or 0, job["steps"]) / job["steps"])
    return lo


def start(filename, work, db_path=None):
    job_id = uuid.uuid4().hex
    conn = db.connect(db_path) if db_path else db.connect()
    db.create_job(conn, job_id, filename)
    if INLINE:
        _run(job_id, work, db_path)
    else:
        _executor.submit(_run, job_id, work, db_path)
    return job_id


def _run(job_id, work, db_path=None):
    conn = db.connect(db_path) if db_path else db.connect()

    def progress(stage, step=None, steps=None, phase=None):
        try:
            db.update_job(conn, job_id, stage, step, steps, phase)
        except Exception:
            pass                                  # progress is best-effort

    try:
        result = work(progress)
        db.finish_job(conn, job_id, "done", result)
    except Exception as e:
        traceback.print_exc()
        db.finish_job(conn, job_id, "failed", {"status": "failed", "message": f"Reading failed: {type(e).__name__}: {e}"})
