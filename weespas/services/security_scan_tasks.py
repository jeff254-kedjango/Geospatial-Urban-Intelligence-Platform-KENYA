"""M17-H17 follow-up — the SCHEDULED database-boundary scan (Celery beat, the Weespas worker) of all three PE databases,
with persistent results and alerts in the Weespas database (models/security_events.py).

Each run, for EACH of weespas / commerce / twin (ops/db/drift.py SERVICES — none is skipped):
  * the inspector URL comes from the environment (SECURITY_DRIFT_URL_WEESPAS / _COMMERCE / _TWIN); none configured →
    NOT_SCANNED is recorded and alerted (a database is never "protected" because the others were inspected);
  * ops.db.drift.inspect → one status; a ``security_scan_runs`` row (append-only) per database;
  * every finding → a security event + its alert (deduplicated by fingerprint); after a CLEAN or DRIFT scan the alerts
    of that database no longer found are resolved; incomplete / failed / baseline_missing / baseline_stale /
    pending_review / not_scanned raise an alert of their own (``scan.<status>``) and resolve nothing;
  * test-only baseline approvals count only in an isolated test run (ops.db.drift.test_mode: PE_DRIFT_TEST_MODE=1 and
    not production) — the scheduler of an operational deployment never accepts them;
  * STALENESS: a database whose last CLEAN-or-DRIFT run is older than SECURITY_DRIFT_STALE_AFTER_MIN (default 3 ×
    the interval) gets ``scan.stale`` — a scheduler that stopped, a database that keeps failing, are visible.
One run at a time (a Redis lock); the task never raises (a failure of one database is that database's FAILED row).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

from PE.weespas.core.celery_app import celery_app
from PE.weespas.core.database import SessionLocal

logger = logging.getLogger(__name__)
SCANNER = "h17-drift"
INTERVAL_MIN = int(os.environ.get("SECURITY_DRIFT_INTERVAL_MIN", "60") or 60)


def _stale_after() -> timedelta:
    return timedelta(minutes=int(os.environ.get("SECURITY_DRIFT_STALE_AFTER_MIN", str(3 * INTERVAL_MIN)) or 3 * INTERVAL_MIN))


def _ts(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch or datetime.now(timezone.utc).timestamp(), tz=timezone.utc)


def run_once(db, *, inspect=None, env=None, now=None) -> dict:
    """One scheduled pass over every database. ``inspect`` / ``env`` / ``now``: seams for tests. Commits."""
    from PE.ops.db import drift as D
    from PE.weespas.models.security_events import SecurityScanRun
    from PE.weespas.services import security_events as SE
    inspect = inspect or D.inspect
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc)
    summary = {}
    for service in D.SERVICES:
        url = env.get(f"SECURITY_DRIFT_URL_{service.upper()}") or None
        baseline = env.get(f"SECURITY_DRIFT_BASELINE_{service.upper()}") or None
        prefix = env.get(f"SECURITY_DRIFT_PREFIX_{service.upper()}", "")
        res = inspect(url, service, baseline_path=baseline, prefix=prefix, accept_test_only=D.test_mode(env))
        db.add(SecurityScanRun(scanner=SCANNER, target=service, status=res.status, baseline_version=res.baseline_version,
                               findings=len(res.findings), error_class=res.error_class,
                               started_at=_ts(res.started_at), finished_at=_ts(res.finished_at)))
        for f in res.findings:
            SE.record(db, source=service, kind=f"drift.{f.boundary}", severity=f.severity, fingerprint=f.fingerprint,
                      subject=f.obj, detail={"database": f.database, "expected": f.expected, "observed": f.observed},
                      occurred_at=now)
        if res.status in (D.CLEAN, D.DRIFT):
            SE.resolve_absent(db, source=service, kind_prefix="drift.", present=[f.fingerprint for f in res.findings])
            SE.resolve_absent(db, source=service, kind_prefix="scan.", present=[])
        else:
            SE.record(db, source=service, kind=f"scan.{res.status}", severity="high",
                      fingerprint=f"{SCANNER}:{service}:{res.status}", subject=service,
                      detail={"error_class": res.error_class, "notes": "; ".join(res.notes)[:500]}, occurred_at=now)
        summary[service] = res.status
    db.flush()
    for service in D.SERVICES:
        last = (db.query(SecurityScanRun.finished_at)
                .filter(SecurityScanRun.scanner == SCANNER, SecurityScanRun.target == service,
                        # a complete scan; "drift" is the pre-closure spelling of drift_detected (history)
                        SecurityScanRun.status.in_((D.CLEAN, D.DRIFT, "drift")))
                .order_by(SecurityScanRun.finished_at.desc()).first())
        # SQLite returns the stored time without its zone: it was written in UTC (_ts) — never compare naive to aware
        last_at = None if last is None else (last[0] if last[0].tzinfo else last[0].replace(tzinfo=timezone.utc))
        if last_at is None or now - last_at > _stale_after():
            SE.record(db, source=service, kind="scan.stale", severity="high", fingerprint=f"{SCANNER}:{service}:stale",
                      subject=service, detail={"last_complete_scan": last_at.isoformat() if last_at else "never"},
                      occurred_at=now)
    db.commit()
    return summary


@celery_app.task(name="security.drift_scan", ignore_result=True, acks_late=False)
def drift_scan() -> None:
    from PE.weespas.services.celery_helpers import redis_setnx_lock
    if not redis_setnx_lock("security:drift_scan:lock", max(60, INTERVAL_MIN * 60 - 30)):
        logger.info("security.drift_scan: another run holds the lock")
        return
    db = SessionLocal()
    try:
        summary = run_once(db)
        logger.info("security.drift_scan %s", " ".join(f"{k}={v}" for k, v in summary.items()))
    except Exception as exc:                                    # noqa: BLE001 — the next run and scan.stale cover it
        db.rollback()
        logger.error("security.drift_scan failed: %s", type(exc).__name__)
    finally:
        db.close()
