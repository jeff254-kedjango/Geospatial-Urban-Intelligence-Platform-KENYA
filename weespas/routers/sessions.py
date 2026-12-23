"""Session-side endpoints: the browser-supplied location of THIS session (M17-B: only under the person's explicit,
current consent for the purpose `discovery`, coarsened to ~1 km — services/location_consent.py), and the person's
location choices themselves (record / read / revoke)."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from PE.weespas.core.database import get_db
from PE.weespas.models.analytics import UserSession
from PE.weespas.models.user import User
from PE.weespas.services import location_consent as LC
from PE.weespas.services.auth_service import get_current_user_optional

router = APIRouter(prefix="/sessions", tags=["Sessions"])


class GeoIn(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


def _session_id(request: Request) -> str:
    sid = getattr(request.state, "session_id", None)
    if not sid:
        raise HTTPException(status_code=400, detail="No active session")
    return sid


def _refused(exc: LC.ConsentError) -> HTTPException:
    status = 403 if exc.code == "location_consent_required" else 422
    return HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)})


@router.post("/geo")
def update_session_geo(body: GeoIn, request: Request, db: Session = Depends(get_db),
                       user: Optional[User] = Depends(get_current_user_optional)):
    sid = _session_id(request)
    try:
        LC.require(db, purpose="discovery", user_id=user.id if user else None, session_id=sid)
    except LC.ConsentError as exc:
        raise _refused(exc) from None
    sess = db.query(UserSession).filter(UserSession.id == sid).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    sess.geo_lat = LC.coarsen(body.lat)
    sess.geo_lng = LC.coarsen(body.lng)
    sess.geo_source = "browser"
    db.commit()
    return {"ok": True, "precision_decimals": LC.PRECISION}


class ConsentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Literal["discovery", "shop_insights"]
    decision: Literal["granted", "declined", "manual", "revoked"]
    notice_version: str = Field(min_length=1, max_length=32)
    area: Optional[str] = Field(default=None, max_length=80)


@router.post("/location-consent")
def record_location_consent(body: ConsentIn, request: Request, db: Session = Depends(get_db),
                            user: Optional[User] = Depends(get_current_user_optional)):
    try:
        out = LC.record(db, purpose=body.purpose, decision=body.decision, notice_version=body.notice_version,
                        user_id=user.id if user else None, session_id=_session_id(request), area=body.area)
    except LC.ConsentError as exc:
        raise _refused(exc) from None
    if body.purpose == "shop_insights" and body.decision in LC.WITHDRAWING and user is not None:
        # positions stored by Commerce for this person's shop views (m17-location-data-flow.md L3) go too
        from PE.weespas.services import commerce_location_client
        role = user.role.value if hasattr(user.role, "value") else (user.role or "user")
        out["commerce_positions_cleared"] = commerce_location_client.clear_view_locations(
            user.id, role, sid=getattr(user, "_auth_sid", None), epoch=int(user.auth_epoch or 0))
    return out


@router.get("/location-consent")
def read_location_consent(request: Request, purpose: Literal["discovery", "shop_insights"] = "discovery",
                          db: Session = Depends(get_db), user: Optional[User] = Depends(get_current_user_optional)):
    return LC.current(db, purpose=purpose, user_id=user.id if user else None, session_id=_session_id(request))
