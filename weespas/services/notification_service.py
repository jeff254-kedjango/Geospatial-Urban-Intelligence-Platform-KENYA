"""In-app notification inbox service.

Every read/write is SCOPED BY user_id in the WHERE clause — there is no code path that
returns or mutates a row by id alone. A user can never see or touch another user's
inbox even by guessing an id (the cardinal security rule for this feature).

All queries hit the (user_id, read_at) / (user_id, created_at) composite indexes, so
the unread-count is an indexed count and the inbox list is a bounded keyset scan — no
full-table scans, no per-user N+1.

The `create` helper flushes but does NOT commit, so a caller (e.g. the verify task) can
commit the notification atomically with whatever else it's writing in the same txn.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.models.notification import Notification, KIND_LISTING_VERIFICATION


def create(
    db: Session,
    *,
    user_id: str,
    title: str,
    body: str,
    kind: str = KIND_LISTING_VERIFICATION,
    link: Optional[str] = None,
    dedupe_key: Optional[str] = None,
) -> Notification:
    """Add a notification row for a user. Flushes (so the id is populated) but leaves
    the commit to the caller, allowing it to be atomic with sibling writes.

    `dedupe_key` makes the notification IDEMPOTENT: the row's id is derived from (user, kind, key), so the
    PRIMARY KEY is the uniqueness — the same event told twice (a redelivered task, two overlapping sweeps, two
    workers) is one row, enforced by the database and not only by a check. The existing row is returned; use
    `create_once` to learn whether this call made it."""
    return create_once(db, user_id=user_id, title=title, body=body, kind=kind, link=link, dedupe_key=dedupe_key)[0]


_DEDUPE_NAMESPACE = uuid.UUID("5f0d7c1e-8a44-5b7b-9a51-7765657370a5")     # fixed for ever


def dedupe_id(user_id: str, kind: str, dedupe_key: str) -> str:
    return str(uuid.uuid5(_DEDUPE_NAMESPACE, f"{user_id}|{kind}|{dedupe_key}"))


def create_once(
    db: Session,
    *,
    user_id: str,
    title: str,
    body: str,
    kind: str = KIND_LISTING_VERIFICATION,
    link: Optional[str] = None,
    dedupe_key: Optional[str] = None,
) -> tuple[Notification, bool]:
    """(row, created). Without a `dedupe_key`: always a new row. With one: at most one row per (user, kind, key)
    — a concurrent writer of the same key loses on the primary key, inside a SAVEPOINT, so the caller's
    transaction (the status it writes with the notification) survives."""
    if not dedupe_key:
        row = Notification(user_id=user_id, kind=kind, title=title, body=body, link=link)
        db.add(row)
        db.flush()
        return row, True
    row_id = dedupe_id(user_id, kind, dedupe_key)
    existing = db.query(Notification).filter(Notification.id == row_id, Notification.user_id == user_id).first()
    if existing is not None:
        return existing, False
    row = Notification(id=row_id, user_id=user_id, kind=kind, title=title, body=body, link=link)
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        existing = db.query(Notification).filter(Notification.id == row_id, Notification.user_id == user_id).first()
        if existing is None:
            raise
        return existing, False
    return row, True


def list_for_user(
    db: Session, user_id: str, *, limit: int = 20, before: Optional[datetime] = None
) -> List[Notification]:
    """Newest-first inbox page for one user. Keyset-paginated by created_at (pass the
    oldest created_at you've seen as `before` to fetch the next page). Bounded by limit."""
    limit = max(1, min(limit, 100))  # hard cap — never let a caller request unbounded
    q = db.query(Notification).filter(Notification.user_id == user_id)
    if before is not None:
        q = q.filter(Notification.created_at < before)
    return q.order_by(Notification.created_at.desc()).limit(limit).all()


def unread_count(db: Session, user_id: str) -> int:
    """O(log n) indexed count of this user's unread notifications."""
    return (
        db.query(func.count(Notification.id))
        .filter(Notification.user_id == user_id, Notification.read_at.is_(None))
        .scalar()
        or 0
    )


def mark_read(db: Session, user_id: str, notification_id: str) -> bool:
    """Mark ONE of the user's own notifications read. Returns False if it isn't theirs
    (or doesn't exist) — the user_id filter is what makes id-guessing inert."""
    row = (
        db.query(Notification)
        .filter(Notification.id == notification_id, Notification.user_id == user_id)
        .first()
    )
    if row is None:
        return False
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        db.commit()
    return True


def mark_all_read(db: Session, user_id: str) -> int:
    """Mark all of a user's unread notifications read. Returns the number flipped."""
    n = (
        db.query(Notification)
        .filter(Notification.user_id == user_id, Notification.read_at.is_(None))
        .update({Notification.read_at: datetime.now(timezone.utc)},
                synchronize_session=False)
    )
    db.commit()
    return n
