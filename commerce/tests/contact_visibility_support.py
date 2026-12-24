"""Harness of the contact-visibility suites (Owner direction of 2026-12-22): a stand-in for Weespas's INTERNAL door
(weespas/routers/internal_commerce.py — ``/contacts``, ``/phone-visibility/events``, ``/phone-visibility/state``),
installed in place of the one function that performs the HTTP call (``weespas_client._internal_post``). Everything
of Commerce on both sides of that call is the real code.

The stand-in keeps the door's CONTRACT — the paths, the closed payloads, the status words, the rules of
weespas/services/contact_visibility.py (a grant belongs to ONE subscription; a block refuses and ends grants; a
notification is filed once per event id) — and masks with the REAL function: ``weespas/services/phone_masking.py`` is
loaded from its file (it has no dependency), so a number is never masked by a second implementation. The real door
and the real grants table are exercised by weespas/tests/test_contact_visibility.py; both services together by the
browser journey weespas-frontend/e2e/contact-visibility.e2e.cjs.

Weespas's SIGNED STATEMENT (hardening 2026-12-23): a ``granted`` / ``noted`` answer carries the statement the real
door signs with the Weespas API key (weespas/core/db_assertions.py ``phone_visibility_statement``), made here with ONE
test key per process (``weespas_api_test_key``) whose public half tests/operations_pg_support.py registers in every
disposable database it builds — so on PostgreSQL the consent guard verifies a real signature. ``statements = False``
stands in for a Weespas that answers without one (an older release, a process without the key).

Synthetic people only.
"""
from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import Optional

_MASKING = Path(__file__).resolve().parents[2] / "weespas" / "services" / "phone_masking.py"
_spec = importlib.util.spec_from_file_location("pe_weespas_phone_masking", _MASKING)
masking = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(masking)
mask_for_shop = masking.mask_for_shop

ACTIVE, WITHDRAWN, BLOCKED = "active", "withdrawn", "blocked"

_TEST_KEY: list = []


def weespas_api_test_key():
    """(Signer, public PEM) of the stand-in Weespas API's phone-visibility key — one per test process."""
    if not _TEST_KEY:
        from PE.ops.db import assertions as A
        _TEST_KEY.extend(A.generate_signer("test-weespas-api" + A.PHONE_VISIBILITY_KID_SUFFIX, A.ISSUER_WEESPAS_API,
                                           lifetime_s=120, bits=2048))
    return _TEST_KEY[0], _TEST_KEY[1]


def statement(kind: str, user: str, **claims) -> str:
    """What the real door returns with ``granted`` / ``noted`` (weespas/core/db_assertions.py)."""
    from PE.ops.db import assertions as A
    signer, _ = weespas_api_test_key()
    return signer.statement(audience=A.AUD_COMMERCE, purpose=A.PURPOSE_PHONE_VISIBILITY, subject=user,
                            extra={"pvk": kind, **claims})


