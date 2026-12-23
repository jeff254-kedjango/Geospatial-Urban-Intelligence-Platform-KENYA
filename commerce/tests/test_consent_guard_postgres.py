"""The consent record of a subscription at the DATABASE boundary (hardening of 2026-12-23;
core/rls_contact_visibility.py) — PostgreSQL, the production role model, the RESTRICTED runtime role ``commerce_app``
with a database-verified principal, exactly as the application binds it (tests/operations_pg_support.py).

The question (Owner, 2026-12-23): can a FOLLOWER, through the runtime role, forge or bypass the consent workflow on
its OWN subscription — ``phone_notice_version``, ``phone_notice_accepted_at``, ``phone_notified_at`` and the rest?

    CG-0   REPRODUCTION: without the guard the follower's own UPDATE sets its confirmation, back-dates its notice and
           moves its confirmed row to another shop (the defect as it stood) — the same statements are refused with it
    CG-1   a confirmation without Weespas's statement, with a statement for another subscription / person / shop /
           notice, of the wrong kind, expired, signed by an unregistered key, signed by the AUTHORITY key (purpose
           tenant), or an assertion (typ pe-dba) in place of a statement: all refused; a valid one is stamped with the
           database's clock (the supplied time is ignored)
    CG-2   the notice: only the current version, a known source, the database's clock; never changed or removed
    CG-3   what a subscription is (follower, shop, time) never changes; a new row starts unconfirmed
    CG-4   a confirmation is never re-dated; clearing one is allowed, and re-setting it needs a statement again
    CG-5   a statement does not outlive its subscription: after unfollow + follow (a new row) the old one is refused
    CG-6   the notice of the rule change: needs its statement, stamped once
    CG-7   only the runtime role presents a statement: the owner (migration) role cannot confirm, even with one
    CG-8   the legitimate journeys still work end to end through the API: follow → confirmed → the shop sees the
           number; unfollow withdraws it; a Weespas answer without a statement leaves the follow PENDING (nothing
           exposed) and the next read confirms it once the statement comes
    CG-9   the guard is part of the model start-up checks, and the notice version is one value in both places
    CG-10  (follow-up) a statement issued before a clear cannot re-confirm the row; the clearing time is the database's
    CG-11  (follow-up) the rule-change notice confirms only a follow from before the rule, created before the statement
    CG-12  (follow-up) a database failure propagates — it is never reported as an ordinary pending confirmation
"""
from __future__ import annotations

import time
import uuid

import pytest

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import rls_contact_visibility as RCV
from PE.commerce.services import contact_visibility as cv
from PE.commerce.services import weespas_client
from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from .contact_visibility_support import FakeWeespas, statement, weespas_api_test_key
from .governance_support import API, auth, business, shop
from .operations_pg_support import build_database, drop_database, establish, rows, serving
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER = "cg-owner"
FOLLOW = {"follow": True, "phone_notice_version": cv.NOTICE_VERSION}
REFUSED = ("42501", "28000")


@pytest.fixture(scope="module")
def it():
    db = build_database("cgd")
    try:
        fake = FakeWeespas()
        previous, weespas_client._internal_post = weespas_client._internal_post, fake.post
        try:
            with serving(db) as clients:
                client = clients()
                db.business_id = business(client, OWNER, "CG Traders")["business_id"]
                db.a = shop(client, OWNER, "CG Branch", db.business_id, lat=-1.292, lng=36.8219)["id"]
                db.b = shop(client, OWNER, "CG Branch B", db.business_id, lat=-1.302, lng=36.8219)["id"]
        finally:
            weespas_client._internal_post = previous
        yield db
    finally:
        drop_database(db)


@pytest.fixture
def weespas():
    previous, fake = weespas_client._internal_post, FakeWeespas()
    weespas_client._internal_post = fake.post
    try:
        yield fake
    finally:
        weespas_client._internal_post = previous


def _person(fake: FakeWeespas) -> str:
    who = f"cg-fan-{uuid.uuid4().hex[:8]}"
    fake.person(who, f"Fan {who[-4:]}", f"+2547{uuid.uuid4().int % 10**8:08d}")
    return who


