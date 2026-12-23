"""Hardening round 2026-12-22 (weespas-hunt): inputs that one request may carry are bounded.

  * GET /properties/nearby — the radius bounds the work of one ANONYMOUS request (every listing in the radius'
    bounding box is loaded and sorted before pagination);
  * POST /metering/event (no session needed) and POST /insar-telemetry/event — every accepted event is a broker
    message and a row: their strings are bounded to what the row holds.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from PE.weespas.main import app
from PE.weespas.routers import metering
from PE.weespas.services.property_service import PropertyService

API = "/api/v1"


def test_the_nearby_radius_is_clamped(monkeypatch):
    asked = []

    def spy(db, *args, **kw):
        asked.append(kw["radius"] if "radius" in kw else args[2])
        return {"items": [], "total": 0, "skip": 0, "limit": 10}

    monkeypatch.setattr(PropertyService, "get_nearby_properties", staticmethod(spy))
    client = TestClient(app, raise_server_exceptions=False)
    for radius in (5, 200, 20_000, 1e12):
        client.get(f"{API}/properties/nearby", params={"latitude": -1.28, "longitude": 36.82, "radius": radius})
    assert asked and max(asked) <= 200, f"radii handed to the query: {asked}"      # NEARBY_MAX_RADIUS_KM
    assert asked[0] == 5


def test_a_client_metering_event_cannot_carry_an_unbounded_string(monkeypatch):
    queued = []
    monkeypatch.setattr(metering, "safe_delay", lambda task, *a, **kw: queued.append((a, kw)))
    client = TestClient(app, raise_server_exceptions=False)
    ok = client.post(f"{API}/metering/event", json={"action": "map_open", "listing_id": "a" * 36})
    assert ok.status_code == 202
    huge = client.post(f"{API}/metering/event", json={"action": "map_open", "listing_id": "x" * 200_000})
    assert huge.status_code == 422, f"a 200 kB listing_id was accepted: {huge.status_code}"
    assert all(len(kw.get("target_ref") or "") <= 64 for _, kw in queued), "an oversized event reached the broker"


def test_a_dot_segment_id_never_reaches_another_commerce_route(monkeypatch):
    """An id of ".." is one path segment only until the HTTP client normalises the URL: /shops/../seller is sent as
    /seller. Such an id is answered as an unknown shop / record, and NOTHING is sent."""
    import requests
    from PE.weespas.services import commerce_discovery_client as cdc, commerce_read_client as crc
    from PE.weespas.shopfloor import authority, references
    from types import SimpleNamespace

    sent = []

    def record(self, method, url, **kw):
        sent.append(url)
        raise requests.ConnectionError("no Commerce in this test")

    monkeypatch.setattr(requests.Session, "request", record)
    user = SimpleNamespace(id="u-1", auth_epoch=0, _auth_sid="sid-1")
    for bad in ("..", "."):
        assert crc.seller_uuid_for_shop("u-1", "user", bad, sid="sid-1", epoch=0) is None
        assert crc.shop_building("u-1", "user", bad, sid="sid-1", epoch=0) is None
        try:
            cdc.discovery_get("shop", "u-1", sid="sid-1", epoch=0, shop_id=bad)
            raise AssertionError("a dot-segment shop id was sent to Commerce discovery")
        except cdc.CommerceDiscoveryError as exc:
            assert exc.status == 404
        assert references.resolve(user, "customer", "shop-a", "shop_order", bad) is None
        assert references.resolve(user, "shop", bad, "shop_order", "o-1") is None
        try:
            authority._path(bad, "authority/reply")
            raise AssertionError("a dot-segment shop id was turned into a Commerce path")
        except authority.Denied as exc:
            assert not exc.unavailable
    assert sent == [], f"requests left for Commerce: {sent}"
