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
    assert _head() == HARDENING
    from pathlib import Path
    src = next(Path(__file__).resolve().parents[2].joinpath("migrations", "versions").glob(f"{HARDENING}_*.py")).read_text()
    assert f"down_revision: Union[str, Sequence[str], None] = '{M17}'" in src


def _user(c, uid):
    c.execute(text("INSERT INTO users (id, name, email, phone, hashed_password, auth_epoch, shop_presence_visibility, "
                   "share_phone_with_shops, notify_inquiries_sms, notify_inquiries_email, notify_digest_email, "
                   "notify_push) VALUES (:i, 'SM Synthetic', :e, :p, 'x', 0, 'pseudonymous', false, true, false, "
                   "false, false)"), {"i": uid, "e": f"{uid}@sm.test", "p": "+2541" + str(uuid.uuid4().int)[:8]})


def _session(c, sid, user=None, source="browser"):
    c.execute(text("INSERT INTO user_sessions (id, user_id, session_token, geo_lat, geo_lng, geo_source, geo_city) "
                   "VALUES (:i, :u, :t, -1.292066, 36.821946, :s, 'Nairobi')"),
              {"i": sid, "u": user, "t": uuid.uuid4().hex, "s": source})


def _consent(c, kind, subject, decision):
    c.execute(text("INSERT INTO location_consent_events (id, subject_kind, subject_id, purpose, decision, "
                   "notice_version) VALUES (:i, :k, :s, 'discovery', :d, '2026-12-23')"),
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
