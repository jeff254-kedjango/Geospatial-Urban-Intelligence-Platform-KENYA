"""Hardening round 2026-12-22 (weespas-followup, item 4): the window is the window of the purchase made LAST —
whatever order the payments settle in.

billing_architecture.md §2.2: "A NEW purchase replaces any existing window (we do not stack windows — simpler, and
the user just bought the bigger thing)". A payment that was INITIATED EARLIER and SETTLES LATER (its callback was
lost and the reconciliation sweep found it) is not a new purchase. As an unconditional replace, it took the window of
the newer purchase away: a customer who bought the 2-hour tier, then the 24-hour tier, was left with the 2-hour window
because the first payment happened to be confirmed second.

THE RULE (entitlement_service._GRANT_LUA): a settled purchase replaces the existing window only when it was initiated
later than the purchase that window came from. Proven on the suite's REAL Redis: both settlement orders, one at a
time and with the two settlements released together by a barrier, many rounds; and through billing_service._settle
with two real intents. Daraja is a double; no payment provider is contacted.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.database import Base
from PE.weespas.models.billing import INTENT_PAID, INTENT_PENDING, PaymentIntent, PaymentLedger
from PE.weespas.models.user import User, UserRole
from PE.weespas.services import billing_service as bs
from PE.weespas.services import entitlement_service as ent
from PE.weespas.services import mpesa_client
from PE.weespas.services.billing_tiers import HOOK_TIER

ROUNDS = 60


@pytest.fixture
def real_redis(auth_redis_url, monkeypatch):
    url, owned = auth_redis_url
    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2, max_connections=64)
    if owned:
        client.flushdb()
    monkeypatch.setattr(ent, "redis_client", client)
    monkeypatch.setattr(ent, "_redis", lambda: client)
    yield client
    client.close()


def _together(fns):
    barrier = threading.Barrier(len(fns), timeout=60)

    def run(fn):
        barrier.wait()
        return fn()
    with ThreadPoolExecutor(len(fns)) as pool:
        return [f.result() for f in [pool.submit(run, fn) for fn in fns]]


def _grant(user, tier, txn, initiated_at):
    try:
        return ent.grant_window(user, tier, txn_id=txn, initiated_at=initiated_at)
    except TypeError:
        # the code before this round: grant_window knew nothing of when a purchase was made — the reproduction
        # runs it as it was called then
        return ent.grant_window(user, tier, txn_id=txn)


def _reveal(user, listing) -> bool:
    return ent.reveal(user, listing).outcome == ent.RevealOutcome.REVEALED


T0 = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
EARLIER, LATER = T0, T0 + timedelta(seconds=45)                 # T1 was bought first, T3 forty-five seconds later


@pytest.mark.parametrize("order", ["purchase-order", "reversed"])
def test_the_final_window_is_the_later_purchase_in_either_settlement_order(real_redis, order):
    user = str(uuid.uuid4())
    settlements = [("T1", "RCPT-EARLY", EARLIER), ("T3", "RCPT-LATE", LATER)]
    for tier, txn, when in (settlements if order == "purchase-order" else settlements[::-1]):
        _grant(user, tier, txn, when)
    status = ent.entitlement_status(user)
    assert status["tier"] == "T3" and status["quota"] == 10, f"the newer, larger purchase was replaced: {status}"
    assert real_redis.hget(ent._window_key(user), "txn_id") == "RCPT-LATE"
    assert 23 * 3600 < real_redis.ttl(ent._window_key(user)) <= 24 * 3600


def test_a_late_settling_earlier_purchase_does_not_wipe_what_was_revealed_in_the_newer_window(real_redis):
    user = str(uuid.uuid4())
    _grant(user, "T3", "RCPT-LATE", LATER)
    assert _reveal(user, "listing-1") and _reveal(user, "listing-2")
    _grant(user, "T1", "RCPT-EARLY", EARLIER)                    # the older purchase is confirmed only now
    assert ent.is_revealed(user, "listing-1") and ent.is_revealed(user, "listing-2")
    assert ent.entitlement_status(user)["remaining"] == 8


def test_a_new_purchase_still_replaces_the_window_as_the_document_says(real_redis):
    user = str(uuid.uuid4())
    _grant(user, "T3", "RCPT-1", EARLIER)
    assert _reveal(user, "listing-1")
    _grant(user, "T1", "RCPT-2", LATER)                          # bought afterwards: replaces, also by a smaller tier
    status = ent.entitlement_status(user)
    assert status["tier"] == "T1" and status["remaining"] == 3 and not ent.is_revealed(user, "listing-1")
    # no purchase time given = a purchase that begins now (every older caller)
    ent.grant_window(user, "T2", txn_id="RCPT-3")
    assert ent.entitlement_status(user)["tier"] == "T2"


def test_the_same_transaction_granted_twice_does_not_reset_its_window(real_redis):
    user = str(uuid.uuid4())
    _grant(user, "T1", "RCPT-1", EARLIER)
    assert _reveal(user, "listing-1")
    _grant(user, "T1", "RCPT-1", EARLIER)                        # a retried settle of the same payment
    assert ent.is_revealed(user, "listing-1") and ent.entitlement_status(user)["remaining"] == 2


def test_an_earlier_purchase_is_granted_when_there_is_no_newer_window_and_replaces_the_free_hook(real_redis):
    user = str(uuid.uuid4())
    assert ent.try_grant_hook(user) is HOOK_TIER
    _grant(user, "T1", "RCPT-EARLY", EARLIER - timedelta(days=30))   # initiated long before the hook was taken
    assert ent.entitlement_status(user)["tier"] == "T1"
    # the newer window has EXPIRED: the late-settling older payment is credited
    other = str(uuid.uuid4())
    _grant(other, "T3", "RCPT-LATE", LATER)
    real_redis.delete(ent._window_key(other), ent._unlocked_key(other))
    _grant(other, "T1", "RCPT-EARLY", EARLIER)
    assert ent.entitlement_status(other)["tier"] == "T1"


def test_two_settlements_at_the_same_instant_always_end_with_the_later_purchase(real_redis):
    wrong = []
    for n in range(ROUNDS):
        user = f"race-{uuid.uuid4()}"
        _together([lambda u=user: _grant(u, "T1", f"E-{n}", EARLIER), lambda u=user: _grant(u, "T3", f"L-{n}", LATER)]
                  * 5)                                            # 10 settlements at once: retries of both payments
        status = ent.entitlement_status(user)
        if status.get("tier") != "T3" or real_redis.hget(ent._window_key(user), "txn_id") != f"L-{n}":
            wrong.append((n, status))
    assert not wrong, f"{len(wrong)} of {ROUNDS} rounds ended with the older purchase's window: {wrong[:3]}"


# ---- through the settle: two real intents, both settlement orders, also at the same instant ----------------------------

@pytest.fixture
def billing(real_redis, monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'grant.sqlite3'}", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(bs, "safe_delay", lambda *a, **k: None)
    monkeypatch.setattr(mpesa_client, "stk_query", lambda *, checkout_request_id: {"ResultCode": 0})
    yield Session
    engine.dispose()


def _purchases(Session):
    with Session() as db:
        user = User(name="t", email=f"{uuid.uuid4()}@e.example", phone=f"07{uuid.uuid4().int % 10**8:08d}",
                    hashed_password="x", role=UserRole.USER)
        db.add(user)
        db.commit()
        now = datetime.now(timezone.utc)
        small = PaymentIntent(user_id=user.id, phone=user.phone, tier="T1", amount_kes=20, status=INTENT_PENDING,
                              checkout_request_id=f"CR-{uuid.uuid4().hex}", created_at=now - timedelta(seconds=600))
        large = PaymentIntent(user_id=user.id, phone=user.phone, tier="T3", amount_kes=100, status=INTENT_PENDING,
                              checkout_request_id=f"CR-{uuid.uuid4().hex}", created_at=now - timedelta(seconds=300))
        db.add_all([small, large])
        db.commit()
        return user.id, small.checkout_request_id, large.checkout_request_id


def _callback(Session, crid, amount):
    with Session() as db:
        return bs.settle_from_callback(db, {"checkout_request_id": crid, "merchant_request_id": "MR", "result_code": 0,
                                            "mpesa_receipt": f"R{uuid.uuid4().hex[:12].upper()}", "amount": amount,
                                            "phone": 254712345678})


@pytest.mark.parametrize("order", ["purchase-order", "reversed", "simultaneous"])
def test_two_paid_intents_leave_the_later_purchases_window_in_every_settlement_order(billing, real_redis, order):
    rounds = 1 if order != "simultaneous" else 15
    for _ in range(rounds):
        user_id, small, large = _purchases(billing)
        if order == "purchase-order":
            outcomes = [_callback(billing, small, 20), _callback(billing, large, 100)]
        elif order == "reversed":
            outcomes = [_callback(billing, large, 100), _callback(billing, small, 20)]
        else:
            outcomes = _together([lambda: _callback(billing, small, 20), lambda: _callback(billing, large, 100)])
        assert outcomes == ["granted", "granted"], outcomes        # both payments are settled and ledgered
        with billing() as db:
            assert db.query(PaymentLedger).filter_by(user_id=user_id).count() == 2
            assert {i.status for i in db.query(PaymentIntent).filter_by(user_id=user_id)} == {INTENT_PAID}
        status = ent.entitlement_status(user_id)
        assert status["tier"] == "T3" and status["quota"] == 10, f"[{order}] the customer was left with {status}"
