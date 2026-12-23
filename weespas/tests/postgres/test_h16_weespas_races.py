"""Hardening round 2026-12-22 (weespas-hunt): invariants of the Weespas backend under REAL concurrency.

Every test here drives the real application (FastAPI TestClient → routers → services) against a throwaway
PostgreSQL database and a real Redis, with 10–20 simultaneous actors released by one barrier, for several
rounds. Nothing is mocked: the point is what row locks, unique indexes and atomic Redis scripts actually do.

Each test states the invariant it proves in its docstring.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_authority_db, get_db
from PE.weespas.main import app
from PE.weespas.middleware.admission import AdmissionLimit
from PE.weespas.models.user import User
from PE.weespas.services import session_service
from PE.weespas.services.auth_service import create_access_token, verify_password
from tests.auth_helpers import PASSWORD, make_user

API = "/api/v1"
ACTORS = 20


@pytest.fixture
def api(pg, auth_redis):
    _, _, SM = pg

    def _override():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    app.dependency_overrides[get_authority_db] = _override
    # Admission control (middleware/admission.py) admits ADMISSION_MAX_INFLIGHT requests per worker (12 by
    # default) and sheds the rest with a fast 503. These tests need all 20 actors INSIDE the application at the
    # same instant, so this one process is configured as a larger worker for their duration (a deployment
    # setting, not a guard: nothing a shed request would have done is skipped by admitting it).
    admission = _admission_limit()
    saved = admission.max_inflight
    admission.max_inflight = 4 * ACTORS
    try:
        yield SM
    finally:
        admission.max_inflight = saved
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_authority_db, None)


def _admission_limit() -> AdmissionLimit:
    if app.middleware_stack is None:
        app.middleware_stack = app.build_middleware_stack()
    layer = app.middleware_stack
    while layer is not None and not isinstance(layer, AdmissionLimit):
        layer = getattr(layer, "app", None)
    assert layer is not None, "the application has no admission control layer"
    return layer


def _signed_in(SM, **kw) -> tuple[str, dict]:
    """A verified account with one device session; returns (user id, bearer headers)."""
    with SM() as db:
        user = make_user(db, **kw)
        sid = session_service.create_session(db, user.id, user_agent="h16").id
        token = create_access_token(user.id, "user", int(user.auth_epoch or 0), sid)
        return user.id, {"Authorization": f"Bearer {token}"}


def _together(n: int, fn):
    """Run fn(i) for i in range(n) on n threads released at the same instant; return the results in order."""
    barrier = threading.Barrier(n, timeout=120)

    def run(i):
        barrier.wait()
        return fn(i)

    with ThreadPoolExecutor(n) as pool:
        return [f.result() for f in [pool.submit(run, i) for i in range(n)]]


# ---- F-01: the current password, asked of a signed-in session, has a guess budget ----------------------------------

def test_change_password_guesses_are_limited_even_when_made_in_parallel(api):
    """INVARIANT: a bearer token alone gets at most `login_max_failures` guesses at the account's current
    password per window through POST /auth/change-password — counted atomically, so 20 simultaneous guesses do
    not all reach the password check — and the budget is the SAME one the phone-change step-up spends
    (one budget for "prove the current password to a signed-in session", whichever door is tried).

    Without it a stolen access token (its holder cannot change the phone: that needs the password) could try
    passwords without limit and turn a short-lived token into the account itself."""
    SM = api
    client = TestClient(app)
    limit = int(settings.login_max_failures)
    uid, headers = _signed_in(SM)

    def guess(i):
        return client.post(f"{API}/auth/change-password", headers=headers,
                           json={"old_password": f"wrong-guess-{i}", "new_password": "attacker-chosen-1"})

    answers = _together(ACTORS, guess)
    codes = sorted(r.status_code for r in answers)
    checked = [r for r in answers if r.status_code == 401]
    refused = [r for r in answers if r.status_code == 429]
    assert len(checked) + len(refused) == ACTORS, codes
    assert len(checked) <= limit, f"{len(checked)} parallel guesses reached the password check (limit {limit}): {codes}"
    assert refused and all(r.json()["detail"]["code"] == "rate_limited" and r.headers.get("retry-after")
                           for r in refused)

    # The budget is spent: more guesses — and the phone-change step-up, the other door to the same secret — are
    # refused without a password check; the session itself is untouched (429, never a 401 sign-out).
    for i in range(5):
        assert guess(100 + i).status_code == 429
    r = client.post(f"{API}/me/phone/start-change", headers=headers,
                    json={"new_phone": "+254700000001", "current_password": "wrong-again"})
    assert r.status_code == 429, r.text
    assert client.get(f"{API}/auth/me", headers=headers).status_code == 200
    with SM() as db:
        assert verify_password(PASSWORD, db.get(User, uid).hashed_password)   # nothing was changed


def test_a_correct_current_password_clears_the_guess_budget(api):
    """INVARIANT: the limit bounds GUESSES, not the owner — a successful change clears the count, so a user who
    mistyped a few times and then got it right starts afresh (same rule as password sign-in)."""
    SM = api
    client = TestClient(app)
    limit = int(settings.login_max_failures)
    uid, headers = _signed_in(SM)
    for i in range(limit - 1):
        r = client.post(f"{API}/auth/change-password", headers=headers,
                        json={"old_password": f"typo-{i}", "new_password": "new-password-1"})
        assert r.status_code == 401, r.text
    r = client.post(f"{API}/auth/change-password", headers=headers,
                    json={"old_password": PASSWORD, "new_password": "new-password-1"})
    assert r.status_code == 200, r.text
    fresh = {"Authorization": f"Bearer {r.json()['token']}"}
    # a full budget again
    for i in range(limit):
        r = client.post(f"{API}/auth/change-password", headers=fresh,
                        json={"old_password": f"typo-again-{i}", "new_password": "new-password-2"})
        assert r.status_code == 401, (i, r.text)
    assert client.post(f"{API}/auth/change-password", headers=fresh,
                       json={"old_password": "one-more", "new_password": "new-password-2"}).status_code == 429


# ---- F-03: a reveal slot is spent only on a listing that exists and is on the market --------------------------------

@pytest.fixture
def entitlement_redis(auth_redis, monkeypatch):
    """The entitlement service on the suite's disposable Redis (it otherwise uses the configured REDIS_URL)."""
    from PE.weespas.services import entitlement_service as ent
    monkeypatch.setattr(ent, "redis_client", auth_redis)
    monkeypatch.setattr(ent, "_redis", lambda: auth_redis)
    return ent


