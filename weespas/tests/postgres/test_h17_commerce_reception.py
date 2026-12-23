"""Hardening round 2026-12-22, pass 2 (H17, outbox-delivery, item J): the Weespas RECEPTION of Commerce's deliveries
is idempotent on the event id — also when the same event arrives twice at the same instant on two workers.

Commerce's outbox is at-least-once (commerce/services/receipt_outbox.py): after an ambiguous send — Commerce timed
out after Weespas filed the notification — or a dispatcher that died between the send and its record, the SAME event
is sent again, possibly while the first request is still inside Weespas. INVARIANT, for ``POST /internal/commerce/
receipt-issued`` and ``POST /internal/commerce/order-notice``: exactly ONE inbox notification per event id; exactly
one delivery is answered ``delivered``, every other ``duplicate``; no delivery is answered with a server fault.

What holds it: the notification's PRIMARY KEY is derived from the event id (services/receipt_channels.py /
services/order_notices.py ``notification_id``), so the database — not the "is it there yet?" read — is the arbiter:
the loser's INSERT waits for the winner's commit, is refused by the primary key and is answered ``duplicate``.

The real application (FastAPI TestClient → router → service), one database session per request, a throwaway
PostgreSQL; real threads released by one barrier, ``H16_ROUNDS`` rounds (at least 10). Synthetic users; no provider.
"""
from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.middleware.admission import AdmissionLimit
from PE.weespas.models.notification import Notification
from PE.weespas.models.user import User, UserRole
from PE.weespas.services import order_notices
from PE.weespas.services import receipt_channels as channels

SECRET = "commerce-service-secret-for-tests-0123456789abcdef"
RECEIPT_URL, NOTICE_URL = "/internal/commerce/receipt-issued", "/internal/commerce/order-notice"
ROUNDS = max(10, int(os.environ.get("H16_ROUNDS", "20")))
SENDERS = 8                                            # one event sent by 8 "dispatchers" at the same instant
KIND = {"awaiting_acceptance": "awaiting", "declined": "declined", "cancelled_by_shop": "cancelled",
        "expired": "expired"}


def _admission_limit() -> AdmissionLimit:
    if app.middleware_stack is None:
        app.middleware_stack = app.build_middleware_stack()
    layer = app.middleware_stack
    while layer is not None and not isinstance(layer, AdmissionLimit):
        layer = getattr(layer, "app", None)
    assert layer is not None, "the application has no admission control layer"
    return layer


@pytest.fixture
def api(pg, monkeypatch):
    _, _, SM = pg

    def _override():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    monkeypatch.setattr(settings, "commerce_introspection_secret", SECRET)
    saved_providers = dict(channels.PROVIDERS)
    channels.PROVIDERS.clear()
    # every sender must be INSIDE the application at the same instant (a deployment setting, not a guard)
    admission = _admission_limit()
    saved = admission.max_inflight
    admission.max_inflight = 4 * SENDERS
    try:
        yield SM
    finally:
        admission.max_inflight = saved
        channels.PROVIDERS.clear()
        channels.PROVIDERS.update(saved_providers)
        app.dependency_overrides.pop(get_db, None)


def _user(SM) -> str:
    with SM() as db:
        u = User(id=str(uuid.uuid4()), name="synthetic-buyer", email=f"h17-{uuid.uuid4().hex[:8]}@synthetic.test",
                 phone="+2547" + str(uuid.uuid4().int)[:8], hashed_password="x", role=UserRole.USER)
        db.add(u)
        db.commit()
        return u.id


def _receipt(recipient: str) -> dict:
    receipt_id = str(uuid.uuid4())
    return {"event": "commerce.receipt.issued", "event_id": f"shop_order:{receipt_id}", "receipt_kind": "shop_order",
            "receipt_id": receipt_id, "recipient_user_uuid": recipient, "shop_name": "Synthetic Shop",
            "issued_at": datetime.now(timezone.utc).isoformat(), "link": "/trade/orders/synthetic-order"}


