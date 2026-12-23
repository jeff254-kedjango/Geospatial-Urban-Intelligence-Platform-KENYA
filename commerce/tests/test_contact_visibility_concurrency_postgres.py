"""Contact visibility (Owner direction of 2026-12-22) — the follow / subscriber relation under simultaneous actors
and at the DATABASE, on PostgreSQL as the restricted runtime role (tests/operations_pg_support.py: production
provisioning, the real application, one pool, every request its own session and database-verified principal; threads
released by a barrier; every race repeated ``ROUNDS`` times). Weespas is the stand-in of
tests/contact_visibility_support.py (thread-safe; the door's contract, the real masking function).

    CV-C1  20 simultaneous follow requests of ONE user on ONE shop in the released client's form (no body) never
           answer 5xx and leave at most one subscription row. (Run on the tree BEFORE this change too — it PASSED
           there: the unique index held and the old toggle only logged "DELETE … expected to delete 1 row(s); 0
           were matched". No defect of that kind existed; the test stays as the regression of the same property.)
    CV-C2  20 simultaneous follows WITH the notice by one user: every one 200, ONE row, ONE grant, ONE notification
    CV-C3  20 simultaneous follows / unfollows of one shop by one user: no 5xx, one consistent state — the row, the
           counter, the caller's own answer afterwards and what the shop is served all agree
    CV-C4  20 users follow one shop at the same instant: 20 rows, the counter is 20
    CV-C5  an unfollow racing 10 reads of the shop: no 5xx; once the unfollow has answered, no read serves the
           number; every read that served it is attributed
    CV-C6  a follow / unfollow whose row is locked by somebody else: 503 with Retry-After within the lock bound —
           never 500, nothing half-done — and the retry ends in one state
    (In every race a 503 WITH Retry-After — the service's "come back" for a lock or admission bound — is retried like
    a client would; any other 5xx, or a 503 that never clears, fails the test.)
    CV-D1  row security: a subscription is read by its follower and by the operators of its shop (Owner, members in
           force) — not by a member of another shop, not without a principal; only the follower changes it; a shop
           cannot write a notice onto a subscription
    CV-D2  the CHECKs: a notice is recorded whole; a confirmation exists only for an accepted notice
    CV-D3  the upgrade of a database that predates the rule (create_tables, as db_migrate runs it): the five columns,
           the two CHECKs and the two policies appear, every existing follow is kept and exposes nothing
"""
from __future__ import annotations

import os
import time
import uuid

import pytest

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core.database import CONTACT_VISIBILITY_COLUMNS, create_tables
from PE.commerce.services import contact_visibility as cv
from PE.commerce.services import weespas_client

from .contact_visibility_support import ACTIVE, FakeWeespas
from .governance_support import API, auth, business, member, shop
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving, together
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER, MANAGER, MANAGER_B = "cv-owner", "cv-manager", "cv-manager-b"
FOLLOW = {"follow": True, "phone_notice_version": cv.NOTICE_VERSION}
ROUNDS = int(os.environ.get("CV_ROUNDS", "10"))


def _admission_limits() -> list:
    """The application's admission-control middleware instance(s) (core/admission.py). The bound is read when the
    middleware is CONSTRUCTED (main.py ``add_middleware``), so changing ``settings.admission_max_inflight`` afterwards
    changes nothing: the instance itself is switched off for these suites."""
    from PE.commerce.core.admission import AdmissionLimit
    from PE.commerce.main import app
    if app.middleware_stack is None:
        app.middleware_stack = app.build_middleware_stack()
    found, node = [], app.middleware_stack
    while node is not None:
        if isinstance(node, AdmissionLimit):
            found.append(node)
        node = getattr(node, "app", None)
    return found


@pytest.fixture(scope="module")
def ops():
    it = build_database("cvc")
    # The races are the subject here; admission control (a 503 ``overloaded`` beyond 12 requests in flight for more
    # than 250 ms — which a loaded host produces for 20 simultaneous requests) has its own suite (test_admission.py).
    limits = _admission_limits()
    assert limits, "the admission middleware was not found in the application's middleware stack"
    previous = [(limit, limit.max_inflight) for limit in limits]
    for limit in limits:
        limit.max_inflight = 0
    try:
        with serving(it) as clients:
            client = clients()
            it.business_id = business(client, OWNER, "CV Traders")["business_id"]
            it.a = shop(client, OWNER, "CV Branch", it.business_id, lat=-1.292, lng=36.8219)["id"]
            it.b = shop(client, OWNER, "CV Branch B", it.business_id, lat=-1.302, lng=36.8219)["id"]
            member(client, OWNER, it.business_id, MANAGER, "manager")
            member(client, OWNER, it.business_id, MANAGER_B, "manager", shop_id=it.b)
        yield it
    finally:
        for limit, value in previous:
            limit.max_inflight = value
        drop_database(it)


