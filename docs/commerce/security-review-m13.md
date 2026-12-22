# Commerce security review — M13 / WP-C13 (AC-C13-5)

Specification: [15 §11](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#11-wp-c13--m13-reputation-verification-cross-platform-integration-and-commerce-acceptance)
items 5, 8 and 10 — **AC-C13-5: "Security review of Commerce closed (no open high finding); Commerce privacy
requirements all PASS."** Date: 2026-12-21. Tree: `078105d` + the merged wave-2 work (uncommitted) + this change.
The result of AC-C13-5 is in [STATUS.md](../insar-city-digital-twin/milestones/STATUS.md#M13); this document is the
review itself. It is an engineering review, not an Owner acceptance and not an external penetration test.

## 1. Scope and method

Scope: the Commerce service (`commerce/`): `main.py`, `core/` (auth, config, tenancy, `rls*.py`, permissions,
admission, media policy, financial authority / context), all 22 routers in `routers/`, the services they call, and the
schemas. Areas: authentication and session introspection; tenancy and row-level security; permissions; input
validation; IDOR on every router; idempotency; financial guards; upload handling; error leakage; rate limits; secrets
in configuration.

Method: a static review of every router → dependency → service → query path, with each candidate High traced end to
end and checked against the other layers (RLS, dependencies, service checks) before it is called High. The High
finding was then confirmed and fixed with regression tests on SQLite and on PostgreSQL. The other findings are static
results: the file and line references are on the current tree, and the reproductions have **not** been executed
unless the row says so. The repository's own scanners were also run (`ci/security.sh`, §5).

Severity: **High** = a realistic cross-tenant read or write, an authentication bypass, financial manipulation, or a
secret exposure. **Medium** = a control gap that can be exploited only under a further condition, or that causes
disruption without exposing data. **Low** = hardening. **Info** = for the record.

**Open High findings: none.** The one High finding (SR-C13-01) is fixed (§2).

## 2. Findings

| ID | Severity | Finding | Where | State |
|---|---|---|---|---|
| SR-C13-01 | **High** | Stub settlements counted as real payments in production | `commerce/services/payment_rail.py` `get_rail`; `services/settlement.py` `settle`; `services/financial_records.py` `record_payment` (rail) | **FIXED** — regression tests below |
| SR-C13-02 | Medium | The fraud denylist is not checked on the M10 financial writes | `commerce/routers/finance.py:97-189, 234-258` | OPEN |
| SR-C13-03 | Medium | No per-client rate limit; unauthenticated health routes skip admission and fan out | `commerce/core/admission.py:28-53`; `commerce/main.py` `/health/ready`, `/health/authority`; `routers/shop_views.py:107-147` | OPEN |
| SR-C13-04 | Medium | A seller can claim any building footprint id (`property_uuid`) for a shop or listing | `commerce/schemas/catalog.py:199, 269`; `services/catalog.py` `create_shop` / `create_listing`; `routers/sellers.py:544-579` | OPEN |
| SR-C13-05 | Low–Medium | No request body size limit; bodies are parsed before authentication | `commerce/main.py` (no limit); `core/shop_context.py:66-67` | OPEN |
| SR-C13-06 | Low | Legacy seller schemas have no upper bound on money / quantity (500 on overflow) | `commerce/schemas/catalog.py:247, 257, 305, 326, 352`; `schemas/order.py:20, 24` | OPEN |
| SR-C13-07 | Low | The `COMMERCE_ENV` default is development; there is no Commerce production env template | `commerce/core/config.py:136-137, 539-540` | OPEN |
| SR-C13-08 | Low | Concurrent double-submit of a legacy order with one Idempotency-Key gets a 500 (no double effect) | `commerce/services/settlement.py:162-179, 320-408` | OPEN |
| SR-C13-09 | Low | Comment threads publish the author's Weespas account id | `commerce/schemas/engagement.py:116`; `routers/engagement.py:149-172` | OPEN |
| SR-C13-10 | Low | A role claim is kept when the authority answers without a role | `commerce/core/auth.py:111` | OPEN |
| SR-C13-11 | Info | Items for the record (§2.3) | — | — |

### 2.1 SR-C13-01 (High) — stub settlements counted as real payments in production — FIXED

**What was wrong.** The only payment rail is `StubRail`. It moves no money and always answers `ok=True`
(`services/payment_rail.py`). `get_rail()` returned it in every environment, production included. As a result:

- A fixed-price legacy order is `PRICE_LOCKED` as soon as it is opened (`settlement.open_order`).
- Either party may then `POST /orders/{id}/settle` (`routers/orders.py:104-114`, `@declare(SELF)`;
  `settlement.settle` checks only that the caller is a party). The buyer alone could therefore settle an order and no
  money moved. Row-level security allows every write involved (the buyer's stock update, the party's receipt insert
  and order update in `core/rls.py`).
- The stub "settlement" took stock and minted a receipt.
- That receipt counted as **verified revenue**:
  - in the WeeStock credit profile and market (`services/credit_score.py`, `routers/weesstock.py`);
  - in the shop ranking (`services/shop_ranking.py`).
- The buyer could then write a **"verified purchase"** review (`services/reviews.py`).
- The M10 `payments/rail` write used the same stub (`services/financial_records.py`).

That is a simulated sale presented as a payment, which the two-tap rule forbids. It is also realistic manipulation:
one-star "verified" review bombing, draining a shop's stock, and inflating a seller's investor-facing profile from a
second account.

**Reproduction (before the fix, production configuration).** Any signed-in user B:

1. `POST /api/v1/orders` with `Idempotency-Key: k1` and body `{"listing_id": "<fixed-price listing of shop S>"}` →
   201, `PRICE_LOCKED`.
2. `POST /api/v1/orders/{id}/settle` with `Idempotency-Key: k2` → 200, `SETTLED`, `rail_ref = stub-obl-…`.
3. `POST /api/v1/orders/{id}/review` with body `{"rating": 1}` → 201, `basis: verified_purchase`.

**Fix.**

- On the production tap (`COMMERCE_ENV=production…`), `payment_rail.get_rail()` refuses the stub with
  `RailUnavailable`. The decision point is `payment_rail._production()`, which reads `COMMERCE_ENV` on every call.
- `settlement.settle` resolves the rail **before** it takes stock or records anything. It answers **503
  `payment-rail-unavailable`**; the order stays `PRICE_LOCKED`, with no receipt, no stock movement and no verified
  review.
- The M10 rail payment answers 503 `payment-rail-unavailable` and writes nothing. A cash payment is a record of money
  the shop received, not a rail call, and is unaffected.
- The development tap keeps the stub (synthetic data). No guard was weakened, and the behaviour of the development
  tap is unchanged.

**Regression tests:** `commerce/tests/test_security_review_m13.py`. These tests:

- show that the decision follows `COMMERCE_ENV`;
- show that in production neither party can settle through the stub, and that no receipt, stock movement or review
  results;
- show that the development tap still settles;
- show that in production a rail payment is refused and writes nothing, while cash still works.

They run on `commerce-sqlite` and on `commerce-postgres` (the restricted runtime role); results in §4.

**Not covered by this fix (stays as designed, development tap only):** in development a buyer may still settle their
own fixed-price legacy order through the stub. Those records are development data. The Owner's direction for who
confirms a legacy settlement once a real rail exists is outside this review: the real rail does not exist
(`payment_rail.py` docstring).

### 2.2 Medium and Low findings (open; static analysis — reproductions not executed)

- **SR-C13-02 — denylist not checked on financial writes (Medium).**
  - Every M10 financial write depends on `financially_authorised` and `create:trades`, but none on
    `require_settlement_principal` (`core/auth.py:174-191`, the Redis denylist).
  - The legacy money routes and the basket checkout do check it.
  - Reproduction (needs an Owner-approved financial authority that lets Managers write): put Manager M's `sub` on the
    denylist, then `POST /api/v1/shops/{S}/shop-orders/{O}/refunds` with `Idempotency-Key` → 201.
  - Recommended: add the dependency to every financial write.
  - Not changed in this round: it would make the M10 / M13 financial criteria stale, and they are not a High.
- **SR-C13-03 — rate limits (Medium).**
  - The only limit is a global in-flight count per worker (`core/admission.py`), which does not tell clients apart;
    `/health*` is exempt.
  - Two of those health routes are public and expensive:
    - `/health/ready` opens a database connection and pings Redis on every call;
    - `/health/authority` makes an outbound call to Weespas.
  - The anonymous `POST /shops/{id}/heartbeat` accepts any number of new `session_id`s, which inflates view counts.
  - Reproduction: `curl :8003/health/authority` in a loop with no token → one outbound call per request.
  - Recommended: a per-client limit at the gateway (M16), and limiting or internalising the authority probe.
- **SR-C13-04 — `property_uuid` is unverified (Medium).**
  - `ShopCreate` / `ListingCreate` accept any 64-character string; `POST /shops/by-property` returns every shop that
    claims the footprint.
  - Reproduction: `POST /api/v1/shops` with `"property_uuid": "<a competitor's footprint>"` puts the shop on that
    building in the by-property answer.
  - This affects integrity, not confidentiality. `wsp_id` (the twin-linked identity, `by-building`) is sound.
- **SR-C13-05 — body size (Low–Medium).** There is no size-limiting middleware, so a large JSON body is buffered and
  parsed before the 401. Recommended: a body limit at the gateway / ASGI layer.
- **SR-C13-06 — unbounded legacy integers (Low).** For example `PATCH /listings/{own}/stock` with
  `{"delta": 99999999999}` → 500 on PostgreSQL (`DataError`). The M9 / M10 schemas cap at `2_000_000_000`.
- **SR-C13-07 — environment default (Low).**
  - `commerce_env = "development"` by default. An unset or misspelt value (`prd`) gives the development security
    posture: no production key / authority boot guard, no database-assertion requirement, and `/docs` on.
  - There is no `deploy/commerce.env.prod.example`.
- **SR-C13-08 — legacy idempotency race (Low).** The order is check-then-insert. The unique index stops the
  duplicate, but the request that loses the race gets a 500 instead of a replay. The M9 / M10 paths handle this
  correctly.
- **SR-C13-09 — `author_uuid` in comments (Low).** It undercuts the `resolve:shop-owner` protection of owner ids
  (`routers/sellers.py:671-677`).
- **SR-C13-10 — role fallback (Low).** When the authority omits `role`, the token's role is kept. Exploiting this needs
  a Weespas-signed stale staff token. Recommended: treat `None` as `"user"`.

### 2.3 Info (SR-C13-11)

- An approval request can be filed before the `create:trades` scope check refuses (`services/authorisation.py`).
- The heartbeat's `viewing_listing_id` is not checked to belong to the shop (on PostgreSQL, RLS hides drafts).
- Live viewers show followers' phone numbers and area to the shop owner. This is by design (PRIV-SHOP-07, OD-25).
- The introspection secret doubles as the service-to-service push credential. The authority URL is not forced to
  https in production.
- Public storefront reads do not apply the M14 production filter that `by-building` / `by-property` apply.
- Every WeeStock market read appends a `service_purpose_records` row, so any signed-in user can grow that table
  without bound.

## 3. Areas found sound (guards cited)

- **Authentication.**
  - RS256 only (`core/auth.py:78-86`); `exp` and `sub` are required; the `commerce_trade` scope is required.
  - Session introspection on every request, with no cache, so revocation takes effect immediately. It fails closed
    to 503 on a timeout, error, malformed answer or sub/sid mismatch (`services/session_authority.py:90-135`).
  - Production refuses to start without the authority and refuses requests that lack a database assertion
    (`main.py:69-84`, `core/auth.py:114-118`).
  - Hardening note: no `iss` / `kid` check. Issuer separation rests on the key, the scope and introspection.
- **Tenancy and RLS.**
  - The context is transaction-local and re-applied on every `after_begin`; a request without a bound scope raises
    `ScopeMissing` (`core/tenancy.py:250-468`).
  - No SECURITY DEFINER functions.
  - `USING (true)` appears only on public-read tables and purpose roles (`core/rls.py`).
  - Production purposes never fall back to the runtime credential (`tenancy.py:593-596`).
- **Permissions.**
  - Every route must declare a permission or the application does not start (`permissions.check_routes`).
  - The membership engine resolves the tenant from the path, with a uniform 404 (`core/shop_context.py`).
  - The financial engine is separate (`core/financial_context.py`), and the writer is re-checked
    (`services/financial_records.py` `_check_writer`).
- **IDOR — every lookup filters on the path tenant.**
  - Shop orders, baskets, financial records, shop receipts, delegations, catalogue items, offers, suppliers and
    prices, transfers (destination re-authorised, same business), memberships, invitations and approvals (no
    self-approval).
  - Legacy owner routes (`_owned_shop` / `_owned_listing`), inquiries, comment moderation, legacy orders and receipts
    (party check), reviews (buyer only), WeeStock (consent enforced by the purpose role).
- **Financial guards.**
  - A payment must equal the order total.
  - Refunds and chargebacks are capped at the net amount; a reversal requires an untouched payment; corrections and
    adjustments must keep the net within [0, paid].
  - Append-only (no update / delete routes; database guards: AC-C10-1).
  - The order row is locked and the idempotency key fingerprinted.
  - Prices are computed on the server; request bodies use `extra="forbid"`.
- **Idempotency (M9 / M10).** Keys are scoped to the user and shop and replay through
  `operations.commit_or_replay`. A concurrent checkout of the same basket is handled.
- **Uploads.** Commerce has no upload endpoint. Stored media URLs go through `core/media_policy.py` (only `/uploads/`
  or approved origins; dot segments, including `%2e`, refused). Scanning and quarantine belong to Weespas media
  (AC-C12-5).
- **Error leakage.** Database and pool errors become a generic 503 and tenancy errors a generic 500 / 401 / 503. Docs
  and OpenAPI are off in production. A uniform 404 hides other tenants' objects.
- **Secrets.**
  - No default secrets in `core/config.py`.
  - `dev/keys/*.pem` is untracked.
  - `commerce/.env.example` holds no secrets.
  - `COMMERCE_FINANCIAL_AUTHORITY_FILE` and `ETIMS_ENABLED` refuse the start.
  - The repository-wide secret scan is in §5.

## 4. Regression evidence (SR-C13-01)

Evidence directory: `~/.local/share/pe-evidence/2026-12-21-w2/m13-acceptance/` (`sr-c13-01-*`), and the `pe-audit`
evidence of AC-C13-5 under `~/.local/share/pe-evidence/<date>-audit/M13/`. Counts are in the workstream report and in
`results/M13.json` (written by the tool).

## 5. `ci/security.sh`

Run under the shared lock on this tree (`ci/security.sh`, all five checks). The log is
`~/.local/share/pe-evidence/2026-12-21-w2/m13-acceptance/security-sh-run1.log`; its outcome is stated in the workstream
report.

## 6. Commerce privacy requirements (PRIV-SHOP, [privacy-traceability](../privacy/privacy-traceability.md))

AC-C13-5's second half asks for every PRIV-SHOP requirement to PASS, or to be formally waived by the Owner (15 §11
item 8). The check is `dev/audit/gates/tests/test_commerce_privacy_gate.py`: it reads the register and fails while a row is
not IMPLEMENTED. This review does not change any row's status.

| Row | Requirement | Status in the register | Evidence | What it needs |
|---|---|---|---|---|
| PRIV-SHOP-01 | Orders, receipts and settlement readable only by the owner and the customer party | IMPLEMENTED (application level) | party-only reads with a uniform 404 (§3 IDOR); database row-level security since M7 (AC-C8-1 / AC-C8-2 — HISTORICAL in `pe-audit`, not re-run on this tree) | nothing for the row; re-verification of AC-C8-1 / -2 on the current tree |
| PRIV-SHOP-02 | Isolation between shop owners | IMPLEMENTED (application level) | the same, plus AC-C8-4 (pool leaks) — HISTORICAL | same |
| PRIV-SHOP-03 | No automatic staff / administrator read of shop finances | IMPLEMENTED | `require_staff` only on sponsored caps and comment moderation (§3) | — (OD-23 for any exception) |
| PRIV-SHOP-04 | The owner decides the WeeStock listing; publishing does not publish confidential finances | **AWAITING APPROVAL** | opt-in `weesstock_listed`, default off; uniform 404; aggregates only (`cross-platform.e2e.cjs` step 9 checks that no customer, order or receipt id reaches WeeStock) | **Owner: OD-25** (which figures a listing publishes) |
| PRIV-SHOP-05 | Financial delegates by explicit, revocable grant | **FUTURE** (the row predates M10) | delegation built in M10 (AC-C10-3: bounded, expiring, revocable, audited — STALE in `pe-audit`) | engineering: re-run AC-C10-3 on the current tree, then update the row with that evidence |
| PRIV-SHOP-06 | Protection at the database level | **AWAITING APPROVAL** (the row predates M7) | row-level security and purpose roles since M7 on the Owner-approved OD-27 direction (15 §14.1 note); AC-C8-2 — HISTORICAL | a privacy-register update with current evidence; OD-22 as the row names it |
| PRIV-SHOP-07 | A viewer's phone reaches a shop owner only with the viewer's authorisation | **PARTIAL** | interim: `share_phone_with_shops`, default off (PRIV-M12-03) | **Owner: OD-25** (confirm the interim) |

**Privacy half: NOT all PASS.** PRIV-SHOP-04 and -07 wait for the Owner (OD-25). PRIV-SHOP-05 and -06 are records that
predate the controls built since; they need their evidence re-run on the current tree and the rows updated. Nothing
here is waived, and engineering records no waiver.

**Update 2026-12-21 (completion round) — the table above is kept as written.** The evidence of all four open rows was
run on the current tree, each requirement on its own (`~/.local/share/pe-evidence/2026-12-21-m13-completion/privacy/`,
one `.log` / `.junit.xml` / `.meta` per requirement and database), 0 skipped everywhere:

| Row | Run | Result | Status in the register now |
|---|---|---|---|
| PRIV-SHOP-04 | WeeStock endpoint / market, discovery public fields — SQLite, PostgreSQL | 39 / 39, 39 / 39 | **AWAITING APPROVAL** — unchanged: the Owner's OD-25 |
| PRIV-SHOP-05 | staff management, financial delegation, operation permissions, permission engine — SQLite, PostgreSQL | 144 / 144, 199 / 199 | **IMPLEMENTED (engineering)** — updated with this evidence; activation stays with OD-29 / OD-31 |
| PRIV-SHOP-06 | privilege separation, tenant and governance isolation as the real restricted roles — PostgreSQL | 242 / 242 | **IMPLEMENTED** — updated with this evidence, on the Owner-approved OD-27 direction |
| PRIV-SHOP-07 | live viewers, API disclosure (SQLite, PostgreSQL); Weespas user-lookup bridge, shop-floor isolation | 25 / 25, 25 / 25, 18 / 18 | **PARTIAL** — unchanged: the interim of OD-25 is built and tested, the rule is not approved |

**Privacy half: still NOT all PASS — two of seven rows wait for the Owner (OD-25), and only the Owner can close or waive
them.** AC-C13-5 therefore cannot be met by engineering; it is not reclassified, and no waiver is recorded.

**Update 2026-12-22 — OD-25 decided (derived by engineering under the Owner's direction of 2026-12-22).** PRIV-SHOP-07:
option (a), the explicit setting (default off, enforced at Weespas) is the rule. PRIV-SHOP-04: a listing publishes
exactly the written field list (`test_weesstock_market.py::TestPublishedFieldList`) to signed-in users, by the seller's
opt-in, and the seller's card says so. Both rows are IMPLEMENTED in the privacy register
([decision](../insar-city-digital-twin/m5-2/owner-decision-register.md#update-2026-12-22-decisions-derived-by-engineering)).
**Privacy half: every PRIV-SHOP requirement is IMPLEMENTED; AC-C13-5 is a current PASS** (STATUS.md).
