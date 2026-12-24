"""M17-H17 follow-up — the scheduled scan's persistence and alerting (services/security_scan_tasks.py,
services/security_events.py) with the inspection stood in for (the real inspection: commerce/tests/
test_m17_drift_postgres.py). SQLite; the append-only / alert guards are PostgreSQL triggers (fresh install + migration
e1f2a3b4c5d6 — tests/postgres/test_m17_security_store.py).

    SS-1  every database gets a run row every pass — a database without an inspector is NOT_SCANNED, alerted
    SS-2  a finding opens ONE alert per fingerprint; recurrences count; the alert resolves when a complete scan no
          longer finds it, and re-opens on recurrence
    SS-3  INCOMPLETE / FAILED / MISSING_BASELINE raise their own alert and resolve nothing
    SS-4  staleness: no complete scan within the window → scan.stale
    SS-5  nothing secret is stored: detail keys naming secrets / tokens / phones / coordinates are dropped
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.ops.db import drift as D
from PE.weespas.core.database import Base
from PE.weespas.models.security_events import SecurityAlert, SecurityEvent, SecurityScanRun
from PE.weespas.services import security_events as SE
from PE.weespas.services import security_scan_tasks as T

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


seen: list = []


def _fake(results):
    def inspect(url, service, baseline_path=None, prefix="", accept_test_only=False):
        seen.append(accept_test_only)
        status, findings = results.get(service, (D.NOT_SCANNED, []))
        if url is None:
            status, findings = D.NOT_SCANNED, []
        r = D.ScanResult(service=service, status=status, database=service, started_at=NOW.timestamp(),
                         finished_at=NOW.timestamp())
        r.findings = findings
        return r
    return inspect


def _f(service, kind="rls_disabled", obj="shops"):
    return D._finding(service, kind, obj, "enabled", "disabled")


ENV = {"SECURITY_DRIFT_URL_COMMERCE": "postgresql://inspector@db/commerce",
       "SECURITY_DRIFT_URL_TWIN": "postgresql://inspector@db/twin"}               # weespas: NOT configured


def test_ss1_every_database_is_recorded_and_an_unconfigured_one_is_not_scanned(db):
    summary = T.run_once(db, inspect=_fake({"commerce": (D.CLEAN, []), "twin": (D.CLEAN, [])}), env=ENV, now=NOW)
    assert summary == {"weespas": D.NOT_SCANNED, "commerce": D.CLEAN, "twin": D.CLEAN}
    assert {(r.target, r.status) for r in db.query(SecurityScanRun)} == {
        ("weespas", "not_scanned"), ("commerce", "clean"), ("twin", "clean")}
    assert db.query(SecurityAlert).filter_by(kind="scan.not_scanned", source="weespas", state="open").count() == 1


def test_ss2_one_alert_per_fingerprint_resolved_when_gone_reopened_on_recurrence(db):
    drift = _fake({"commerce": (D.DRIFT, [_f("commerce")]), "twin": (D.CLEAN, [])})
    T.run_once(db, inspect=drift, env=ENV, now=NOW)
    T.run_once(db, inspect=drift, env=ENV, now=NOW + timedelta(hours=1))
    a = db.query(SecurityAlert).filter_by(kind="drift.rls_disabled").one()
    assert a.state == "open" and a.occurrences == 2 and a.severity == "critical"
    assert db.query(SecurityEvent).filter_by(kind="drift.rls_disabled").count() == 2
    T.run_once(db, inspect=_fake({"commerce": (D.CLEAN, []), "twin": (D.CLEAN, [])}), env=ENV,
               now=NOW + timedelta(hours=2))
    db.refresh(a)
    assert a.state == "resolved" and a.resolved_at is not None
    T.run_once(db, inspect=drift, env=ENV, now=NOW + timedelta(hours=3))
    db.refresh(a)
    assert a.state == "open" and a.occurrences == 3


def test_ss3_an_incomplete_or_failed_scan_alerts_and_resolves_nothing(db):
    T.run_once(db, inspect=_fake({"commerce": (D.DRIFT, [_f("commerce")]), "twin": (D.CLEAN, [])}), env=ENV, now=NOW)
    T.run_once(db, inspect=_fake({"commerce": (D.FAILED, []), "twin": (D.MISSING_BASELINE, [])}), env=ENV,
               now=NOW + timedelta(minutes=5))
    assert db.query(SecurityAlert).filter_by(kind="drift.rls_disabled").one().state == "open"   # not resolved
    kinds = {a.kind for a in db.query(SecurityAlert).filter_by(state="open")}
    assert {"scan.failed", "scan.baseline_missing"} <= kinds


def test_ss4_no_complete_scan_within_the_window_is_stale(db, monkeypatch):
    monkeypatch.setenv("SECURITY_DRIFT_STALE_AFTER_MIN", "60")
    T.run_once(db, inspect=_fake({"commerce": (D.CLEAN, []), "twin": (D.CLEAN, [])}), env=ENV, now=NOW)
    assert db.query(SecurityAlert).filter_by(kind="scan.stale", source="commerce").count() == 0
    T.run_once(db, inspect=_fake({"commerce": (D.FAILED, []), "twin": (D.CLEAN, [])}), env=ENV,
               now=NOW + timedelta(hours=2))
    assert db.query(SecurityAlert).filter_by(kind="scan.stale", source="commerce", state="open").count() == 1
    assert db.query(SecurityAlert).filter_by(kind="scan.stale", source="weespas", state="open").count() == 1


def test_ss5_no_secret_or_personal_value_is_stored(db):
    SE.record(db, source="platform", kind="test.event", severity="low", fingerprint="fp-1", subject="x",
              detail={"api_token": "abc", "phone": "+254700000000", "lat": -1.29, "note": "ok"})
    db.commit()
    assert db.query(SecurityEvent).one().detail == {"note": "ok"}
    with pytest.raises(ValueError):
        SE.record(db, source="platform", kind="x", severity="urgent", fingerprint="fp-2")


# ---- M17 closure (2026-12-24): §5.5 scenarios 13 – 15 and the review statuses ----------------------------------------

def test_ss6_a_recovered_scan_resolves_its_alert_and_keeps_the_failed_history(db):
    from datetime import timedelta
    from PE.weespas.models.security_events import SecurityAlert
    T.run_once(db, inspect=_fake({"commerce": (D.FAILED, []), "twin": (D.CLEAN, [])}), env=ENV, now=NOW)
    T.run_once(db, inspect=_fake({"commerce": (D.FAILED, []), "twin": (D.CLEAN, [])}), env=ENV,
               now=NOW + timedelta(minutes=60))
    failed = db.query(SecurityAlert).filter(SecurityAlert.kind == "scan.failed", SecurityAlert.source == "commerce").all()
    assert len(failed) == 1 and failed[0].occurrences == 2                     # deduplicated: one alert, two sightings
    T.run_once(db, inspect=_fake({"commerce": (D.CLEAN, []), "twin": (D.CLEAN, [])}), env=ENV,
               now=NOW + timedelta(minutes=120))
    db.expire_all()
    assert db.query(SecurityAlert).filter(SecurityAlert.kind == "scan.failed").one().state == "resolved"
    statuses = [r.status for r in db.query(SecurityScanRun).filter(SecurityScanRun.target == "commerce")
                .order_by(SecurityScanRun.finished_at)]
    assert statuses == [D.FAILED, D.FAILED, D.CLEAN]                           # the failures stay in the history


def test_ss7_pending_review_is_alerted_never_clean_and_resolves_nothing(db):
    from PE.weespas.models.security_events import SecurityAlert
    T.run_once(db, inspect=_fake({"commerce": (D.DRIFT, [_f("commerce")]), "twin": (D.CLEAN, [])}), env=ENV, now=NOW)
    T.run_once(db, inspect=_fake({"commerce": (D.PENDING_REVIEW, []), "twin": (D.CLEAN, [])}), env=ENV, now=NOW)
    kinds = {(a.kind, a.state) for a in db.query(SecurityAlert).filter(SecurityAlert.source == "commerce")}
    assert ("scan.pending_review", "open") in kinds
    assert ("drift.rls_disabled", "open") in kinds                             # not resolved by an unreviewed scan


def test_ss8_statuses_are_the_specified_ones_and_history_keeps_the_earlier_spellings(db):
    assert set(D.STATUSES) == {"clean", "drift_detected", "incomplete", "failed", "not_scanned", "baseline_missing",
                               "baseline_stale", "pending_review"}
    from datetime import timedelta
    db.add(SecurityScanRun(scanner=T.SCANNER, target="weespas", status="drift", findings=1,
                           started_at=NOW, finished_at=NOW))                   # a pre-closure row
    db.commit()
    T.run_once(db, inspect=_fake({"commerce": (D.CLEAN, []), "twin": (D.CLEAN, [])}),
               env=dict(ENV, SECURITY_DRIFT_URL_WEESPAS="postgresql://inspector@db/weespas"),
               now=NOW + timedelta(minutes=5))
    from PE.weespas.models.security_events import SecurityAlert
    stale = db.query(SecurityAlert).filter(SecurityAlert.kind == "scan.stale", SecurityAlert.source == "weespas").all()
    assert stale == []                                                          # "drift" counted as a complete scan


def test_ss9_test_only_approvals_reach_the_scan_only_in_an_isolated_test_run(db):
    seen.clear()
    T.run_once(db, inspect=_fake({"commerce": (D.CLEAN, []), "twin": (D.CLEAN, [])}),
               env=dict(ENV, PE_DRIFT_TEST_MODE="1", APP_ENV="production"), now=NOW)
    assert seen and not any(seen)
    seen.clear()
    T.run_once(db, inspect=_fake({"commerce": (D.CLEAN, []), "twin": (D.CLEAN, [])}),
               env=dict(ENV, PE_DRIFT_TEST_MODE="1", APP_ENV="test"), now=NOW)
    assert seen and all(seen)