@pytest.fixture
def weespas():
    """A fresh stand-in for Weespas's internal door behind the ONE function that performs the HTTP call."""
    previous, fake = weespas_client._internal_post, FakeWeespas()
    weespas_client._internal_post = fake.post
    try:
        yield fake
    finally:
        weespas_client._internal_post = previous


def _fan(fake: FakeWeespas, n: int = 0) -> str:
    who = f"cv-fan-{uuid.uuid4().hex[:8]}"
    fake.person(who, f"Fan {who[-4:]}", f"+2547{uuid.uuid4().int % 10**8:08d}")
    return who


def _subs(it, who=None, shop_id=None) -> list:
    return rows(it, "SELECT id, phone_notice_version, phone_notified_at IS NOT NULL FROM shop_subscriptions "
                    "WHERE shop_id = :s AND (:u IS NULL OR user_uuid = :u)", s=shop_id or it.a, u=who)


def _retryable(response) -> bool:
    """A 503 that tells the client to come back (``Retry-After``): the service's own answer when a request could not
    get a database lock in time (core/database.py ``lock_timeout`` → main.py ``database_unavailable``) or was shed by
    admission control. It did nothing; it is not a server fault."""
    return getattr(response, "status_code", None) == 503 and "retry-after" in response.headers


def _send(request, tries: int = 8):
    """Send as a client that honours ``Retry-After`` (with a short wait, for the suite's speed): a retryable 503 is
    sent again; anything else — a 500 included — is the answer."""
    response = request()
    for attempt in range(tries):
        if not _retryable(response):
            break
        time.sleep(0.05 * (attempt + 1))
        response = request()
    return response


def _bad(results):
    """Thread exceptions and server errors. A retryable 503 that survived every retry is listed too: the request
    never got through."""
    return [(getattr(r, "status_code", None), getattr(r, "text", repr(r))[:200]) for r in results
            if not hasattr(r, "status_code") or r.status_code >= 500]


def test_cv_c1_twenty_simultaneous_bodyless_follow_requests_never_fail_and_leave_one_state(ops):
    failures = []
    with serving(ops, pool_size=12) as clients:
        thread_clients = [clients() for _ in range(20)]
        for round_no in range(ROUNDS):
            who = f"cv-fan-{uuid.uuid4().hex[:8]}"
            results = together(20, lambda i: _send(lambda: thread_clients[i].post(f"{API}/shops/{ops.a}/follow",
                                                                                  headers=auth(who))))
            n = scalar(ops, "SELECT count(*) FROM shop_subscriptions WHERE user_uuid = :u AND shop_id = :s",
                       u=who, s=ops.a)
            bad = _bad(results)
            if bad or n > 1:
                failures.append({"round": round_no, "rows": n, "bad": bad[:3]})
    assert not failures, failures[:5]


def test_cv_c2_twenty_simultaneous_follows_with_the_notice_make_one_subscription_one_grant_one_notification(ops, weespas):
    failures = []
    with serving(ops, pool_size=12) as clients:
        thread_clients = [clients() for _ in range(20)]
        for round_no in range(ROUNDS):
            who = _fan(weespas)
            results = together(20, lambda i: _send(lambda: thread_clients[i].post(
                f"{API}/shops/{ops.a}/follow", json=FOLLOW, headers=auth(who))))
            codes = sorted(getattr(r, "status_code", repr(r)) for r in results)
            subs = _subs(ops, who)
            grant = weespas.grant(who, ops.a)
            ok_ = (codes == [200] * 20 and len(subs) == 1 and subs[0][1] == cv.NOTICE_VERSION and subs[0][2] is True
                   and grant == {"state": ACTIVE, "ref": subs[0][0], "version": cv.NOTICE_VERSION}
                   and len(weespas.notified(who)) == 1
                   and all(r.json()["following"] is True for r in results))
            if not ok_:
                failures.append({"round": round_no, "codes": codes, "subs": subs, "grant": grant,
                                 "notified": len(weespas.notified(who))})
    assert not failures, failures[:5]


