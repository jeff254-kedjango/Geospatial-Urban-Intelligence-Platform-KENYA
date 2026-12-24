"""Contact visibility (Owner direction of 2026-12-22) — Weespas's half: the SOURCE of every phone number.

    "when a user does transactions with the shop they can see the name of the buyer and partial phone numbers of the
     buyer (for example Francis Nganga Ojwando 07X2 3X45XX, Grace kariuki +1 23X XX457X, Nasra Ahmed +254X12679XXX).
     but when users subscribe to a shop … then their phone numbers can be seen by the shop … and they should be
     notified of this. They should however be told that they can always block, or unsubscribe …"

    CVW-01  THE mask (services/phone_masking.py): the rule, the Owner's three examples, every writing of one number
            alike, short / malformed numbers, and — over thousands of generated numbers — never more than the rule
            allows, never fewer than 4 hidden digits, always the same answer
    CVW-02  the internal door is Commerce's alone: its own service secret; a browser token, another service's
            secret, no secret → refused; nothing configured → 503; it is not under /api/v1
    CVW-03  a buyer: name + the PARTIAL number — the full number is not in the answer
    CVW-04  a subscriber: the FULL number only with an active grant of EXACTLY that subscription
    CVW-05  a grant and its notification are one transaction, once; the notification says how to withdraw and
            carries no number
    CVW-06  a block (in a conversation, or directly) ends the grant in the same transaction, refuses a new one, and
            unblocking does not bring the old one back
    CVW-07  the retired account setting releases nothing and cannot be set
    CVW-08  nothing of this writes a number into a log, a notification or any table but ``users``
    CVW-09  the direct block is bounded and validated; a mute is not a block
"""
from __future__ import annotations

import random
import re
import uuid

import pytest

from PE.weespas.core.config import settings
from PE.weespas.models.contact_visibility import ACTIVE, BLOCKED, WITHDRAWN, PhoneVisibilityGrant
from PE.weespas.models.notification import Notification
from PE.weespas.services import contact_visibility as cv
from PE.weespas.services import phone_masking
from PE.weespas.services.phone_masking import MALFORMED, mask_for_shop
from PE.weespas.shopfloor import config as sf_config

from tests.shopfloor_support import API, every_row_text, world  # noqa: F401

SECRET = "cv-commerce-service-secret-0123456789abcdef"
DOOR = "/internal/commerce"
NOTICE = "2026-12-22"


@pytest.fixture
def door(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "commerce_introspection_secret", SECRET)
    monkeypatch.setattr(settings, "insar_introspection_secret", "cv-insar-secret-0123456789abcdef-0123", raising=False)
    monkeypatch.setattr(settings, "commerce_users_lookup_secret", "cv-lookup-secret-0123456789", raising=False)
    return world


def post(w, path: str, body: dict, secret: str | None = SECRET, **headers):
    return w.client.post(DOOR + path, json=body, headers={**({"X-Service-Secret": secret} if secret else {}),
                                                          **headers})


def grant_event(user, shop_id: str, ref: str | None = None, **over) -> dict:
    ref = ref or str(uuid.uuid4())
    return {"event": "commerce.phone_visibility", "kind": "granted", "event_id": f"pv-grant:{ref}",
            "user_uuid": str(user.id), "shop_id": shop_id, "shop_name": "Duka A", "subscription_ref": ref,
            "notice_version": NOTICE, "accepted_at": "2026-12-22T09:00:00+00:00",
            # M17 closure 2026-12-24: the proof names the grant generation and the business
            "grant_generation": 0, "business_id": "biz-a", **over}


def granted(w, user, shop_id: str) -> str:
    ref = str(uuid.uuid4())
    r = post(w, "/phone-visibility/events", grant_event(user, shop_id, ref))
    assert r.status_code == 200 and r.json()["status"] == "granted", r.text
    return ref


def contacts(w, shop_id: str, masked=(), full=()):
    r = post(w, "/contacts", {"shop_id": shop_id, "masked": [str(u.id) for u in masked],
                              "full": [{"uuid": str(u.id), "subscription_ref": ref} for u, ref in full]})
    assert r.status_code == 200, r.text
    return {i["uuid"]: i for i in r.json()["items"]}, r.text


def grant_of(w, user, shop_id: str):
    w.db.expire_all()
    return w.db.get(PhoneVisibilityGrant, (str(user.id), "shop", shop_id))


# ----------------------------- CVW-01: the mask -----------------------------

