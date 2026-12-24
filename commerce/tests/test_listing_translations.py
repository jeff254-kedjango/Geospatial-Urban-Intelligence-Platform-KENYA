"""M17 closure (2026-12-24; OD-41 decided by the Owner's direction of 2026-12-24; AC-17A-6) — listing translations,
original first (services/listing_translation.py, routers/listing_translations.py). Runs on SQLite and, under
COMMERCE_TEST_DB=postgres, on PostgreSQL with row security.

    LT-1  the original is returned exactly and is byte-identical before and after every translation operation
    LT-2  an automatic translation is labelled ("Automatic translation — view original"), never seller-authored,
          shown only when the viewer asks (default view: the original), marked development data (fake adapter)
    LT-3  prices, quantities, units, identifiers and variant codes are carried over unchanged
    LT-4  a warranty / refund / legal sentence is never machine-translated — kept in the seller's words, flagged
    LT-5  the seller provides a translation (versioned, its own label, default view) — tokens must match the original
    LT-6  the seller may approve the automatic draft (origin seller_approved_machine) — never when it has a legal
          sentence; another account cannot add a translation to the listing
    LT-7  editing the original makes the seller's translation stale: it is not served; the automatic one is
    LT-8  production has no adapter configured: originals only; publishing never needs a translation
"""
from __future__ import annotations

import hashlib

import pytest

from PE.commerce.core.config import settings
from PE.commerce.models.listing import Listing
from PE.commerce.models.seller import Seller, Shop
from PE.commerce.services import listing_translation as LT

API = "/api/v1"
TITLE = "Unga wa Ndovu 2kg — SKU-UN2K"
DESC = "Maize flour 2kg, KES 230 per pack. Pack of 12 available. 1-year warranty on the bag sealer."


def _auth(sub):
    from .governance_support import auth
    return auth(sub)


@pytest.fixture
def world(db_session):
    seller = Seller(user_uuid="lt-seller", display_name="LT Traders")
    db_session.add(seller)
    db_session.flush()
    shop = Shop(seller_id=seller.id, name="LT Shop", lat=-1.29, lng=36.82)
    db_session.add(shop)
    db_session.flush()
    listing = Listing(shop_id=shop.id, seller_id=seller.id, title=TITLE, description=DESC, price_cents=23000,
                      lat=-1.29, lng=36.82)
    db_session.add(listing)
    db_session.commit()
    return {"listing": listing.id, "db": db_session}


@pytest.fixture
def client(db_session):
    """A TestClient WITHOUT a principal override: the bearer of each request decides who acts."""
    from .governance_support import make_client
    return make_client(db_session)


def _row_digest(db, lid):
    db.expire_all()
    l = db.get(Listing, lid)
    return hashlib.sha256(repr((l.title, l.description, l.price_cents, l.currency, l.media_urls)).encode()).hexdigest()