def _follow(it, fake, who, shop_id=None) -> str:
    """Follow through the API (the legitimate path); returns the subscription id."""
    with serving(it) as clients:
        r = clients().post(f"{API}/shops/{shop_id or it.a}/follow", json=FOLLOW, headers=auth(who))
        assert r.status_code == 200, r.text
    return rows(it, "SELECT id FROM shop_subscriptions WHERE user_uuid = :u AND shop_id = :s",
                u=who, s=shop_id or it.a)[0][0]


def _sub(it, sid) -> dict:
    got = rows(it, "SELECT user_uuid, shop_id, created_at, phone_notice_version, phone_notice_accepted_at, "
                   "phone_notice_source, phone_notified_at, phone_change_notified_at FROM shop_subscriptions "
                   "WHERE id = :i", i=sid)
    if not got:
        return {}
    keys = ("user_uuid", "shop_id", "created_at", "version", "accepted_at", "source", "notified_at", "change_at")
    return dict(zip(keys, got[0]))


class _As:
    """A transaction on the restricted runtime role (or another role of the model) with ``principal`` bound the way
    the application binds it. Each ``try_`` runs in a savepoint and returns the SQLSTATE (None: it succeeded)."""

    def __init__(self, it, principal, role="commerce_app"):
        # the owner role is NOLOGIN: reached as the migration login with SET ROLE (the suite's own engine)
        self.shared = role == "owner"
        self.eng = it.engine("owner") if self.shared else create_engine(it.url(it.role(role)))
        self.conn = self.eng.connect()
        self.tx = self.conn.begin()
        if role == "commerce_app":
            establish(it, self.conn, principal)

    def try_(self, sql, statement_jws=None, **params):
        try:
            with self.conn.begin_nested():
                if statement_jws is not None:
                    self.conn.execute(text("SELECT set_config(:n, :v, true)"),
                                      {"n": RCV.STATEMENT_SETTING, "v": statement_jws})
                n = self.conn.execute(text(sql), params).rowcount
                return None if n else "no-row"
        except DBAPIError as exc:
            return getattr(exc.orig, "pgcode", "?")

    def commit(self):
        self.tx.commit()

    def close(self):
        if self.tx.is_active:
            self.tx.rollback()
        self.conn.close()
        if not self.shared:
            self.eng.dispose()


def _granted(who, sid, shop_id, nv=cv.NOTICE_VERSION, **over):
    claims = {"shp": shop_id, "ref": sid, "nv": nv, **over}
    return statement("granted", who, **claims)


CONFIRM = "UPDATE shop_subscriptions SET phone_notified_at = now() - interval '30 days' WHERE id = :i"


# --------------------------------------------------------------------------------------------------------------------

def test_cg0_reproduction_without_the_guard_the_follower_rewrites_its_own_consent_record(it, weespas):
    """The defect as it stood (the policy pe_user_update decides WHOSE row, not WHICH columns): with the guard
    removed, the follower's own transaction on commerce_app confirms itself, back-dates its notice and moves its row
    to another shop. With the guard, every one of these is refused."""
    who = _person(weespas)
    weespas.statements = False                           # Weespas answers without a statement: stays unconfirmed
    sid = _follow(it, weespas, who)
    weespas.statements = True
    assert _sub(it, sid)["notified_at"] is None
    forge = ("UPDATE shop_subscriptions SET phone_notified_at = now(), "
             "phone_notice_accepted_at = now() - interval '400 days', shop_id = :b WHERE id = :i")
    owner = it.engine("owner")
    with owner.begin() as c:
        c.execute(text("ALTER TABLE shop_subscriptions DISABLE TRIGGER trg_shop_subscriptions_consent_guard"))
    try:
        s = _As(it, who)
        try:
            assert s.try_(forge, i=sid, b=it.b) is None          # the defect: accepted
        finally:
            s.close()                                            # (rolled back)
    finally:
        with owner.begin() as c:
            c.execute(text("ALTER TABLE shop_subscriptions ENABLE TRIGGER trg_shop_subscriptions_consent_guard"))
    s = _As(it, who)
    try:
        assert s.try_(forge, i=sid, b=it.b) in REFUSED
        assert s.try_(CONFIRM, i=sid) in REFUSED
        assert s.try_("UPDATE shop_subscriptions SET phone_notice_accepted_at = now() - interval '400 days' "
                      "WHERE id = :i", i=sid) in REFUSED
        assert s.try_("UPDATE shop_subscriptions SET shop_id = :b WHERE id = :i", i=sid, b=it.b) in REFUSED
    finally:
        s.close()
    row = _sub(it, sid)
    assert row["shop_id"] == it.a and row["notified_at"] is None


