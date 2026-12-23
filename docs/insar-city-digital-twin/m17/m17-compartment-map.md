# M17-C2 — Compartment map: identities, credentials, keys and trust edges (2026-12-23)

> Status: [`STATUS.md`](../milestones/STATUS.md#M17) (generated). Work package **C2** of
> [24 §4.3](../24-m17-regional-accessibility-adaptive-security-pq-agility.md). Read from `ops/db/privileges.py`
> (role models), `ops/db/assertions.py` (key profiles) and each service's configuration on 2026-12-23. **Governing
> principle (D):** compromise of one account, tenant, service or key must not automatically compromise the platform;
> no universal PE credential; `wsp_id`, `business_id` and `shop_id` stay distinct.

## 1. Database credentials (three separate clusters / databases, three role models)

| Service | Owner (NOLOGIN) | Migrator | Runtime roles (each: its purpose only) | Verifier (NOLOGIN, owns `pe_auth`) | Backup |
|---|---|---|---|---|---|
| Commerce | `commerce_owner` | `commerce_migrator` | `commerce_app` (API, tenant-RLS), `commerce_sweeper` (expiry / delivery workers), `commerce_references` (building reviews), `commerce_staff`, `commerce_ranking`, `commerce_weesstock` | `commerce_verifier` | `commerce_backup` (BYPASSRLS, read-only) |
| Twin | `twin_owner` | `twin_migrator` | `twin_api`, `twin_worker`, `twin_reviewer`, `twin_contributor` (definer-function-only paths) | `twin_verifier` | `twin_backup` |
| Weespas | `weespas_owner` | `weespas_migrator` | `weespas_app`, `weespas_worker`, `weespas_authority` | `weespas_verifier` | `weespas_backup` |

No role exists in more than one database; no runtime role has BYPASSRLS, ownership or CREATE; every runtime role's
privileges are audited at start-up (`P.runtime_self_check`) and by `pe-audit`.

## 2. Signing keys and their purpose bindings (one key id = one (issuer, audience, purposes, presenters))

| Profile | Issuer (holds the private key) | Audience | Purposes | Presented by | Blast radius if the private key leaks |
|---|---|---|---|---|---|
| commerce-tenant | Weespas session authority | `pe-db:commerce` | tenant | `commerce_app` | any Commerce account's RLS view — until the kid is revoked (seconds: `assertion-key-revoke`) |
| commerce-review | session authority (key id `.review`) | `pe-db:commerce` | building_review | `commerce_references` | building-review acceptances (only for DESIGNATED reviewers — the database checks the designation) |
| commerce-phone-visibility | Weespas API (key id `.pv`, 2026-12-23) | `pe-db:commerce` | phone_visibility | `commerce_app` | confirmation flags of subscriptions whose person / shop / notice the statement names; Weespas's own grant still decides disclosure |
| twin-session | session authority | `pe-db:twin` | session | `twin_reviewer`, `twin_contributor` | twin reviewer / contributor actions of any account |
| weespas-api | Weespas API | `pe-db:weespas` | user, listing_state, attachment_scan | `weespas_app` | property-document RLS of any Weespas account |
| weespas-worker | Weespas workers | `pe-db:weespas` | retention, listing_state | `weespas_worker` | retention / listing-state jobs |
| *-owner-decision | the Project Owner (offline key; NONE registered) | commerce / twin | owner_decision | the migrators | Owner-reserved authority changes — default-deny while no key exists |

Session tokens: HS256 `SECRET_KEY` (Weespas only); RS256 cross-service token key (verified by Commerce, InSAR,
Mobility, the twin API). Inventory and quantum exposure: `dev/crypto_inventory/inventory.toml`.

## 3. Service-to-service edges

| Edge | Credential | Direction | What it can do |
|---|---|---|---|
| Commerce / InSAR / twin → Weespas `/internal/auth/introspect` | per-caller service secret (`COMMERCE_` / `INSAR_` / `TWIN_INTROSPECTION_SECRET`, must differ) | caller asks | learn whether ONE token is in force (+ a database assertion for the caller's own database) |
| Commerce → Weespas `/internal/commerce/*` | `COMMERCE_INTROSPECTION_SECRET` | Commerce reports | receipts, order notices, contacts (masked / granted), phone-visibility events |
| Commerce → Weespas user lookup | `COMMERCE_USERS_LOOKUP_SECRET` | Commerce asks | names of people a shop already has a relation with |
| Weespas → twin (owner attestations) | RS256 attestation signed by Weespas | browser carries | one owner's link to one building, minutes |
| InSAR pipeline control | `control_api` bearer token | operator → pipeline | run controls |

## 4. Edges found wider than their purpose (C2 findings, 2026-12-23)

| # | Finding | Fix | Status |
|---|---|---|---|
| CF-1 | `SECRET_KEY` (session signing) also seeds the listing-location fuzz and the OTP delivery key — one secret, three purposes; rotating sessions moves fuzzed locations (privacy leak under rotation) | purpose keys derived with HKDF from dedicated secrets; the fuzz key never rotates with sessions | M17-D6 (implemented — see the M17 record) |
| CF-2 | Service secrets are static, without expiry or overlap window | rotation drill with a dual-acceptance window (C3) | M17-C3 |
| CF-3 | `/internal/commerce` went to the authority URL (a process that does not serve it) | `WEESPAS_INTERNAL_URL` (2026-12-23) | DONE |
| CF-4 | The RS256 cross-service token key has no key id: rotation is "everyone at once" | key id + purpose policy with dual acceptance (D6) | M17-D6 |
| CF-5 | Mobility tokens have no revocation path (OD-15) | open decision; Mobility verifies via the session authority when OD-15 is decided | NEEDS OWNER DECISION (OD-15) |
| CF-6 | A dedicated Weespas worker database identity is prepared but awaits the Owner's set-up step | — | Owner step |

## 5. Tests that hold the compartments (credential by credential — AC-17C-1)

Existing, passing on the current tree: `commerce/tests/test_privilege_separation_postgres.py` (each Commerce runtime
role reaches only its tables), `test_tenant_isolation_postgres.py` (tenant RLS), `test_consent_guard_postgres.py`
(the statement key confirms nothing else), `twin/tests/test_h16_db_definer_security.py` (39 definer functions:
pinned search_path, grants, no bypass), `weespas/tests/postgres/test_*row_security*.py`, `test_authority_coverage.py`
(every internal route names its credential). M17-C2 adds the cross-database matrix: each runtime credential tried
against every OTHER service's database is refused (`ops/db/tests/test_compartments.py`).

## 6. Follow-up — 2026-12-23

- **Inspection identities (H17):** one `<service>_drift_inspector` LOGIN role per database (`python -m PE.ops.db.drift
  inspector-sql`): NOINHERIT, no attribute, CONNECT only, member of nothing. The scanner refuses it the moment it could
  write, read business data, belong to a role, own an object or EXECUTE a SECURITY DEFINER function. It is the only
  credential the scan uses in Commerce and Twin; findings are written by the Weespas WORKER into the Weespas security
  store — no credential crosses into another service's database with write rights.
- **New edge:** Commerce → Weespas `/internal/commerce/location-consent/state` (Commerce's existing service secret):
  "did this ACCOUNT allow shop_insights?" — a boolean and a notice version, no location. Weespas → Commerce
  `DELETE /shops/me/view-locations` is called AS THE PERSON (a minted Commerce token, the existing pattern), never with
  a service-wide credential.
- **AI:** no AI identity exists; the runtime (`ops/ai_guardrails/runtime.py`) runs a tool as the person it acts for,
  never with a credential of its own.