def test_lt1_to_lt4_original_first_labelled_and_faithful(client, world):
    before = _row_digest(world["db"], world["listing"])
    r = client.get(f"{API}/listings/{world['listing']}/translation", params={"locale": "sw-TZ"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["original"]["title"] == TITLE and body["original"]["description"] == DESC
    assert body["default_view"] == "original"
    tr = body["translation"]
    assert tr["label"] == LT.LABEL_AUTOMATIC and tr["seller_authored"] is False and tr["origin"] == "machine"
    assert tr["development_data"] is True
    assert LT.tokens(f"{tr['title']} {tr['description']}") == LT.tokens(f"{TITLE} {DESC}")
    for t in ("2kg", "KES 230", "12", "SKU-UN2K"):
        assert t in f"{tr['title']} {tr['description']}"
    assert tr["kept_in_original"] == ["1-year warranty on the bag sealer."]
    assert "1-year warranty on the bag sealer." in tr["description"]                 # verbatim, not re-voiced
    assert _row_digest(world["db"], world["listing"]) == before                       # byte-identical
    plain = client.get(f"{API}/listings/{world['listing']}/translation").json()
    assert plain["translation"] is None and plain["original"]["title"] == TITLE


def test_lt5_the_sellers_translation_is_versioned_and_bound_to_the_original(client, world):
    before = _row_digest(world["db"], world["listing"])
    good = {"locale": "sw-TZ", "title": "Unga wa Ndovu 2kg — SKU-UN2K",
            "description": "Unga wa mahindi 2kg, KES 230 kwa pakiti. Pakiti 12 zinapatikana. Dhamana ya mwaka 1-year."}
    bad = dict(good, description="Unga wa mahindi 2kg, KES 199 kwa pakiti. Pakiti 12. 1-year.")
    r = client.post(f"{API}/listings/{world['listing']}/translations", json=bad, headers=_auth("lt-seller"))
    assert r.status_code == 422 and "prices" in r.json()["detail"]
    r = client.post(f"{API}/listings/{world['listing']}/translations", json=good, headers=_auth("lt-seller"))
    assert r.status_code == 201 and r.json()["version"] == 1 and r.json()["origin"] == "seller", r.text
    r2 = client.post(f"{API}/listings/{world['listing']}/translations", json=good, headers=_auth("lt-seller"))
    assert r2.json()["version"] == 2
    body = client.get(f"{API}/listings/{world['listing']}/translation", params={"locale": "sw-TZ"}).json()
    assert body["default_view"] == "translation" and body["translation"]["label"] == LT.LABEL_SELLER
    assert body["translation"]["seller_authored"] is True and body["translation"]["version"] == 2
    assert body["original"]["description"] == DESC
    assert _row_digest(world["db"], world["listing"]) == before


def test_lt6_approving_the_draft_and_nobody_else_writes(client, world, db_session):
    r = client.post(f"{API}/listings/{world['listing']}/translations",
                    json={"locale": "fr-CD", "approve_automatic": True}, headers=_auth("lt-seller"))
    assert r.status_code == 422 and "legal" in r.json()["detail"]                    # has a warranty sentence
    l = db_session.get(Listing, world["listing"])
    l.description = "Maize flour 2kg, KES 230 per pack."                            # the seller edits its original
    db_session.commit()
    r = client.post(f"{API}/listings/{world['listing']}/translations",
                    json={"locale": "fr-CD", "approve_automatic": True}, headers=_auth("lt-seller"))
    assert r.status_code == 201 and r.json()["origin"] == "seller_approved_machine", r.text
    stranger = client.post(f"{API}/listings/{world['listing']}/translations",
                           json={"locale": "so-SO", "title": TITLE}, headers=_auth("lt-stranger"))
    assert stranger.status_code == 404


def test_lt7_an_edited_original_makes_the_sellers_translation_stale(client, world, db_session):
    good = {"locale": "am-ET", "title": TITLE, "description": DESC}
    assert client.post(f"{API}/listings/{world['listing']}/translations", json=good,
                       headers=_auth("lt-seller")).status_code == 201
    l = db_session.get(Listing, world["listing"])
    l.title = "Unga wa Ndovu 2kg — SKU-UN2K (new pack)"
    db_session.commit()
    body = client.get(f"{API}/listings/{world['listing']}/translation", params={"locale": "am-ET"}).json()
    assert body["stale_seller_translation"] is True
    assert body["translation"]["origin"] == "machine" and body["default_view"] == "original"


def test_lt8_production_shows_originals_only(client, world, monkeypatch):
    monkeypatch.setattr(type(settings), "is_production", lambda self: True)
    assert LT.adapter() is None                                                     # no provider selected
    monkeypatch.undo()
    monkeypatch.setattr(LT, "adapter", lambda: None)
    body = client.get(f"{API}/listings/{world['listing']}/translation", params={"locale": "sw-TZ"}).json()
    assert body["translation"] is None and body["original"]["title"] == TITLE
