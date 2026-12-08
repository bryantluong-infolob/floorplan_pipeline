"""Step 2: check the file is a good, readable PDF.

Result statuses:
  accepted              - good file
  warned                - good file, but something looks odd (kept, flagged)
  rejected              - bad file (goes to quarantine)
  waiting_for_password  - locked; needs the uploader to provide a password
"""
import multiprocessing as mp
import os
from dataclasses import dataclass, field

import pymupdf

from . import settings


@dataclass
class ValidationResult:
    status: str
    reason: str = ""
    warnings: list = field(default_factory=list)
    page_count: int = 0
    unlocked_path: str = ""    # set when a password was used to unlock the file


def _validate(path, password=None, unlocked_out=None):
    # 1. Actually a PDF?
    with open(path, "rb") as f:
        if f.read(5) != b"%PDF-":
            return ValidationResult("rejected", "not a PDF")

    # 2. Sane size?
    size = os.path.getsize(path)
    if size == 0:
        return ValidationResult("rejected", "empty file")
    if size > settings.MAX_FILE_MB * 1024 * 1024:
        return ValidationResult("rejected", f"larger than {settings.MAX_FILE_MB} MB")

    # 3. Opens? (corrupted files fail here)
    try:
        doc = pymupdf.open(path)
    except Exception as e:
        return ValidationResult("rejected", f"won't open ({type(e).__name__})")

    # 4. Password protected?
    unlocked_path = ""
    if doc.needs_pass:
        if not password:
            return ValidationResult("waiting_for_password", "password protected")
        if not doc.authenticate(password):
            return ValidationResult("waiting_for_password", "wrong password")
        # Save an unlocked copy so later steps can open it. The password is never stored.
        unlocked_path = unlocked_out or path + ".unlocked.pdf"
        doc.save(unlocked_path, encryption=pymupdf.PDF_ENCRYPT_NONE)
        doc = pymupdf.open(unlocked_path)

    # 5. Has pages?
    if doc.page_count == 0:
        return ValidationResult("rejected", "no pages")

    warnings = []
    if doc.is_repaired:
        warnings.append("file needed repairing to open")
    if doc.page_count == 1:
        warnings.append("only one page, which is unusual for a plan set")
    elif doc.page_count > 300:
        warnings.append(f"very large set ({doc.page_count} pages)")

    # 6. Every page loads? A tiny render catches broken page content.
    small_pages = []
    for page in doc:
        try:
            page.get_pixmap(dpi=10)
        except Exception as e:
            return ValidationResult("rejected", f"page {page.number} won't load: {e}")
        if max(page.rect.width, page.rect.height) < settings.SMALL_PAGE_PT:
            small_pages.append(page.number)
    if small_pages:
        warnings.append(f"unusually small pages: {small_pages[:10]}"
                        + (" ..." if len(small_pages) > 10 else ""))

    return ValidationResult("warned" if warnings else "accepted", "", warnings,
                            doc.page_count, unlocked_path)


def _worker(conn, path, password, unlocked_out):
    try:
        conn.send(_validate(path, password, unlocked_out))
    except Exception as e:
        conn.send(ValidationResult("rejected", f"validation error: {e}"))


def validate(path, password=None, unlocked_out=None, timeout=settings.VALIDATE_TIMEOUT_S):
    """Runs the checks in a separate process so a strange file that hangs
    the PDF library can be stopped after `timeout` seconds."""
    # "spawn" starts a clean process: forking a process that already runs threads (the OCR
    # engine starts some) can deadlock
    # Size is checked here, before starting a worker: cheap, and it uses this process's
    # settings (a spawned worker would re-read them from the environment)
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return ValidationResult("rejected", f"can't read the file ({type(e).__name__})")
    if size > settings.MAX_FILE_MB * 1024 * 1024:
        return ValidationResult("rejected", f"larger than {settings.MAX_FILE_MB} MB")
    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_worker, args=(child, path, password, unlocked_out))
    proc.start()
    if parent.poll(timeout):
        result = parent.recv()
        proc.join()
        return result
    proc.terminate()
    proc.join()
    return ValidationResult("rejected", f"timed out after {timeout}s")
