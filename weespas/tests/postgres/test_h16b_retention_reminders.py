"""Hardening round 2026-12-22 (weespas-followup, item 7): two overlapping retention sweeps send each reminder ONCE.

The daily sweep (services/property_document_tasks.py) is "idempotent: each reminder is sent once" — when the runs
follow each other. Two runs that OVERLAP (a beat fail-over while the old leader's run is still going; a worker that
redelivers the task with acks_late; an operator starting it by hand) each read "not sent yet" from their own batch,
each notified the owner, each wrote the timestamp: the owner got every reminder twice.

INVARIANT: however many sweeps run at the same time, the owner's inbox holds exactly one notification per document
and reminder, and the access log one record. The claim is a conditional UPDATE on the document row (the database's
row lock decides), committed together with the notification.

PostgreSQL (the disposable cluster of this suite), the sweep as the WORKER credential under the retention principal,
real threads released together by a barrier, several rounds. Synthetic listings and documents.
"""
from __future__ import annotations

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.config import settings
from PE.weespas.models.notification import KIND_PROPERTY_DOCUMENT, Notification
from PE.weespas.models.property_document import PropertyDocument
from PE.weespas.services.property_document_tasks import run_retention_sweep

from .test_property_document_events_guard import SIX_MONTH_END, T0, own_world  # noqa: F401  (fixture)
from .test_privilege_separation import fresh_separated  # noqa: F401  (fixture own_world may use)

SWEEPS = 6


def _sweeps_together(w, now, n=SWEEPS) -> list[dict]:
    worker = sessionmaker(bind=w.engines["worker"])
    barrier = threading.Barrier(n, timeout=60)

    def one():
        with worker() as db:
            barrier.wait()
            return run_retention_sweep(db, now=now)
    with ThreadPoolExecutor(n) as pool:
        return [f.result() for f in [pool.submit(one) for _ in range(n)]]


def _inbox(w) -> Counter:
    with w.owner_session() as db:
        rows = db.query(Notification.title).filter(Notification.user_id == w.owner_id,
                                                   Notification.kind == KIND_PROPERTY_DOCUMENT).all()
    return Counter(title for (title,) in rows)


def _log_counts(w) -> Counter:
    from sqlalchemy import create_engine
    eng = create_engine(w.sep.admin_url)
    try:
        with eng.connect() as c:
            rows = c.execute(text("SELECT action, count(*) FROM property_document_access_log "
                                  "WHERE action LIKE 'retention%' GROUP BY action")).all()
    finally:
        eng.dispose()
    return Counter({a: n for a, n in rows})


def test_overlapping_sweeps_send_the_expectation_notice_once_per_document(own_world):  # noqa: F811
    w = own_world
    w.clock.set(T0)
    docs = [w.upload("public", title=f"Shared for a while {n}")["id"] for n in range(4)]
    w.clock.set(T0 + timedelta(days=60))
    for d in docs:
        w.choose(d, "private")                                   # available 60 days of the 120 expected

    results = _sweeps_together(w, SIX_MONTH_END)
    assert sum(r["errors"] for r in results) == 0, results
    assert sum(r["expectation_unmet_notified"] for r in results) == len(docs), results
    inbox = _inbox(w)
    assert inbox["Your floor plan was available for less than 4 months"] == len(docs), \
        f"the owner was told {inbox} for {len(docs)} documents"
    assert _log_counts(w)["retention_expectation_unmet"] == len(docs)
    # a later run, alone or overlapping again, adds nothing
    again = _sweeps_together(w, SIX_MONTH_END + timedelta(days=1))
    assert sum(r["expectation_unmet_notified"] for r in again) == 0 and _inbox(w) == inbox


def test_overlapping_sweeps_send_each_warning_once_per_document(own_world):  # noqa: F811
    w = own_world
    w.clock.set(T0)
    docs = [w.upload("private", title=f"Never shared {n}")["id"] for n in range(4)]
    # inside both warning windows: the deletion date is near, and four months are out of reach
    now = SIX_MONTH_END - timedelta(days=max(1, int(settings.property_document_deletion_warning_days) - 1))

    results = _sweeps_together(w, now)
    assert sum(r["errors"] for r in results) == 0, results
    assert sum(r["deletion_warnings"] for r in results) == len(docs), results
    assert sum(r["availability_warnings"] for r in results) == len(docs), results
    inbox = _inbox(w)
    assert inbox["Make your floor plan available to users"] == len(docs), inbox
    assert sum(n for title, n in inbox.items() if title.startswith("Your floor plan will be deleted on")) == len(docs), inbox
    with w.owner_session() as db:
        for d in docs:
            row = db.get(PropertyDocument, d)
            assert row.deletion_warning_sent_at == now and row.availability_warning_sent_at == now
    again = _sweeps_together(w, now + timedelta(hours=1))
    assert sum(r["deletion_warnings"] + r["availability_warnings"] for r in again) == 0 and _inbox(w) == inbox
