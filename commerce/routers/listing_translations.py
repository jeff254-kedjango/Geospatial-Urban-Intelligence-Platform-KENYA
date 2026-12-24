"""M17 closure (2026-12-24; OD-41, AC-17A-6) — listing translations, original first (services/listing_translation.py).

    GET  /api/v1/listings/{listing_id}/translation?locale=sw-TZ    anyone who may see the listing: the original,
                                                                   and the seller's or an automatic translation
    POST /api/v1/listings/{listing_id}/translations                the listing's seller: its own translation, or its
                                                                   approval of the current automatic draft (a version)
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from PE.commerce.core import tenancy
from PE.commerce.core.auth import CommercePrincipal, require_scope
from PE.commerce.core.permissions import OWNER_ACCOUNT, SELF, declare
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.models.listing import Listing
from PE.commerce.models.seller import Seller
from PE.commerce.routers.shop_views import _optional_principal
from PE.commerce.services import listing_translation as LT

router = APIRouter(tags=["listing-translations"])
_LOCALE = r"^[a-z]{2,3}-[A-Z]{2}$"
_NOT_FOUND = "Listing not found"
_viewer_db = tenancy.scoped_db_for(_optional_principal)


class TranslationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    locale: str = Field(pattern=_LOCALE)
    title: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=10_000)
    approve_automatic: bool = False


@router.get("/listings/{listing_id}/translation")
@declare(SELF)
def read_translation(listing_id: str, locale: Optional[str] = Query(default=None, pattern=_LOCALE),
                     db: Session = Depends(_viewer_db)) -> dict:
    listing = db.query(Listing).filter(Listing.id == listing_id).one_or_none()    # row security: visible only
    if listing is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return LT.view(db, listing, locale)


@router.post("/listings/{listing_id}/translations", status_code=201)
@declare("catalogue.listing.update", binding=OWNER_ACCOUNT)
def provide_translation(listing_id: str, body: TranslationIn, db: Session = Depends(scoped_db),
                        principal: CommercePrincipal = Depends(require_scope("create:trades"))) -> dict:
    listing = (db.query(Listing).join(Seller, Seller.id == Listing.seller_id)
               .filter(Listing.id == listing_id, Seller.user_uuid == principal.sub).one_or_none())
    if listing is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    try:
        row = LT.provide(db, listing, locale=body.locale, by=principal.sub, title=body.title,
                         description=body.description, approve_automatic=body.approve_automatic)
    except LT.TranslationRefused as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    db.commit()
    return {"listing_id": listing_id, "locale": row.locale, "version": row.version, "origin": row.origin}