@pytest.mark.parametrize("number, shown", [
    # the Owner's three examples, under the ONE rule
    ("0712 345678", "07X2 3X56XX"),                 # "07X2 3X45XX": the same positions hidden and shown
    ("+1 234 567 8901", "+1 2X4 5X7 8XXX"),         # "+1 23X XX457X"
    ("+254712679123", "+2547X26X91XX"),             # "+254X12679XXX"
    # the canonical form Weespas stores, and the other writings of the same number
    ("+254712345678", "+2547X23X56XX"),
    ("0712345678", "07X23X56XX"),
    ("712345678", "7X23X56XX"),
    ("00254712345678", "002547X23X56XX"),
    ("+254 712-345-678", "+254 7X2-3X5-6XX"),       # separators stay where they are
    ("(020) 123-4567", "(02X) 12X-45XX"),
    ("+44 20 7946 0958", "+44 2X 79X6 0XXX"),
    ("0049 151 23456789", "0049 1X1 2X45X7XX"),
    # short: fully masked (the + and the separators stay)
    ("12345", "XXXXX"), ("+254 7", "+XXX X"), ("+254712345", "+XXXXXXXXX"), ("0712", "XXXX"),
    # longer than any E.164 number: fully masked
    ("+2547123456789012345", "+XXXXXXXXXXXXXXXXXXX"),
    # malformed: nothing of the text is echoed
    ("abc", MALFORMED), ("+254712+345678", MALFORMED), ("0712 34x678", MALFORMED), ("++254712345678", MALFORMED),
    ("+000712345678", MALFORMED), ("+", MALFORMED), ("٠٧١٢٣٤٥٦٧٨", MALFORMED), ("0712345678; DROP", MALFORMED),
    ("1" * 60, MALFORMED),
])
def test_cvw01_the_mask_follows_the_one_rule(number, shown):
    assert mask_for_shop(number) == shown


def test_cvw01_no_number_on_the_account_is_no_mask():
    assert mask_for_shop(None) is None and mask_for_shop("") is None and mask_for_shop("   ") is None


def _rest_shown(number: str, prefix_digits: int) -> tuple[str, int, int]:
    """(the REST as masked, how many of its digits are shown, how many are hidden)."""
    masked = mask_for_shop(number)
    assert masked is not None and len(masked) == len(number)
    digits = [(a, b) for a, b in zip(number, masked) if a.isdigit()]
    for original, out in digits[:prefix_digits]:
        assert out == original                                   # the prefix is kept
    rest = digits[prefix_digits:]
    for original, out in rest:
        assert out in (original, "X")                            # a digit is itself or hidden — never another digit
    return "".join(out for _o, out in rest), sum(out != "X" for _o, out in rest), sum(out == "X" for _o, out in rest)


def test_cvw01_over_generated_numbers_the_mask_never_shows_more_than_the_rule_allows():
    rng = random.Random(20261222)
    for _ in range(4000):
        national = str(rng.randint(1, 9)) + "".join(rng.choice("0123456789") for _ in range(rng.randint(6, 11)))
        k = len(national) - 1                                    # the REST: everything after the network digit
        writings = {"+254" + national: 4, "0" + national: 2, national: 1, "00254" + national: 6}
        shapes = set()
        for number, prefix in writings.items():
            if len(re.sub(r"\D", "", number)) > 15:
                continue
            rest, shown, hidden = _rest_shown(number, prefix)
            assert hidden >= 4 and shown <= k // 2, (number, rest)
            assert rest.endswith("XX") and rest.startswith("X")  # the last two and the first are never shown
            assert "X" in rest[:4]
            assert mask_for_shop(number) == mask_for_shop(number)                 # the same answer, every time
            shapes.add(rest)
            # no run of the number longer than the kept prefix + nothing: at most 2 adjacent digits of the REST
            assert max(len(run) for run in re.findall(r"\d+|^", rest)) <= 2
        assert len(shapes) == 1, (national, shapes)              # one number, one view — whatever its writing
        # separators change nothing about which digits are shown
        spaced = "+254 " + " ".join(national[i:i + 3] for i in range(0, len(national), 3))
        if len(national) + 3 <= 15:
            assert mask_for_shop(spaced).replace(" ", "") == mask_for_shop("+254" + national)


def test_cvw01_the_mask_never_raises_and_never_echoes_junk():
    rng = random.Random(7)
    alphabet = "0123456789+-() .xX;'\"\\\n\t٣é"
    for _ in range(3000):
        text_ = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 45)))
        out = mask_for_shop(text_)
        assert out is None or out == MALFORMED or (len(out) == len(text_.strip()) and set(out) <= set("0123456789X+-() ."))


