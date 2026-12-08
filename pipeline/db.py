"""Database for documents and pages.

SQLite for local development. The tables are plain SQL, so moving to
Postgres later means changing the connection, not the design.
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_hash          TEXT PRIMARY KEY,   -- SHA-256 of the stored (unlocked) PDF
    locked_hash       TEXT,               -- SHA-256 of the original if it was password protected
    original_filename TEXT NOT NULL,
    project           TEXT,
    revision          TEXT,
    supersedes        TEXT,               -- doc_hash of the revision this replaces
    page_count        INTEGER,
    status            TEXT NOT NULL,      -- accepted | warned | rejected | waiting_for_password | split
    reason            TEXT,
    warnings          TEXT,               -- JSON list
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    doc_hash     TEXT NOT NULL,
    page_no      INTEGER NOT NULL,
    width_pt     REAL,
    height_pt    REAL,
    rotation     INTEGER,
    n_paths      INTEGER,     -- clues for classification (step 5)
    n_words      INTEGER,
    img_coverage REAL,
    status       TEXT NOT NULL,   -- split | classified | extracted | ...
    PRIMARY KEY (doc_hash, page_no)
);

-- Step 5 results, one row per page
CREATE TABLE IF NOT EXISTS page_classes (
    doc_hash      TEXT NOT NULL,
    page_no       INTEGER NOT NULL,
    kind          TEXT,      -- vector | scanned | hybrid | blank
    content_type  TEXT,      -- floor_plan | elevation | section | details | schedules | title_sheet | other
    sheet_number  TEXT,
    title         TEXT,
    level         TEXT,
    level_order   INTEGER,
    scale_text    TEXT,
    scale_n       REAL,      -- real size = drawn size x scale_n
    room_words    TEXT,      -- JSON list
    confidence    REAL,
    is_anchor     INTEGER,
    method        TEXT,      -- rules | profile | review
    notes         TEXT,      -- JSON list
    PRIMARY KEY (doc_hash, page_no)
);

-- Manual review choices for a page; these win over the automatic classification
CREATE TABLE IF NOT EXISTS page_overrides (
    doc_hash     TEXT NOT NULL,
    page_no      INTEGER NOT NULL,
    content_type TEXT NOT NULL,
    level        TEXT,
    scale_text   TEXT,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (doc_hash, page_no)
);

-- Files that never made it to the raw bucket (rejected or waiting for a password)
CREATE TABLE IF NOT EXISTS intake (
    incoming_key TEXT PRIMARY KEY,
    status       TEXT NOT NULL,
    reason       TEXT,
    updated_at   TEXT NOT NULL,
    original_filename TEXT
);

-- Background jobs: one per uploaded file (or unlock), with its progress
CREATE TABLE IF NOT EXISTS jobs (
    job_id     TEXT PRIMARY KEY,
    filename   TEXT,
    stage      TEXT,
    phase      TEXT,
    step       INTEGER,
    steps      INTEGER,
    status     TEXT NOT NULL,           -- running | done | failed
    result     TEXT,                    -- JSON, when finished
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Wrong-password attempts, per file (SHA-256 of the locked file as uploaded), so a
-- re-upload of the same file doesn't reset the count
CREATE TABLE IF NOT EXISTS password_attempts (
    file_hash    TEXT PRIMARY KEY,
    attempts     INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT
);
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def connect(path=settings.DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)   # background workers write too
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def find_document(conn, doc_hash):
    return conn.execute(
        "SELECT * FROM documents WHERE doc_hash = ? OR locked_hash = ?", (doc_hash, doc_hash)
    ).fetchone()


def insert_document(conn, **row):
    row.setdefault("created_at", now())
    if isinstance(row.get("warnings"), list):
        row["warnings"] = json.dumps(row["warnings"])
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO documents ({cols}) VALUES ({marks})", tuple(row.values()))
    conn.commit()


def add_document_warnings(conn, doc_hash, warnings):
    row = conn.execute("SELECT warnings FROM documents WHERE doc_hash = ?", (doc_hash,)).fetchone()
    if not row:
        return
    current = json.loads(row["warnings"]) if row["warnings"] else []
    merged = current + [w for w in warnings if w not in current]
    conn.execute("UPDATE documents SET warnings = ? WHERE doc_hash = ?", (json.dumps(merged), doc_hash))
    conn.commit()


def set_document_status(conn, doc_hash, status):
    conn.execute("UPDATE documents SET status = ? WHERE doc_hash = ?", (status, doc_hash))
    conn.commit()


def upsert_page(conn, **row):
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT OR REPLACE INTO pages ({cols}) VALUES ({marks})", tuple(row.values()))
    conn.commit()


def pages_done(conn, doc_hash):
    rows = conn.execute("SELECT page_no FROM pages WHERE doc_hash = ?", (doc_hash,)).fetchall()
    return {r["page_no"] for r in rows}


def create_job(conn, job_id, filename):
    conn.execute("INSERT INTO jobs (job_id, filename, stage, phase, status, created_at, updated_at) "
                 "VALUES (?, ?, 'Waiting to start', 'queued', 'running', ?, ?)", (job_id, filename, now(), now()))
    conn.commit()


def update_job(conn, job_id, stage, step=None, steps=None, phase=None):
    conn.execute("UPDATE jobs SET stage = ?, step = ?, steps = ?, phase = COALESCE(?, phase), updated_at = ? "
                 "WHERE job_id = ?", (stage, step, steps, phase, now(), job_id))
    conn.commit()


def finish_job(conn, job_id, status, result):
    conn.execute("UPDATE jobs SET status = ?, result = ?, phase = 'done', stage = ?, updated_at = ? WHERE job_id = ?",
                 (status, json.dumps(result), "Finished" if status == "done" else "Failed", now(), job_id))
    conn.commit()


def get_job(conn, job_id):
    row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    if not row:
        return None
    job = dict(row)
    job["result"] = json.loads(job["result"]) if job["result"] else None
    return job


def _migrate(conn):
    """Columns added after a database was first created."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(intake)")}
    if "original_filename" not in cols:
        conn.execute("ALTER TABLE intake ADD COLUMN original_filename TEXT")
        conn.commit()


