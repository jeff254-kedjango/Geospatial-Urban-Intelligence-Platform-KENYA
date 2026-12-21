"""M14 — third-party places: what this twin may publish, through the per-feature licence gate (M14-REQ-1, DS-COM-001).

    GET /v1/places/status   the gate's state (twin/places_contract.py status): available only when a registered,
                            acquired, licence-verified, authorised source exists — none in this version, so
                            ``available: false`` with the reason and the DS-COM-001 catalogue entry. Any signed-in
                            session (``authenticate``); no place, no feature and no building link is ever served here.

There is deliberately no route that lists places: a place may leave PE only through ``places_contract.publish``
(every feature checked; unlicensed features refused), and no source is registered. Unavailable is not "no places".
"""
from __future__ import annotations

from fastapi import Depends

from PE.twin import places_contract

from .auth import Principal, authenticate


def register(app, settings, *, responses=None) -> None:
    @app.get("/v1/places/status", tags=["places"], responses=responses,
             summary="M14: third-party places — the per-feature licence gate and whether any source may be published")
    def places_status(p: Principal = Depends(authenticate)):
        return places_contract.status(production=settings.production)
