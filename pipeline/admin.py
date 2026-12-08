"""Deleting a drawing set, behind a password.

The delete password is stored as a salted PBKDF2 hash (never the password itself), set
with `python -m pipeline.cli set-delete-password`, or chosen in the delete dialog the
first time anyone deletes a set. FLOORPLAN_DELETE_PASSWORD in the environment works too
when no password has been stored. Wrong passwords count toward a lockout, like PDF
passwords (MAX_PASSWORD_ATTEMPTS, then PASSWORD_LOCKOUT_MIN minutes).

Deleting removes the set everywhere the app keeps it: its database rows, page images and
text, standard file, review, estimate, drawings and corrections. The original PDF in the
raw bucket stays: that bucket has a retention rule (originals can't be changed or removed
until it runs out), so the app can't delete it, but nothing in the app shows it any more.
"""
import hashlib
import hmac
import os
import secrets

from . import db, settings

ITERATIONS = 240_000
MIN_LENGTH = 8
LOCK_KEY = "delete-password"          # the wrong-attempt counter for the delete password


def _table(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS).hex()


def has_password(conn):
    _table(conn)
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'delete_password'").fetchone()
    return bool(row) or bool(os.getenv("FLOORPLAN_DELETE_PASSWORD"))


def set_password(conn, password):
    if len(password or "") < MIN_LENGTH:
        raise ValueError(f"the delete password needs at least {MIN_LENGTH} characters")
    _table(conn)
    salt = secrets.token_bytes(16)
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('delete_password', ?)",
                 (f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${_hash(password, salt)}",))
    conn.commit()


def check_password(conn, password):
    """True if right. Raises PermissionError while locked out after too many wrong tries."""
    until = db.password_blocked_until(conn, LOCK_KEY)
    if until:
        raise PermissionError(f"too many wrong passwords; try again after {until[11:16]} UTC")
    _table(conn)
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'delete_password'").fetchone()
    ok = False
    if row:
        _, n, salt, want = row["value"].split("$")
        ok = hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", (password or "").encode(), bytes.fromhex(salt),
                                                     int(n)).hex(), want)
    elif os.getenv("FLOORPLAN_DELETE_PASSWORD"):
        ok = hmac.compare_digest((password or "").encode(), os.environ["FLOORPLAN_DELETE_PASSWORD"].encode())
    if ok:
        db.password_succeeded(conn, LOCK_KEY)
    else:
        db.password_failed(conn, LOCK_KEY, settings.MAX_PASSWORD_ATTEMPTS, settings.PASSWORD_LOCKOUT_MIN)
    return ok


def delete_set(conn, storage, doc_hash):
    """Removes a set from the app. Returns how many stored files were removed."""
    removed = 0
    for bucket, prefixes in ((settings.PAGES_BUCKET, [f"pages/{doc_hash}/"]),
                             (settings.OUTPUT_BUCKET, [f"standard/{doc_hash}.", f"estimates/{doc_hash}/",
                                                       f"overlays/{doc_hash}/", f"corrections/{doc_hash}/"])):
        for prefix in prefixes:
            for key in storage.list(bucket, prefix):
                storage.delete(bucket, key)
                removed += 1
    for table in ("pages", "page_classes", "page_overrides"):
        conn.execute(f"DELETE FROM {table} WHERE doc_hash = ?", (doc_hash,))
    conn.execute("UPDATE documents SET supersedes = NULL WHERE supersedes = ?", (doc_hash,))
    conn.execute("DELETE FROM documents WHERE doc_hash = ?", (doc_hash,))
    conn.commit()
    return removed