def test_cg1_a_confirmation_needs_weespas_statement_naming_exactly_this_subscription(it, weespas):
    who, other = _person(weespas), _person(weespas)
    weespas.statements = False
    sid = _follow(it, weespas, who)
    other_sid = _follow(it, weespas, other)
    weespas.statements = True
    signer, _ = weespas_api_test_key()
    forged_key, _ = A.generate_signer(signer.kid, A.ISSUER_WEESPAS_API)              # same kid, unregistered key
    bad = {
        "none": None,
        "another subscription": _granted(who, other_sid, it.a),
        "another person": _granted(other, sid, it.a),
        "another shop": _granted(who, sid, it.b),
        "another notice": _granted(who, sid, it.a, nv="2020-01-01"),
        "the wrong kind": statement("rule_change", who),
        "expired": signer.statement(audience=A.AUD_COMMERCE, purpose=A.PURPOSE_PHONE_VISIBILITY, subject=who,
                                    extra={"pvk": "granted", "shp": it.a, "ref": sid, "nv": cv.NOTICE_VERSION},
                                    now=time.time() - 3600),
        "an unregistered key": forged_key.statement(
            audience=A.AUD_COMMERCE, purpose=A.PURPOSE_PHONE_VISIBILITY, subject=who,
            extra={"pvk": "granted", "shp": it.a, "ref": sid, "nv": cv.NOTICE_VERSION}),
        "the authority key (tenant)": it.signer.statement(
            audience=A.AUD_COMMERCE, purpose=A.PURPOSE_PHONE_VISIBILITY, subject=who,
            extra={"pvk": "granted", "shp": it.a, "ref": sid, "nv": cv.NOTICE_VERSION}),
        "a tenant assertion": it.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=who,
                                             cnf=A.process_presenter().jwk()),
        "garbage": "a.b.c",
    }
    s = _As(it, who)
    try:
        outcome = {name: s.try_(CONFIRM, statement_jws=jws, i=sid) for name, jws in bad.items()}
        assert all(code in REFUSED for code in outcome.values()), outcome
        # the valid statement: accepted, and the TIME is the database's (the -30 days supplied is ignored)
        assert s.try_(CONFIRM, statement_jws=_granted(who, sid, it.a), i=sid) is None
        stamped = s.conn.execute(text("SELECT phone_notified_at > now() - interval '1 minute' FROM shop_subscriptions "
                                      "WHERE id = :i"), {"i": sid}).scalar()
        assert stamped is True
        s.commit()
    finally:
        s.close()


def test_cg2_the_notice_is_the_current_text_from_a_known_source_stamped_and_never_rewritten(it, weespas):
    who = _person(weespas)
    s = _As(it, who)
    try:
        sid = "cg2-" + uuid.uuid4().hex
        ins = ("INSERT INTO shop_subscriptions (id, user_uuid, shop_id, phone_notice_version, phone_notice_accepted_at, "
               "phone_notice_source) VALUES (:i, :u, :s, :v, now() - interval '400 days', :src)")
        assert s.try_(ins, i=sid, u=who, s=it.a, v="1999-01-01", src="subscribe") in REFUSED   # an old notice
        assert s.try_(ins, i=sid, u=who, s=it.a, v=cv.NOTICE_VERSION, src="admin") in REFUSED  # an unknown source
        assert s.try_(ins, i=sid, u=who, s=it.a, v=cv.NOTICE_VERSION, src="subscribe") is None
        recent = s.conn.execute(text("SELECT phone_notice_accepted_at > now() - interval '1 minute' "
                                     "FROM shop_subscriptions WHERE id = :i"), {"i": sid}).scalar()
        assert recent is True                                          # the supplied 400-day-old time was replaced
        for change in ("phone_notice_version = 'other'", "phone_notice_accepted_at = now() - interval '1 day'",
                       "phone_notice_source = 'existing'",
                       "phone_notice_version = NULL, phone_notice_accepted_at = NULL, phone_notice_source = NULL"):
            assert s.try_(f"UPDATE shop_subscriptions SET {change} WHERE id = :i", i=sid) in REFUSED, change  # nosec B608
    finally:
        s.close()