def _notice(recipient: str, which: str = "expired") -> dict:
    order_id = str(uuid.uuid4())
    return {"event": "commerce.shop_order.notice", "event_id": f"{KIND[which]}:{order_id}", "notice": which,
            "shop_order_id": order_id, "recipient_user_uuid": recipient, "shop_name": "Synthetic Shop",
            "deadline_at": "2026-12-20T09:05:00+00:00" if which == "awaiting_acceptance" else None,
            "link": f"/trade/orders/{order_id}"}


CASES = {
    "receipt": (RECEIPT_URL, _receipt, channels.notification_id, channels.KIND_COMMERCE_RECEIPT),
    "order-notice": (NOTICE_URL, _notice, order_notices.notification_id, order_notices.KIND_COMMERCE_ORDER),
}


def _post(client, url: str, body: dict):
    return client.post(url, json=body, headers={"X-Service-Secret": SECRET})


def _in_app(response) -> str:
    return {c["channel"]: c["status"] for c in response.json()["channels"]}["in_app"]


def _together(n: int, fn):
    barrier = threading.Barrier(n, timeout=120)

    def run(i):
        barrier.wait()
        return fn(i)

    with ThreadPoolExecutor(n) as pool:
        return [f.result() for f in [pool.submit(run, i) for i in range(n)]]


def _rows(SM, user_id: str) -> list:
    with SM() as db:
        return [(n.id, n.kind) for n in db.query(Notification).filter(Notification.user_id == user_id).all()]


@pytest.mark.parametrize("case", sorted(CASES))
def test_h17_j_the_same_event_sent_twice_in_a_row_files_one_notification(api, case):
    """Sequential (the ambiguous send: Commerce timed out after Weespas filed it, and sends again)."""
    SM = api
    url, make, nid, kind = CASES[case]
    client = TestClient(app)
    buyer = _user(SM)
    body = make(buyer)
    first, second, third = (_post(client, url, body) for _ in range(3))
    assert [r.status_code for r in (first, second, third)] == [200, 200, 200], (first.text, second.text)
    assert [_in_app(r) for r in (first, second, third)] == ["delivered", "duplicate", "duplicate"]
    assert all(r.json()["event_id"] == body["event_id"] for r in (first, second, third))
    assert _rows(SM, buyer) == [(nid(body["event_id"]), kind)]
    # another event of the same person is its own notification
    other = make(buyer)
    assert _in_app(_post(client, url, other)) == "delivered"
    assert sorted(_rows(SM, buyer)) == sorted([(nid(body["event_id"]), kind), (nid(other["event_id"]), kind)])


@pytest.mark.parametrize("case", sorted(CASES))
@pytest.mark.parametrize("senders", [2, SENDERS])
def test_h17_j_the_same_event_arriving_at_the_same_instant_files_one_notification(api, case, senders):
    """Concurrent (a second dispatcher, or a retry racing the first request, on two Weespas workers): the
    check-then-insert race. ``senders`` requests of ONE event are released together, ``ROUNDS`` times."""
    SM = api
    url, make, nid, kind = CASES[case]
    buyer = _user(SM)
    clients = [TestClient(app) for _ in range(senders)]
    expected = []
    for round_ in range(ROUNDS):
        body = make(buyer)
        answers = _together(senders, lambda i: _post(clients[i], url, body))
        codes = [r.status_code for r in answers]
        assert codes == [200] * senders, f"round {round_}: {codes} {[r.text[:200] for r in answers if r.status_code != 200]}"
        seen = sorted(_in_app(r) for r in answers)
        assert seen == ["delivered"] + ["duplicate"] * (senders - 1), f"round {round_}: {seen}"
        # every answer names every channel (Commerce records one row per channel per attempt)
        assert all({c["channel"] for c in r.json()["channels"]} == set(channels.CHANNELS) for r in answers)
        expected.append((nid(body["event_id"]), kind))
        # a late repeat (after everything committed) is a duplicate too
        assert _in_app(_post(clients[0], url, body)) == "duplicate"
    assert sorted(_rows(SM, buyer)) == sorted(expected), "exactly one inbox notification per event id"