def password_blocked_until(conn, file_hash):
    """When too many wrong passwords were tried for this file: the time it unblocks."""
    row = conn.execute("SELECT attempts, locked_until FROM password_attempts WHERE file_hash = ?",
                       (file_hash,)).fetchone()
    if not row or not row["locked_until"]:
        return None
    if row["locked_until"] <= now():                       # lockout over: start counting again
        conn.execute("DELETE FROM password_attempts WHERE file_hash = ?", (file_hash,))
        conn.commit()
        return None
    return row["locked_until"]


def password_failed(conn, file_hash, max_attempts, lockout_minutes):
    from datetime import timedelta
    row = conn.execute("SELECT attempts FROM password_attempts WHERE file_hash = ?", (file_hash,)).fetchone()
    attempts = (row["attempts"] if row else 0) + 1
    locked = None
    if attempts >= max_attempts:
        locked = (datetime.now(timezone.utc) + timedelta(minutes=lockout_minutes)).isoformat()
    conn.execute("INSERT OR REPLACE INTO password_attempts (file_hash, attempts, locked_until) VALUES (?, ?, ?)",
                 (file_hash, attempts, locked))
    conn.commit()
    return attempts


def password_succeeded(conn, file_hash):
    conn.execute("DELETE FROM password_attempts WHERE file_hash = ?", (file_hash,))
    conn.commit()


def record_intake(conn, incoming_key, status, reason=None, original_filename=None):
    conn.execute(
        "INSERT OR REPLACE INTO intake (incoming_key, status, reason, updated_at, original_filename) "
        "VALUES (?, ?, ?, ?, ?)",
        (incoming_key, status, reason, now(), original_filename),
    )
    conn.commit()


def save_page_class(conn, **row):
    for k in ("room_words", "notes"):
        if isinstance(row.get(k), list):
            row[k] = json.dumps(row[k])
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT OR REPLACE INTO page_classes ({cols}) VALUES ({marks})", tuple(row.values()))
    conn.commit()


def get_document(conn, doc_hash):
    return conn.execute("SELECT * FROM documents WHERE doc_hash = ?", (doc_hash,)).fetchone()


def save_override(conn, doc_hash, page_no, content_type, level=None, scale_text=None):
    conn.execute("INSERT OR REPLACE INTO page_overrides (doc_hash, page_no, content_type, level, scale_text, "
                 "updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                 (doc_hash, page_no, content_type, level, scale_text, now()))
    conn.commit()


def get_overrides(conn, doc_hash):
    rows = conn.execute("SELECT * FROM page_overrides WHERE doc_hash = ?", (doc_hash,)).fetchall()
    return {r["page_no"]: dict(r) for r in rows}
