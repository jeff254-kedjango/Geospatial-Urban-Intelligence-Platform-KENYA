# M14 H14.1 — inventory of discovery, eligibility, street, building-inspector, shop-visibility and urban-analysis surfaces

Status: engineering inventory, 2026-12-20, written from the code of the working tree (base `078105d` + the M14 changes
listed in [m14-implementation-record.md](m14-implementation-record.md)). It is not an Owner acceptance. Milestone M14
(Neighbourhood and Commerce Intelligence) — step H14.1 of
[implementation-plan-m13-m23.md](../../product/implementation-plan-m13-m23.md#m14-h). Line numbers refer to that tree.

**The rule this inventory checks (Owner, M14).** Showing a shop marker on a map and establishing a verified
relationship between that shop and a physical building are **two different claims** and stay distinct. In this
inventory every field is given:

- **origin**: `real` (published by a real business or person in PE), `synthetic` (development-generated, recorded in
  `synthetic_provenance` or a development table), `derived` (computed by PE from other fields), `licensed source`
  (third-party data under its own licence — **none is present**), `unknown` (provenance unreadable);
- **identity kind**: `wsp_id admitted` (a permanent building identity, active, admitted from real data),
  `development identity` (a `wsp_id` issued in a development database for a genuine M4 candidate footprint, origin
  `simulated` / non-real admission), `candidate footprint` (an M4 candidate id — never a `wsp_id`), `shop point`
  (the shop's own published point — a placement), `simulated placement` (a development table row), `business`,
  `shop`, `place` (a third-party place — none), `area` (a Commerce neighbourhood rectangle — not a ward);
- **who may see it** and **the claim it makes**.

## 1. Summary

| # | Surface | Kind | Claim before M14 | M14 result |
|---|---|---|---|---|
| 1 | Commerce `GET /api/v1/discovery/*` (9 routes) | API | `building` present = twin link (not confirmed by Commerce) | + `claims` on every card: `point` / `building: twin_link_unconfirmed` / `verified_building_link: false` (always) |
| 2 | Commerce `POST /shops/by-property`, `POST /shops/by-building`, `GET /shops/{id}/building` | API (older, beside the contract) | no production-tap exclusion; no provenance; shops of inactive businesses served | **gap closed**: active businesses only, production excludes development shops (503 when provenance unreadable), `development_data` on every item |
| 3 | Weespas door `GET /insar/discovery/*` | API | `building_identity` verdict | + door-computed `claims` (`verified_building_link` / `development_building_link` / `withheld` / `unverified` / `none`) |
| 4 | Weespas `GET /trade/discovery/identities` | API | verdict per identity | + `building_claim` per identity |
| 5 | Weespas `GET /insar/shops/by-building(s)` (older) | API | shops in a building **without** registry confirmation, no tap | **gap closed**: only identities the registry confirms carry shops (`withheld` otherwise), `identity` / `identities` with `building_claim`, production passes only shops Commerce marks not development |
| 6 | Weespas `GET /insar/shops/near` (property-stitch pins) | API | pins on a listing's footprint, no tap, no provenance | **gap closed**: `placement: property_stitch_footprint` (never a building link), `development_data`, production passes only non-development shops |
| 7 | Weespas web `/trade/discover` (DiscoverPage) | screen | "In a building of the 3D city (development identity)" | "Verified building link" only for a genuine confirmed identity; development link labelled "Development data", never verified; placement said; **limits panel** |
| 8 | Twin client: cards, street list, comparison, profile, building popup | screen | "(development identity)" wording; comparison showed a bare `wsp_id` | one wording (`buildingNote`): "Verified building link: …" / "Development data — development building link: …"; popup summary says which |
| 9 | Twin client: building cart markers, standalone points, simulated placements | screen | already distinct ("Dev" badge, "DEV"/"?" points, "SIM") | unchanged (correct) |
| 10 | Twin `GET /v1/assets/{wsp_id}` (`discovery_eligibility`) | API | the identity authority's verdict | unchanged; finding F-3 below |
| 11 | Twin `GET /v1/urban/*` | API | geometric, labelled | unchanged; finding F-4 below |
| 12 | Twin `GET /v1/places/status` (new) | API | — | third-party places: per-feature licence gate; nothing publishable (DS-COM-001 not acquired) |
| 13 | Commerce trade feed / search / storefront / shop profile / public catalogue | API + screens (other workstreams) | no building claim; **no production-tap exclusion of development shops** | out of M14's discovery scope — finding F-1 (owned by the trade / storefront workstreams and AC-13H-17) |

## 2. Commerce — the public discovery contract `pe-commerce-discovery/1`

Router `commerce/routers/discovery.py` (routes at 68 `/contract`, 75 `/neighbourhoods`, 84 `/shops`, 102
`/shops/{shop_id}`, 110 `/products`, 132 `/buildings`, 142 `/street`, 156 `/compare/{shop_id}`, 166 `/dev/placements`);
service `commerce/services/discovery.py`; allow-list `commerce/schemas/discovery.py`. **Who may see it:** any signed-in
person with a Commerce token carrying `read:feed` (`_reader`, router line 46), access class `discovery`, no shop
context, as the restricted runtime role with the public-read policies only. **Taps:** `production()` (service line
276, `COMMERCE_ENV`); production excludes development shops / businesses / listings in the query (`_genuine_shop`
317, `_genuine_listing` 322, `_eligible` 409) and answers 503 `provenance-unavailable` when the provenance cannot be
read (`require_tap` 310). **Eligibility:** shops of ACTIVE businesses only (join on `public_business_names`, 409).

### 2.1 Shop card (`ShopCardOut`, schema line 83; built by `shop_card`, service 444)

| Field | Origin | Identity kind | Claim | Notes |
|---|---|---|---|---|
| `shop_id` | real (or synthetic, see `provenance`) | shop | this shop location | never collapsed with another shop |
| `business_id` | real / synthetic | business | the business the shop belongs to | distinct from `shop_id` and `wsp_id` |
| `trading_name` | real / synthetic (published) | business | the published trading name | from the owner-owned view `public_business_names` |
| `name`, `shop_category`, `description`, `media.*` | real / synthetic (published by the owner) | shop | published shop facts | |
| `location {status, lat, lng, basis: shop_published_point}` | real / synthetic (owner-set point) | **shop point** | "the shop says it is HERE" — a **placement**, says nothing about a building | `_location_out` 425 |
| `building {wsp_id, floor, unit, shop_number, entrance, wayfinding}` | derived (the twin's reference result applied by `apply_result`) + owner-published location details | `wsp_id` (admitted **or** development identity — Commerce cannot tell) | the twin LINKED the shop's reference to this identity — **not** confirmed by Commerce | `_building_out` 417: only `building_identity_status = linked` and a point |
| `claims {point, building, verified_building_link}` (**M14**) | derived | — | `point`: `shop_published_point` / `none`; `building`: `twin_link_unconfirmed` / `none`; `verified_building_link`: **always `false`** | `claims_out` 436; `ClaimsOut` schema 66 |
| `neighbourhood {slug, name}` | derived (Commerce rectangle containing the point) | area | approximate area, **not a ward** | `_resolve` 243 |
| `rating {average, count, available, basis, scope}` | derived (verified purchases, synthetic reviews excluded) | business/seller | verified-purchase rating | `verified_ratings` 368; unavailable ≠ none |
| `provenance {development_data, basis}` | derived (`synthetic_provenance`) | — | `true` development-generated / `false` not recorded / `null` unknown | `provenance_out` 333 |

`ShopDetailOut` (schema 111) adds `hours`, `fulfilment` (published); `ComparedShopOut` (129) adds `catalogue` (public
catalogue only: count, categories, price range); `StreetShopOut` (133) adds `street {along_m, offset_m}` (derived from
the client-supplied centreline — never a building). `ProductCardOut` (137): published catalogue item fields, `in_stock`
a **boolean** (never the quantity), its `shop` card and `provenance` (listing, shop or business recorded).

### 2.2 Answers

| Route | What it claims | Identity rule |
|---|---|---|
| `/buildings?wsp_id=…` (`buildings`, service 570) | the shops the twin LINKED to each asked canonical `wsp_id` — every shop its own card; several businesses per building | exact `wsp_id` equality, `linked`, a point; `building_rule: linked_by_twin_reference_only`; never proximity, never a candidate |
| `/street?line=…` (`street`, 594) | shops whose OWN point lies within `width_m` of the client's trace | a spatial search of points — never a building placement; `basis: client_supplied_centreline` |
| `/shops`, `/shops/{id}`, `/products`, `/compare/{id}` | published cards | as §2.1 |
| `/neighbourhoods` (253) | the Commerce rectangles | `neighbourhood_basis` says "not an official ward"; `wards: {available: false}` |
| `/dev/placements` (`dev_placements`, 779) | **simulated development placements** of seeded shops — labelled `simulated_development_placement` | development only (404 in production whatever the flag); no `wsp_id`, no candidate id; superseded once a shop is linked |
| `/contract` (`contract`, 819) | the machine-readable rules — **M14** adds `claims` (incl. "third-party places: not served — DS-COM-001") | — |

**Never in any answer** (pinned by `commerce/tests/test_discovery_public_fields.py` and
`commerce/tests/test_public_discovery_fields.py`): stock quantities, supplier data, sales / finance figures, the
WeeStock credit profile (OD-25), staff / membership, customers, conversations, presence, registration reference, legal
name, owner identity, seller id, contact, handle, property stitch key.

## 3. Commerce — the older shop-location reads beside the contract (`commerce/routers/sellers.py`)

These are declared `discovery` and reached by Weespas server-side (`weespas/services/commerce_read_client.py`) for the
InSAR map's shop pins and building lookups.

| Route (sellers.py) | Fields | Origin / identity | Who | Claim | Before M14 → M14 |
|---|---|---|---|---|---|
| `POST /shops/by-property` (544) | `property_uuid` (asked), `shop_id`, `name`, `category`, `wsp_id`, **`development_data`** | shop; `property_uuid` = the shop owner's property stitch (a listing footprint key) | `read:feed` | "this shop sits on that footprint" (owner's stitch) | no tap / provenance / eligibility → `_located` (582) → `discovery.eligible_located_shops` (service 337) |
| `POST /shops/by-building` (591) | `wsp_id`, `shop_id`, `business_id`, `name`, `category`, floor/unit/…, **`development_data`** | shop, business; `wsp_id` linked | `read:feed` | shops LINKED to the identity (not confirmed) | same |
| `GET /shops/{id}/building` (641) | `shop_id`, `wsp_id`, `status`, **`development_data`** | shop; the link status | `read:feed` | the stored link outcome | an inactive-business or (production) development shop now answers 404 like an unknown shop |

## 4. Weespas — the doors

### 4.1 `/insar/discovery/*` (`weespas/routers/insar_discovery.py`) — the Twin client's only way to Commerce

**Who:** a Weespas telemetry token bound to a device session (`_principal`, line 75), rate-limited; Weespas mints a
60 s `read:feed` Commerce token per request. **Allow-list:** `weespas/services/commerce_discovery_client.py` (`CARD`
etc.; **M14** adds `claims`, recomputed by the door). **Taps:** `apply_tap` (135): production passes only records whose
`development_data` is exactly `false`. **Building:** `verify_card_buildings` (184) asks the Twin registry
(`twin_identity_client.verify_identities`), `_stamp` (171) keeps `building` only for `eligible`, otherwise
`building: null` + `building_identity {state, reason}`. **M14:** `building_claim` (155) / `card_claims` (164) set
`claims` on every card leaving the door:

| `claims.building` | When | `verified_building_link` |
|---|---|---|
| `verified_building_link` | registry: eligible, **not** development | `true` |
| `development_building_link` | registry: eligible on the development tap, development identity ("Development data") | `false` |
| `withheld` / `unverified` | ineligible / could not be checked (association removed) | `false` |
| `none` | the card names no building — its point is a placement | `false` |

Routes: `/neighbourhoods` 214, `/shops` 224, `/products` 241, `/buildings` 265 (adds `identity`, `withheld[]`,
`withheld_development`, `environment`, `identity_check`), `/street` 314, `/shops/{id}` 325, `/compare/{id}` 337,
`/dev/placements` 357 (development only, labelled rows only).

### 4.2 `/trade/discovery/identities` (line 384) — the Weespas trade app's identity question

Ordinary Weespas session with a device session; 1 … 50 canonical identities; answers `state`, `reason`,
`development_data`, and (**M14**) `building_claim` per identity. `/trade/discover` shows a building only for `eligible`.

### 4.3 Older routes in `weespas/routers/insar.py`

| Route | Fields | Claim | Before M14 → M14 |
|---|---|---|---|
| `GET /insar/shops/near?aoi=` (332) | `property_uuid`, `insar_building_id`, `shop_id`, `name`, `category`, `confirmed` (a structural assessment exists — provenance, not safety), **`development_data`**, **`placement: property_stitch_footprint`** | a shop pin ON the footprint the LISTING owner's property stitch names — a placement, **never** a verified building link; no `wsp_id` (private to the listing owner) | provenance passed; production passes only `development_data === false`; the claim is named |
| `GET /insar/shops/by-building` (525) | `reference`, `resolution`, `wsp_id`, `shops[]` (+ `development_data`), **`identity {state, development_data, building_claim, reason}`** | shops in ONE building | **gap closed:** the building carries shops only when the Twin registry confirms it now (`resolution: withheld` otherwise); production tap (`_tap_keeps` 642, `_identity_claim` 648) |
| `GET /insar/shops/by-buildings` (676) | `buildings{wsp: shops}`, `partial`, **`identities{wsp: claim}`** | shops of several buildings | same — unconfirmed buildings are absent from `buildings` and listed in `identities` |

No Twin client screen calls the last two any more (the client's `useBuildingShops`, `InSAR-Final-main/frontend/src/lib/
workspace/twinShops.ts:107`, has no caller; markers come from `/insar/discovery/buildings`) — they are closed anyway
because they are reachable.

## 5. Weespas web — `/trade/discover` (`weespas-frontend/src/pages/DiscoverPage.tsx`)

Signed-in person (TeamShell gate); Commerce discovery read directly with the person's own Commerce token
(`weespas-frontend/src/api/discovery.ts` `discoveryApi`, line 95); identities asked of Weespas
(`verifyBuildingIdentities`, line 140; fail closed: no answer = unverified).

| Element | Shows | Origin label | Identity kind | Claim (M14) |
|---|---|---|---|---|
| Shop card `ShopResult` (78) | name, trading name, category, neighbourhood area, where, rating | `ProvenanceBadge` "Development data" / "Provenance unavailable"; **M14** extra "Development data" badge (`discover-link-development`) when the LINK is a development identity | shop, business (`data-business`) | `data-building` = `buildingClaim` (45): `verified` / `development` / `ineligible` / `unverified` / `checking` / `none`; `data-point` = point status; `where` (54): "Verified building link — in a building of the 3D city" **only** for a genuine confirmed identity; "Development data — development building link (not a verified building)"; "Not linked to a building — the shop's own published point (a placement only)" |
| "Shops in this building" panel (448) | every shop the twin linked, each separately; "N shops of M businesses — each listed separately" (460) | development identity: "Development data — a development building identity of the 3D city — not a real-data admission" | `wsp_id` | opened only for a confirmed (verified or development) identity |
| Profile `ShopProfile` (207), comparison `CompareTable` (141) | hours, fulfilment, public catalogue (boolean availability), "Where" row, "Data" row | badges / Data row | shop | same `where` |
| Area and ward notes | "Neighbourhood areas are approximate Commerce areas, not official wards"; ward filter disabled | — | area | — |
| **Limits panel `DiscoveryLimits` (190, M14)** | what is shown and its limits: PE businesses only, no third-party places (no licensed dataset); a point is a placement; "Verified building link" only for a genuine admitted identity confirmed for this session, development identities labelled and never verified; "Development data" / "Provenance unavailable"; areas are approximate; ratings are verified purchases; nothing private is shown | — | — | — |

The storefront's branch map (`weespas-frontend/src/components/map/BranchMap.tsx`) shows branch **points** only (no
building claim) — storefront workstream, not changed here.

## 6. Twin web client (`InSAR-Final-main/frontend/src`)

All Commerce data arrives through the Weespas door (§4.1) with the telemetry token (`lib/workspace/commerceDiscovery.ts`).
`parseCard` (134) keeps `building` only for the door's `eligible` verdict with a boolean development flag and a canonical
`wsp_id`; `whereNote` (104) and (**M14**) `buildingNote` (111) are the one wording:

| Surface | file:line | Origin label | Identity kind | Claim |
|---|---|---|---|---|
| Building cart marker | `components/workspace/WorkspaceMap.tsx` 538-546, `BuildingShops.tsx` 22-41 | "Dev" badge, title "DEVELOPMENT DATA" for a development identity | `wsp_id` — the door's verdict **and** the client's own re-check of `GET /v1/assets/{wsp_id}` (`verifyIdentity`, commerceDiscovery.ts) + drawn tile + in view | "N shops in this building" |
| Building popup | `DiscoveryPopup.tsx` 149-220 | "Development data — a development building identity, not a real-data admission" | `wsp_id` | **M14**: summary says "verified building link … confirmed active, current and admitted" only for a genuine identity, "development building link … not a verified building" otherwise |
| Shop card / comparison / street list / profile | `DiscoveryPopup.tsx` 37-114, `StreetExplorer.tsx` 120-126, `DiscoveryWorkbench.tsx` 100-105, 305 | `ProvenanceBadge`; **M14** "Development data — development building link: wsp…" | shop / `wsp_id` | **M14**: one wording — "Verified building link: wsp…" only for a genuine identity |
| Standalone shop point | `WorkspaceMap.tsx` 522-536, popup `CityWorkspace.tsx` 872-893 | "DEV" / "?" markers | shop point (`standalonePoints`, commerceDiscovery.ts 693: only shops with `building === null`) | "its own published location, not linked to a building" — a placement |
| Simulated development placement | `WorkspaceMap.tsx` 527-531 ("SIM"), `CityWorkspace.tsx` 878-883 | "Simulated development placement … not a real location, not a building link" | simulated placement | none; development builds with `VITE_DISCOVERY_DEV_PLACEMENTS=1` only |
| Street explorer | `StreetExplorer.tsx` 48-134 | — | shop points along the user's trace ("your trace, not an official street register") | points along a line |
| Building inspector | `BuildingInspector.tsx` 190-241, `twin3d/BuildingPanel.tsx` 42-86, `identity/AssetPanel.tsx` 54-56 | "Test identity" (identity scope test), "synthetic" chip for origin `simulated` | `wsp_id` (permanent) **or** candidate footprint ("Candidate — no permanent identity") | identity facts — no shop claim; finding F-2 |
| Urban analysis panel | `UrbanAnalysisPanel.tsx` 522+, `lib/workspace/urbanAnalysis.ts` 157-211 | "Development data — synthetic test fixture" when the source says so; per-item synthetic / identity marks | "Twin building asset {wsp}" vs "Candidate footprint {id} — not a building identity" | "Geometric measurement — not a statutory / legal determination"; finding F-4 |

## 7. Twin API

| Route | Fields | Who | Claim |
|---|---|---|---|
| `GET /v1/assets/{wsp_id}` (`twin/api/app.py` 707) | identity, admission presence, `discovery_eligibility` (`twin/api/discovery_eligibility.py` `evaluate`: eligible, development_data, origin_class, allowlist, reasons) | Weespas session (`authenticate`) | the identity authority's verdict for THIS environment — production: real-data origins only |
| `GET /v1/urban/*` (`twin/api/urban.py` 587-698) | geometric measurements with quality, limitations, input source; items `identity {status: synthetic / admitted / not_admitted}`; `source=m6_candidates` → `id_kind: candidate_id` | Weespas session | geometric, never legal; candidate ids are never presented as `wsp_id` (privacy refuses a `wsp_id` with the candidate source) |
| **`GET /v1/places/status`** (`twin/api/places.py`, M14) | gate state, DS-COM-001 catalogue entry (NOT ACQUIRED, licence NOT VERIFIED), `available: false`, `registered_sources: []` | Weespas session | no third-party place is published; there is no route that lists places (`twin/places_contract.py` `publish` is the only way out, and every feature is checked) |

## 8. Third-party places (M14-REQ-1, DS-COM-001)

**No licensed external places dataset is present or acquired** — `docs/insar-city-digital-twin/03-data-source-catalogue.md`
DS-COM-001 (Overture places) is NOT ACQUIRED; no file, table or loader for it exists in the tree (searched: `overture`,
`places`, `DS-COM-001` across `twin/`, `commerce/`, `weespas/`, `InSAR-Final-main/`, `dev/`). The safe gate is
`twin/places_contract.py`: `REGISTERED_SOURCES` is empty (line 71), `licence_check` (155) checks every feature,
`publish` (168) returns only features whose every source entry carries a verified licence of a registered, acquired,
licence-verified, authorised source; synthetic places only on the development tap, labelled "Development data";
a place is a point and never a building link. The real-data part stays blocked (implementation record §5).

## 9. Findings (not changed by M14 — owner named)

- **F-1 — Commerce trade surfaces have no production-tap exclusion of development shops.** The feed (`commerce/routers/
  feed.py` 22), search (`search.py` 26), storefront (`sellers.py` 495, the `@handle` storefront), shop profile
  (`sellers.py` 517), public catalogue (`catalogue.py` 152, 167) apply no `synthetic_provenance` rule (only
  `services/discovery.py` and `routers/shop_floor.py` read it). They make no building claim (M14's subject), so they
  are recorded, not changed here: owners are the trade-page / storefront workstreams and the record-origin hardening
  of M13 (AC-13H-17).
- **F-2 — The building inspector labels a development identity only for `origin_class = simulated`.**
  `identity/AssetPanel.tsx` 56 does not use `discovery_eligibility.development_data` (which also covers
  `rests_on_simulation` and a non-real admission); `twin3d/BuildingPanel.tsx` shows "Permanent identity" without a
  development label unless the identity scope is `test`. No shop claim is made there; recommended follow-up for the
  Twin client (M15 twin work or a later H-round).
- **F-3 — `identity.permanent` of `GET /v1/assets/{wsp_id}` is hard-coded `true`** (`twin/api/app.py` 721) whatever
  `issued_at` says. The discovery gate does not rely on it — `discovery_eligibility.permanent` is computed from the
  ledger (`issued_at`) and every door checks that — but any other reader is misled. Owner: twin identity API.
- **F-4 — Urban analysis, twin source:** the twin input envelope (`TWIN_INPUT`) carries no `evidence_class`, so the
  source-level "Development data" banner never shows for `source=twin`; per-item marks need an `inputs` entry that the
  "nearest" list does not pass (`UrbanAnalysisPanel.tsx` 370). Owner: M11 urban analysis.
- **F-5 — `business_id` appears in DOM data attributes** (`DiscoveryPopup.tsx` 47, `DiscoverPage.tsx` `data-business`).
  It is a published identifier of the contract (not private); noted for completeness.