def test_cvw01_there_is_one_masking_function_for_shops():
    """No second implementation: nothing else in the Weespas service builds a partial number for a shop."""
    from pathlib import Path
    root = Path(phone_masking.__file__).resolve().parents[1]
    users = []
    for path in root.rglob("*.py"):
        if "tests" in path.parts or path.name == "phone_masking.py":
            continue
        source = path.read_text(encoding="utf-8")
        if "mask_for_shop" in source:
            users.append(path.relative_to(root).as_posix())
    assert users == ["services/contact_visibility.py"]


# ----------------------------- CVW-02: the door is Commerce's alone -----------------------------

@pytest.mark.parametrize("path, body", [
    ("/contacts", {"shop_id": "shop-a", "masked": ["u"], "full": []}),
    ("/phone-visibility/state", {"user_uuid": "u", "shop_ids": ["shop-a"]}),
    ("/phone-visibility/events", {"event": "commerce.phone_visibility", "kind": "rule_change", "event_id": "pv-x:1",
                                  "user_uuid": "u"}),
])
def test_cvw02_only_commerces_own_secret_opens_the_door(door, path, body):
    w = door
    person = w.user("Francis Nganga Ojwando")
    assert post(w, path, body, secret=None).status_code == 401
    assert post(w, path, body, secret="wrong-" + SECRET).status_code == 401
    assert post(w, path, body, secret=settings.insar_introspection_secret).status_code == 401
    assert post(w, path, body, secret=settings.commerce_users_lookup_secret).status_code == 401
    # a signed-in person (the suite's session header) or a bearer token is not a service
    assert post(w, path, body, secret=None, **w.h(person)).status_code == 401
    assert post(w, path, body, secret=None, Authorization="Bearer some-user-token").status_code == 401
    # not routed where browsers reach the API
    assert w.client.post("/api/v1" + DOOR + path, json=body, headers={"X-Service-Secret": SECRET}).status_code == 404
    assert post(w, path, body).status_code == 200


def test_cvw02_nothing_configured_is_refused(door, monkeypatch):
    monkeypatch.setattr(settings, "commerce_introspection_secret", "")
    assert post(door, "/contacts", {"shop_id": "shop-a", "masked": ["u"], "full": []}, secret="").status_code == 503
    assert post(door, "/contacts", {"shop_id": "shop-a", "masked": ["u"], "full": []}, secret="x").status_code == 503


def test_cvw02_the_requests_are_closed_and_bounded(door):
    w = door
    ok = {"shop_id": "shop-a", "masked": [], "full": []}
    assert post(w, "/contacts", {**ok, "reveal": True}).status_code == 422
    assert post(w, "/contacts", {**ok, "masked": [str(uuid.uuid4()) for _ in range(101)]}).status_code == 422
    assert post(w, "/contacts", {**ok, "full": [{"uuid": str(uuid.uuid4()), "subscription_ref": "r"}] * 101}
                ).status_code == 422
    assert post(w, "/contacts", {**ok, "full": [{"uuid": "u", "subscription_ref": "r", "force": True}]}
                ).status_code == 422
    assert post(w, "/contacts", {**ok, "full": [{"uuid": "u"}]}).status_code == 422       # a full number names its
    assert post(w, "/contacts", {"masked": ["u"], "full": []}).status_code == 422         # subscription and shop
    person = w.user("Somebody")
    event = grant_event(person, "shop-a")
    assert post(w, "/phone-visibility/events", {**event, "phone": "+254700000000"}).status_code == 422
    for missing in ("subscription_ref", "notice_version", "accepted_at", "shop_id"):
        assert post(w, "/phone-visibility/events", {k: v for k, v in event.items() if k != missing}
                    ).status_code == 422, missing
    assert post(w, "/phone-visibility/events", {**event, "kind": "reveal"}).status_code == 422
    assert post(w, "/phone-visibility/state", {"user_uuid": str(person.id), "shop_ids": ["s"] * 201}).status_code == 422
    assert grant_of(w, person, "shop-a") is None


# ----------------------------- CVW-03: a buyer -----------------------------

