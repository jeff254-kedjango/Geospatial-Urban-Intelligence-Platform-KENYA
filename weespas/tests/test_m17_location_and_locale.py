"""M17-B (location consent, enforced by the server) and M17-A (the chosen language, messages in it) — Weespas side.

The real routers (routers/sessions.py, routers/me.py), service (services/location_consent.py), models and catalogue
(i18n/) on a SQLite database; the visitor's SESSION is named by a test header (the session middleware is the only
stand-in: it writes through its own engine).

    LB-1  a location without a recorded choice is refused (403 location_consent_required) and nothing is stored
    LB-2  after "Allow location" under the CURRENT notice: accepted and stored at ~1 km (2 decimals), never more
    LB-3  a choice made under an older notice does not count (422 notice_outdated); the location stays refused
    LB-4  revoking deletes the stored browser positions of the session at once; later locations are refused
    LB-5  signed in: the choice is the ACCOUNT's (another device sees it); revoking deletes every session's position
    LB-6  "Choose manually" records the area NAME only (no coordinates) and needs one; "Not now" stores nothing
    LB-4b (closure 2026-12-24) a grant and a withdrawal recorded at the same instant: the withdrawal wins
    LB-7  only the two purposes exist; the IP-derived row is never touched by a revocation (it is not device location)
    LA-1  the language an account chose is stored only from the catalogue's locales (never inferred)
    LA-2  the one-time code SMS is in the recipient's stored language; in production an UNREVIEWED translation of this
          security message is never sent (the source text is)
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.config import settings
from PE.weespas.core.database import Base, get_db
from PE.weespas.models.analytics import UserSession
from PE.weespas.models.location_consent import LocationConsentEvent
from PE.weespas.models.user import User
from PE.weespas.routers import me as me_router
from PE.weespas.routers import sessions as sessions_router
from PE.weespas.services import location_consent as LC
from PE.weespas.services import sms_service
from PE.weespas.services.auth_service import get_current_user, get_current_user_optional

API = "/api/v1"


@pytest.fixture
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    app = FastAPI()

    @app.middleware("http")
    async def session_from_header(request: Request, call_next):
        request.state.session_id = request.headers.get("X-Test-Session")
        return await call_next(request)

    def _db():
        yield db

    def _user_optional(request: Request):
        uid = request.headers.get("X-Test-User")
        return db.get(User, uid) if uid else None

    def _user(request: Request):
        from fastapi import HTTPException
        u = _user_optional(request)
        if u is None:
            raise HTTPException(status_code=401)
        return u

    app.include_router(sessions_router.router, prefix=API)
    app.include_router(me_router.router, prefix=API)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user_optional] = _user_optional
    app.dependency_overrides[get_current_user] = _user
    with TestClient(app) as client:
        yield client, db


def _session(db, user=None) -> str:
    sid = str(uuid.uuid4())
    db.add(UserSession(id=sid, session_token=uuid.uuid4().hex, user_id=user.id if user else None))
    db.commit()
    return sid


def _user(db) -> User:
    u = User(id=str(uuid.uuid4()), name="M17 Synthetic", email=f"{uuid.uuid4().hex[:10]}@m17.test",
             phone="+2541" + f"{uuid.uuid4().int % 10**8:08d}", hashed_password="x")
    db.add(u)
    db.commit()
    return u


def _consent(client, sid, decision="granted", purpose="discovery", notice=LC.NOTICE_VERSION, user=None, area=None):
    h = {"X-Test-Session": sid, **({"X-Test-User": user.id} if user else {})}
    return client.post(f"{API}/sessions/location-consent", headers=h,
                       json={"purpose": purpose, "decision": decision, "notice_version": notice, "area": area})


def _geo(client, sid, lat=-1.292066, lng=36.821946, user=None):
    h = {"X-Test-Session": sid, **({"X-Test-User": user.id} if user else {})}
    return client.post(f"{API}/sessions/geo", headers=h, json={"lat": lat, "lng": lng})


def _stored(db, sid):
    db.expire_all()
    s = db.get(UserSession, sid)
    return (s.geo_lat, s.geo_lng, s.geo_source)


def test_lb1_without_a_choice_a_location_is_refused_and_nothing_is_stored(env):
    client, db = env
    sid = _session(db)
    r = _geo(client, sid)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "location_consent_required"
    assert _stored(db, sid) == (None, None, None)


def test_lb2_after_allow_the_location_is_stored_at_about_one_kilometre(env):
    client, db = env
    sid = _session(db)
    assert _consent(client, sid).status_code == 200
    r = _geo(client, sid, lat=-1.292066, lng=36.821946)
    assert r.status_code == 200 and r.json()["precision_decimals"] == 2
    lat, lng, src = _stored(db, sid)
    assert (Decimal(lat), Decimal(lng), src) == (Decimal("-1.29"), Decimal("36.82"), "browser")


def test_lb3_a_choice_under_an_older_notice_does_not_count(env):
    client, db = env
    sid = _session(db)
    r = _consent(client, sid, notice="2020-01-01")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "notice_outdated"
    assert _geo(client, sid).status_code == 403


def test_lb4_revoking_deletes_the_stored_position_and_stops_collection(env):
    client, db = env
    sid = _session(db)
    _consent(client, sid)
    assert _geo(client, sid).status_code == 200 and _stored(db, sid)[2] == "browser"
    r = _consent(client, sid, decision="revoked")
    assert r.status_code == 200 and r.json()["positions_deleted"] == 1
    assert _stored(db, sid) == (None, None, None)
    assert _geo(client, sid).status_code == 403
    read = client.get(f"{API}/sessions/location-consent", headers={"X-Test-Session": sid}).json()
    assert read["decision"] == "revoked" and read["granted"] is False


def test_lb4b_a_grant_and_a_withdrawal_at_the_same_instant_resolve_to_the_withdrawal(env):
    from datetime import datetime, timezone
    _client, db = env
    sid, at = _session(db), datetime(2026, 12, 24, 9, 0, 0, tzinfo=timezone.utc)
    for decision, rid in (("revoked", "00000000-0000-0000-0000-000000000000"),   # sorts LAST by id
                          ("granted", "ffffffff-ffff-ffff-ffff-ffffffffffff")):  # sorts FIRST by id
        db.add(LocationConsentEvent(id=rid, subject_kind="session", subject_id=sid, purpose="discovery",
                                    decision=decision, notice_version=LC.NOTICE_VERSION, created_at=at))
    db.commit()
    assert LC.current(db, purpose="discovery", user_id=None, session_id=sid)["granted"] is False
    with pytest.raises(LC.ConsentError):
        LC.require(db, purpose="discovery", user_id=None, session_id=sid)


def test_lb5_signed_in_the_choice_is_the_accounts_and_revoking_clears_every_device(env):
    client, db = env
    person = _user(db)
    phone_session, laptop_session = _session(db, person), _session(db, person)
    _consent(client, phone_session, user=person)
    assert _geo(client, laptop_session, user=person).status_code == 200      # the account's choice, another device
    assert _geo(client, phone_session, user=person).status_code == 200
    assert _consent(client, laptop_session, decision="revoked", user=person).json()["positions_deleted"] == 2
    assert _stored(db, phone_session) == _stored(db, laptop_session) == (None, None, None)
    assert _geo(client, phone_session, user=person).status_code == 403


def test_lb6_manual_records_the_area_name_only_and_not_now_stores_nothing(env):
    client, db = env
    sid = _session(db)
    assert _consent(client, sid, decision="manual").status_code == 422            # an area is required
    assert _consent(client, sid, decision="manual", area="Kilimani, Nairobi").status_code == 200
    rows = db.query(LocationConsentEvent).filter(LocationConsentEvent.subject_id == sid).all()
    assert [(r.decision, r.area) for r in rows] == [("manual", "Kilimani, Nairobi")]
    assert _geo(client, sid).status_code == 403                                  # manual is not device location
    sid2 = _session(db)
    assert _consent(client, sid2, decision="declined").status_code == 200
    assert _geo(client, sid2).status_code == 403 and _stored(db, sid2) == (None, None, None)


def test_lb7_purposes_are_bound_and_the_ip_derived_row_is_not_device_location(env):
    client, db = env
    sid = _session(db)
    assert _consent(client, sid, purpose="advertising").status_code == 422
    _consent(client, sid, purpose="shop_insights")
    assert _geo(client, sid).status_code == 403                                  # shop_insights is not discovery
    s = db.get(UserSession, sid)
    s.geo_lat, s.geo_lng, s.geo_source = Decimal("-1.3"), Decimal("36.8"), "ip"
    db.commit()
    _consent(client, sid, decision="revoked")
    assert _stored(db, sid)[2] == "ip"                                           # untouched: network-derived


def test_la1_the_chosen_language_is_stored_only_from_the_catalogues(env):
    client, db = env
    person = _user(db)
    h = {"X-Test-User": person.id}
    assert client.get(f"{API}/me/locale", headers=h).json() == {"locale": None}
    assert client.put(f"{API}/me/locale", headers=h, json={"locale": "am-ET"}).json() == {"locale": "am-ET"}
    assert client.get(f"{API}/me/locale", headers=h).json() == {"locale": "am-ET"}
    assert client.put(f"{API}/me/locale", headers=h, json={"locale": "de-DE"}).status_code == 422
    assert client.put(f"{API}/me/locale", headers=h, json={"locale": "Kenya"}).status_code == 422
    assert client.put(f"{API}/me/locale", json={"locale": "sw-TZ"}).status_code == 401


def test_la2_the_code_sms_is_in_the_recipients_language_and_production_never_sends_an_unreviewed_one(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "development")
    sw = sms_service.otp_message("482913", 5, "sw-TZ")
    assert sw == "Nambari yako ya Weespas ni 482913. Inaisha baada ya dakika 5. Weespas haitakuuliza nambari hii kamwe."
    am = sms_service.otp_message("482913", 1, "am-ET")
    assert "482913" in am and "1 ደቂቃ" in am
    assert sms_service.otp_message("482913", 5, None).startswith("Your Weespas code is 482913.")
    monkeypatch.setattr(settings, "app_env", "production")
    assert sms_service.otp_message("482913", 5, "sw-TZ").startswith("Your Weespas code is 482913.")  # unreviewed


def test_cf1_the_listing_blur_survives_a_session_key_rotation(monkeypatch):
    """M17 CF-1: GEO_FUZZ_SECRET set to the current SECRET_KEY keeps every blurred marker exactly where it was, and
    after that a SECRET_KEY rotation moves none of them (before: it moved all of them)."""
    from PE.weespas.services import geo_fuzz
    monkeypatch.setattr(settings, "secret_key", "old-session-key-0123456789abcdef0123456789")
    monkeypatch.setattr(settings, "geo_fuzz_secret", "")
    legacy = [geo_fuzz.fuzz_coords(-1.2921, 36.8219, listing_id=f"L{i}") for i in range(20)]
    monkeypatch.setattr(settings, "secret_key", "rotated-session-key-abcdef0123456789abcdef")
    assert [geo_fuzz.fuzz_coords(-1.2921, 36.8219, listing_id=f"L{i}") for i in range(20)] != legacy   # the defect
    monkeypatch.setattr(settings, "geo_fuzz_secret", "old-session-key-0123456789abcdef0123456789")    # the migration
    assert [geo_fuzz.fuzz_coords(-1.2921, 36.8219, listing_id=f"L{i}") for i in range(20)] == legacy   # nothing moved
    monkeypatch.setattr(settings, "secret_key", "rotated-again-key-0000000000000000000000000")
    assert [geo_fuzz.fuzz_coords(-1.2921, 36.8219, listing_id=f"L{i}") for i in range(20)] == legacy   # rotation: none


# ---- follow-up 2026-12-23 ------------------------------------------------------------------------------------------

def test_lb8_an_account_withdrawal_closes_every_session_of_the_account(env):
    """A session that granted while signed in keeps no grant once the ACCOUNT withdraws elsewhere — even after it is
    signed out again (before: its session-level 'granted' row still counted)."""
    client, db = env
    person = _user(db)
    phone, laptop = _session(db, person), _session(db, person)
    _consent(client, phone, user=person)                                  # granted on the phone, signed in
    _consent(client, laptop, decision="revoked", user=person)             # withdrawn on the laptop
    assert _geo(client, phone).status_code == 403                         # the phone, now signed OUT: no grant left
    assert LC.current(db, purpose="discovery", user_id=None, session_id=phone)["decision"] == "revoked"


def test_lb9_the_account_level_answer_for_commerce_counts_only_the_accounts_own_record(env):
    client, db = env
    person = _user(db)
    anon = _session(db)
    _consent(client, anon, purpose="shop_insights")                       # a session grant, not the account's
    assert LC.granted_for_user(db, purpose="shop_insights", user_id=person.id)["granted"] is False
    sid = _session(db, person)
    _consent(client, sid, purpose="shop_insights", user=person)
    assert LC.granted_for_user(db, purpose="shop_insights", user_id=person.id) == {
        "purpose": "shop_insights", "granted": True, "notice_version": LC.NOTICE_VERSION}
    _consent(client, sid, purpose="shop_insights", decision="declined", user=person)
    assert LC.granted_for_user(db, purpose="shop_insights", user_id=person.id)["granted"] is False
    with pytest.raises(LC.ConsentError):
        LC.granted_for_user(db, purpose="advertising", user_id=person.id)


def test_lb10_withdrawing_shop_insights_asks_commerce_to_forget_the_positions(env, monkeypatch):
    from PE.weespas.services import commerce_location_client as CLC
    client, db = env
    person = _user(db)
    sid = _session(db, person)
    calls = []
    monkeypatch.setattr(CLC, "clear_view_locations", lambda uid, role, sid=None, epoch=0: calls.append(uid) or 3)
    _consent(client, sid, purpose="shop_insights", user=person)
    assert calls == []
    r = _consent(client, sid, purpose="shop_insights", decision="revoked", user=person)
    assert r.status_code == 200 and r.json()["commerce_positions_cleared"] == 3 and calls == [person.id]


def test_la3_server_templates_are_catalogue_messages_byte_identical_in_the_source(monkeypatch):
    """M17-A4: the receipt, order-notice and phone-visibility notifications come from the catalogue; the en-KE source
    text IS the template (no drift), a recipient's chosen language is used, and production never sends an unreviewed
    (protected) translation."""
    from PE import i18n
    from PE.weespas.services import contact_visibility as cvw, order_notices as on, receipt_channels as rc
    src = i18n.catalogues()["en-KE"]["messages"]
    for kind, key in cvw._I18N_KEYS.items():
        assert (src[f"{key}.title"]["text"], src[f"{key}.body"]["text"]) == cvw.TEMPLATES[kind]
    for channel, (title, body) in rc.TEMPLATES.items():
        assert src[f"notify.receipt.{channel}.body"]["text"] == body
        assert (src.get(f"notify.receipt.{channel}.title", {}).get("text", "")) == title
    for notice, (title, body) in on.TEMPLATES.items():
        assert (src[f"notify.order.{notice}.title"]["text"], src[f"notify.order.{notice}.body"]["text"]) == (title, body)
    monkeypatch.setattr(settings, "app_env", "development")
    assert cvw.render(cvw.GRANTED, "Duka A", "sw-TZ")[0] == "Duka A sasa linaweza kuona nambari yako ya simu"
    assert rc.render(rc.SMS, {"shop_name": "Duka A"}, "fr-CD").body.startswith("Weespas : votre reçu de Duka A")
    assert cvw.render(cvw.GRANTED, "Duka A")[0] == "Duka A can now see your phone number"
    monkeypatch.setattr(settings, "app_env", "production")
    assert cvw.render(cvw.GRANTED, "Duka A", "sw-TZ")[0] == "Duka A can now see your phone number"   # unreviewed


def test_lb11_analytics_keep_the_search_centre_at_about_one_kilometre(env):
    from decimal import Decimal
    from PE.weespas.models.analytics import SearchLog
    from PE.weespas.services.analytics_service import log_search
    _client, db = env
    log_search(db, session_id=None, latitude=-1.292066, longitude=36.821946, result_count=3)
    row = db.query(SearchLog).one()
    assert (Decimal(row.latitude), Decimal(row.longitude)) == (Decimal("-1.29"), Decimal("36.82"))
