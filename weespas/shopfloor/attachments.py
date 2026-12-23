"""Shop-floor attachments (images, voice notes): authenticated, bound to one conversation, stored privately,
QUARANTINED first, scanned, and released only after a clean scan (AC-C12-5, AC-C12-6).

Storage (config.attachment_root(), never under the public /uploads mount; directories 0700, files 0600):

    quarantine/<attachment id>      where every upload lands, and where an infected or unscannable one STAYS
    released/<attachment id>        where a file is moved (atomic rename) after a ``clean`` verdict — the only
                                    directory the download route reads

The file name on disk is the attachment's own id: nothing a client sent (name, path, type) reaches the filesystem.
The stored row carries the declared type after it was checked against the file's leading bytes, the size, a
SHA-256 and the scan outcome.

Images are re-encoded (Pillow) before they are stored: that strips EXIF / GPS metadata — a photograph must not
disclose where it was taken (location is shared only by the explicit, consented location message) — and refuses a
file that is not really an image. A voice note is accepted when its leading bytes are those of its declared
container; it is stored as recorded.

Serving: only state ``clean``, only to a party of the conversation, as an attachment body with nosniff and
no-store. No public URL exists for an attachment.

WHO RECORDS THE VERDICT (M13 / H13-SF, gap register SF-5, 2026-12-20): not the uploader. The uploader's transaction
inserts the row QUARANTINED and unscanned (the database refuses any other state from it, sfa_create); the verdict is
written under the SCANNER principal (core/db_context.py ``attachment_scan``: one attachment id, no user, no shop
right), bound only around that one statement and then replaced by the request's own principal again. On PostgreSQL
the policy ``sfa_change`` admits that principal alone (``sf_scanner``), and only from quarantined / scan_failed — an
infected verdict is final. When the scanner principal cannot be established (no assertion key, or a key registered
before the ``attachment_scan`` purpose existed) the attachment STAYS QUARANTINED — never delivered, nothing guessed —
and the failure is logged; ``rescan`` can record it later. The limit, stated: the scanner principal is signed by the
same API process (its key may assert any Weespas principal — ops/db/assertions.py threat model); what it removes is
the uploader's own authority over its verdict, not trust in that process.
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from sqlalchemy import text

from PE.weespas.core import db_context
from PE.weespas.shopfloor import config as cfg
from PE.weespas.shopfloor import models as m
from PE.weespas.shopfloor import scanner

_CHUNK = 256 * 1024
logger = logging.getLogger(__name__)


class Refused(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code = code
        self.status = status


def _dirs() -> tuple[Path, Path]:
    root = cfg.attachment_root()
    quarantine, released = root / "quarantine", root / "released"
    for d in (root, quarantine, released):
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return quarantine, released


def _audio_container(head: bytes) -> Optional[str]:
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm"
    if head[:4] == b"OggS":
        return "audio/ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[4:8] == b"ftyp":
        return "audio/mp4"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    return None


def read_upload(stream, limit: int) -> bytes:
    """The upload's bytes, refused (413) as soon as it exceeds ``limit`` — never buffered beyond it."""
    buf = io.BytesIO()
    while True:
        chunk = stream.read(_CHUNK)
        if not chunk:
            break
        buf.write(chunk)
        if buf.tell() > limit:
            raise Refused("attachment-too-large", 413)
    if buf.tell() == 0:
        raise Refused("attachment-empty")
    return buf.getvalue()


def _normalise_image(data: bytes) -> tuple[bytes, str]:
    """Decode and re-encode: proves it is an image and drops every metadata block (EXIF, GPS, comments)."""
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            if img.format not in ("JPEG", "PNG", "WEBP"):
                raise Refused("attachment-type-not-allowed")
            if img.width * img.height > 40_000_000:
                raise Refused("attachment-too-large", 413)
            img = ImageOps.exif_transpose(img)
            keep_alpha = img.mode in ("RGBA", "LA", "P")
            out = io.BytesIO()
            if keep_alpha:
                img.convert("RGBA").save(out, format="PNG", optimize=True)
                return out.getvalue(), "image/png"
            img.convert("RGB").save(out, format="JPEG", quality=85, optimize=True)
            return out.getvalue(), "image/jpeg"
    except Refused:
        raise
    except Exception:                                     # noqa: BLE001 — anything Pillow cannot decode
        raise Refused("attachment-not-an-image") from None


