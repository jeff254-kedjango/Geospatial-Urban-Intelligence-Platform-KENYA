"""M17-B follow-up — tell Commerce to forget a person's shop-viewing positions when that person withdraws the
`shop_insights` location choice. Called AS THE PERSON (a Commerce token minted for them — least privilege, the same
pattern as services/commerce_read_client.py): Commerce clears only the rows whose viewer is that principal (its own
row security + guard). Best effort: when Commerce cannot be reached the next heartbeat of that viewer clears them
anyway (Commerce asks Weespas for the consent before it stores, and clears on a refusal)."""
from __future__ import annotations

import logging
from typing import Optional

import requests

from PE.weespas.core.config import settings
from PE.weespas.services import outbound
from PE.weespas.services.auth_service import create_commerce_token

logger = logging.getLogger(__name__)
PATH = "/api/v1/shops/me/view-locations"


def clear_view_locations(user_id: str, role: str, *, sid: Optional[str], epoch: int) -> Optional[int]:
    """The number of Commerce rows whose positions were cleared, or None when Commerce did not answer."""
    token = create_commerce_token(user_id, role, scopes=["read:feed"], epoch=epoch, sid=sid)
    try:
        resp = outbound.send(outbound.COMMERCE, requests.delete, f"{settings.commerce_public_url}{PATH}",
                             headers={"Authorization": f"Bearer {token}"}, timeout=settings.commerce_read_timeout_s)
        resp.raise_for_status()
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("commerce.view_locations.clear_failed kind=%s", type(exc).__name__)
        return None
    cleared = body.get("cleared") if isinstance(body, dict) else None
    return int(cleared) if isinstance(cleared, int) else None
