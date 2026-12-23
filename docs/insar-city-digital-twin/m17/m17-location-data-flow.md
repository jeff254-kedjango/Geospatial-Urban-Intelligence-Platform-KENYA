# M17-B1 — Location data-flow inventory (2026-12-23)

> Status: [`STATUS.md`](../milestones/STATUS.md#M17) (generated). Work package **B1** of
> [24 §3.3](../24-m17-regional-accessibility-adaptive-security-pq-agility.md). Read from the code at `46778b2` +
> working tree; every row names its file. The location notice (B3) is written from THIS table and every notice
> sentence maps to a row (AC-17B-4). "Before" = the tree as found; "M17" = what M17-B changes (implemented rows say so).

## 1. Sources and hops

| # | Source | Where acquired | Trigger (before) | Sent to | Precision sent | Stored where / how long | Purpose | Before → M17 |
|---|---|---|---|---|---|---|---|---|
| L1 | Device geolocation | `weespas-frontend/src/App.tsx` on-load effect | **automatic on every session's first load when the browser permission was already granted — no prompt, no notice** | `POST /api/v1/sessions/geo` (`weespas/routers/sessions.py`) — **no authentication, no consent check** | full (float64) | `user_sessions.geo_lat/geo_lng` NUMERIC(9,6) (≈ 0.1 m), `geo_source='browser'`; kept with the session row, no deletion job | "analytics", then the personalised feed's candidate radius (`services/personalization.py`) | **REMOVED** (no automatic call); the endpoint accepts a location only under a recorded consent for purpose `discovery`, coarsened |
| L2 | Device geolocation | `App.tsx handleUseLocation` ("use my location" in search) | the person's click (no notice) | (a) the nearby search as `latitude/longitude` **query parameters** → gateway and uvicorn **access logs**; (b) `POST /sessions/geo` at full precision | (a) 4 decimals (≈ 11 m); (b) full | (a) access logs (retention of the host's log rotation); (b) as L1 | nearby search; analytics | only after "Allow location" (consent, purpose `discovery`); search coordinates coarsened to 2 decimals (≈ 1.1 km) and sent in the BODY, not the URL; no session copy at full precision |
| L3 | Device geolocation | `hooks/useShopHeartbeat.ts` (every storefront mount) | **automatic on mount: a browser prompt or a silent read when granted** | `POST /shops/{id}/heartbeat` (Commerce, anonymous-callable) | full | `shop_view_events.last_lat/last_lng` (Float, overwritten each ping; rows kept); seller sees only a neighbourhood label (`services/reverse_geocode.py`) | the seller's "where viewers are" (area) | only with consent for purpose `shop_insights`; coarsened to 2 decimals before it leaves the device (the label needs no more) |
| L4 | Device geolocation | `hooks/useViewerPosition.ts` (storefront distances) | automatic when already granted | **nowhere** — distances computed on the device (`utils/geo.ts`) | — | not stored | branch distances | only after consent (purpose `discovery`); still on-device only |
| L5 | Device geolocation | `hooks/useGeolocation.ts` (AddPropertyModal, CreateShopForm, NavbarSearch, TradePage, BranchPicker, ProductFeed) | a person's action in each form | the form's own request (a property's or shop's location — the PLACE, not the person) | as entered | the listing / shop row (the place's address) | placing a property / shop | goes through the same consent gate when it uses the DEVICE position; typing an address needs none |
| L6 | Device geolocation | `components/shopfloor/ShopFloorThread.tsx` "Share location" | a dialog EVERY time (WP-C12) | the conversation (Weespas shop floor) | full | the message (shop-floor retention) | showing the shop where the customer is, once | unchanged (already explicit per share) |
| L7 | IP-derived (GeoIP) | `weespas/services/geoip_service.py` via `session_tasks.enrich_session_geo` | every new session | internal | the local GeoIP database's ESTIMATED coordinates and city / county (`lookup_ip` → {lat, lng, city, county}) are stored | `user_sessions.geo_lat/geo_lng/geo_city/geo_county`, `geo_source='ip'` | analytics; feed radius | labelled network-derived; NEVER presented as "your location"; never used to choose a language (AC-17A-2); a VPN changes it (the VPN exit) |
| L8 | Ride pickup / drop-off | `mobility/routers/rides.py` | the rider's request | Mobility | as entered | ride rows | the ride | outside M17-B's discovery consent (a ride needs the pickup point); unchanged |
| L9 | Place coordinates (properties, shops, buildings) | listings, shops, twin | the owner | public discovery | as published | listing / shop / building rows | finding places | not personal location; unchanged |

## 2. Processors

No external maps or geocoding service receives coordinates from the SERVER: reverse geocoding is a local table
(`commerce/models/neighbourhood.py`), GeoIP a local database file (`weespas/services/geoip_service.py`). **Map tiles
are fetched by the BROWSER directly from OpenStreetMap's tile servers** (`https://{s}.tile.openstreetmap.org`, in both
frontends): the OpenStreetMap Foundation receives the person's IP address and which map area they view (not the device
position) — a third party the notice and the Privacy Notice must name (row P1). No analytics vendor is integrated.

