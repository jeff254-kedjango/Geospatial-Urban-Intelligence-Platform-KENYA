"""Who may act for a shop: asked of COMMERCE, per action (commerce/routers/shop_floor.py). Weespas holds no
membership, no role and no permission of its own — there is no second permission system.

The path (the WP-C11 discovery pattern): for the signed-in Weespas user this mints a short-lived Commerce token
(``sub`` = the user, the request's device session ``sid`` and account epoch ``ae``, role ``user``; the single scope
``shop-floor:authority``, which opens nothing but that door) and calls ONE authority route with it. Commerce verifies
the token, asks the session authority about the session, resolves the caller's membership in the path's shop and
evaluates the route's declared permission. The token exists only in this function's local variable.

FAIL CLOSED: anything but a 200 with the expected, self-consistent document — a refusal (403 / 404), a timeout, an
unreachable or erroring Commerce, a malformed answer, a session without a device session — is "not authorised".
``Denied.reason`` says which, with a fixed code and never a credential.

Caching: a READ authority (presence / profile / conversations — non-sensitive, polled every second by an open
console — and call management, polled with every call signal) is reused for ``authority_cache_s`` (default 3 s) per
(user, session, shop, permission). An ACTION authority (reply / prompt / call answer / attachment / customer control)
is never cached: Commerce decides, and attributes, every one.

After every answer the member's DATABASE authority follows it (H13-SF, 2026-12-19): an "allowed" opens the matching
right in the shop in the request's VERIFIED database principal (core/db_context.py ``sfa`` — signed by this process,
verified by PostgreSQL, bound to the transaction it is presented in); a refusal closes it. Nothing is written: the
former self-maintained grant rows (sf_member_grants), which a member's own transaction could insert for itself, are no
longer a source of authority (the table is owner-only, migration a5b6c7d8e9f0).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from PE.weespas.core import db_context
from PE.weespas.core.config import settings
from PE.weespas.services import outbound
from PE.weespas.services.auth_service import create_commerce_token, current_sid
from PE.weespas.shopfloor import config as cfg

FORMAT = "pe-commerce-shop-floor-authority/1"
PRESENCE, PROFILE, CONVERSATIONS, REPLY, PROMPT, CALL = "presence", "profile", "conversations", "reply", "prompt", "call"
CALL_MANAGE, ATTACHMENT, CONTROL = "call-manage", "attachment", "control"
# capability → (HTTP method, Commerce permission, the database right it opens)
#
# M13 / H13-SF (AC-13H-4, gap register SF-4): the nine shop-floor capabilities are DISTINCT — conversation read,
# reply, customer prompt, customer profile, call answer / manage, presence, attachments, customer controls (block,
# end a conversation) and platform moderation (Weespas staff: service.reports_queue / sf_moderator(), never a shop
# membership). Each shop capability is its own Commerce permission and opens its own database right; read-only
# authority (``read``) opens no write: not a reply, a prompt, a call state change, an attachment or a customer control.
# Presence (Redis) and the profile (the customer's own users row, read by this process) have no shop-floor row, so
# they open no database right: Weespas enforces them, Commerce decides them.
CAPABILITIES: dict[str, tuple[str, str, Optional[str]]] = {
    PRESENCE: ("GET", "customers.presence.read", None),
    PROFILE: ("GET", "customers.profile.read", None),
    CONVERSATIONS: ("GET", "customers.conversation.read", "read"),
    REPLY: ("POST", "customers.conversation.reply", "reply"),
    PROMPT: ("POST", "customers.prompt.send", "prompt"),
    CALL: ("POST", "customers.call.answer", "answer"),
    # polled with every call signal: a READ-style (cached, unattributed) authority — the accept is the attributed act
    CALL_MANAGE: ("GET", "customers.call.manage", "manage"),
    ATTACHMENT: ("POST", "customers.attachment.send", "attach"),
    CONTROL: ("POST", "customers.control.manage", "control"),
}
TOKEN_TTL_S = 30
# the ONE scope of the token minted for the authority door: it opens nothing else in Commerce
AUTHORITY_SCOPE = "shop-floor:authority"

NOT_MEMBER, NOT_PERMITTED, UNAVAILABLE, NO_SESSION, NOT_FOUND = (
    "not-a-member", "permission-denied", "commerce-unavailable", "session-not-bound", "shop-not-found")


class Denied(Exception):
    """Not authorised (``reason`` — a fixed code). ``unavailable``: Commerce could not be asked (503, not 403)."""

    def __init__(self, reason: str, *, unavailable: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.unavailable = unavailable


@dataclass(frozen=True)
class ShopIdentity:
    shop_id: str
    name: str
    avatar_url: Optional[str]
    development_data: Optional[bool]

    def as_dict(self) -> dict:
        return {"shop_id": self.shop_id, "name": self.name, "avatar_url": self.avatar_url,
                "development_data": self.development_data}


@dataclass(frozen=True)
class Authority:
    shop: ShopIdentity
    capability: str
    role: str
    role_title: str


def _session() -> requests.Session:
    s = requests.Session()
    adapter = HTTPAdapter(max_retries=Retry(total=0, connect=0, read=False, redirect=0, status=0, other=0,
                                            raise_on_redirect=False, raise_on_status=False))
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    s.trust_env = False
    return s


_http = _session()
_cache: dict[tuple, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _call(user, method: str, path: str) -> dict:
    """One request to Commerce as ``user``; the JSON document of a 200. Raises Denied."""
    sid = current_sid(user)
    if not sid:
        raise Denied(NO_SESSION)
    token = create_commerce_token(str(user.id), "user", scopes=[AUTHORITY_SCOPE], epoch=int(user.auth_epoch or 0),
                                  sid=sid, ttl_seconds=TOKEN_TTL_S)
    timeout = float(settings.commerce_read_timeout_s)
    try:
        resp = outbound.send(outbound.COMMERCE, _http.request, method, f"{settings.commerce_public_url}{path}",
                             headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                             timeout=(min(timeout, 2.0), timeout), allow_redirects=False)
    except requests.RequestException:
        raise Denied(UNAVAILABLE, unavailable=True) from None
    finally:
        del token
    if resp.status_code == 404:
        raise Denied(NOT_MEMBER)
    if resp.status_code == 403:
        raise Denied(NOT_PERMITTED)
    if resp.status_code != 200:
        # 401 (Commerce refused the session), 5xx, a redirect: not an answer about the membership
        raise Denied(UNAVAILABLE, unavailable=True)
    try:
        doc = resp.json()
    except ValueError:
        raise Denied(UNAVAILABLE, unavailable=True) from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or not isinstance(doc.get("shop"), dict):
        raise Denied(UNAVAILABLE, unavailable=True)
    return doc


def _shop(doc: dict, shop_id: str) -> ShopIdentity:
    shop = doc["shop"]
    name, dev = shop.get("name"), shop.get("development_data")
    if str(shop.get("shop_id")) != str(shop_id) or not isinstance(name, str) or not name:
        raise Denied(UNAVAILABLE, unavailable=True)       # an answer about another shop is no answer
    avatar = shop.get("avatar_url")
    return ShopIdentity(str(shop_id), name[:160], avatar if isinstance(avatar, str) else None,
                        dev if isinstance(dev, bool) else None)


def _path(shop_id: str, tail: str) -> str:
    from PE.weespas.services.commerce_read_client import one_path_segment
    if not one_path_segment(str(shop_id)):
        raise Denied(NOT_FOUND)             # "." / "..": no shop — and it would address another Commerce route
    return f"/api/v1/shops/{quote(str(shop_id), safe='')}/shop-floor/{tail}"


def shop_context(user, shop_id: str) -> ShopIdentity:
    """The PUBLISHED identity of a discoverable shop, for a customer — read through the existing public discovery
    contract (pe-commerce-discovery/1, services/commerce_discovery_client.py: its token, its allow-list). Raises
    Denied(NOT_FOUND) for a shop that is not discoverable. Cached 60 s per shop (published data, the same for all)."""
    from PE.weespas.services import commerce_discovery_client as discovery
    key = ("context", str(shop_id))
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    try:
        doc = discovery.discovery_get("shop", str(user.id), sid=current_sid(user), epoch=int(user.auth_epoch or 0),
                                      shop_id=str(shop_id))
    except discovery.CommerceDiscoveryError as exc:
        if exc.reason == discovery.NO_SESSION:
            raise Denied(NO_SESSION) from None
        if exc.reason == discovery.REFUSED and exc.status == 404:
            raise Denied(NOT_FOUND) from None
        raise Denied(UNAVAILABLE, unavailable=True) from None
    card = doc.get("shop") if isinstance(doc, dict) else None
    if not isinstance(card, dict) or str(card.get("shop_id")) != str(shop_id) or not card.get("name"):
        raise Denied(UNAVAILABLE, unavailable=True)
    media = card.get("media") if isinstance(card.get("media"), dict) else {}
    provenance = card.get("provenance") if isinstance(card.get("provenance"), dict) else {}
    dev = provenance.get("development_data")
    avatar = media.get("avatar_url")
    identity = ShopIdentity(str(shop_id), str(card["name"])[:160], avatar if isinstance(avatar, str) else None,
                            dev if isinstance(dev, bool) else None)
    with _cache_lock:
        _cache[key] = (now + 60.0, identity)
    return identity


def verify(db, user, shop_id: str, capability: str) -> Authority:
    """Is ``user`` an authorised member of ``shop_id`` holding ``capability`` NOW? Raises Denied. Maintains the
    member's database grant in ``db`` (flushed; the caller commits — on a refusal too, so the access closes)."""
    method, permission, right = CAPABILITIES[capability]
    cacheable = method == "GET"
    key = (str(user.id), current_sid(user), str(shop_id), capability)
    now = time.monotonic()
    if cacheable:
        with _cache_lock:
            hit = _cache.get(key)
        if hit and hit[0] > now:
            if isinstance(hit[1], Denied):
                raise hit[1]
            _grant(db, user, shop_id, right)
            return hit[1]
    try:
        doc = _call(user, method, _path(shop_id, f"authority/{capability}"))
        if doc.get("permission") != permission or doc.get("outcome") != "allowed":
            raise Denied(UNAVAILABLE, unavailable=True)
        authority = Authority(_shop(doc, shop_id), capability, str(doc.get("role") or ""),
                              str(doc.get("role_title") or "Staff")[:64])
    except Denied as exc:
        if not exc.unavailable:
            # Commerce said no: the database access closes now — all of it when the person is not a member
            if exc.reason == NOT_MEMBER:
                _close(db, user, shop_id, None)
            elif right is not None:
                _close(db, user, shop_id, right)
            if cacheable and cfg.authority_cache_s() > 0:
                with _cache_lock:
                    _cache[key] = (now + cfg.authority_cache_s(), exc)
        raise
    if cacheable and cfg.authority_cache_s() > 0:
        with _cache_lock:
            _cache[key] = (now + cfg.authority_cache_s(), authority)
            if len(_cache) > 20_000:
                for k in [k for k, v in _cache.items() if v[0] <= now]:
                    _cache.pop(k, None)
    _grant(db, user, shop_id, right)
    return authority


def _grant(db, user, shop_id: str, right: Optional[str]) -> None:
    """Open ``right`` in ``shop_id`` for this member — in the request's verified database principal (the shop floor's
    row security reads it from the assertion, security.py). Called only after Commerce answered "allowed"."""
    if right is None:
        return
    principal = db_context.current(db)
    if principal.kind != db_context.KIND_USER or principal.user_id != str(user.id):
        return                      # no user principal on this session (SQLite / no row security): nothing to open
    db_context.bind(db, db_context.with_shop_right(principal, shop_id, right))


def _close(db, user, shop_id: str, right: Optional[str]) -> None:
    """Close ``right`` (every right when None) in ``shop_id`` for this member — after Commerce refused."""
    principal = db_context.current(db)
    if principal.kind != db_context.KIND_USER or principal.user_id != str(user.id):
        return
    db_context.bind(db, db_context.without_shop_right(principal, shop_id, right))
