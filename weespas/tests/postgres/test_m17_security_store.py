"""M17 follow-up on real PostgreSQL — migration e1f2a3b4c5d6: the security store's guards and the cleanup of
historical browser coordinates without recorded consent.

    SM-1  the migration is the single head and follows d0e1f2a3b4c5 (no second M17 branch)
    SM-2  CLEANUP: browser coordinates are cleared ONLY where the latest 'discovery' decision for the session or its
          account is not 'granted'; IP-derived rows, rows with a current grant and every other column are untouched;
          the count is recorded in privacy_cleanup_events; re-running the upgrade path clears nothing more
    SM-3  the append-only tables refuse UPDATE / DELETE / TRUNCATE for every role; an alert never changes what it is,
          never loses occurrences; an AI approval is used once and never after it expires
    SM-4  downgrade: refused while the security store holds rows (data_guard); the cleared coordinates are not restored
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from .test_downgrade_data_guard import _alembic_rc
from .test_fresh_install import _fresh_install, _head

M17 = "d0e1f2a3b4c5"
HARDENING = "e1f2a3b4c5d6"


@pytest.fixture
def fresh(pg_cluster):
    name, url = _fresh_install(pg_cluster)
    yield url


def test_sm1_single_head_following_the_published_m17_revision():
    # (2026-12-24) the M17 closure (f2a3b4c5d6e7) follows this revision on the same single chain
    assert _head() == "f2a3b4c5d6e7"
    from pathlib import Path
    src = next(Path(__file__).resolve().parents[2].joinpath("migrations", "versions").glob(f"{HARDENING}_*.py")).read_text()
    assert f"down_revision: Union[str, Sequence[str], None] = '{M17}'" in src


def _user(c, uid):
    # (2026-12-24) users.role is NOT NULL without a server default (models/user.py): the synthetic user names it
    c.execute(text("INSERT INTO users (id, name, email, phone, hashed_password, role, auth_epoch, "
                   "shop_presence_visibility, share_phone_with_shops, notify_inquiries_sms, notify_inquiries_email, "
                   "notify_digest_email, notify_push) VALUES (:i, 'SM Synthetic', :e, :p, 'x', 'user', 0, "
                   "'pseudonymous', false, true, false, false, false)"), {"i": uid, "e": f"{uid}@sm.test", "p": "+2541" + str(uuid.uuid4().int)[:8]})


def _session(c, sid, user=None, source="browser"):
    c.execute(text("INSERT INTO user_sessions (id, user_id, session_token, geo_lat, geo_lng, geo_source, geo_city) "
                   "VALUES (:i, :u, :t, -1.292066, 36.821946, :s, 'Nairobi')"),
              {"i": sid, "u": user, "t": uuid.uuid4().hex, "s": source})


def _consent(c, kind, subject, decision):
    # (2026-12-24) each decision at its own instant (clock_timestamp), as separate requests record them: rows seeded in
    # ONE transaction shared now() and the "latest" decision was decided by a random id (a flaky test). The published
    # migration's SQL is unchanged; the tie behaviour is recorded in m17-closure-findings.md
    c.execute(text("INSERT INTO location_consent_events (id, subject_kind, subject_id, purpose, decision, "
                   "notice_version, created_at) VALUES (:i, :k, :s, 'discovery', :d, '2026-12-23', clock_timestamp())"),
              {"i": str(uuid.uuid4()), "k": kind, "s": subject, "d": decision})


def test_sm2_only_unconsented_browser_coordinates_are_cleared_and_the_count_is_recorded(fresh):
    assert _alembic_rc(fresh, "downgrade", M17).returncode == 0              # (the store is empty: allowed)
    eng = create_engine(fresh)
    with eng.begin() as c:
        _user(c, "u-granted")
        _user(c, "u-revoked")
        _session(c, "s-none")                                                # browser, no decision → cleared
        _session(c, "s-ip", source="ip")                                     # network-derived → untouched
        _session(c, "s-granted")                                             # session grant → kept
        _consent(c, "session", "s-granted", "granted")
        _session(c, "s-user-granted", user="u-granted")                      # account grant → kept
        _consent(c, "user", "u-granted", "granted")
        _session(c, "s-revoked", user="u-revoked")                           # latest is revoked → cleared
        _consent(c, "user", "u-revoked", "granted")
        _consent(c, "user", "u-revoked", "revoked")
    assert _alembic_rc(fresh, "upgrade", "head").returncode == 0
    with eng.connect() as c:
        got = {r[0]: (r[1] is not None, r[2], r[3]) for r in c.execute(text(
            "SELECT id, geo_lat, geo_source, geo_city FROM user_sessions"))}
        assert got == {"s-none": (False, None, "Nairobi"), "s-ip": (True, "ip", "Nairobi"),
                       "s-granted": (True, "browser", "Nairobi"), "s-user-granted": (True, "browser", "Nairobi"),
                       "s-revoked": (False, None, "Nairobi")}
        ev = c.execute(text("SELECT cleanup, table_name, rows_affected FROM privacy_cleanup_events")).all()
        assert [tuple(r) for r in ev] == [("m17-unconsented-browser-coordinates", "user_sessions", 2)]
    eng.dispose()


def test_sm3_the_security_store_is_guarded_for_every_role(fresh):
    eng = create_engine(fresh)
    with eng.begin() as c:
        c.execute(text("INSERT INTO security_events (id, source, kind, severity, fingerprint, detail, occurred_at) "
                       "VALUES ('e1', 'commerce', 'drift.rls_disabled', 'critical', 'fp', '{}', now())"))
        c.execute(text("INSERT INTO security_alerts (fingerprint, source, kind, severity, state, first_seen_at, "
                       "last_seen_at, occurrences, notify_attempts) VALUES ('fp', 'commerce', 'drift.rls_disabled', "
                       "'critical', 'open', now(), now(), 2, 0)"))
        c.execute(text("INSERT INTO ai_tool_approvals (id, request_digest, tool, actor_subject, approver_subject, "
                       "expires_at) VALUES ('ap1', 'd1', 'shop.update_profile', 'u1', 'staff-1', now() + interval '1 hour')"))
    refused = [
        "UPDATE security_events SET severity = 'low'", "DELETE FROM security_events", "TRUNCATE security_events",
        "UPDATE security_alerts SET kind = 'other'", "UPDATE security_alerts SET occurrences = 1",
        "DELETE FROM security_alerts", "UPDATE ai_tool_approvals SET tool = 'payments.refund'",
        "DELETE FROM ai_tool_approvals",
    ]
    for sql in refused:
        with eng.connect() as c:
            with pytest.raises(DBAPIError):
                c.execute(text(sql))
                c.commit()
    with eng.begin() as c:
        c.execute(text("UPDATE security_alerts SET state = 'acknowledged', acknowledged_by = 'ops-1'"))   # allowed
        c.execute(text("UPDATE ai_tool_approvals SET used_at = now()"))                                   # once
    with eng.connect() as c:
        with pytest.raises(DBAPIError):
            c.execute(text("UPDATE ai_tool_approvals SET used_at = now()"))                               # twice: no
            c.commit()
    eng.dispose()


def test_sm4_downgrade_is_refused_while_the_store_holds_evidence(fresh):
    eng = create_engine(fresh)
    with eng.begin() as c:
        c.execute(text("INSERT INTO privacy_cleanup_events (id, cleanup, table_name, rows_affected, criteria) "
                       "VALUES ('p1', 'x', 'user_sessions', 0, 'x')"))
    eng.dispose()
    r = _alembic_rc(fresh, "downgrade", M17)
    assert r.returncode != 0 and "refused: it would destroy data in table privacy_cleanup_events" in r.stderr


# ---- M17 closure (f2a3b4c5d6e7, 2026-12-24) ----------------------------------------------------------------------

CLOSURE = "f2a3b4c5d6e7"


def _decision(c, did, **over):
    v = {"id": did, "policy_id": "auth-failures", "policy_version": 1, "mode": "simulation", "signal": "auth.failed_login",
         "evidence_category": "credential_failures", "subject_kind": "account", "subject_ref": "acct-1",
         "operation_class": "routine", "action": "monitor", "applied": 0, "scope": "account:acct-1", "reason": "r",
         "recovery": "none needed", "review_required": 0, "synthetic": 0, **over}
    c.execute(text(f"INSERT INTO adaptive_security_decisions ({', '.join(v)}) VALUES ({', '.join(':' + k for k in v)})"),
              v)


def test_sm5_the_closure_follows_the_hardening_and_accepts_the_specified_statuses(fresh):
    from pathlib import Path
    src = next(Path(__file__).resolve().parents[2].joinpath("migrations", "versions").glob(f"{CLOSURE}_*.py")).read_text()
    assert f"down_revision: Union[str, Sequence[str], None] = '{HARDENING}'" in src
    eng = create_engine(fresh)
    try:
        with eng.begin() as c:
            for i, status in enumerate(("drift_detected", "baseline_missing", "baseline_stale", "pending_review",
                                        "drift", "missing_baseline")):                  # new and historical spellings
                c.execute(text("INSERT INTO security_scan_runs (id, scanner, target, status, findings, started_at, "
                               "finished_at) VALUES (:i, 'h17-drift', 'commerce', :s, 0, now(), now())"),
                          {"i": f"r{i}", "s": status})
        with eng.connect() as c:
            with pytest.raises(DBAPIError):
                c.execute(text("INSERT INTO security_scan_runs (id, scanner, target, status, findings, started_at, "
                               "finished_at) VALUES ('rx', 'h17-drift', 'commerce', 'looks_fine', 0, now(), now())"))
                c.commit()
    finally:
        eng.dispose()


def test_sm6_decisions_and_reviews_are_append_only_and_carry_the_safety_rules(fresh):
    eng = create_engine(fresh)
    try:
        with eng.begin() as c:
            _decision(c, "d1")
            c.execute(text("INSERT INTO adaptive_security_reviews (id, decision_id, reviewer_ref, outcome, test_only) "
                           "VALUES ('rv1', 'd1', 'TEST-ONLY reviewer', 'false_positive', 1)"))
        for sql in ("UPDATE adaptive_security_decisions SET action = 'allow'", "DELETE FROM adaptive_security_decisions",
                    "TRUNCATE adaptive_security_decisions", "UPDATE adaptive_security_reviews SET outcome = 'upheld'",
                    "DELETE FROM adaptive_security_reviews"):
            with eng.connect() as c:
                with pytest.raises(DBAPIError):
                    c.execute(text(sql))
                    c.commit()
        unsafe = [{"mode": "simulation", "applied": 1},                                   # simulation never applies
                  {"mode": "enforcement_test", "applied": 1, "synthetic": 0},           # test mode: synthetic only
                  {"action": "restrict", "review_required": 0},                          # restriction needs review
                  {"action": "hold_operation", "review_required": 0},
                  {"mode": "live"}, {"action": "ban"}]
        for i, over in enumerate(unsafe):
            with eng.connect() as c:
                with pytest.raises(DBAPIError):
                    _decision(c, f"bad{i}", **over)
                    c.commit()
        with eng.begin() as c:
            _decision(c, "ok-test", mode="enforcement_test", applied=1, synthetic=1, action="step_up")
            _decision(c, "ok-hold", mode="enforcement_test", applied=1, synthetic=1, action="hold_operation",
                      review_required=1, operation_class="financial")
    finally:
        eng.dispose()


def test_sm7_the_closure_downgrade_is_refused_while_a_decision_exists(fresh):
    eng = create_engine(fresh)
    with eng.begin() as c:
        _decision(c, "keep")
    eng.dispose()
    r = _alembic_rc(fresh, "downgrade", HARDENING)
    assert r.returncode != 0 and "adaptive_security_decisions" in r.stderr