| # | Processor | Receives | From | Disclosed in |
|---|---|---|---|---|
| P1 | OpenStreetMap Foundation tile servers | IP address, viewed map tiles (area, zoom) | the browser, on every map view | the location notice ("map images come from OpenStreetMap") and the Privacy Notice | (Re-check before production: any added processor is a new row here and a notice
change.)

## 3. Findings (before M17)

1. **Silent collection on load** (L1) and **on storefront mount** (L3) — violates 24 §3.1 "precise device location is
   not requested automatically on page load". AC-17B-1 would fail.
2. **Full precision sent and stored for analytics** (L1, L2b, L3) where the purposes need ≈ 1 km.
3. **Coordinates in URLs** (L2a) → in every access log (AC-17B-5).
4. **No server-side consent**: `/sessions/geo` and the shop heartbeat accept a position from anyone, with no
   recorded choice (AC-17B-7 / B5).
5. **No retention**: session and shop-view positions are kept indefinitely (OD-24 safe default "nothing deleted
   automatically" — so revocation must at least delete the stored positions of the person; AC-17B-6).
6. **No in-product revoke**; only the browser's setting.

## 4. Purposes and precision (decided — derived, OD-42 safe default "coarse by default")

| Purpose | Used by | Stored precision | Retention |
|---|---|---|---|
| `discovery` (nearby properties, shops, distances, the personalised feed) | L1–L2, L4–L5 | 2 decimals (≈ 1.1 km) on the session; nothing more | the session's lifetime; deleted on revoke |
| `shop_insights` (the seller's viewer area) | L3 | 2 decimals | the view event's; the coordinates of a person's view events are cleared on revoke |
| conversation share (L6), rides (L8) | their own explicit actions | as shared | their own records |

Precision rests on 24 §3.1 ("use coarse location when precise coordinates are unnecessary") and the purposes' needs
(a neighbourhood label and a ~1 km nearby ring). OD-42's final wording and counsel's review stay open (AC-17B-4 is an
external criterion).

## 5. Follow-up — 2026-12-23

- **L3 (shop views):** a position is stored only for a signed-in viewer whose ACCOUNT chose `shop_insights` (Weespas is
  asked); never for an anonymous viewer; a refusal clears the viewer's stored positions; a withdrawal clears them across
  all their rows; the database refuses a position without a consent basis (`ck_shop_view_location_needs_basis`).
- **Historical data:** browser positions without consent were cleared — Weespas `user_sessions` (migration
  `e1f2a3b4c5d6`, count in `privacy_cleanup_events`), Commerce `shop_view_events` (count logged on
  `commerce.privacy_cleanup`). IP-derived rows, search logs (mixed provenance), places and every other column untouched.
- **Search logs:** new search centres are stored at 2 decimals; historical ones are unchanged (provenance unknown).
- **Still open:** nearby-search coordinates travel as query parameters (access logs).
