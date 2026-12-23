"""Where Commerce sends its service-to-service calls to Weespas (hardening of 2026-12-23).

The defect: every ``/internal/commerce/*`` call (receipts, order notices, contacts, phone visibility) went to
``WEESPAS_AUTHORITY_URL`` when it was set — and deploy/weespas.env.prod.example tells the operator to point it at a
SEPARATE session-authority process (weespas/authority_app.py), which serves ``/internal/auth`` only. In that
documented layout every receipt, order notice and contact lookup would be answered 404 (no stack ran it: every stack
points both URLs at the one Weespas API process).

    WIU-1  the internal door's base: WEESPAS_INTERNAL_URL, else the authority URL, else WEESPAS_URL (every existing
           single-process stack keeps working unchanged)
    WIU-2  production with a SEPARATE authority and no WEESPAS_INTERNAL_URL refuses to start (the broken layout);
           with it, or with the authority on the API's own address, it starts
    WIU-3  the authority's introspection URL is unchanged
    WIU-4  the three callers use the one base (receipts, order notices, the contacts / phone-visibility client)
"""
from __future__ import annotations

import pytest

from PE.commerce.core.config import Settings

PROD = dict(commerce_env="production", database_schema_startup="verify")


def test_wiu1_the_internal_base_prefers_the_internal_url_then_the_authority_then_the_api():
    assert Settings(weespas_url="http://api:8000/").weespas_internal_base == "http://api:8000"
    assert Settings(weespas_url="http://api:8000", weespas_authority_url="http://api-int:8000/"
                    ).weespas_internal_base == "http://api-int:8000"
    assert Settings(weespas_url="http://api:8000", weespas_authority_url="http://authority:8010",
                    weespas_internal_url="http://api-int:8000").weespas_internal_base == "http://api-int:8000"


def test_wiu2_production_refuses_a_separate_authority_without_the_internal_url():
    with pytest.raises(ValueError, match="WEESPAS_INTERNAL_URL"):
        Settings(**PROD, weespas_url="https://weespas.example", weespas_authority_url="http://authority:8010")
    Settings(**PROD, weespas_url="https://weespas.example", weespas_authority_url="http://authority:8010",
             weespas_internal_url="http://api-int:8000")
    Settings(**PROD, weespas_url="http://api:8000", weespas_authority_url="http://api:8000/")   # one process
    Settings(**PROD, weespas_url="https://weespas.example")                                     # no authority URL
    # development: no refusal (a developer may point both anywhere)
    Settings(weespas_url="http://api:8000", weespas_authority_url="http://authority:8010")


def test_wiu3_the_introspection_url_still_follows_the_authority():
    s = Settings(weespas_url="http://api:8000", weespas_authority_url="http://authority:8010",
                 weespas_internal_url="http://api-int:8000")
    assert s.session_authority_introspect_url == "http://authority:8010/internal/auth/introspect"


def test_wiu4_every_internal_caller_uses_the_one_base():
    import inspect

    from PE.commerce.services import order_acceptance, receipt_outbox, weespas_client
    for module in (order_acceptance, receipt_outbox, weespas_client):
        src = inspect.getsource(module)
        assert "settings.weespas_internal_base" in src, module.__name__
        assert "weespas_authority_url or" not in src, module.__name__
