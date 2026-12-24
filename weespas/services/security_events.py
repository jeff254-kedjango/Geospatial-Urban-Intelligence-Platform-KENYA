"""M17 follow-up — record security events and maintain alerts (models/security_events.py). ONE path for every
detector (the scheduled H17 scan, the AI tool runtime, future detectors), every service (source = weespas / commerce /
twin / platform). Idempotent per (fingerprint, occurrence time); an alert is opened once per fingerprint, re-opened on
recurrence after it was resolved, resolved when a scan of the same scope no longer finds it. Nothing here stores a
secret, a phone number, a coordinate or a row of business data: callers pass identifiers and short descriptions."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from PE.weespas.models.security_events import SEVERITIES, SecurityAlert, SecurityEvent

alert_log = logging.getLogger("pe.security.alert")
_MAX_DETAIL = 2000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(detail: Optional[dict]) -> dict:
    out = {}
    for k, v in (detail or {}).items():
        if any(s in k.lower() for s in ("secret", "password", "token", "phone", "lat", "lng", "credential", "key")):
            continue                                            # never stored, whatever a caller passes
        out[k] = v if isinstance(v, (int, float, bool)) or v is None else str(v)[:_MAX_DETAIL]
    return out


def _aware(dt: datetime) -> datetime:
    """A stored time with its zone: SQLite returns it without one, and every time here is written in UTC."""
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def record(db: Session, *, source: str, kind: str, severity: str, fingerprint: str, subject: Optional[str] = None,
           detail: Optional[dict] = None, occurred_at: Optional[datetime] = None, alert: bool = True) -> SecurityEvent:
    """One occurrence: an append-only event and (``alert``) the alert of its fingerprint — opened, counted or
    re-opened. An audit-only event (an allowed AI tool call, say) passes ``alert=False``. Does not commit."""
    if severity not in SEVERITIES:
        raise ValueError(f"severity {severity!r}")
    at = occurred_at or _now()
    ev = SecurityEvent(source=source[:32], kind=kind[:64], severity=severity, fingerprint=fingerprint[:64],
                       subject=(subject or "")[:200] or None, detail=_clean(detail), occurred_at=at)
    db.add(ev)
    db.flush()
    if not alert:
        return ev
    alert = db.query(SecurityAlert).filter(SecurityAlert.fingerprint == ev.fingerprint).with_for_update().one_or_none()
    if alert is None:
        db.add(SecurityAlert(fingerprint=ev.fingerprint, source=ev.source, kind=ev.kind, severity=severity,
                             state="open", subject=ev.subject, first_seen_at=at, last_seen_at=at, occurrences=1,
                             last_event_id=ev.id))
        alert_log.warning("security.alert.opened source=%s kind=%s severity=%s fingerprint=%s subject=%s",
                          ev.source, ev.kind, severity, ev.fingerprint, ev.subject)
    else:
        reopened = alert.state == "resolved"
        alert.occurrences += 1
        alert.last_seen_at = max(_aware(alert.last_seen_at), _aware(at))
        alert.last_event_id = ev.id
        if reopened:
            alert.state, alert.resolved_at = "open", None
            alert_log.warning("security.alert.reopened source=%s kind=%s fingerprint=%s", ev.source, ev.kind,
                              ev.fingerprint)
    return ev


def resolve_absent(db: Session, *, source: str, kind_prefix: str, present: Iterable[str]) -> int:
    """Resolve the open / acknowledged alerts of one scope (source + kind prefix) whose fingerprint was NOT found by a
    complete scan of that scope. Does not commit."""
    keep = set(present)
    rows = (db.query(SecurityAlert).filter(SecurityAlert.source == source, SecurityAlert.kind.like(f"{kind_prefix}%"),
                                           SecurityAlert.state != "resolved").with_for_update().all())
    n = 0
    for a in rows:
        if a.fingerprint not in keep:
            a.state, a.resolved_at = "resolved", _now()
            n += 1
    return n