def test_cg3_what_a_subscription_is_never_changes_and_a_new_one_starts_unconfirmed(it, weespas):
    who = _person(weespas)
    sid = _follow(it, weespas, who)
    s = _As(it, who)
    try:
        for change in ("shop_id = :b", "created_at = now() - interval '1 year'", "id = 'cg3-moved'"):
            assert s.try_(f"UPDATE shop_subscriptions SET {change} WHERE id = :i", i=sid, b=it.b) in REFUSED, change  # nosec B608
        for preset in ("phone_notified_at", "phone_change_notified_at"):
            assert s.try_(f"INSERT INTO shop_subscriptions (id, user_uuid, shop_id, {preset}) "  # nosec B608
                          "VALUES (:i, :u, :s, now())", i="cg3-" + uuid.uuid4().hex, u=who, s=it.b) in REFUSED
    finally:
        s.close()


def test_cg4_a_confirmation_is_never_re_dated_clearing_is_allowed_and_resetting_needs_a_statement(it, weespas):
    who = _person(weespas)
    sid = _follow(it, weespas, who)
    assert _sub(it, sid)["notified_at"] is not None                       # the legitimate path confirmed it
    s = _As(it, who)
    try:
        assert s.try_(CONFIRM, statement_jws=_granted(who, sid, it.a), i=sid) in REFUSED   # re-dating
        assert s.try_("UPDATE shop_subscriptions SET phone_notified_at = NULL WHERE id = :i", i=sid) is None
        assert s.try_(CONFIRM, i=sid) in REFUSED                                            # no statement
        assert s.try_(CONFIRM, statement_jws=_granted(who, sid, it.a), i=sid) is None
    finally:
        s.close()


def test_cg5_a_statement_does_not_outlive_its_subscription(it, weespas):
    who = _person(weespas)
    sid = _follow(it, weespas, who)
    old = _granted(who, sid, it.a)                                        # captured while it was valid
    with serving(it) as clients:
        client = clients()
        assert client.post(f"{API}/shops/{it.a}/follow", json={"follow": False}, headers=auth(who)).status_code == 200
        weespas.statements = False
        assert client.post(f"{API}/shops/{it.a}/follow", json=FOLLOW, headers=auth(who)).status_code == 200
        weespas.statements = True
    new_sid = rows(it, "SELECT id FROM shop_subscriptions WHERE user_uuid = :u AND shop_id = :s", u=who, s=it.a)[0][0]
    assert new_sid != sid and _sub(it, new_sid)["notified_at"] is None
    s = _As(it, who)
    try:
        assert s.try_(CONFIRM, statement_jws=old, i=new_sid) in REFUSED
    finally:
        s.close()


def test_cg6_the_notice_of_the_rule_change_needs_its_statement_and_is_stamped_once(it, weespas):
    who = _person(weespas)
    sid = "cg6-" + uuid.uuid4().hex
    with it.engine("owner").begin() as c:                 # a follow from before the rule (no notice)
        c.execute(text("INSERT INTO shop_subscriptions (id, user_uuid, shop_id) VALUES (:i, :u, :s)"),
                  {"i": sid, "u": who, "s": it.a})
    told = "UPDATE shop_subscriptions SET phone_change_notified_at = now() - interval '9 days' WHERE id = :i"
    s = _As(it, who)
    try:
        assert s.try_(told, i=sid) in REFUSED
        assert s.try_(told, statement_jws=statement("rule_change", "somebody-else"), i=sid) in REFUSED
        assert s.try_(told, statement_jws=_granted(who, sid, it.a), i=sid) in REFUSED     # the wrong kind
        assert s.try_(told, statement_jws=statement("rule_change", who), i=sid) is None
        assert s.try_(told, statement_jws=statement("rule_change", who), i=sid) in REFUSED  # once
    finally:
        s.close()