def test_cvw03_a_buyer_is_answered_with_the_name_and_the_partial_number_only(door):
    w = door
    buyer, other = w.user("Francis Nganga Ojwando"), w.user("Grace Kariuki")
    items, raw = contacts(w, "shop-a", masked=[buyer])
    assert items == {str(buyer.id): {"uuid": str(buyer.id), "display_name": "Francis Nganga Ojwando",
                                     "phone_masked": mask_for_shop(buyer.phone), "phone": None}}
    assert buyer.phone not in raw and buyer.phone[-6:] not in raw and other.name not in raw
    assert items[str(buyer.id)]["phone_masked"].count("X") >= 4
    # the answer is the same for every shop and every request: several views are one view
    for shop_id in ("shop-b", "shop-c"):
        assert contacts(w, shop_id, masked=[buyer])[0][str(buyer.id)]["phone_masked"] == mask_for_shop(buyer.phone)
    # somebody Weespas does not know, or an account that is not active, is simply absent
    buyer.is_active = False
    w.db.commit()
    r = post(w, "/contacts", {"shop_id": "shop-a", "masked": [str(buyer.id), str(uuid.uuid4())], "full": []})
    assert r.json() == {"items": []}


# ----------------------------- CVW-04: a subscriber -----------------------------

def test_cvw04_the_full_number_needs_an_active_grant_of_exactly_that_subscription(door):
    w = door
    person, other = w.user("Nasra Ahmed"), w.user("Grace Kariuki")
    # no grant: asking for the full number yields none — and not the partial one either (not a buyer)
    items, raw = contacts(w, "shop-a", full=[(person, "sub-1")])
    assert items[str(person.id)]["phone"] is None and items[str(person.id)]["phone_masked"] is None
    assert person.phone not in raw
    ref = granted(w, person, "shop-a")
    assert contacts(w, "shop-a", full=[(person, ref)])[0][str(person.id)]["phone"] == person.phone
    # another subscription's reference, another shop, another person: nothing
    for shop_id, subject in (("shop-a", (person, "sub-other")), ("shop-b", (person, ref)), ("shop-a", (other, ref))):
        items, raw = contacts(w, shop_id, full=[subject])
        assert items[str(subject[0].id)]["phone"] is None and person.phone not in raw and other.phone not in raw
    # a buyer who also subscribes: both forms, each for its reason
    both = contacts(w, "shop-a", masked=[person], full=[(person, ref)])[0][str(person.id)]
    assert both["phone"] == person.phone and both["phone_masked"] == mask_for_shop(person.phone)
    # withdrawn (the person unsubscribed): the very next answer has no number
    r = post(w, "/phone-visibility/events", {"event": "commerce.phone_visibility", "kind": "withdrawn",
                                             "event_id": f"pv-withdraw:{ref}", "user_uuid": str(person.id),
                                             "shop_id": "shop-a", "subscription_ref": ref})
    assert r.json()["status"] == "withdrawn" and grant_of(w, person, "shop-a").state == WITHDRAWN
    items, raw = contacts(w, "shop-a", full=[(person, ref)])
    assert items[str(person.id)]["phone"] is None and person.phone not in raw
    # a later subscription is another grant; the withdrawal of the OLD one does not end it
    new_ref = granted(w, person, "shop-a")
    post(w, "/phone-visibility/events", {"event": "commerce.phone_visibility", "kind": "withdrawn",
                                         "event_id": f"pv-withdraw:{ref}", "user_uuid": str(person.id),
                                         "shop_id": "shop-a", "subscription_ref": ref})
    assert contacts(w, "shop-a", full=[(person, new_ref)])[0][str(person.id)]["phone"] == person.phone
    assert contacts(w, "shop-a", full=[(person, ref)])[0][str(person.id)]["phone"] is None
    state = post(w, "/phone-visibility/state", {"user_uuid": str(person.id), "shop_ids": ["shop-a", "shop-b"]}).json()
    assert state["states"] == {"shop-a": {"state": ACTIVE, "subscription_ref": new_ref}}


def test_cvw04_a_late_report_of_an_older_subscription_does_not_replace_the_newer_grant(door):
    """The person unsubscribed and subscribed again; the report of the FIRST subscription arrives after the report
    of the second (two requests overtaking each other). The newer grant stands, and nobody is notified twice."""
    w = door
    person = w.user("Nasra Ahmed")
    newer = grant_event(person, "shop-a", "sub-newer", accepted_at="2026-12-22T10:00:00+00:00")
    older = grant_event(person, "shop-a", "sub-older", accepted_at="2026-12-22T09:00:00+00:00")
    assert post(w, "/phone-visibility/events", newer).json()["status"] == "granted"
    assert post(w, "/phone-visibility/events", older).json()["status"] == "superseded"
    assert grant_of(w, person, "shop-a").subscription_ref == "sub-newer"
    assert w.db.query(Notification).filter(Notification.user_id == person.id).count() == 1
    assert contacts(w, "shop-a", full=[(person, "sub-newer")])[0][str(person.id)]["phone"] == person.phone
    assert contacts(w, "shop-a", full=[(person, "sub-older")])[0][str(person.id)]["phone"] is None
    # in order, a later subscription replaces an earlier one (and is notified)
    latest = grant_event(person, "shop-a", "sub-latest", accepted_at="2026-12-22T11:00:00+00:00")
    assert post(w, "/phone-visibility/events", latest).json()["status"] == "granted"
    assert grant_of(w, person, "shop-a").subscription_ref == "sub-latest"
    assert w.db.query(Notification).filter(Notification.user_id == person.id).count() == 2


