"""Hardening round 2026-12-22 (weespas-hunt): a payment that Daraja took is credited — also when the answer to the
STK Push never reached us.

INVARIANT: a purchase is recorded as failed only when it is KNOWN that no payment can follow. When the push was sent
and its answer was lost (a read timeout, a dropped connection, a 5xx) the customer may be looking at the PIN prompt:
the intent stays pending, and the callback of that payment — whose CheckoutRequestID we never learned — is matched to
it (same payer phone, same amount, still pending, without ids) once Daraja's own STK Query confirms the checkout was
paid. Before: the intent was marked failed, the callback's id matched nothing, the sweep skips id-less intents —
paid, never credited.

Daraja is a double here (no real payment provider is ever contacted): `stk_push` raises what the HTTP client raises,
`stk_query` is the recorded-answer double of tests/test_billing_service.py. The database is real (SQLite), the
window is the entitlement service's (the unit suite's in-memory Redis port).
"""
from __future__ import annotations

import pytest
import requests

from PE.weespas.core.config import settings
from PE.weespas.models.billing import INTENT_FAILED, INTENT_PAID, INTENT_PENDING, PaymentIntent, PaymentLedger
from PE.weespas.services import billing_service as bs
from PE.weespas.services import entitlement_service as ent
from PE.weespas.services import mpesa_client
from tests.test_billing_service import daraja, db, fake, user  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def billing_on(monkeypatch):
    for name, value in {"mpesa_consumer_key": "k", "mpesa_consumer_secret": "s", "mpesa_shortcode": "174379",
                        "mpesa_passkey": "p", "mpesa_callback_url": "https://weespas.example/cb"}.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    assert settings.is_billing_enabled
    monkeypatch.setattr(mpesa_client, "get_access_token", lambda: "token")


def _http(monkeypatch, outcome):
    """What the HTTP POST of the STK Push does."""
    def post(url, **kw):
        if isinstance(outcome, Exception):
            raise outcome

        class Resp:
            status_code = outcome[0]

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise requests.HTTPError(f"{self.status_code}")

            def json(self):
                if outcome[1] is None:
                    raise ValueError("not json")
                return outcome[1]
        return Resp()
    monkeypatch.setattr(mpesa_client.requests, "post", post)


def _success_callback(crid, *, amount=20, phone=254712345678, receipt="QGH7XYZ123"):
    return {"checkout_request_id": crid, "merchant_request_id": "MR-9", "result_code": 0,
            "mpesa_receipt": receipt, "amount": amount, "phone": phone}


@pytest.mark.parametrize("lost_answer", [
    requests.ReadTimeout("no answer in 30 s"), requests.ConnectionError("connection reset"), (502, None), (200, None),
], ids=["read-timeout", "connection-reset", "gateway-502", "unreadable-200"])
def test_a_push_whose_answer_was_lost_is_not_failed_and_its_payment_is_credited(db, user, fake, daraja, monkeypatch,
                                                                                lost_answer):
    _http(monkeypatch, lost_answer)
    with pytest.raises(bs.BillingError):
        bs.create_checkout(db, user_id=user.id, phone=user.phone, tier_code="T1")
    intent = db.query(PaymentIntent).one()
    assert intent.status == INTENT_PENDING, "a purchase whose prompt may be on the customer's phone was marked failed"
    assert intent.checkout_request_id is None

    # the customer pays; Safaricom calls back with a CheckoutRequestID we never saw; Daraja confirms it (code 0)
    assert bs.settle_from_callback(db, _success_callback("ws_CO_LOST_1")) == "granted"
    db.refresh(intent)
    assert intent.status == INTENT_PAID and intent.checkout_request_id == "ws_CO_LOST_1"
    assert db.query(PaymentLedger).filter_by(intent_id=intent.id).count() == 1
    assert ent.entitlement_status(user.id)["tier"] == "T1"
    # the same callback again: nothing more
    assert bs.settle_from_callback(db, _success_callback("ws_CO_LOST_1")) == "duplicate"
    assert db.query(PaymentLedger).count() == 1


def test_a_refused_push_is_still_failed(db, user, monkeypatch):
    for refused in ((400, {"errorCode": "400.002.02"}), (200, {"ResponseCode": "1"}),
                    requests.ConnectTimeout("never connected")):
        _http(monkeypatch, refused)
        with pytest.raises(bs.BillingError):
            bs.create_checkout(db, user_id=user.id, phone=user.phone, tier_code="T1")
    assert [i.status for i in db.query(PaymentIntent).all()] == [INTENT_FAILED] * 3


def test_an_unknown_callback_adopts_nothing_it_should_not(db, user, fake, daraja, monkeypatch):
    _http(monkeypatch, requests.ReadTimeout("lost"))
    with pytest.raises(bs.BillingError):
        bs.create_checkout(db, user_id=user.id, phone=user.phone, tier_code="T1")
    intent = db.query(PaymentIntent).one()

    # Daraja does not confirm the checkout: a made-up id credits nobody
    daraja["code"] = 1032
    assert bs.settle_from_callback(db, _success_callback("ws_CO_FORGED")) == "unknown"
    daraja["code"] = 0
    # another payer's phone, another amount, a failure callback: not this intent's payment
    assert bs.settle_from_callback(db, _success_callback("ws_CO_A", phone=254799999999)) == "unknown"
    assert bs.settle_from_callback(db, _success_callback("ws_CO_B", amount=100)) == "unknown"
    assert bs.settle_from_callback(db, {**_success_callback("ws_CO_C"), "result_code": 1032}) == "unknown"
    db.refresh(intent)
    assert intent.status == INTENT_PENDING and intent.checkout_request_id is None
    assert db.query(PaymentLedger).count() == 0 and ent.entitlement_status(user.id) == {"active": False}
    # an intent that HAS its ids is never re-pointed by somebody else's callback
    intent.checkout_request_id = "ws_CO_OWN"
    db.commit()
    assert bs.settle_from_callback(db, _success_callback("ws_CO_OTHER")) == "unknown"
    db.refresh(intent)
    assert intent.checkout_request_id == "ws_CO_OWN"