def test_cv_c3_twenty_simultaneous_follows_and_unfollows_end_in_one_consistent_state(ops, weespas):
    failures, ended_following = [], 0
    with serving(ops, pool_size=12) as clients:
        thread_clients = [clients() for _ in range(20)]
        reader = clients()
        for round_no in range(ROUNDS):
            who = _fan(weespas)
            before = scalar(ops, "SELECT count(*) FROM shop_subscriptions WHERE shop_id = :s", s=ops.a)

            def work(i):
                url, me = f"{API}/shops/{ops.a}/follow", auth(who)
                if i % 2:
                    return _send(lambda: thread_clients[i].post(url, json=FOLLOW, headers=me))
                if i % 4:
                    return _send(lambda: thread_clients[i].delete(url, headers=me))
                return _send(lambda: thread_clients[i].post(url, json={"follow": False}, headers=me))

            results = together(20, work)
            bad = _bad(results) + [(r.status_code, r.text[:120]) for r in results
                                   if hasattr(r, "status_code") and r.status_code != 200]
            subs = _subs(ops, who)
            total = scalar(ops, "SELECT count(*) FROM shop_subscriptions WHERE shop_id = :s", s=ops.a)
            profile = reader.get(f"{API}/shops/{ops.a}/profile", headers=auth(who)).json()
            mine = reader.get(f"{API}/me/phone-visibility", headers=auth(who)).json()   # (retries a pending grant)
            subs = _subs(ops, who)
            served = [i["name"] for i in reader.get(f"{API}/shops/{ops.a}/subscribers?limit=50",
                                                    headers=auth(OWNER)).json()["items"]]
            name = weespas.users[who]["name"]
            grant = weespas.grant(who, ops.a) or {}
            consistent = (
                not bad and len(subs) <= 1 and total == before + len(subs)
                and profile["following"] == bool(subs) and profile["follower_count"] == total
                and len(mine["visible"]) == len(subs) and mine["pending"] == [] and mine["undecided"] == []
                and (name in served) == bool(subs)
                # the grant Weespas serves is the surviving subscription's — or serves nothing
                and (not subs or (grant.get("state") == ACTIVE and grant.get("ref") == subs[0][0])))
            ended_following += len(subs)
            if not consistent:
                failures.append({"round": round_no, "bad": bad[:3], "subs": subs, "total": total, "before": before,
                                 "profile": profile, "served": name in served, "grant": grant})
            reader.delete(f"{API}/shops/{ops.a}/follow", headers=auth(who))
    assert not failures, failures[:5]
    # (both outcomes are legal; over the rounds the storm should not always end the same way — informational)
    print(f"cv-c3: {ended_following}/{ROUNDS} rounds ended following")