def test_cg7_only_the_runtime_role_presents_a_statement_not_even_the_owner_role(it, weespas):
    who = _person(weespas)
    weespas.statements = False
    sid = _follow(it, weespas, who)
    weespas.statements = True
    s = _As(it, None, role="owner")
    try:
        assert s.try_(CONFIRM, statement_jws=_granted(who, sid, it.a), i=sid) in REFUSED
    finally:
        s.close()
    assert _sub(it, sid)["notified_at"] is None


def test_cg8_the_legitimate_journeys_work_end_to_end_through_the_api(it, weespas):
    who = _person(weespas)
    with serving(it) as clients:
        client = clients()
        # follow with the notice → Weespas records the grant, signs its statement → confirmed → the shop sees it
        r = client.post(f"{API}/shops/{it.a}/follow", json=FOLLOW, headers=auth(who)).json()
        assert r["phone_visibility"] == cv.VISIBLE
        page = client.get(f"{API}/shops/{it.a}/subscribers", headers=auth(OWNER)).json()
        assert weespas.users[who]["phone"] in [i.get("phone") for i in page["items"]]
        # unfollow → the row is gone, Weespas is told, the number is no longer served
        assert client.post(f"{API}/shops/{it.a}/follow", json={"follow": False}, headers=auth(who)).status_code == 200
        page = client.get(f"{API}/shops/{it.a}/subscribers", headers=auth(OWNER)).json()
        assert weespas.users[who]["phone"] not in [i.get("phone") for i in page["items"]]
        assert weespas.state(who, it.a) == "withdrawn"
        # a Weespas answer WITHOUT a statement: the follow stands, nothing is exposed, nothing fails
        weespas.statements = False
        r = client.post(f"{API}/shops/{it.a}/follow", json=FOLLOW, headers=auth(who))
        assert r.status_code == 200 and r.json()["phone_visibility"] == cv.PENDING
        page = client.get(f"{API}/shops/{it.a}/subscribers", headers=auth(OWNER)).json()
        assert weespas.users[who]["phone"] not in [i.get("phone") for i in page["items"]]
        # … and the next read of the follower confirms it once Weespas signs again
        weespas.statements = True
        mine = client.get(f"{API}/me/phone-visibility", headers=auth(who)).json()
        assert [x["shop_id"] for x in mine["visible"]] == [it.a]
        page = client.get(f"{API}/shops/{it.a}/subscribers", headers=auth(OWNER)).json()
        assert weespas.users[who]["phone"] in [i.get("phone") for i in page["items"]]


def test_cg9_the_guard_is_checked_at_start_up_and_the_notice_version_is_one_value(it):
    registered = {(g.table, g.trigger, g.function, g.tgtype) for g in P.COMMERCE.guards}
    assert set(RCV.CONTACT_VISIBILITY_GUARDS) <= registered
    assert RCV.NOTICE_VERSION_SQL == cv.NOTICE_VERSION
    ddl = "\n".join(RCV.CONTACT_VISIBILITY_GUARD_DDL)
    assert f"'{cv.NOTICE_VERSION}'::text" in ddl and f"'{RCV.STATEMENT_SETTING}'" in ddl
    assert f"'{RCV.STATEMENT_PURPOSE}'" in ddl and RCV.STATEMENT_PURPOSE == A.PURPOSE_PHONE_VISIBILITY
    assert rows(it, "SELECT tgenabled, tgtype FROM pg_trigger WHERE tgname = :t AND tgrelid = "
                    "'shop_subscriptions'::regclass", t=RCV.GUARD_TRIGGER) == [("O", 1 | 2 | 4 | 16)]
    # nothing of pe_auth is readable by the runtime role: it cannot see, let alone use, a private key (there is none)
    assert rows(it, "SELECT has_table_privilege(:r, 'pe_auth.issuer_key', 'SELECT')", r=it.role("commerce_app")) == [
        (False,)]


# ---- follow-up 2026-12-23: replay after a clear, the row-scoped rule-change notice, failures stay failures ----------

