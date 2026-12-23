"""Hydrated live-viewers service (§8 Chunk C+).

Turns a shop's LIVE rows in ``shop_view_events`` into human-facing rows for the seller-
console Viewing Card. One purpose: `get_hydrated_live_viewers(db, shop_id)` — everything
else in this module supports that call.

Orchestration:
  1. Fetch the live viewer rows for this shop (last heartbeat within LIVE_WINDOW_SECONDS).
  2. Batch-lookup viewer identity from weespas (one bridge call for every signed-in viewer).
  3. Reverse-geocode each viewer's coarse coord to a Nairobi neighbourhood label.
  4. Batch-fetch the current `viewing_listing` titles (one IN() query for all listings).
  5. NO PHONE NUMBER. Presence never carries one (Owner direction of 2026-12-22; until then a follower's number
     was shown here "by implicit consent via follow"). A shop sees a subscriber's number in ONE place — its
     subscribers list, for a subscription whose notice the person accepted (services/contact_visibility.py).
  6. Assemble hydrated rows.

Anonymous viewers (viewer_uuid = NULL) show up as 'Guest' with no phone, no avatar. They
still populate the area + product-viewed columns when the client sent coords / a listing id.
That's deliberate: an anonymous browsing shopper is still valuable signal for the seller,
even without a name.

Bounded work:
  * At most ``LIVE_VIEWERS_LIMIT`` rows, the freshest (H17) — the freshness window alone bounds nothing: a row is
    made by every heartbeat with a fresh session id.
  * ONE bridge call (batched), ONE reverse-geocode statement, ONE listing lookup. Never N+1.
  * Bridge failure degrades gracefully: viewer is labelled 'Guest', card still renders.

The endpoint layer (routers/shop_views.py) is thin: ownership check → this service → shape
into the response schema. All the composition lives here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from PE.commerce.models.listing import Listing
from PE.commerce.models.shop_view import ShopViewEvent
from PE.commerce.services import reverse_geocode as geo
from PE.commerce.services import weespas_client
from PE.commerce.services.shop_views import LIVE_WINDOW_SECONDS, _ensure_aware


@dataclass(frozen=True)
class HydratedViewer:
    """One row on the Viewing Card's live tab. Every field is optional at the display
    layer — a viewer might be anonymous, might have denied geolocation, might not be on a
    listing. The card renders whatever's present. It carries NO phone number."""
    session_id: str                     # stable key so React can list-key without leaking uuid
    viewer_uuid: Optional[str]          # None for anonymous
    display_name: str                   # 'Guest' when no identity available
    avatar_url: Optional[str]
    area_label: Optional[str]           # 'Kilimani', 'CBD', ...; None outside Nairobi metro
    viewing_listing_id: Optional[str]
    viewing_listing_title: Optional[str]
    last_heartbeat_at: datetime


# The most rows the list answers with — the freshest (H17, 2026-12-23). A row is made by any heartbeat with a fresh
# session id, signed in or not (routers/shop_views.py), so the live window of a shop is not bounded by the number of
# people; the list was. The bound is the batch the identity bridge resolves in ONE call (weespas_client._MAX_BATCH):
# beyond it the names of the page could not be looked up at once anyway. HOW MANY are on the shop is the live count's
# (``GET …/live-count``: it counts, it does not list).
LIVE_VIEWERS_LIMIT = weespas_client._MAX_BATCH

# Label shown to the seller for viewers we can't identify (anonymous, or the bridge is
# unavailable). Deliberately generic — never a fake name.
_GUEST_LABEL = "Guest"


def get_hydrated_live_viewers(
    db: Session, *, shop_id: str, now: datetime,
) -> list[HydratedViewer]:
    """Return the LIVE viewers for the shop, one hydrated row each.

    Ordered newest-heartbeat first — the freshest visitor is at the top of the seller's
    card. Callers don't need to sort.

    Returns [] when the shop has no live viewers (the endpoint returns 200 with an empty
    list, not a 404 — an empty live-viewers set is the normal case for a quiet shop).
    """
    if not shop_id:
        return []
    now = _ensure_aware(now)
    cutoff = now - timedelta(seconds=LIVE_WINDOW_SECONDS)

    # 1) Fetch the live rows. Range scan on (shop_id, last_heartbeat_at DESC).
    rows = (
        db.query(ShopViewEvent)
        .filter(
            ShopViewEvent.shop_id == shop_id,
            ShopViewEvent.last_heartbeat_at > cutoff,
        )
        .order_by(ShopViewEvent.last_heartbeat_at.desc(), ShopViewEvent.id)
        .limit(LIVE_VIEWERS_LIMIT)
        .all()
    )
    if not rows:
        return []

    # 2) Batch-lookup identities. Only signed-in viewers have a uuid to look up. Anonymous
    # rows contribute nothing to the batch — they'll be labelled 'Guest' regardless.
    signed_in_uuids = [r.viewer_uuid for r in rows if r.viewer_uuid]
    summaries = weespas_client.lookup_user_summaries(signed_in_uuids) if signed_in_uuids else {}

    # 3) Reverse-geocode — ONE statement for the page (H17, 2026-12-23: it was one statement per viewer).
    # Keyed by the ROW (2026-12-07): two viewers may share a session id (a shared browser — one row
    # each, models/shop_view.py), and each row's area is its own.
    areas = geo.reverse_geocode_many(db, [(r.last_lat, r.last_lng) for r in rows])
    area_by_session: dict[str, Optional[str]] = {r.id: area for r, area in zip(rows, areas)}

    # 4) Batch-fetch listing titles. De-duplicated so a shop with 20 viewers all on the
    # same PDP still gets one query, not 20.
    listing_ids = list({r.viewing_listing_id for r in rows if r.viewing_listing_id})
    title_by_id: dict[str, str] = {}
    if listing_ids:
        for row in (
            db.query(Listing.id, Listing.title)
            .filter(Listing.id.in_(listing_ids))
            .all()
        ):
            title_by_id[row.id] = row.title

    # 6) Assemble.
    out: list[HydratedViewer] = []
    for r in rows:
        summary = summaries.get(r.viewer_uuid) if r.viewer_uuid else None
        # Fall through to 'Guest' when: anonymous row, OR the bridge failed / had no record.
        # We never expose the bare uuid as a name.
        display_name = (summary.display_name if summary else "") or _GUEST_LABEL
        out.append(HydratedViewer(
            session_id=r.session_id,
            viewer_uuid=r.viewer_uuid,
            display_name=display_name,
            avatar_url=summary.avatar_url if summary else None,
            area_label=area_by_session.get(r.id),
            viewing_listing_id=r.viewing_listing_id,
            viewing_listing_title=(
                title_by_id.get(r.viewing_listing_id) if r.viewing_listing_id else None
            ),
            last_heartbeat_at=_ensure_aware(r.last_heartbeat_at),
        ))
    return out
