"""Hardening round 2026-12-22 (weespas-followup, item 3): the billing reconciliation sweep.

INVARIANTS (services/billing_tasks.py)
  1. One slow or failing intent does not hold the others: a question to Daraja made by the sweep is bounded by
     BILLING_RECONCILE_INTENT_TIMEOUT_S (not the interactive 30 s); the sweep ends itself within its budget, says how
     many intents it did not reach, and the NEXT sweep starts with those (least recently asked first) — every intent
     is asked once before any is asked twice.
  2. A failing intent is passed, the sweep continues.
  3. Celery's soft time limit is not swallowed: it is logged and re-raised.
  4. An intent older than one hour is still asked about, on an escalating schedule, up to the provider's query horizon.
  5. Past the horizon — or with no provider id an hour after the push — it becomes `manual_review`, which staff can
     see, re-check and close. Nothing is ever credited without the provider's confirmation; a confirmed late callback
     still settles a payment under review, exactly once.

Daraja is the recorded-answer double (no payment provider is contacted); the database is real (SQLite); the window
is the entitlement service's in-memory Redis port.
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.config import settings
from PE.weespas.core.database import Base, get_db
from PE.weespas.main import app
from PE.weespas.models.billing import INTENT_FAILED, INTENT_PAID, INTENT_PENDING, PaymentIntent, PaymentLedger
from PE.weespas.models.user import User, UserRole
from PE.weespas.services import billing_service as bs
from PE.weespas.services import billing_tasks as bt
from PE.weespas.services import entitlement_service as ent
from PE.weespas.services import mpesa_client
from PE.weespas.services.auth_service import get_current_user

from tests.test_entitlement_service import FakeRedis

MANUAL_REVIEW = "manual_review"
REAL_STK_QUERY = mpesa_client.stk_query
HOUR = 3600


@pytest.fixture
def world(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(bt, "SessionLocal", Session)
    for name in ("mpesa_consumer_key", "mpesa_consumer_secret", "mpesa_shortcode", "mpesa_passkey"):
        monkeypatch.setattr(settings, name, "x", raising=False)
    fake = FakeRedis()
    monkeypatch.setattr(ent, "redis_client", fake)
    monkeypatch.setattr(ent, "_redis", lambda: fake)
    monkeypatch.setattr(bs, "safe_delay", lambda *a, **k: None)
    db = Session()
    user = User(name="t", email=f"{uuid.uuid4()}@e.example", phone="0712345678", hashed_password="x",
                role=UserRole.USER)
    db.add(user)
    db.commit()
    daraja = {"codes": {}, "default": 1032, "queries": [], "errors": set(), "delay": 0.0}

    def stk_query(*, checkout_request_id):
        daraja["queries"].append(checkout_request_id)
        if daraja["delay"]:
            time.sleep(daraja["delay"])
        if checkout_request_id in daraja["errors"]:
            raise mpesa_client.MpesaError("no answer")
        return {"ResultCode": daraja["codes"].get(checkout_request_id, daraja["default"])}
    monkeypatch.setattr(mpesa_client, "stk_query", stk_query)
    yield {"db": db, "user": user, "daraja": daraja, "Session": Session, "fake": fake}
    db.close()
    engine.dispose()


def intent(world, crid, *, age_s, checked_ago_s=None, status=INTENT_PENDING):
    """A pending intent created `age_s` ago and last asked about `checked_ago_s` ago (default: never since)."""
    now = datetime.now(timezone.utc)
    created = now - timedelta(seconds=age_s)
    row = PaymentIntent(user_id=world["user"].id, phone="0712345678", tier="T1", amount_kes=20, status=status,
                        checkout_request_id=crid, created_at=created,
                        updated_at=created if checked_ago_s is None else now - timedelta(seconds=checked_ago_s))
    world["db"].add(row)
    world["db"].commit()
    return row.id


def status_of(world, intent_id) -> str:
    world["db"].expire_all()
    return world["db"].query(PaymentIntent).filter_by(id=intent_id).one().status


# ---- 1. bounded per-intent time, no head-of-line blocking --------------------------------------------------------------

def test_the_sweeps_question_to_daraja_is_bounded_well_under_the_interactive_timeout(world, monkeypatch):
    seen: list = []

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"ResultCode": "1032", "access_token": "t"}

    monkeypatch.setattr(mpesa_client, "stk_query", REAL_STK_QUERY)    # the real client, on a recording transport
    monkeypatch.setattr(mpesa_client.requests, "post", lambda url, **kw: (seen.append(("query", kw["timeout"])), Resp())[1])
    monkeypatch.setattr(mpesa_client.requests, "get", lambda url, **kw: (seen.append(("token", kw["timeout"])), Resp())[1])
    monkeypatch.setattr(settings, "mpesa_timeout_s", 30.0)
    intent(world, "CR-slow", age_s=300)
    assert bt.reconcile_pending_intents() == 0
    assert seen and all(t <= 10.0 for _, t in seen), f"the sweep asked Daraja with timeouts {seen}"
    # an interactive question (outside the sweep) keeps the configured timeout
    seen.clear()
    mpesa_client.stk_query(checkout_request_id="CR-slow")
    assert [t for _, t in seen] == [30.0, 30.0]


def test_a_sweep_that_runs_out_of_budget_says_so_and_the_next_one_continues_where_it_stopped(world, monkeypatch, caplog):
    ids = [intent(world, f"CR-{n:02d}", age_s=1800 - n) for n in range(12)]          # CR-00 is the oldest
    world["daraja"]["delay"] = 0.05
    monkeypatch.setattr(settings, "billing_reconcile_budget_s", 0.22, raising=False)
    asked_per_sweep = []
    with caplog.at_level(logging.WARNING):
        for _ in range(8):
            before = len(world["daraja"]["queries"])
            bt.reconcile_pending_intents()
            asked_per_sweep.append(world["daraja"]["queries"][before:])
            if len(set(world["daraja"]["queries"])) == 12:
                break
    queries = world["daraja"]["queries"]
    assert len(set(queries)) == 12, f"only {sorted(set(queries))} were ever asked about: the head of the line held the rest"
    first_round = queries[:12]
    assert len(set(first_round)) == 12, f"an intent was asked twice before another was asked once: {queries}"
    assert all(len(s) < 12 for s in asked_per_sweep[:2]), "the sweep did not end itself within its budget"
    assert any("budget_exhausted" in r.getMessage() and "not_reached=" in r.getMessage() for r in caplog.records)
    assert bt.last_sweep["checked"] >= 1 and len(ids) == 12


def test_a_failing_intent_is_passed_and_goes_to_the_back_of_the_order(world, monkeypatch):
    bad = intent(world, "CR-bad", age_s=900)
    good = intent(world, "CR-good", age_s=600)
    world["daraja"]["codes"]["CR-good"] = 0
    real = bs.reconcile_intent

    def reconcile(db, row):
        if row.checkout_request_id == "CR-bad":
            raise RuntimeError("boom")
        return real(db, row)
    monkeypatch.setattr(bs, "reconcile_intent", reconcile)
    assert bt.reconcile_pending_intents() == 1
    assert status_of(world, good) == INTENT_PAID and status_of(world, bad) == INTENT_PENDING
    assert bt.last_sweep["errors"] == 1
    # next time the failing one is not at the head again
    third = intent(world, "CR-third", age_s=700)
    order: list = []
    monkeypatch.setattr(bs, "reconcile_intent", lambda db, row: order.append(row.checkout_request_id) or "still_pending")
    bt.reconcile_pending_intents()
    assert order == ["CR-third", "CR-bad"] and third


# ---- 3. the soft time limit is surfaced -----------------------------------------------------------------------------------

def test_the_soft_time_limit_is_not_swallowed(world, monkeypatch, caplog):
    intent(world, "CR-a", age_s=600)
    intent(world, "CR-b", age_s=500)
    asked: list = []

    def reconcile(db, row):
        asked.append(row.checkout_request_id)
        raise SoftTimeLimitExceeded()
    monkeypatch.setattr(bs, "reconcile_intent", reconcile)
    with caplog.at_level(logging.ERROR), pytest.raises(SoftTimeLimitExceeded):
        bt.reconcile_pending_intents()
    assert asked == ["CR-a"], "the sweep carried on after the worker's soft time limit"
    assert any("soft_time_limit" in r.getMessage() for r in caplog.records)


# ---- 4. older than one hour: the escalating schedule ------------------------------------------------------------------------

def test_a_payment_confirmed_three_hours_later_is_still_credited(world):
    late = intent(world, "CR-late", age_s=3 * HOUR)
    world["daraja"]["codes"]["CR-late"] = 0
    assert bt.reconcile_pending_intents() == 1
    assert status_of(world, late) == INTENT_PAID
    assert world["db"].query(PaymentLedger).filter_by(intent_id=late).count() == 1
    assert ent.entitlement_status(world["user"].id)["tier"] == "T1"


@pytest.mark.parametrize("age_s, interval_s", [(2 * HOUR, 900), (10 * HOUR, HOUR), (30 * HOUR, 6 * HOUR)],
                         ids=["1h-6h:15min", "6h-24h:hourly", "1d-horizon:6-hourly"])
def test_the_schedule_escalates_with_age(world, age_s, interval_s):
    not_yet = intent(world, "CR-recent", age_s=age_s, checked_ago_s=interval_s - 120)
    due = intent(world, "CR-due", age_s=age_s, checked_ago_s=interval_s + 5)
    bt.reconcile_pending_intents()
    assert world["daraja"]["queries"] == ["CR-due"]
    bt.reconcile_pending_intents()                               # two minutes later in real life: neither is due
    assert world["daraja"]["queries"] == ["CR-due"]
    assert status_of(world, not_yet) == status_of(world, due) == INTENT_PENDING


def test_in_its_first_hour_an_intent_is_asked_about_every_sweep_and_not_before_ninety_seconds(world):
    intent(world, "CR-young", age_s=30)
    intent(world, "CR-fresh", age_s=600)
    bt.reconcile_pending_intents()
    bt.reconcile_pending_intents()
    assert world["daraja"]["queries"] == ["CR-fresh", "CR-fresh"]


# ---- 5. the end of the schedule: manual review, visible to staff ----------------------------------------------------------------

def test_past_the_horizon_an_unconfirmed_payment_goes_to_manual_review_never_credited(world):
    horizon = int(settings.billing_reconcile_horizon_s)
    assert horizon == 72 * HOUR
    old = intent(world, "CR-old", age_s=horizon + 60)
    just_inside = intent(world, "CR-inside", age_s=horizon - 600, checked_ago_s=7 * HOUR)
    unanswered = intent(world, "CR-unanswered", age_s=horizon + 60)
    world["daraja"]["errors"].add("CR-unanswered")
    assert bt.reconcile_pending_intents() == 0
    assert sorted(world["daraja"]["queries"]) == ["CR-inside", "CR-old", "CR-unanswered"]      # one last question
    assert status_of(world, old) == MANUAL_REVIEW
    assert status_of(world, just_inside) == INTENT_PENDING
    assert status_of(world, unanswered) == INTENT_PENDING, "given up on without the provider's answer"
    assert world["db"].query(PaymentLedger).count() == 0 and ent.entitlement_status(world["user"].id) == {"active": False}
    # under review it is no longer swept
    world["daraja"]["queries"].clear()
    world["daraja"]["errors"].clear()
    world["daraja"]["codes"]["CR-unanswered"] = 0               # …and the one Daraja now answers IS credited
    assert bt.reconcile_pending_intents() == 1
    assert "CR-old" not in world["daraja"]["queries"] and status_of(world, unanswered) == INTENT_PAID


def test_an_intent_whose_ids_and_callback_were_both_lost_reaches_a_person(world):
    young_orphan = intent(world, None, age_s=1800)
    orphan = intent(world, None, age_s=HOUR + 120)
    assert bt.reconcile_pending_intents() == 0
    assert world["daraja"]["queries"] == []                      # nothing to ask with
    assert status_of(world, orphan) == MANUAL_REVIEW and status_of(world, young_orphan) == INTENT_PENDING
    assert bt.last_sweep["manual_review"] == 1


def test_a_confirmed_late_callback_still_settles_a_payment_under_review_exactly_once(world):
    old = intent(world, "CR-review", age_s=int(settings.billing_reconcile_horizon_s) + 60)
    bt.reconcile_pending_intents()
    assert status_of(world, old) == MANUAL_REVIEW
    callback = {"checkout_request_id": "CR-review", "merchant_request_id": "MR-1", "result_code": 0,
                "mpesa_receipt": "QGH7XYZ999", "amount": 20, "phone": 254712345678}
    world["daraja"]["codes"]["CR-review"] = 1032                # Daraja does not confirm: nothing is credited
    assert bs.settle_from_callback(world["db"], callback) == "unconfirmed"
    assert status_of(world, old) == MANUAL_REVIEW and world["db"].query(PaymentLedger).count() == 0
    world["daraja"]["codes"]["CR-review"] = 0
    assert bs.settle_from_callback(world["db"], callback) == "granted"
    assert bs.settle_from_callback(world["db"], callback) == "duplicate"
    assert status_of(world, old) == INTENT_PAID and world["db"].query(PaymentLedger).count() == 1


@pytest.fixture
def staff_api(world):
    db = world["db"]
    staff = User(name="s", email=f"{uuid.uuid4()}@e.example", phone="0700000001", hashed_password="x", role=UserRole.STAFF)
    db.add(staff)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    actor = {"user": staff}
    app.dependency_overrides[get_current_user] = lambda: actor["user"]
    try:
        yield TestClient(app), actor
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def test_staff_see_re_check_and_close_payments_under_review(world, staff_api):
    client, actor = staff_api
    horizon = int(settings.billing_reconcile_horizon_s)
    paid_late = intent(world, "CR-paid-late", age_s=horizon + 300)
    never_paid = intent(world, "CR-never", age_s=horizon + 200)
    orphan = intent(world, None, age_s=2 * HOUR)
    pending = intent(world, "CR-pending", age_s=600)
    bt.reconcile_pending_intents()

    listing = client.get("/api/v1/staff/billing/manual-review").json()
    assert listing["total"] == 3 and [i["id"] for i in listing["items"]] == [paid_late, never_paid, orphan]
    first = listing["items"][0]
    assert first["phone_hint"] == "…5678" and "phone" not in first and first["provider_result_code"] == 1032
    assert first["can_recheck"] is True and listing["items"][2]["can_recheck"] is False

    # re-check: credited only when the provider confirms
    r = client.post(f"/api/v1/staff/billing/manual-review/{never_paid}/recheck")
    assert r.status_code == 200 and r.json() == {"id": never_paid, "outcome": "still_pending", "credited": False}
    assert status_of(world, never_paid) == MANUAL_REVIEW and world["db"].query(PaymentLedger).count() == 0
    world["daraja"]["codes"]["CR-paid-late"] = 0
    r = client.post(f"/api/v1/staff/billing/manual-review/{paid_late}/recheck")
    assert r.json()["outcome"] == "granted" and r.json()["credited"] is True
    assert status_of(world, paid_late) == INTENT_PAID and world["db"].query(PaymentLedger).count() == 1
    assert client.post(f"/api/v1/staff/billing/manual-review/{paid_late}/recheck").status_code == 409
    assert client.post(f"/api/v1/staff/billing/manual-review/{orphan}/recheck").json()["outcome"] == "no_provider_id"

    # close: no payment was found — never a credit; only what is under review can be closed
    assert client.post(f"/api/v1/staff/billing/manual-review/{never_paid}/close").json()["status"] == "failed"
    assert status_of(world, never_paid) == INTENT_FAILED
    assert client.post(f"/api/v1/staff/billing/manual-review/{pending}/close").status_code == 409
    assert status_of(world, pending) == INTENT_PENDING
    assert client.get("/api/v1/staff/billing/manual-review").json()["total"] == 1

    # not staff: no door
    actor["user"] = world["user"]
    assert client.get("/api/v1/staff/billing/manual-review").status_code == 403
    assert client.post(f"/api/v1/staff/billing/manual-review/{orphan}/close").status_code == 403
    assert status_of(world, orphan) == MANUAL_REVIEW