def test_cg10_a_statement_issued_before_a_clear_cannot_re_confirm_the_row(it, weespas):
    who = _person(weespas)
    sid = _follow(it, weespas, who)                                       # confirmed by the legitimate path
    signer, _ = weespas_api_test_key()
    claims = {"pvk": "granted", "shp": it.a, "ref": sid, "nv": cv.NOTICE_VERSION}
    captured = signer.statement(audience=A.AUD_COMMERCE, purpose=A.PURPOSE_PHONE_VISIBILITY, subject=who,
                                extra=claims, now=time.time() - 5)        # captured before the clear
    s = _As(it, who)
    try:
        assert s.try_("UPDATE shop_subscriptions SET phone_notified_at = NULL WHERE id = :i", i=sid) is None
        stamped = s.conn.execute(text("SELECT phone_confirmation_cleared_at IS NOT NULL FROM shop_subscriptions "
                                      "WHERE id = :i"), {"i": sid}).scalar()
        assert stamped is True                                            # the database stamped the clear
        assert s.try_(CONFIRM, statement_jws=captured, i=sid) in REFUSED  # replay: refused
        assert s.try_("UPDATE shop_subscriptions SET phone_confirmation_cleared_at = NULL WHERE id = :i",
                      i=sid) in REFUSED                                   # the clearing time cannot be erased
        fresh = signer.statement(audience=A.AUD_COMMERCE, purpose=A.PURPOSE_PHONE_VISIBILITY, subject=who,
                                 extra=claims, now=time.time() + 2)
        assert s.try_(CONFIRM, statement_jws=fresh, i=sid) is None        # Weespas's new statement: accepted
    finally:
        s.close()


def test_cg11_the_rule_change_notice_is_row_scoped_to_follows_from_before_the_rule(it, weespas):
    who = _person(weespas)
    accepted_sid = _follow(it, weespas, who)                              # a follow WITH an accepted notice
    late_sid = "cg11-" + uuid.uuid4().hex
    with it.engine("owner").begin() as c:                                 # a pre-rule follow, but created NOW
        c.execute(text("INSERT INTO shop_subscriptions (id, user_uuid, shop_id) VALUES (:i, :u, :s)"),
                  {"i": late_sid, "u": who, "s": it.b})
    signer, _ = weespas_api_test_key()
    old_statement = signer.statement(audience=A.AUD_COMMERCE, purpose=A.PURPOSE_PHONE_VISIBILITY, subject=who,
                                     extra={"pvk": "rule_change"}, now=time.time() - 100)
    told = "UPDATE shop_subscriptions SET phone_change_notified_at = now() WHERE id = :i"
    s = _As(it, who)
    try:
        assert s.try_(told, statement_jws=statement("rule_change", who), i=accepted_sid) in REFUSED   # not legacy
        assert s.try_(told, statement_jws=old_statement, i=late_sid) in REFUSED      # created after the statement
        assert s.try_(told, statement_jws=statement("rule_change", who), i=late_sid) is None
    finally:
        s.close()


def test_cg12_a_database_failure_is_not_reported_as_pending(it, weespas, monkeypatch):
    """_record_confirmation: a guard refusal (42501 / 28000) is an ordinary "not confirmed"; any other database error
    propagates (before: every DBAPIError became a harmless-looking pending state)."""
    from sqlalchemy.exc import DBAPIError as _DBAPIError

    class _Orig(Exception):
        pgcode = "53300"                                                  # too_many_connections
    who = _person(weespas)
    weespas.statements = False
    sid = _follow(it, weespas, who)
    weespas.statements = True
    from sqlalchemy.orm import Session as _S
    eng = create_engine(it.url(it.role("commerce_app")))
    sess = _S(bind=eng)
    try:
        establish(it, sess.connection(), who)

        def boom(*a, **k):
            raise _DBAPIError("UPDATE …", {}, _Orig())
        monkeypatch.setattr(cv, "_with_statement", boom)
        with pytest.raises(_DBAPIError):
            cv._record_confirmation(sess, sid, who, _granted(who, sid, it.a))
    finally:
        sess.close()
        eng.dispose()