# ----------------------------- CVW-05: the notification -----------------------------

def test_cvw05_a_grant_and_its_notification_are_one_transaction_filed_once(door):
    w = door
    person = w.user("Nasra Ahmed")
    event = grant_event(person, "shop-a", shop_name="Mama Njeri   Groceries")
    for _ in range(3):                                                    # delivered again and again
        assert post(w, "/phone-visibility/events", event).json()["status"] == "granted"
    rows = w.db.query(Notification).filter(Notification.user_id == person.id).all()
    assert len(rows) == 1
    n = rows[0]
    assert n.kind == cv.KIND_PHONE_VISIBILITY and n.link == "/account/phone-visibility" and n.read_at is None
    assert n.title == "Mama Njeri Groceries can now see your phone number"
    body = n.body.lower()
    assert "full phone number" in body and "unsubscribe" in body and "block" in body and "at any time" in body
    assert person.phone not in n.title + n.body and not re.search(r"\d{4,}", n.title + n.body)
    g = grant_of(w, person, "shop-a")
    assert (g.state, g.subscription_ref, g.notice_version) == (ACTIVE, event["subscription_ref"], NOTICE)
    assert g.granted_at is not None and g.accepted_at is not None and g.party_name == "Mama Njeri Groceries"
    # the person reads it in their own inbox, through the existing inbox API
    inbox = w.client.get("/api/v1/notifications", headers=w.h(person))
    assert [i["kind"] for i in inbox.json()] == ["phone_visibility"]
    # somebody Weespas does not know: no grant, no notification
    ghost = grant_event(person, "shop-a", user_uuid=str(uuid.uuid4()))
    assert post(w, "/phone-visibility/events", ghost).json()["status"] == "recipient-unknown"
    assert w.db.query(PhoneVisibilityGrant).count() == 1 and w.db.query(Notification).count() == 1


def test_cvw05_the_rule_change_is_told_once_and_grants_nothing(door):
    w = door
    person = w.user("Old Follower")
    event = {"event": "commerce.phone_visibility", "kind": "rule_change", "event_id": f"pv-change:{NOTICE}:{person.id}",
             "user_uuid": str(person.id)}
    for _ in range(2):
        assert post(w, "/phone-visibility/events", event).json()["status"] == "noted"
    rows = w.db.query(Notification).filter(Notification.user_id == person.id).all()
    assert len(rows) == 1 and rows[0].link == "/account/phone-visibility"
    assert "cannot see it unless you agree" in rows[0].body and "unfollow" in rows[0].body
    assert w.db.query(PhoneVisibilityGrant).count() == 0
    assert contacts(w, "shop-a", full=[(person, "any")])[0][str(person.id)]["phone"] is None


# ----------------------------- CVW-06: blocks -----------------------------

def test_cvw06_blocking_in_a_conversation_ends_the_grant_at_once_and_refuses_a_new_one(door):
    w = door
    a = w.commerce.shop("shop-a", "Duka A")
    w.commerce.shop("shop-b", "Duka B")
    person = w.user("Nasra Ahmed")
    ref_a, ref_b = granted(w, person, "shop-a"), granted(w, person, "shop-b")
    cid = w.conversation(person, a)
    r = w.client.post(f"{API}/me/conversations/{cid}/block", headers=w.h(person))
    assert r.status_code == 200 and r.json()["blocked_by_me"] is True
    assert grant_of(w, person, "shop-a").state == BLOCKED and grant_of(w, person, "shop-a").ended_at is not None
    items, raw = contacts(w, "shop-a", masked=[], full=[(person, ref_a)])                 # the shop's next read
    assert items[str(person.id)]["phone"] is None and person.phone not in raw
    assert contacts(w, "shop-b", full=[(person, ref_b)])[0][str(person.id)]["phone"] == person.phone   # B: untouched
    # no silent re-subscription: a new grant is refused, nothing is recorded, nobody is notified
    before = w.db.query(Notification).count()
    again = post(w, "/phone-visibility/events", grant_event(person, "shop-a"))
    assert again.json()["status"] == "blocked"
    assert grant_of(w, person, "shop-a").state == BLOCKED and w.db.query(Notification).count() == before
    state = post(w, "/phone-visibility/state", {"user_uuid": str(person.id), "shop_ids": ["shop-a"]}).json()
    assert state["states"] == {"shop-a": {"state": BLOCKED, "subscription_ref": None}}
    # unblocking does not bring the old grant back …
    r = w.client.post(f"{API}/me/conversations/{cid}/unblock", headers=w.h(person))
    assert r.status_code == 200 and grant_of(w, person, "shop-a").state == WITHDRAWN
    assert contacts(w, "shop-a", full=[(person, ref_a)])[0][str(person.id)]["phone"] is None
    # … a new subscription with a new notice does
    new_ref = granted(w, person, "shop-a")
    assert contacts(w, "shop-a", full=[(person, new_ref)])[0][str(person.id)]["phone"] == person.phone


