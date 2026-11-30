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
    updated_at   TEXT NOT NULL
);
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def connect(path=settings.DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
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


def record_intake(conn, incoming_key, status, reason=None):
    conn.execute(
        "INSERT OR REPLACE INTO intake (incoming_key, status, reason, updated_at) VALUES (?, ?, ?, ?)",
        (incoming_key, status, reason, now()),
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
