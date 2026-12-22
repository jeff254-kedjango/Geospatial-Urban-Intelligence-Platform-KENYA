# Commerce feature acceptance register — F-01 … F-55 (M13 / WP-C13, AC-C13-4)

Specification: [15 — Commerce development plan §11](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#11-wp-c13--m13-reputation-verification-cross-platform-integration-and-commerce-acceptance),
item 10: **AC-C13-4 — "Every feature F-01 … F-55 is PASS in the acceptance register, or carries an owner-recorded
waiver."** The features are the rows of the traceability matrix
([15 §12](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#12-feature-traceability-matrix)); the
acceptance register is [engineering-acceptance-register §11](../insar-city-digital-twin/engineering-acceptance-register.md#11-commerce-workstream-m7--m13--planned-acceptance)
and the per-package records `wp-c7-acceptance-record.md` … `wp-c12-acceptance-record.md`.

## How a feature's status is decided

This table is the **machine-checkable** part of the register. It names, for every feature, the milestone criteria
that accept it — the "Acceptance test" column of 15 §12; where that column names a test file, the criterion whose
check runs that file. **It carries no status.** The status of each feature is derived, on the current tree, by

```
dev/audit/pe-audit features            # exit 0 only when every F-01 … F-55 is accepted; --json for the details
```

(`dev/audit/features.py`) from the recorded results of its criteria (`milestones/results/M<N>.json`), with the same
rules as `pe-audit status`: a result produced on different content is STALE, a transcribed older record is HISTORICAL,
and neither is a pass. A feature is

- **PASS** when every one of its criteria is a current PASS; **PASS WITH LIMITATIONS** when every one is a current pass
  and at least one carries a recorded limitation;
- **FAIL / BLOCKED** when a criterion is recorded so on the current tree; **NOT RUN** when a criterion has no result;
- **NOT VERIFIED** otherwise — a criterion's result is not current, is itself NOT VERIFIED, or 15 §12 names a test
  file that none of the feature's criteria runs.

A feature that is not a pass is accepted only by an **owner-recorded waiver**: the Waiver cell then names a record
(repository path, optionally `#anchor`) that exists, names the feature id and says that it is waived. Engineering never
writes such a record and never fills that cell for the Owner (CLAUDE.md §5); the check only verifies that one exists.
Every cell below reads "—": **no feature carries a waiver.** The "Open decisions" column is copied from 15 §12; it does
not change a status (the decisions themselves are criteria of their milestones, with their safe defaults).

The check also holds this table to the specification: every F-01 … F-55 exactly once, and every acceptance criterion
id that 15 §12 names for a feature among that feature's criteria. AC-C13-4 is wired in
[`M13.toml`](../insar-city-digital-twin/milestones/M13.toml) to `pe-audit features`; its result is in
[STATUS.md](../insar-city-digital-twin/milestones/STATUS.md#M13).

## The register

<!-- feature-register:begin -->
| ID | Feature | Criteria | Open decisions | Waiver |
|---|---|---|---|---|
| F-01 | Building, business, shop location as three entities | `M7:AC-C7-1` | — | — |
| F-02 | One building → many independent shops / businesses | `M7:AC-C7-1`, `M7:AC-C7-3` | — | — |
| F-03 | One business → many branches in many buildings | `M7:AC-C7-2` | — | — |
| F-04 | Business before a mapped / verified location | `M7:AC-C7-4` | — | — |
| F-05 | Floor, unit, shop number, entrance, wayfinding | `M7:AC-C7-4` | — | — |
| F-06 | Building ownership ≠ business ownership; no silent merge on building-identity change | `M7:AC-C7-6` | — | — |
| F-07 | Duplicates prevented by the entity's own identity | `M7:AC-C7-5` | — | — |
| F-08 | Owner: registers, owns, governs, appoints Manager, reads finances (read-only), not building owner | `M7:AC-C7-1`, `M8:AC-C8-7` | OD-30 | — |
| F-09 | Manager: operations, staff, permissions, permitted finance, bounded delegation, cannot rewrite history | `M8:AC-C8-1`, `M8:AC-C8-2`, `M8:AC-C8-3`, `M8:AC-C8-4`, `M8:AC-C8-5`, `M8:AC-C8-6`, `M8:AC-C8-7`, `M9:CW-C9-OD30`, `M10:AC-C10-3` | OD-29, OD-30 | — |
| F-10 | Staff as individuals; duty profiles (six named) | `M9:CW-C9-OD30` | OD-29 | — |
| F-11 | Outcomes allowed / denied / approval required (Manager approval / PIN) | `M8:AC-C8-7` | OD-29 | — |
| F-12 | Every sensitive action attributable to the person | `M8:AC-C8-7` | — | — |
| F-13 | Permission catalogue — nine areas | `M8:AC-C8-6` | OD-29 | — |
| F-14 | Shop-scoped records, server-derived scope, API enforcement | `M8:AC-C8-1` | — | — |
| F-15 | Database-level enforcement; commerce_app grants; deny on missing context; pooling safe | `M8:AC-C8-2`, `M8:AC-C8-4` | OD-27, OD-28 | — |
| F-16 | Cross-shop access only for published data or explicit service identities; background jobs with identities | `M8:AC-C8-3`, `M8:AC-C8-8` | OD-28 | — |
| F-17 | Revocation and delegation expiry enforced at server (and database) | `M8:AC-C8-5`, `M10:AC-C10-3` | OD-27 | — |
| F-18 | Business / shop profiles, branches, opening hours, location details | `M9:AC-C9-1` | — | — |
| F-19 | Products / services, categories, variants, descriptions, photos, media | `M9:AC-C9-2` | — | — |
| F-20 | Prices, discounts, promotions, offers | `M9:AC-C9-2` | — | — |
| F-21 | Catalogue creation and publishing | `M9:AC-C9-3` | — | — |
| F-22 | Stock, adjustments, transfers, suppliers | `M9:AC-C9-1`, `M9:AC-C9-2` | — | — |
| F-23 | Baskets, orders, sales, order management, fulfilment | `M9:AC-C9-4` | — | — |
| F-24 | Per-branch staff, stock, hours, fulfilment | `M9:AC-C9-1` | — | — |
| F-25 | Customer assistance and shop-level operations | `M9:AC-C9-5`, `M12:AC-C12-2` | — | — |
| F-26 | Durable, uniquely identified financial / receipt records | `M10:AC-C10-2` | — | — |
| F-27 | Records not updatable / deletable by shop users or runtime roles | `M10:AC-C10-1` | OD-32 | — |
| F-28 | Refunds, reversals, corrections, chargebacks, adjustments as linked records | `M10:AC-C10-2` | — | — |
| F-29 | Actor, scope, event, time, amount / currency, reason, order / payment, correlation captured | `M10:AC-C10-2` | — | — |
| F-30 | WeeStock through explicit, versioned contracts; its source-of-truth preserved | `M10:AC-C10-6` | OD-32 | — |
| F-31 | Temporary financial delegation (scope, action, start / expiry, revocation, reason, every use, no onward, within authority) | `M10:AC-C10-3` | — | — |
| F-32 | Delegation caps, transaction limits, shifts, extra approvals | `M10:AC-C10-3` | OD-31 | — |
| F-33 | Durable receipt in the Weespas account + in-app notification | `M10:AC-C10-4` | OD-33 | — |
| F-34 | FCM push | `M10:H-C10-13` | OD-33 | — |
| F-35 | SMS fallback / chosen | `M10:H-C10-13` | OD-33 | — |
| F-36 | WhatsApp Business opt-in adapter | `M10:H-C10-13` | OD-33 | — |
| F-37 | Outbox, idempotency, bounded retries, delivery status, failure log; no duplicate receipts | `M10:AC-C10-4`, `M10:H-C10-10` | OD-33 | — |
| F-38 | Communication preferences and consent; minimal previews | `M10:AC-C10-5` | — | — |
| F-39 | Receipt ≠ KRA eTIMS invoice; integration path | `M10:AC-C10-7` | OD-34 | — |
| F-40 | Shop-scoped presence, visible to authorised members only; not tracking | `M12:AC-C12-2` | OD-36 | — |
| F-41 | Quick prompts: 10 s unopened expiry with body deletion; opened → persistent chat | `M12:AC-C12-1` | OD-35 | — |
| F-42 | Chat: text, emoji, images, location sharing | `M12:AC-C12-2`, `M12:AC-C12-4` | OD-35 | — |
| F-43 | Voice notes | `M12:AC-C12-6` | OD-35 | — |
| F-44 | Live voice calls | `M12:AC-C12-6` | OD-37 | — |
| F-45 | Floating chat window; sender name, shop title / role, photo | `M12:AC-C12-4` | — | — |
| F-46 | Customer controls (accept, mute, block, report, end); consent indicators; permission before contact | `M12:AC-C12-3`, `M12:AC-C12-4` | OD-36 | — |
| F-47 | Secure attachments + malware scanning; retention; rate limits / anti-spam | `M12:AC-C12-5`, `M12:AC-C12-7` | OD-35, OD-24 | — |
| F-48 | Social Commerce: browse shops, products, media, catalogues, categories, offers | `M11:AC-C11-2` | — | — |
| F-49 | From a profile: enter shop, ask, basket, order, transaction | `M11:AC-C11-2` | — | — |
| F-50 | Floating basket marker above a building with ≥ 1 discoverable shop | `M11:AC-C11-1` | — | — |
| F-51 | Popup with every eligible shop as a separate card; card → profile / catalogue | `M11:AC-C11-1` | — | — |
| F-52 | Filters: shop category, product category, combined, area ("butchers in Kilimani"), street exploration, comparison | `M11:AC-C11-3` | — | — |
| F-53 | Ratings and reviews, verified vs unverified, moderation, disputes | `M13:AC-C13-1`, `M13:AC-C13-2` | OD-38 | — |
| F-54 | Discovery exposes only permitted public fields | `M11:AC-C11-4` | OD-25 | — |
| F-55 | Platform responsibilities and integration rules (§13) | `M13:AC-C13-3` | — | — |
<!-- feature-register:end -->

## Mapping notes (where the row is not a literal copy of 15 §12)

- **F-05** — 15 §12 names `test_shop_location.py`; it is a target of `M7:AC-C7-4`.
- **F-09** — adds `M9:CW-C9-OD30` (Manager governance as decided, OD-30) beside the AC ids 15 §12 names.
- **F-10** — 15 §12 names `test_memberships.py`; since 2026-12-21 it is a target of `M9:CW-C9-OD30` (staff
  management), the row's criterion. (Until that date no criterion ran the file and the check reported it not wired.)
- **F-12** — `test_permission_engine.py` is a target of `M8:AC-C8-7`. **F-29** — `test_refunds_linked.py` is a target
  of `M10:AC-C10-2`. **F-32** — `test_financial_delegation.py` is a target of `M10:AC-C10-3`.
- **F-20** — 15 §12 names `test_offers.py`; since 2026-12-21 it is a target of `M9:AC-C9-2`, the row's criterion.
  (Until that date no criterion ran the file and the check reported it not wired.)
- **F-25** — adds `M12:AC-C12-2` (the conversations the row's "(+ conversations M12)" refers to).
- **F-34 … F-36** — 15 §12 names `test_notification_channels.py`; it is the target of `M10:H-C10-13`.
- **F-37** — adds `M10:H-C10-10` (the receipt outbox).
- **F-42** — 15 §12 names `test_shop_floor_isolation.py` (a target of `M12:AC-C12-2`); adds `M12:AC-C12-4` (the chat
  window, location consent and the browser journey).
- **F-45** — 15 §12 names a "browser journey": `M12:AC-C12-4` runs `shop-floor.e2e.cjs`.
- **F-53** — `M13:AC-C13-2` (moderation and disputes) is delivered by another M13 workstream; the feature cannot be a
  pass before that criterion is.
- **F-55** — `M13:AC-C13-3` is the cross-platform suite (`weespas-frontend/e2e/cross-platform.e2e.cjs`).