def test_cvw06_a_shop_can_be_blocked_directly_before_or_after_subscribing(door):
    w = door
    a = w.commerce.shop("shop-a", "Duka A")
    person = w.user("Nasra Ahmed")
    # blocked BEFORE any subscription: the grant is refused from the start
    r = w.client.put(f"{API}/me/blocks/never-followed-shop", headers=w.h(person))
    assert r.status_code == 200 and r.json() == {"shop_id": "never-followed-shop", "kind": "block", "blocked": True}
    assert post(w, "/phone-visibility/events", grant_event(person, "never-followed-shop")).json()["status"] == "blocked"
    # blocked AFTER subscribing — from "who can see my number", no conversation needed; an open conversation ends
    ref = granted(w, person, a)
    cid = w.conversation(person, a)
    assert w.client.put(f"{API}/me/blocks/{a}", headers=w.h(person)).status_code == 200
    assert w.client.put(f"{API}/me/blocks/{a}", headers=w.h(person)).status_code == 200           # idempotent
    assert grant_of(w, person, a).state == BLOCKED
    assert contacts(w, a, full=[(person, ref)])[0][str(person.id)]["phone"] is None
    mine = w.client.get(f"{API}/me/blocks", headers=w.h(person)).json()["blocks"]
    assert sorted(b["shop_id"] for b in mine) == sorted([a, "never-followed-shop"])
    assert w.say(person, cid, "hello?").status_code == 403                                        # blocked both ways
    assert w.client.get(f"{API}/me/conversations", headers=w.h(person)).json()["conversations"][0]["state"] == "ended"
    # unblock (the existing route): withdrawn, not active
    assert w.client.delete(f"{API}/me/blocks/{a}", headers=w.h(person)).status_code == 204
    assert grant_of(w, person, a).state == WITHDRAWN
    assert contacts(w, a, full=[(person, ref)])[0][str(person.id)]["phone"] is None
    # nobody blocks for somebody else: the route acts for the signed-in person only
    other = w.user("Grace Kariuki")
    other_ref = granted(w, other, a)
    w.client.put(f"{API}/me/blocks/{a}", headers=w.h(person))
    assert contacts(w, a, full=[(other, other_ref)])[0][str(other.id)]["phone"] == other.phone
    assert w.client.put(f"{API}/me/blocks/{a}").status_code == 401


def test_cvw06_the_shops_own_block_of_a_customer_is_not_the_customers_withdrawal(door):
    """A SHOP blocking a customer ends the conversation; it is not the customer's decision about their number —
    the grant is the customer's to withdraw. (The shop's members still see the number of a subscriber they blocked;
    the customer can unsubscribe or block the shop at any time.)"""
    w = door
    a = w.commerce.shop("shop-a", "Duka A")
    member, person = w.user("Member A"), w.user("Nasra Ahmed")
    w.commerce.member(a, member)
    ref = granted(w, person, a)
    cid = w.conversation(person, a)
    assert w.client.post(f"{API}/shops/{a}/conversations/{cid}/block", headers=w.h(member)).status_code == 200
    assert grant_of(w, person, a).state == ACTIVE
    assert contacts(w, a, full=[(person, ref)])[0][str(person.id)]["phone"] == person.phone


# ----------------------------- CVW-07: the retired setting -----------------------------