def test_cv_c4_twenty_users_following_one_shop_at_once_are_twenty_rows_and_a_counter_of_twenty(ops, weespas):
    with serving(ops, pool_size=12) as clients:
        thread_clients = [clients() for _ in range(20)]
        for _round in range(max(1, ROUNDS // 2)):
            before = scalar(ops, "SELECT count(*) FROM shop_subscriptions WHERE shop_id = :s", s=ops.b)
            fans = [_fan(weespas) for _ in range(20)]
            results = together(20, lambda i: _send(lambda: thread_clients[i].post(
                f"{API}/shops/{ops.b}/follow", json=FOLLOW, headers=auth(fans[i]))))
            assert not _bad(results) and all(r.status_code == 200 for r in results), _bad(results)[:3]
            after = scalar(ops, "SELECT count(*) FROM shop_subscriptions WHERE shop_id = :s", s=ops.b)
            assert after == before + 20
            assert scalar(ops, "SELECT followers FROM shop_follower_counts WHERE shop_id = :s", s=ops.b) == after
            assert max(r.json()["follower_count"] for r in results) == after
            results = together(20, lambda i: _send(lambda: thread_clients[i].delete(
                f"{API}/shops/{ops.b}/follow", headers=auth(fans[i]))))
            assert not _bad(results)
            assert scalar(ops, "SELECT count(*) FROM shop_subscriptions WHERE shop_id = :s", s=ops.b) == before


def test_cv_c5_an_unfollow_racing_the_shops_reads_ends_the_disclosure_and_every_disclosure_is_attributed(ops, weespas):
    failures = []
    with serving(ops, pool_size=12) as clients:
        thread_clients = [clients() for _ in range(11)]
        after_client = clients()
        for round_no in range(ROUNDS):
            who = _fan(weespas)
            phone = weespas.users[who]["phone"]
            assert thread_clients[0].post(f"{API}/shops/{ops.a}/follow", json=FOLLOW,
                                          headers=auth(who)).json()["phone_visibility"] == cv.VISIBLE
            attributed_before = scalar(
                ops, "SELECT count(*) FROM permission_decisions WHERE permission = 'customers.phone.read' "
                     "AND detail LIKE :u", u=f"%{who}%")

            def work(i):
                if i == 0:
                    return _send(lambda: thread_clients[0].delete(f"{API}/shops/{ops.a}/follow", headers=auth(who)))
                return _send(lambda: thread_clients[i].get(f"{API}/shops/{ops.a}/subscribers?limit=50",
                                                           headers=auth(OWNER if i % 2 else MANAGER)))

            results = together(11, work)
            served = sum(1 for r in results[1:] if hasattr(r, "text") and phone in r.text)
            later = [after_client.get(f"{API}/shops/{ops.a}/subscribers?limit=50", headers=auth(OWNER))
                     for _ in range(3)]
            attributed = scalar(
                ops, "SELECT count(*) FROM permission_decisions WHERE permission = 'customers.phone.read' "
                     "AND detail LIKE :u", u=f"%{who}%") - attributed_before
            if (_bad(results) or any(r.status_code != 200 for r in results) or any(phone in r.text for r in later)
                    or attributed != served):
                failures.append({"round": round_no, "bad": _bad(results)[:3], "served": served,
                                 "attributed": attributed, "later": [phone in r.text for r in later]})
    assert not failures, failures[:5]


def test_cv_c6_a_follow_or_unfollow_that_cannot_get_its_lock_answers_503_retry_after_and_the_retry_succeeds(ops, weespas):
    """The runtime connections wait for a row lock for a bounded time only (``lock_timeout``; H16-20). A follow / an
    unfollow whose subscription row is locked by somebody else is answered 503 with ``Retry-After`` — never 500, and
    nothing is half-done: the shop still reads exactly what it read before, and the retry ends in one state."""
    from .test_schema_postgis import _admin

    who = _fan(weespas)
    phone = weespas.users[who]["phone"]
    role = ops.role("commerce_app")
    url = f"{API}/shops/{ops.a}/follow"
    _admin(f"ALTER ROLE {role} SET lock_timeout = '400ms'")        # this disposable cluster's runtime role only
    try:
        with serving(ops) as clients:                              # (a new pool: its connections carry the bound)
            client = clients()
            assert client.post(url, json=FOLLOW, headers=auth(who)).json()["phone_visibility"] == cv.VISIBLE
            holder = ops.engine("owner").connect()
            held = holder.begin()
            try:
                assert holder.execute(text("SELECT id FROM shop_subscriptions WHERE user_uuid = :u AND shop_id = :s "
                                           "FOR UPDATE"), {"u": who, "s": ops.a}).scalar() is not None
                started = time.monotonic()
                blocked = [client.delete(url, headers=auth(who)),
                           client.post(url, json={"follow": False}, headers=auth(who)),
                           client.post(url, json=FOLLOW, headers=auth(who))]
                assert time.monotonic() - started < 10, "a request waited for the lock without a bound"
                for r in blocked:
                    assert r.status_code == 503 and int(r.headers["retry-after"]) >= 1, (r.status_code, r.text[:200])
                    assert phone not in r.text
                # nothing was half-done: the subscription stands, and the shop reads what it read before
                assert [x[0] for x in _subs(ops, who)] and _subs(ops, who)[0][2] is True
                page = client.get(f"{API}/shops/{ops.a}/subscribers?limit=50", headers=auth(OWNER)).json()
                assert phone in [i["phone"] for i in page["items"]]
            finally:
                held.rollback()
                holder.close()
            # the lock is free: the retry goes through, and the state is one
            gone = _send(lambda: client.delete(url, headers=auth(who)))
            assert gone.status_code == 200 and gone.json()["following"] is False
            assert _subs(ops, who) == []
            page = client.get(f"{API}/shops/{ops.a}/subscribers?limit=50", headers=auth(OWNER)).json()
            assert phone not in [i["phone"] for i in page["items"]]
            again = _send(lambda: client.post(url, json=FOLLOW, headers=auth(who)))
            assert again.status_code == 200 and again.json()["phone_visibility"] == cv.VISIBLE
            assert len(_subs(ops, who)) == 1
    finally:
        _admin(f"ALTER ROLE {role} RESET lock_timeout")


# ----------------------------- the database -----------------------------

def _as(it, principal):
    """A connection on the restricted runtime role with ``principal`` bound the way the application binds it."""
    eng = create_engine(it.url(it.role("commerce_app")))
    conn = eng.connect()
    tx = conn.begin()
    establish(it, conn, principal)
    return eng, conn, tx


def test_cv_d1_row_security_of_a_subscription(ops, weespas):
    who = _fan(weespas)
    with serving(ops) as clients:
        assert clients().post(f"{API}/shops/{ops.a}/follow", json=FOLLOW, headers=auth(who)).status_code == 200
    sub_id = _subs(ops, who)[0][0]
    count = "SELECT count(*) FROM shop_subscriptions WHERE id = :i"
    seen = {}
    for principal in (who, OWNER, MANAGER, MANAGER_B, "cv-somebody-else", None):
        eng, conn, tx = _as(ops, principal)
        try:
            seen[principal] = conn.execute(text(count), {"i": sub_id}).scalar()
        finally:
            tx.rollback(); conn.close(); eng.dispose()
    assert seen == {who: 1, OWNER: 1, MANAGER: 1,          # the follower; the shop's operators
                    MANAGER_B: 0,                          # a member of ANOTHER shop of the same business
                    "cv-somebody-else": 0, None: 0}
    # only the follower changes or removes it: the shop's people cannot write a notice onto it, clear one, or
    # delete it; nobody inserts a subscription for another person
    for principal in (OWNER, MANAGER, MANAGER_B, "cv-somebody-else"):
        eng, conn, tx = _as(ops, principal)
        try:
            assert conn.execute(text("UPDATE shop_subscriptions SET phone_notified_at = now(), "
                                     "phone_notice_version = 'forged', phone_notice_accepted_at = now() "
                                     "WHERE id = :i"), {"i": sub_id}).rowcount == 0
            assert conn.execute(text("DELETE FROM shop_subscriptions WHERE id = :i"), {"i": sub_id}).rowcount == 0
            with pytest.raises(DBAPIError):
                with conn.begin_nested():
                    conn.execute(text("INSERT INTO shop_subscriptions (id, user_uuid, shop_id, phone_notice_version, "
                                      "phone_notice_accepted_at, phone_notified_at) VALUES (:i, :u, :s, 'forged', "
                                      "now(), now())"), {"i": "forged-" + uuid.uuid4().hex, "u": who, "s": ops.b})
        finally:
            tx.rollback(); conn.close(); eng.dispose()
    assert _subs(ops, who) == [(sub_id, cv.NOTICE_VERSION, True)] and _subs(ops, who, ops.b) == []


def test_cv_d2_the_notice_is_recorded_whole_and_a_confirmation_needs_a_notice(ops, weespas):
    who = _fan(weespas)
    eng, conn, tx = _as(ops, who)
    try:
        for values in ("'v1', NULL, NULL",            # a version without its time
                       "NULL, now(), NULL",           # a time without its version
                       "NULL, NULL, now()"):          # a confirmation without a notice
            with pytest.raises(DBAPIError):
                with conn.begin_nested():
                    conn.execute(text("INSERT INTO shop_subscriptions (id, user_uuid, shop_id, phone_notice_version, "  # nosec B608
                                      f"phone_notice_accepted_at, phone_notified_at) VALUES (:i, :u, :s, {values})"),
                                 {"i": "ck-" + uuid.uuid4().hex, "u": who, "s": ops.a})
    finally:
        tx.rollback(); conn.close(); eng.dispose()


def test_cv_d3_the_upgrade_of_a_database_that_predates_the_rule_keeps_every_follow_and_exposes_none(weespas):
    it = build_database("cvu")
    try:
        owner = it.engine("owner")
        with serving(it) as clients:
            client = clients()
            business_id = business(client, OWNER, "CV Upgrade Traders")["business_id"]
            shop_id = shop(client, OWNER, "CV Upgrade Branch", business_id, lat=-1.292, lng=36.8219)["id"]
        fans = [_fan(weespas) for _ in range(3)]
        with owner.begin() as c:                              # back to the schema before the rule …
            # (2026-12-23: the consent guard of core/rls_contact_visibility.py did not exist before the rule either)
            c.execute(text("DROP TRIGGER IF EXISTS trg_shop_subscriptions_consent_guard ON shop_subscriptions"))
            for policy in ("pe_operator_read", "pe_user_update"):
                c.execute(text(f"DROP POLICY IF EXISTS {policy} ON shop_subscriptions"))
            for constraint in ("ck_shop_sub_notice_whole", "ck_shop_sub_notified_needs_notice"):
                c.execute(text(f"ALTER TABLE shop_subscriptions DROP CONSTRAINT IF EXISTS {constraint}"))
            for name, *_ in CONTACT_VISIBILITY_COLUMNS:
                c.execute(text(f"ALTER TABLE shop_subscriptions DROP COLUMN {name}"))
            for n, who in enumerate(fans):                    # … with the follows people made then
                c.execute(text("INSERT INTO shop_subscriptions (id, user_uuid, shop_id) VALUES (:i, :u, :s)"),
                          {"i": f"old-{n}", "u": who, "s": shop_id})
        for _ in range(2):                                    # the migration path, twice (idempotent)
            create_tables(bind=owner, model=it.model)
        columns = [r[0] for r in rows(it, "SELECT column_name FROM information_schema.columns "
                                          "WHERE table_name = 'shop_subscriptions'")]
        assert {n for n, *_ in CONTACT_VISIBILITY_COLUMNS} <= set(columns)
        assert {r[0] for r in rows(it, "SELECT conname FROM pg_constraint WHERE conrelid = "
                                       "'shop_subscriptions'::regclass AND contype = 'c'")} >= {
            "ck_shop_sub_notice_whole", "ck_shop_sub_notified_needs_notice"}
        assert rows(it, "SELECT tgenabled FROM pg_trigger WHERE tgname = 'trg_shop_subscriptions_consent_guard' "
                        "AND tgrelid = 'shop_subscriptions'::regclass") == [("O",)]      # the upgrade installs it
        # (pe_owner_all: the migration owner's own policy, which core/rls.py installs on every table)
        assert {r[0] for r in rows(it, "SELECT polname FROM pg_policy WHERE polrelid = "
                                       "'shop_subscriptions'::regclass")} == {
            "pe_read", "pe_user_insert", "pe_user_delete", "pe_operator_read", "pe_user_update", "pe_owner_all"}
        assert rows(it, "SELECT id, phone_notice_version, phone_notice_accepted_at, phone_notice_source, "
                        "phone_notified_at, phone_change_notified_at FROM shop_subscriptions ORDER BY id") == [
            (f"old-{n}", None, None, None, None, None) for n in range(3)]
        with serving(it) as clients:
            client = clients()
            page = client.get(f"{API}/shops/{shop_id}/subscribers", headers=auth(OWNER)).json()
            assert page["items"] == [] and page["subscriber_count"] == 3 and page["sharing_count"] == 0
            assert weespas.asked("/contacts") == []           # no number was even asked for
            mine = client.get(f"{API}/me/phone-visibility", headers=auth(fans[0])).json()
            assert [s["shop_id"] for s in mine["undecided"]] == [shop_id] and mine["visible"] == []
            assert [n["kind"] for n in weespas.notified(fans[0])] == ["rule_change"]
            # one accepts the prompt, one unfollows, one does nothing
            kept = client.post(f"{API}/shops/{shop_id}/follow", json={**FOLLOW, "source": "existing"},
                               headers=auth(fans[0])).json()
            assert kept["phone_visibility"] == cv.VISIBLE
            assert client.post(f"{API}/shops/{shop_id}/follow", json={"follow": False},
                               headers=auth(fans[1])).json()["following"] is False
            page = client.get(f"{API}/shops/{shop_id}/subscribers", headers=auth(OWNER)).json()
            assert [i["phone"] for i in page["items"]] == [weespas.users[fans[0]]["phone"]]
            assert page["subscriber_count"] == 2 and page["sharing_count"] == 1
    finally:
        drop_database(it)