class FakeWeespas:
    def __init__(self):
        self.users: dict[str, dict] = {}                 # uuid → {"name", "phone"}
        self.grants: dict[tuple[str, str], dict] = {}    # (user, shop) → {"state", "ref", "version"}
        self.notifications: list[dict] = []              # {"user", "kind", "event_id", "shop_name"}
        self.calls: list[tuple[str, dict]] = []
        self.down = False                                # True: Weespas does not answer
        self.down_paths: set[str] = set()                # … for these paths only
        self.statements = True                           # False: answers carry no signed statement
        self._lock = threading.Lock()

    # ---- the suite's own handles (what a person does IN Weespas) ----
    def person(self, uuid: str, name: str, phone: str) -> None:
        self.users[uuid] = {"name": name, "phone": phone}

    def block(self, user: str, shop: str) -> None:
        with self._lock:
            row = self.grants.setdefault((user, shop), {"state": BLOCKED, "ref": None, "version": None})
            row["state"] = BLOCKED

    def unblock(self, user: str, shop: str) -> None:
        with self._lock:
            row = self.grants.get((user, shop))
            if row is not None and row["state"] == BLOCKED:
                row["state"] = WITHDRAWN

    def grant(self, user: str, shop: str) -> Optional[dict]:
        """{"state", "ref", "version"} of a grant (None: no row) — without the stand-in's own bookkeeping."""
        row = self.grants.get((user, shop))
        return {k: row[k] for k in ("state", "ref", "version")} if row else None

    def state(self, user: str, shop: str) -> Optional[str]:
        row = self.grants.get((user, shop))
        return row["state"] if row else None

    def notified(self, user: str, kind: Optional[str] = None) -> list[dict]:
        return [n for n in self.notifications if n["user"] == user and (kind is None or n["kind"] == kind)]

    def asked(self, path: str) -> list[dict]:
        return [payload for p, payload in self.calls if p == path]

    # ---- the door ----
    def post(self, path: str, payload: dict) -> Optional[dict]:
        with self._lock:
            self.calls.append((path, payload))
            if self.down or path in self.down_paths:
                return None
            if path == "/phone-visibility/events":
                return self._event(payload)
            if path == "/phone-visibility/state":
                return self._state(payload)
            if path == "/contacts":
                return self._contacts(payload)
        raise AssertionError(f"Commerce called an unknown internal path: {path}")

    def _notify(self, user: str, kind: str, event_id: str, shop_name: Optional[str]) -> None:
        if not any(n["event_id"] == event_id for n in self.notifications):
            self.notifications.append({"user": user, "kind": kind, "event_id": event_id, "shop_name": shop_name})

    def _event(self, e: dict) -> dict:
        allowed = {"event", "kind", "event_id", "user_uuid", "shop_id", "shop_name", "subscription_ref",
                   "grant_generation", "business_id",
                   "notice_version", "accepted_at"}
        assert set(e) <= allowed and e["event"] == "commerce.phone_visibility", e     # the closed model
        user, kind = e["user_uuid"], e["kind"]
        if kind == "rule_change":
            if user not in self.users:
                return {"event_id": e["event_id"], "status": "recipient-unknown"}
            self._notify(user, kind, e["event_id"], None)
            return self._signed({"event_id": e["event_id"], "status": "noted"}, "rule_change", user)
        key = (user, e["shop_id"])
        row = self.grants.get(key)
        if kind == "granted":
            assert e.get("subscription_ref") and e.get("notice_version") and e.get("accepted_at"), e
            if user not in self.users:
                return {"event_id": e["event_id"], "status": "recipient-unknown"}
            if row is not None and row["state"] == BLOCKED:
                return {"event_id": e["event_id"], "status": "blocked"}
            if (row is not None and row["state"] == ACTIVE and row["ref"] != e["subscription_ref"]
                    and e["accepted_at"] < row.get("accepted_at", "")):
                return {"event_id": e["event_id"], "status": "superseded"}       # a late report of an older subscription
            self.grants[key] = {"state": ACTIVE, "ref": e["subscription_ref"], "version": e["notice_version"],
                                "accepted_at": e["accepted_at"]}
            self._notify(user, kind, e["event_id"], e.get("shop_name"))
            return self._signed({"event_id": e["event_id"], "status": "granted"}, "granted", user,
                                shp=e["shop_id"], ref=e["subscription_ref"], nv=e["notice_version"],
                                gen=e["grant_generation"], biz=e["business_id"])
        assert kind == "withdrawn", e
        if row is not None and row["state"] == ACTIVE and e.get("subscription_ref") in (None, row["ref"]):
            row["state"] = WITHDRAWN
        return {"event_id": e["event_id"], "status": "withdrawn"}

    def _signed(self, answer: dict, kind: str, user: str, **claims) -> dict:
        if self.statements:
            answer["statement"] = statement(kind, user, **claims)
        return answer

    def _state(self, body: dict) -> dict:
        assert set(body) == {"user_uuid", "shop_ids"} and 1 <= len(body["shop_ids"]) <= 200, body
        out = {}
        for shop in body["shop_ids"]:
            row = self.grants.get((body["user_uuid"], shop))
            if row is not None:
                out[shop] = {"state": row["state"],
                             "subscription_ref": row["ref"] if row["state"] == ACTIVE else None}
        return {"user_uuid": body["user_uuid"], "states": out}

    def _contacts(self, body: dict) -> dict:
        assert set(body) == {"shop_id", "masked", "full"}, body
        assert len(body["masked"]) <= 100 and len(body["full"]) <= 100, "more than 100 subjects in one call"
        shop = body["shop_id"]
        masked = set(body["masked"])
        full = {s["uuid"]: s["subscription_ref"] for s in body["full"]}
        items = []
        for uuid in dict.fromkeys(list(body["masked"]) + list(full)):
            person = self.users.get(uuid)
            if person is None:
                continue
            row = self.grants.get((uuid, shop))
            granted = (uuid in full and row is not None and row["state"] == ACTIVE and row["ref"] == full[uuid])
            items.append({"uuid": uuid, "display_name": person["name"],
                          "phone_masked": mask_for_shop(person["phone"]) if uuid in masked else None,
                          "phone": person["phone"] if granted else None})
        return {"items": items}


def install(monkeypatch_or_none=None) -> FakeWeespas:
    """Put a FakeWeespas behind ``weespas_client._internal_post``. With pytest's ``monkeypatch`` it is undone at the
    end of the test; without it the caller restores ``weespas_client._internal_post`` itself."""
    from PE.commerce.services import weespas_client
    fake = FakeWeespas()
    if monkeypatch_or_none is not None:
        monkeypatch_or_none.setattr(weespas_client, "_internal_post", fake.post)
    else:
        weespas_client._internal_post = fake.post
    return fake
