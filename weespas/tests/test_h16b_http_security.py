"""Hardening round 2026-12-22 (weespas-followup, item 10b): cookies, CORS and security headers AS SERVED.

Through the real application (TestClient → the whole middleware stack):
  * every response — JSON, an error, a 404, a file under /uploads, a CORS preflight — carries
    X-Content-Type-Options: nosniff, a frame-ancestors policy (+ X-Frame-Options) and a Referrer-Policy; HSTS when
    the deployment is served over TLS (COOKIE_SECURE); a route that sets its own stricter policy keeps it;
  * CORS: only the configured origins are answered with Access-Control-Allow-Origin (+ credentials); another origin —
    a look-alike, `null`, a different port or scheme — gets none, on a simple request and on a preflight alike; and
    CORS_ORIGINS itself can never hold a wildcard (with credentials allowed, every site's Origin would be echoed);
  * the one cookie this service sets (the analytics session) is HttpOnly, SameSite=Lax, Path=/ and Secure on TLS;
    authentication is a bearer token in the Authorization header — a cross-site request carries no credential the
    browser adds by itself, so there is no CSRF surface: a state-changing request with the cookie alone is 401.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from PE.weespas.core.config import Settings, settings
from PE.weespas.main import app

API = "/api/v1"
ALLOWED = settings.cors_origins_list[0]
REQUIRED = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as c:        # start-up runs: the test schema exists
        yield c


def _assert_headers(response, where: str):
    for name, value in REQUIRED.items():
        assert response.headers.get(name) == value, f"{where}: {name} is {response.headers.get(name)!r}"
    assert "frame-ancestors 'none'" in response.headers.get("content-security-policy", ""), where


@pytest.mark.parametrize("method, path", [
    ("GET", "/health"), ("GET", f"{API}/categories"), ("GET", f"{API}/auth/me"), ("GET", "/no-such-route"),
    ("POST", f"{API}/auth/login"), ("GET", "/uploads/no-such-file.jpg"), ("GET", f"{API}/properties/not-a-listing"),
])
def test_every_response_carries_the_security_headers(client, method, path):
    r = client.request(method, path, json={} if method == "POST" else None)
    _assert_headers(r, f"{method} {path} → {r.status_code}")


def test_a_stored_upload_is_served_with_its_own_type_and_nosniff(client, tmp_path, monkeypatch):
    from PE.weespas.core import media_storage
    root = media_storage.upload_root()
    name = "h16b-header-probe.avif"
    target = root / name
    target.write_bytes(b"\x00\x00\x00\x1cftypavif" + b"\x00" * 24)        # SYNTHETIC TEST FIXTURE
    try:
        r = client.get(f"/uploads/{name}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/avif"
        _assert_headers(r, "an uploaded file")
    finally:
        target.unlink(missing_ok=True)


def test_hsts_is_sent_when_the_deployment_is_served_over_tls(client, monkeypatch):
    assert "strict-transport-security" not in client.get("/health").headers
    monkeypatch.setattr(settings, "cookie_secure", True)
    assert client.get("/health").headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"


# ---- CORS ---------------------------------------------------------------------------------------------------------------

HOSTILE = ["https://evil.example", "null", ALLOWED + ".evil.example", ALLOWED.replace("http://", "https://"),
           ALLOWED.rsplit(":", 1)[0] + ":1", "http://localhost.evil.example:5173"]


def test_a_configured_origin_is_answered_with_credentials(client):
    r = client.get(f"{API}/categories", headers={"Origin": ALLOWED})
    assert r.headers["access-control-allow-origin"] == ALLOWED
    assert r.headers["access-control-allow-credentials"] == "true"
    assert "origin" in r.headers.get("vary", "").lower()
    pre = client.options(f"{API}/auth/login", headers={"Origin": ALLOWED, "Access-Control-Request-Method": "POST",
                                                       "Access-Control-Request-Headers": "authorization,content-type"})
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == ALLOWED


@pytest.mark.parametrize("origin", HOSTILE)
def test_an_origin_that_is_not_configured_is_never_reflected(client, origin):
    for r in (client.get(f"{API}/categories", headers={"Origin": origin}),
              client.get(f"{API}/auth/me", headers={"Origin": origin, "Authorization": "Bearer x"}),
              client.options(f"{API}/auth/login", headers={"Origin": origin, "Access-Control-Request-Method": "POST"})):
        assert "access-control-allow-origin" not in r.headers, f"{origin!r} was answered: {dict(r.headers)}"
        assert r.headers.get("access-control-allow-origin") != "*"


@pytest.mark.parametrize("value", ["*", "https://weespas.example,*", "https://*.weespas.example",
                                   "weespas.example", "https://weespas.example/app", "https://user:pw@weespas.example",
                                   "javascript:alert(1)"])
def test_cors_origins_must_be_exact_origins_a_wildcard_refuses_the_start(value):
    with pytest.raises(ValidationError) as refused:
        Settings(database_url="sqlite://", secret_key="test-only-secret-not-used-in-prod", app_env="test",
                 cors_origins=value)
    assert "CORS_ORIGINS" in str(refused.value)


def test_exact_origins_are_accepted_and_a_trailing_slash_is_dropped():
    s = Settings(database_url="sqlite://", secret_key="test-only-secret-not-used-in-prod", app_env="test",
                 cors_origins="https://weespas.example, https://app.weespas.example:8443/")
    assert s.cors_origins_list == ["https://weespas.example", "https://app.weespas.example:8443"]


# ---- the cookie, and why there is no CSRF surface --------------------------------------------------------------------------

def _session_cookie(response) -> str:
    cookies = [v for k, v in response.headers.multi_items() if k.lower() == "set-cookie" and "weespas_session=" in v]
    assert cookies, f"no analytics session cookie was set: {response.headers.get('set-cookie')!r}"
    return cookies[0]


def test_the_session_cookie_flags_as_served(client, monkeypatch):
    plain = _session_cookie(client.get(f"{API}/categories")).lower()
    assert "httponly" in plain and "samesite=lax" in plain and "path=/" in plain and "secure" not in plain
    assert "domain=" not in plain                               # host-only: never shared with sibling hosts
    monkeypatch.setattr(settings, "cookie_secure", True)
    client.cookies.clear()
    tls = _session_cookie(client.get(f"{API}/categories")).lower()
    assert "httponly" in tls and "samesite=lax" in tls and "; secure" in tls


@pytest.mark.parametrize("method, path, body", [
    ("POST", f"{API}/auth/change-password", {"old_password": "x", "new_password": "y-attacker-1"}),
    ("POST", f"{API}/billing/checkout", {"tier": "T1"}),
    ("PUT", f"{API}/properties/some-listing", {"title": "defaced"}),
    ("DELETE", f"{API}/properties/some-listing", None),
])
def test_a_cross_site_request_with_the_cookie_alone_changes_nothing(client, method, path, body):
    """What a hostile page can make a signed-in visitor's browser send: the request, the cookie the browser adds by
    itself, its own Origin — and no Authorization header (a page cannot read another site's token)."""
    visitor = client
    visitor.get(f"{API}/categories")                              # the browser holds the analytics cookie
    assert visitor.cookies.get("weespas_session")
    r = visitor.request(method, path, json=body, headers={"Origin": "https://evil.example"})
    assert r.status_code in (401, 403), f"{method} {path} answered {r.status_code} without a bearer token"
    assert "access-control-allow-origin" not in r.headers
