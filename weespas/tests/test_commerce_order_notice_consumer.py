"""Commerce closed-shop acceptance (Owner instruction of 2026-12-20) — the Weespas consumer of
``commerce.shop_order.notice`` (routers/internal_commerce.py POST /internal/commerce/order-notice).

  * one inbox notification per notice event however often it is delivered; the buyer's "expired" notice says why;
  * service-to-service: only Commerce's own secret; nothing configured → 503;
  * the event is closed (an amount or an item is refused) and the texts carry the shop's name and the deadline only;
  * no external channel is driven (OD-33 open): every external channel answers ``not_attempted``.

Synthetic users; no provider contacted.
"""
import uuid

import pytest

from PE.weespas.core.config import settings
from PE.weespas.main import app
from PE.weespas.models.notification import Notification
from PE.weespas.services import order_notices
from PE.weespas.services.auth_service import get_current_user
from tests.receipt_support import OTHER_SECRET, SECRET, env, statuses, user  # noqa: F401

URL = "/internal/commerce/order-notice"
KIND = {"awaiting_acceptance": "awaiting", "declined": "declined", "cancelled_by_shop": "cancelled",
        "expired": "expired"}


def notice(recipient: str, which: str = "expired", order_id: str | None = None, **extra) -> dict:
    order_id = order_id or str(uuid.uuid4())
    return {"event": "commerce.shop_order.notice", "event_id": f"{KIND[which]}:{order_id}", "notice": which,
            "shop_order_id": order_id, "recipient_user_uuid": recipient, "shop_name": "Mama Njeri Groceries",
            "deadline_at": "2026-12-20T09:05:00+00:00" if which == "awaiting_acceptance" else None,
            "link": f"/trade/orders/{order_id}", **extra}


def post(client, body, secret=SECRET):
    return client.post(URL, json=body, headers={"X-Service-Secret": secret} if secret else {})


def test_an_expired_order_notice_files_one_inbox_notification_for_the_buyer(env):
    db, client = env
    buyer = user(db)
    body = notice(buyer.id)
    r = post(client, body)
    assert r.status_code == 200, r.text
    assert statuses(r) == {"in_app": "delivered", "push": "not_attempted", "sms": "not_attempted",
                           "whatsapp": "not_attempted"}
    rows = db.query(Notification).filter_by(user_id=buyer.id).all()
    assert len(rows) == 1
    n = rows[0]
    assert n.kind == "commerce_order" and n.title == "Your order at Mama Njeri Groceries was cancelled"
    assert "did not accept within 5 minutes" in n.body and n.link == body["link"]
    for _ in range(5):                                                      # repeated deliveries: duplicate
        assert statuses(post(client, body))["in_app"] == "duplicate"
    assert db.query(Notification).count() == 1
    app.dependency_overrides[get_current_user] = lambda: buyer
    try:
        inbox = client.get("/api/v1/notifications").json()
        assert [i["id"] for i in inbox] == [order_notices.notification_id(body["event_id"])]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_every_notice_renders_from_the_shop_name_and_the_deadline_only(env):
    db, client = env
    owner = user(db, "synthetic-owner")
    r = post(client, notice(owner.id, "awaiting_acceptance"))
    assert statuses(r)["in_app"] == "delivered"
    n = db.query(Notification).filter_by(user_id=owner.id).one()
    assert n.title == "New order waiting for you at Mama Njeri Groceries"
    assert "12:05 EAT" in n.body and "cancelled automatically" in n.body            # 09:05 UTC = 12:05 EAT
    for which in ("declined", "cancelled_by_shop"):
        assert statuses(post(client, notice(owner.id, which)))["in_app"] == "delivered"
    for which in order_notices.TEMPLATES:
        title, body = order_notices.render({"notice": which, "shop_name": "S", "deadline_at": None,
                                            "total_cents": 999999, "items": ["secret item"]})
        assert "999999" not in title + body and "secret item" not in title + body


def test_only_commerce_files_an_order_notice_and_the_event_is_closed(env, monkeypatch):
    db, client = env
    buyer = user(db)
    assert post(client, notice(buyer.id), secret=None).status_code == 401
    assert post(client, notice(buyer.id), secret=OTHER_SECRET).status_code == 401
    assert post(client, notice(buyer.id, total_cents=1200)).status_code == 422       # an amount: refused
    assert post(client, notice(buyer.id, items=["rice"])).status_code == 422
    assert post(client, notice(buyer.id, link="https://evil.example/x")).status_code == 422
    bad = notice(buyer.id)
    bad["event_id"] = "declined:" + bad["shop_order_id"]                            # id must match the notice
    assert post(client, bad).status_code == 422
    assert db.query(Notification).count() == 0
    monkeypatch.setattr(settings, "commerce_introspection_secret", "")
    assert post(client, notice(buyer.id)).status_code == 503


def test_an_unknown_recipient_is_an_in_app_failure_not_an_error(env):
    _db, client = env
    r = post(client, notice(str(uuid.uuid4())))
    assert r.status_code == 200
    assert r.json()["channels"][0] == {"channel": "in_app", "status": "failed", "failure_code": "recipient-unknown"}


@pytest.mark.parametrize("which", list(KIND))
def test_each_notice_word_is_accepted(env, which):
    db, client = env
    who = user(db, f"synthetic-{which}")
    assert statuses(post(client, notice(who.id, which)))["in_app"] == "delivered"