def prepare(kind: str, declared_type: str, data: bytes) -> tuple[bytes, str]:
    """Validate the bytes against the kind; (bytes to store, content type)."""
    declared = (declared_type or "").split(";", 1)[0].strip().lower()
    if kind == m.ATT_IMAGE:
        if declared not in cfg.IMAGE_TYPES:
            raise Refused("attachment-type-not-allowed")
        if scanner.EICAR in data[:4096]:
            # not an image at all — but the upload must still be quarantined and judged by the scanner, not
            # silently dropped by the decoder: store it as received
            return data, declared
        return _normalise_image(data)
    if kind == m.ATT_AUDIO:
        if declared not in cfg.AUDIO_TYPES:
            raise Refused("attachment-type-not-allowed")
        sniffed = _audio_container(data[:16])
        if sniffed is None and scanner.EICAR not in data[:4096]:
            raise Refused("attachment-not-audio")
        return data, declared
    raise Refused("attachment-kind-unknown")


def store_and_scan(db, *, conversation, uploader_user_id: str, kind: str, declared_type: str, data: bytes,
                   duration_ms: Optional[int] = None) -> m.Attachment:
    """Quarantine → scan → release (clean only). Returns the attachment row (flushed) in its final state."""
    payload, content_type = prepare(kind, declared_type, data)
    quarantine, released = _dirs()
    row = m.Attachment(conversation_id=conversation.id, shop_id=conversation.shop_id,
                       uploader_user_id=uploader_user_id, kind=kind, content_type=content_type,
                       size_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest(), duration_ms=duration_ms,
                       state=m.ATT_QUARANTINED)
    db.add(row)
    db.flush()                                            # the row exists, quarantined, before a byte is on disk
    path = quarantine / row.id
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        _record(db, row, scanner.scan(path), path, released)
    except BaseException:
        discard_files(row.id)                             # a failed write / scan / record leaves no file behind
        raise
    return row


def discard_files(attachment_id: str) -> None:
    """Remove the file of an attachment whose row was NOT committed (quarantine/ and released/). Best effort, never
    raises: the caller is already reporting the failure that made the row go away."""
    try:
        quarantine, released = _dirs()
        for directory in (quarantine, released):
            try:
                (directory / str(attachment_id)).unlink()
            except FileNotFoundError:
                pass
    except OSError as exc:
        logger.error("shopfloor.attachment_orphan id=%s could not be removed (%s)", attachment_id, exc)


@contextmanager
def _as_scanner(db, row: m.Attachment):
    """Bind the scanner principal of ``row`` for the statements of the block; yields False (nothing bound) when it
    cannot be established — the caller then records nothing. The request's principal is restored afterwards."""
    conn = db.connection()
    if conn.dialect.name != "postgresql":
        yield True                                         # SQLite: no row security to satisfy
        return
    restore = db_context.current(db)
    try:
        with db.begin_nested():                            # a refused establish must not abort the request
            db_context.apply(db.connection(), db_context.attachment_scan(row.id), reapply=True)
            if not db.execute(text("SELECT sf_scanner(:i)"), {"i": row.id}).scalar():
                raise RuntimeError("the database does not recognise the scanner principal")
    except Exception as exc:                               # noqa: BLE001 — fail closed, reported
        logger.error("shopfloor.attachment_scanner_unavailable id=%s (%s): the attachment stays quarantined",
                     row.id, str(getattr(exc, "orig", exc)).splitlines()[0][:200])
        db_context.apply(db.connection(), restore, cache=db.info, reapply=True)
        yield False
        return
    try:
        yield True
    finally:
        db_context.apply(db.connection(), restore, cache=db.info, reapply=True)


def _record(db, row: m.Attachment, result, path: Path, released: Path) -> None:
    """Record ``result`` on ``row`` as the scanner (never as the uploader); release the file only after the clean
    verdict is recorded."""
    state = {scanner.CLEAN: m.ATT_CLEAN, scanner.INFECTED: m.ATT_INFECTED}.get(result.verdict, m.ATT_SCAN_FAILED)
    with _as_scanner(db, row) as bound:
        if not bound:
            return                                         # stays quarantined (fail closed)
        row.scanner, row.scan_detail, row.scanned_at = result.engine[:64], (result.detail or None), m.utcnow()
        row.state = state                                  # infected / scan_failed: stays in quarantine/, never served
        db.flush()
    if state == m.ATT_CLEAN:
        os.replace(path, released / row.id)                # atomic: never half-released