def test_a_reveal_of_a_listing_that_does_not_exist_spends_nothing(api, entitlement_redis):
    """INVARIANT: the window's quota (what the user paid for) is spent only on a listing whose exact location is
    then returned. 20 simultaneous reveals of ids that do not exist — a stale link, a deleted listing, a typo —
    are 404s that leave the quota whole; the listing that does exist is still revealable afterwards.

    The slot used to be consumed BEFORE the listing was looked up: three dead links emptied a paid T1 window."""
    from tests.building_identity_helpers import make_listing
    ent = entitlement_redis
    SM = api
    client = TestClient(app)
    uid, headers = _signed_in(SM)
    with SM() as db:
        real = make_listing(db).id
        off_market = make_listing(db, active=False).id
        no_address = make_listing(db, with_address=False).id
    ent.grant_window(uid, "T1", txn_id="h16-paid")           # 3 reveals
    quota = ent.entitlement_status(uid)["quota"]

    answers = _together(ACTORS, lambda i: client.post(f"{API}/reveal/no-such-listing-{i}", headers=headers))
    assert sorted({r.status_code for r in answers}) == [404], sorted(r.status_code for r in answers)
    assert client.post(f"{API}/reveal/{no_address}", headers=headers).status_code == 404
    # a listing taken off the market is not sold either (its exact location is no longer on offer)
    assert client.post(f"{API}/reveal/{off_market}", headers=headers).status_code == 404
    status = ent.entitlement_status(uid)
    assert status["used"] == 0 and status["remaining"] == quota, f"dead links were charged: {status}"

    r = client.post(f"{API}/reveal/{real}", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["newly_charged"] is True and r.json()["remaining"] == quota - 1


def test_a_listing_already_paid_for_stays_revealed_when_it_goes_off_the_market(api, entitlement_redis):
    """INVARIANT: what was paid for inside the window stays available for the window (re-reveal is free and
    idempotent — billing_architecture.md §2.1 step 2), even if the listing is deactivated meanwhile."""
    from tests.building_identity_helpers import make_listing
    ent = entitlement_redis
    SM = api
    client = TestClient(app)
    uid, headers = _signed_in(SM)
    with SM() as db:
        listing = make_listing(db).id
    ent.grant_window(uid, "T1", txn_id="h16-paid")
    assert client.post(f"{API}/reveal/{listing}", headers=headers).json()["newly_charged"] is True
    # taken off the market (a plain UPDATE: this fixture's schema has no document-principal keys registered, which
    # the ORM's listing-state hook would ask the database to verify)
    with SM.kw["bind"].begin() as conn:
        conn.execute(text("UPDATE properties SET is_active = false WHERE id = :i"), {"i": listing})
    again = client.post(f"{API}/reveal/{listing}", headers=headers)
    assert again.status_code == 200 and again.json()["newly_charged"] is False


def test_the_free_hook_is_not_burned_on_a_listing_that_does_not_exist(api, entitlement_redis):
    """INVARIANT: the one free look (24 h cooldown) is spent on a real listing, never on a dead link."""
    from tests.building_identity_helpers import make_listing
    ent = entitlement_redis
    SM = api
    client = TestClient(app)
    uid, headers = _signed_in(SM)
    with SM() as db:
        real = make_listing(db).id
    assert client.post(f"{API}/reveal/no-such-listing", headers=headers).status_code == 404
    assert ent.entitlement_status(uid) == {"active": False}
    r = client.post(f"{API}/reveal/{real}", headers=headers)
    assert r.status_code == 200 and r.json()["newly_charged"] is True      # the free hook, still available


# ---- F-05: a double tap is one row and never a 500 ------------------------------------------------------------------

def test_twenty_simultaneous_saves_of_one_listing_are_one_favourite_and_no_error(api):
    """INVARIANT: saving (or dismissing) a listing is idempotent under concurrency — one row, and every caller is
    told it is saved. The unique constraint always kept the rows right; the request that lost the race answered
    500 (an unhandled IntegrityError), and a /favorites/migrate batch that contained one such listing lost all
    the others with it."""
    from PE.weespas.models.analytics import Favorite, PropertyDismissal
    from tests.building_identity_helpers import make_listing
    SM = api
    client = TestClient(app, raise_server_exceptions=False)
    for n in range(5):
        uid, headers = _signed_in(SM)
        with SM() as db:
            listings = [make_listing(db).id for _ in range(5)]
        saves = _together(ACTORS, lambda i: client.post(f"{API}/favorites", headers=headers,
                                                        json={"property_id": listings[0]}))
        assert sorted({r.status_code for r in saves}) == [201], sorted(r.status_code for r in saves)
        hides = _together(ACTORS, lambda i: client.post(f"{API}/dismissals/{listings[1]}", headers=headers))
        assert sorted({r.status_code for r in hides}) == [201], sorted(r.status_code for r in hides)
        imports = _together(10, lambda i: client.post(f"{API}/favorites/migrate", headers=headers,
                                                      json={"property_ids": listings}))
        assert sorted({r.status_code for r in imports}) == [200], sorted(r.status_code for r in imports)
        with SM() as db:
            assert db.query(Favorite).filter(Favorite.user_id == uid).count() == 5
            assert db.query(PropertyDismissal).filter(PropertyDismissal.user_id == uid).count() == 1


# ---- F-06: a view is counted, however many arrive together -----------------------------------------------------------

def test_simultaneous_views_are_all_counted(api):
    """INVARIANT: view_count rises by exactly the number of views recorded. `view_count += 1` on a loaded row
    writes back "what I read, plus one": simultaneous views of one listing overwrote each other, and the count
    (an input of ranking and of the staff-eligibility threshold) silently fell behind."""
    from PE.weespas.models.property import Property
    from tests.building_identity_helpers import make_listing
    SM = api
    client = TestClient(app, raise_server_exceptions=False)
    with SM() as db:
        listing = make_listing(db).id
    rounds = 5
    for _ in range(rounds):
        answers = _together(ACTORS, lambda i: client.get(f"{API}/properties/{listing}"))
        assert sorted({r.status_code for r in answers}) == [200], [r.text[:200] for r in answers if r.status_code != 200][:1]
    with SM() as db:
        assert db.get(Property, listing).view_count == rounds * ACTORS


def test_the_offloaded_view_task_counts_every_view(api, monkeypatch):
    """The same invariant for the Celery path (analytics.record_property_view), run by 20 workers at once."""
    from PE.weespas.models.property import Property
    from PE.weespas.services import analytics_tasks
    from tests.building_identity_helpers import make_listing
    SM = api
    monkeypatch.setattr(analytics_tasks, "SessionLocal", SM)
    with SM() as db:
        listing = make_listing(db).id
    for _ in range(5):
        _together(ACTORS, lambda i: analytics_tasks.record_property_view.run(listing, None, None,
                                                                             "2026-12-22T10:00:00+00:00"))
    with SM() as db:
        assert db.get(Property, listing).view_count == 5 * ACTORS


# ---- F-07: one pending request, one decision --------------------------------------------------------------------------

@pytest.fixture
def badge_redis(auth_redis, monkeypatch):
    """The admin badge counters of routers/role_applications.py on the suite's disposable Redis."""
    from PE.weespas.routers import role_applications
    monkeypatch.setattr(role_applications, "redis_client", auth_redis)
    return auth_redis


def test_a_double_submitted_role_application_is_one_pending_application(api, badge_redis):
    """INVARIANT: an applicant has at most one PENDING application per role. The check and the insert were two
    statements with nothing between them (the index on (applicant, status) is not unique): a double tap filed
    two — the administrator then approved one and the other stayed pending for ever."""
    from PE.weespas.models.role_application import RoleApplication
    SM = api
    client = TestClient(app, raise_server_exceptions=False)
    for n in range(6):
        uid, headers = _signed_in(SM)
        answers = _together(ACTORS, lambda i: client.post(
            f"{API}/me/role-applications", headers=headers,
            json={"role_requested": "agent", "message": "I would like to list my own houses."}))
        codes = sorted(r.status_code for r in answers)
        with SM() as db:
            pending = db.query(RoleApplication).filter(RoleApplication.applicant_id == uid,
                                                       RoleApplication.status == "pending").count()
        assert pending == 1, f"round {n}: {pending} pending applications from one double submit ({codes})"
        assert codes.count(201) == 1 and codes.count(400) == ACTORS - 1, codes


def test_two_administrators_deciding_at_once_leave_one_consistent_decision(api, badge_redis):
    """INVARIANT: an application is decided once; what was decided is what happened. Approve and reject at the same
    instant used to both read `pending`: the role was granted (first commit) and the application then recorded as
    REJECTED (second commit) — a rejected applicant holding the role."""
    from PE.weespas.models.role_application import RoleApplication
    from PE.weespas.models.user import User as U, UserRole
    SM = api
    client = TestClient(app, raise_server_exceptions=False)
    _, admin = _signed_in(SM, role=UserRole.ADMIN, roles=["admin"])
    inconsistent = []
    for n in range(8):
        uid, _ = _signed_in(SM)
        with SM() as db:
            row = RoleApplication(applicant_id=uid, role_requested="agent", status="pending",
                                  message="I would like to list my own houses.")
            db.add(row)
            db.commit()
            app_id = row.id

        def decide(i):
            verdict = "approved" if i % 2 == 0 else "rejected"
            return verdict, client.patch(f"{API}/admin/role-applications/{app_id}", headers=admin,
                                         json={"status": verdict})

        answers = _together(10, decide)
        winners = [verdict for verdict, r in answers if r.status_code == 200]
        others = sorted({r.status_code for _, r in answers if r.status_code != 200})
        with SM() as db:
            status = db.get(RoleApplication, app_id).status
            is_agent = db.get(U, uid).has_role(UserRole.AGENT)
        if len(winners) != 1 or status != winners[0] or is_agent != (status == "approved") or others != [400]:
            inconsistent.append((n, winners, status, is_agent, others))
    assert not inconsistent, f"(round, decisions answered 200, recorded status, holds the role, other answers): {inconsistent}"


def test_a_double_submitted_deletion_request_is_one_request_and_is_decided_once(api):
    """INVARIANT: one pending deletion request per account, and a request is decided once."""
    from PE.weespas.models.deletion_request import DeletionRequest
    from PE.weespas.models.user import UserRole
    SM = api
    client = TestClient(app, raise_server_exceptions=False)
    _, admin = _signed_in(SM, role=UserRole.ADMIN, roles=["admin"])
    for n in range(5):
        uid, headers = _signed_in(SM)
        answers = _together(ACTORS, lambda i: client.post(
            f"{API}/me/deletion-request", headers=headers, json={"reason": "I no longer use this account."}))
        assert sorted({r.status_code for r in answers}) == [201], sorted(r.status_code for r in answers)
        with SM() as db:
            rows = db.query(DeletionRequest).filter(DeletionRequest.target_user_id == uid).all()
            assert len(rows) == 1, f"round {n}: {len(rows)} deletion requests from one double submit"
            req_id = rows[0].id
        assert len({r.json()["id"] for r in answers}) == 1
        reviews = _together(10, lambda i: client.patch(f"{API}/admin/deletion-requests/{req_id}", headers=admin,
                                                       json={"status": "rejected", "review_note": f"reviewer {i}"}))
        codes = sorted(r.status_code for r in reviews)
        assert codes.count(200) == 1 and codes.count(400) == 9, codes