def test_cvw07_the_retired_account_setting_releases_nothing_and_cannot_be_set(door):
    w = door
    a = w.commerce.shop("shop-a", "Duka A")
    on = w.user("Had It On", share_phone=True)            # a row as the rule of 2026-12-17 left it
    off = w.user("Had It Off")
    for person in (on, off):
        items, raw = contacts(w, a, masked=[], full=[(person, "sub-x")])
        assert items[str(person.id)]["phone"] is None and person.phone not in raw
        items, raw = contacts(w, a, masked=[person])
        assert items[str(person.id)]["phone"] is None and person.phone not in raw
        doc = w.client.get(f"{API}/me/settings", headers=w.h(person)).json()
        assert "share_phone_with_shops" not in doc and "share_phone_with_shops" not in doc["defaults"]
        assert doc["phone_visibility"]["screen"] == "/account/phone-visibility"
        r = w.client.put(f"{API}/me/settings", json={"share_phone_with_shops": True}, headers=w.h(person))
        assert r.status_code == 422
    # each is exposed exactly when — and only when — a notice is accepted for a subscription
    ref = granted(w, off, a)
    assert contacts(w, a, full=[(off, ref)])[0][str(off.id)]["phone"] == off.phone
    assert contacts(w, a, full=[(on, ref)])[0][str(on.id)]["phone"] is None
    # no code of the service READS or WRITES the column any more (only the model declares it)
    import ast
    from pathlib import Path
    root = Path(cv.__file__).resolve().parents[1]
    touching = []
    for path in root.rglob("*.py"):
        if {"tests", "migrations"} & set(path.parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr == "share_phone_with_shops":
                touching.append(path.relative_to(root).as_posix())
    assert touching == []


# ----------------------------- CVW-08: no number is written anywhere -----------------------------

def test_cvw08_no_number_reaches_a_log_a_notification_or_any_table_but_users(door, caplog):
    w = door
    a = w.commerce.shop("shop-a", "Duka A")
    person = w.user("Nasra Ahmed")
    ref = granted(w, person, a)
    contacts(w, a, masked=[person], full=[(person, ref)])
    post(w, "/phone-visibility/state", {"user_uuid": str(person.id), "shop_ids": [a]})
    w.client.put(f"{API}/me/blocks/{a}", headers=w.h(person))
    contacts(w, a, masked=[person], full=[(person, ref)])
    w.client.delete(f"{API}/me/blocks/{a}", headers=w.h(person))
    masked = mask_for_shop(person.phone)
    records = [r for r in caplog.records if not r.name.startswith("sqlalchemy")]      # (statement echo, if any, is
    logged = " ".join(f"{r.getMessage()} {r.args}" for r in records)                  # the database's own log)
    assert records and person.phone not in logged and masked not in logged and person.phone[-7:] not in logged
    elsewhere = "\n".join(line for line in every_row_text(w.db).splitlines() if not line.startswith("users|"))
    assert person.phone not in elsewhere and masked not in elsewhere and person.phone[-7:] not in elsewhere


# ----------------------------- CVW-09: the direct block is bounded -----------------------------

def test_cvw09_the_direct_block_is_validated_and_bounded_and_a_mute_is_not_a_block(door, monkeypatch):
    w = door
    a = w.commerce.shop("shop-a", "Duka A")
    person = w.user("Nasra Ahmed")
    for bad in ("x" * 65, "shop a", "shop;a", "-shop"):
        assert w.client.put(f"{API}/me/blocks/{bad}", headers=w.h(person)).status_code == 422
    assert w.db.query(PhoneVisibilityGrant).count() == 0
    # a mute silences the shop's prompts; it withdraws nothing
    ref = granted(w, person, a)
    cid = w.conversation(person, a)
    assert w.client.post(f"{API}/me/conversations/{cid}/mute", headers=w.h(person)).status_code == 200
    assert grant_of(w, person, a).state == ACTIVE
    assert contacts(w, a, full=[(person, ref)])[0][str(person.id)]["phone"] == person.phone
    # bounded: the engineering default is 60 an hour (shopfloor/config.py block_user, derived there)
    assert sf_config.LIMIT_DEFAULTS["block_user"][0] == sf_config.Limit(60, 3600)
    monkeypatch.setenv("SHOPFLOOR_LIMIT_BLOCK_USER", "3/3600")
    other = w.user("Busy Blocker")
    codes = [w.client.put(f"{API}/me/blocks/shop-{i}", headers=w.h(other)).status_code for i in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    assert w.db.query(PhoneVisibilityGrant).filter(PhoneVisibilityGrant.user_id == other.id).count() == 3


# ----------------------------- CVW-10 the signed statement (hardening 2026-12-23) -----------------------------
# Commerce's database records a subscription's confirmation only with the API's SIGNED STATEMENT of what Weespas
# recorded (commerce/core/rls_contact_visibility.py; verified there by pe_auth.statement). Here: the door returns it
# for exactly what was recorded — and for nothing else.

@pytest.fixture
def signed_door(door):
    from PE.ops.db import assertions as A
    from PE.weespas.core import db_assertions
    signer, public_pem = A.generate_signer("cvw-weespas-api", A.ISSUER_WEESPAS_API)
    db_assertions.override(document=signer)
    try:
        yield door, public_pem
    finally:
        db_assertions.override()


def _claims(jws: str, public_pem: str) -> tuple[dict, dict]:
    import jwt
    from PE.ops.db import assertions as A
    header = jwt.get_unverified_header(jws)
    claims = jwt.decode(jws, public_pem, algorithms=["RS256"], audience=A.AUD_COMMERCE)
    return header, claims


def test_cvw10_a_recorded_grant_answers_with_a_statement_naming_exactly_it(signed_door):
    from PE.ops.db import assertions as A
    (w, public_pem) = signed_door
    person = w.user("Signed Follower")
    ref = str(uuid.uuid4())
    r = post(w, "/phone-visibility/events", grant_event(person, "shop-a", ref))
    assert r.status_code == 200 and r.json()["status"] == "granted"
    header, claims = _claims(r.json()["statement"], public_pem)
    assert header["typ"] == A.STATEMENT_TYPE and header["kid"] == "cvw-weespas-api" + A.PHONE_VISIBILITY_KID_SUFFIX
    assert claims["iss"] == A.ISSUER_WEESPAS_API and claims["pur"] == A.PURPOSE_PHONE_VISIBILITY
    assert (claims["sub"], claims["pvk"], claims["shp"], claims["ref"], claims["nv"]) == (
        str(person.id), "granted", "shop-a", ref, NOTICE)
    assert (claims["gen"], claims["biz"]) == (0, "biz-a") and len(claims["jti"]) >= 16
    assert "cnf" not in claims and claims["exp"] - claims["iat"] <= 300
    # no number, no name in it
    assert person.phone not in r.text and "Signed Follower" not in r.json()["statement"]


def test_cvw10_the_rule_change_answers_with_its_statement(signed_door):
    (w, public_pem) = signed_door
    person = w.user("Told Follower")
    event = {"event": "commerce.phone_visibility", "kind": "rule_change", "event_id": f"pv-change:{NOTICE}:{person.id}",
             "user_uuid": str(person.id)}
    body = post(w, "/phone-visibility/events", event).json()
    assert body["status"] == "noted"
    _, claims = _claims(body["statement"], public_pem)
    assert (claims["sub"], claims["pvk"]) == (str(person.id), "rule_change") and "ref" not in claims


def test_cvw10_nothing_recorded_means_no_statement(signed_door):
    (w, _) = signed_door
    person = w.user("Blocking Follower")
    assert w.client.put(f"{API}/me/blocks/shop-b", headers=w.h(person)).status_code == 200
    blocked = post(w, "/phone-visibility/events", grant_event(person, "shop-b")).json()
    assert blocked["status"] == "blocked" and "statement" not in blocked
    gone = post(w, "/phone-visibility/events", {"event": "commerce.phone_visibility", "kind": "withdrawn",
                                                "event_id": "pv-withdraw:x", "user_uuid": str(person.id),
                                                "shop_id": "shop-b"}).json()
    assert gone["status"] == "withdrawn" and "statement" not in gone
    ghost = grant_event(type("U", (), {"id": uuid.uuid4()})(), "shop-a")
    unknown = post(w, "/phone-visibility/events", ghost).json()
    assert unknown["status"] == "recipient-unknown" and "statement" not in unknown


def test_cvw10_without_the_api_key_the_grant_is_recorded_but_unsigned(door):
    """A process without the weespas-api key (a worker; an unconfigured key): Weespas still records the grant and the
    notification, but signs nothing — Commerce then keeps the subscription unconfirmed (fail closed)."""
    from PE.weespas.core import db_assertions
    db_assertions.override(document=None)
    try:
        w = door
        person = w.user("Unsigned Follower")
        body = post(w, "/phone-visibility/events", grant_event(person, "shop-a")).json()
        assert body["status"] == "granted" and "statement" not in body
    finally:
        db_assertions.override()


def test_cvw10_a_grant_without_its_generation_or_business_is_refused(signed_door):
    """M17 closure 2026-12-24: Weespas never signs a proof that does not bind the grant generation and the business."""
    (w, _pem) = signed_door
    person = w.user("Unbound Follower")
    for missing in ("grant_generation", "business_id"):
        event = grant_event(person, "shop-a")
        event.pop(missing)
        r = post(w, "/phone-visibility/events", event)
        assert r.status_code == 422, (missing, r.status_code, r.text)