def released_path(row: m.Attachment) -> Optional[Path]:
    """The file to serve — only for a ``clean`` attachment whose file is in released/. None otherwise."""
    if row.state != m.ATT_CLEAN:
        return None
    path = cfg.attachment_root() / "released" / row.id
    return path if path.is_file() else None


def rescan(db, row: m.Attachment) -> m.Attachment:
    """Scan a quarantined / scan-failed attachment again (the scanner was unavailable). Infected stays infected."""
    if row.state not in (m.ATT_QUARANTINED, m.ATT_SCAN_FAILED):
        return row
    quarantine, released = _dirs()
    path = quarantine / row.id
    if not path.is_file():
        return row
    _record(db, row, scanner.scan(path), path, released)
    return row


# ---- The scheduled rescan --------------------------------------------------------------------------------------------
# An attachment whose scan could not be made (the engine was down: `scan_failed`, or the verdict could not be
# recorded: still `quarantined`) stays quarantined — and until this round nothing ever came back for it: `rescan`
# existed and nothing called it. `rescan_pending` is what the beat task `shopfloor.rescan_attachments` runs.
#   candidates   the files of quarantine/ (the file name IS the attachment id) — the sweep needs no right to list
#                attachments in the database; each one is then read and written under the SCANNER principal of that
#                one attachment, exactly like the upload's own scan;
#   bounded      at most `limit` files per run, least recently examined first: a file's mtime is touched when it was
#                examined, so an infected file (which stays in quarantine/ for ever) or one that keeps failing goes
#                to the back and cannot stand at the head of every run; a file is not re-examined within `min_age_s`;
#   idempotent   only `quarantined` / `scan_failed` change; `clean` is released by an atomic rename; a second sweep
#                at the same time finds the file moved, or the state already final, and does nothing.
# FAIL CLOSED, as everywhere here: no engine, an engine error, a scanner principal the database does not admit for
# this process's credential ⇒ the attachment stays quarantined and is tried again on a later run.
RESCAN_BATCH = 20
RESCAN_MIN_AGE_S = 600


class _AttachmentRef:
    def __init__(self, attachment_id: str):
        self.id = attachment_id


def rescan_pending(db, *, limit: int = RESCAN_BATCH, min_age_s: int = RESCAN_MIN_AGE_S) -> dict:
    import re
    import time

    counts = {"examined": 0, "released": 0, "infected": 0, "still_unscanned": 0, "final": 0, "not_visible": 0,
              "errors": 0}
    quarantine, _released = _dirs()
    now = time.time()
    candidates = []
    for path in quarantine.iterdir():
        try:
            if path.is_file() and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", path.name):
                mtime = path.stat().st_mtime
                if now - mtime >= min_age_s:
                    candidates.append((mtime, path.name))
        except OSError:
            continue
    for _mtime, attachment_id in sorted(candidates)[:max(0, int(limit))]:
        counts["examined"] += 1
        path = quarantine / attachment_id
        try:
            try:
                os.utime(path, None)                       # examined now: to the back of the order
            except FileNotFoundError:
                continue                                   # another sweep released it meanwhile
            row = None
            with _as_scanner(db, _AttachmentRef(attachment_id)) as bound:
                if bound:
                    row = db.get(m.Attachment, attachment_id)
            if row is None:
                counts["not_visible"] += 1                 # no scanner principal for this credential, or no row
                db.rollback()
                continue
            if row.state not in (m.ATT_QUARANTINED, m.ATT_SCAN_FAILED):
                counts["final"] += 1                       # infected: stays where it is, never served
                db.rollback()
                continue
            rescan(db, row)
            db.commit()
            state = row.state
            counts["released" if state == m.ATT_CLEAN else "infected" if state == m.ATT_INFECTED
                   else "still_unscanned"] += 1
        except FileNotFoundError:
            db.rollback()                                  # released by a sweep running at the same time
        except Exception as exc:                           # noqa: BLE001 — one attachment never stops the run
            db.rollback()
            counts["errors"] += 1
            logger.error("shopfloor.attachment_rescan failed id=%s exc=%s", attachment_id, type(exc).__name__)
    if counts["examined"]:
        logger.info("shopfloor.attachment_rescan %s", counts)
    return counts
