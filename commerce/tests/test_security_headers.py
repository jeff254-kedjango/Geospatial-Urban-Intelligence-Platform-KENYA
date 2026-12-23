"""Every answer of Commerce carries the browser-facing security headers Weespas sends (UX sweep F-01, 2026-12-22).

Seen from a real browser on the disposable stack: Weespas answered with ``X-Content-Type-Options``, ``X-Frame-Options``,
``Content-Security-Policy: frame-ancestors 'none'`` and ``Referrer-Policy``; Commerce with none of them
(``~/.local/share/pe-evidence/2026-12-22-hardening/ux-sweep/runB2-roles-perf-confirm/sweep/security.jsonl``, probe
``headers``). The same four, on a success, on a refusal, on an unknown route and on a CORS pre-flight."""
import pytest
from fastapi.testclient import TestClient

from PE.commerce.main import app

EXPECTED = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "content-security-policy": "frame-ancestors 'none'",
    "referrer-policy": "no-referrer",
}


@pytest.mark.parametrize("method, path, headers", [
    ("GET", "/health", {}),                                             # a public success
    ("GET", "/api/v1/me/shop-orders", {}),                              # a refusal: no token
    ("GET", "/api/v1/no/such/route", {}),                               # an unknown route
    ("OPTIONS", "/api/v1/me/shop-orders", {"Origin": "http://localhost:5174",
                                           "Access-Control-Request-Method": "GET"}),   # a CORS pre-flight
])
def test_every_answer_carries_the_security_headers(method, path, headers):
    resp = TestClient(app).request(method, path, headers=headers)
    got = {name: resp.headers.get(name) for name in EXPECTED}
    assert got == EXPECTED, f"{method} {path} -> {resp.status_code}: {got}"

