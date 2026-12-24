# M17 — executable test runbook (closure, 2026-12-24)

> Every command runs on **disposable** infrastructure (no standing database), sequentially, under the host-wide lock:
> `LOCK="${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}"`. Never wrap
> `dev/audit/pe-audit run` in `flock` — it takes the lock itself. Results are recorded by the tool in
> `results/M17.json` → [`STATUS.md`](../milestones/STATUS.md#M17); never by hand. A skip is not a pass
> (`PE_CI_GUARD=1`, `-p pytest_pe_guard` — the runner sets both).

## 1. The test inventory (recovered from the tree and the batch script, not from collection order)

| File | Profile | Area | Notes |
|---|---|---|---|
| `commerce/tests/test_consent_guard_postgres.py` | commerce-postgres | §6 phone grant | CG-0 … CG-16 |
| `commerce/tests/test_contact_visibility.py` | commerce-sqlite **and** commerce-postgres | contact visibility | needs the phone-visibility key (conftest) |
| `commerce/tests/test_location_attestation.py` | commerce-sqlite | §7 / §10 attestation | LA-1 … LA-5 |
| `commerce/tests/test_listing_translations.py` | commerce-sqlite **and** commerce-postgres | §9.3 OD-41 | LT-1 … LT-8 |
| `commerce/tests/test_m17_drift_postgres.py` | commerce-postgres | §5 H17 | DR-1 … DR-15 |
| `commerce/tests/test_shop_views.py`, `test_live_viewers.py` | commerce-sqlite / -postgres | §10 viewer positions | |
| `commerce/tests/test_order_acceptance_migration.py`, `test_schema_postgis.py` | commerce-sqlite (both dialects inside) | upgrade / fresh install | pins of new tables / triggers |
| `weespas/tests/test_m17_security_scan.py` | weespas | §5 scheduler | SS-1 … SS-9 |
| `weespas/tests/test_m17_adaptive_security.py` | weespas | §11 | AS-1 … AS-7 |
| `weespas/tests/test_auth_flows.py` | weespas | §11 lock-out resistance | |
| `weespas/tests/test_m17_location_and_locale.py`, `test_m17_location_notice.py` | weespas | §9 / §10 | LA, LB, LN |
| `weespas/tests/test_contact_visibility.py`, `test_db_assertions_unit.py` | weespas | §6 issuer side | CVW-10 |
| `weespas/tests/postgres/test_m17_security_store.py` | weespas-postgres | §5 / §11 store | SM-1 … SM-7 |
| `weespas/tests/postgres/test_migration_upgrade.py`, `test_privilege_separation.py`, `test_append_only_lifecycle.py`, `test_downgrade_data_guard.py`, `test_fresh_install.py`, `test_h16b_schema_head.py` | weespas-postgres | single head, upgrade / downgrade | long (≈ 10 – 20 min) |
| `i18n/tests/` | plain | §9 catalogues + review ledger | CAT, RV |
| `ops/ai_guardrails/` | plain | §8 | AIG, AIA, RT |
| `ops/crypto/` | plain | §7 | CA, purposes |
| `ops/test_log_redaction.py` | plain | §10 | |
| `dev/crypto_inventory/tests/` | plain | §7 inventory | INV |
| `weespas-frontend/src/components/trade/ListingTranslation.test.tsx`, `src/components/layout/LanguageSelector.test.tsx`, `src/i18n/hardcoded.test.ts`, `src/location/consent.test.tsx` | vitest | §9 / §10 | component evidence only |
| `weespas-frontend/e2e/m17-location.e2e.cjs` | browser (weespas-e2e) | A-1, B-1 | real built app |

The batch of 2026-12-23 (`m17-batch.sh`) ran four groups; its first run was killed (no result). Its files are all in
the table above.

## 2. Tiers

| Tier | What | Command |
|---|---|---|
| 1 static | catalogue completeness, AI gates, inventory, purposes | `flock "$LOCK" bash dev/audit/runner.sh plain <log> <junit> i18n/tests ops/ai_guardrails ops/crypto dev/crypto_inventory/tests ops/test_log_redaction.py` |
| 2 deterministic units | SQLite / fakes | `flock "$LOCK" bash dev/audit/runner.sh weespas <log> <junit> tests/test_m17_adaptive_security.py tests/test_m17_security_scan.py …` ; `… commerce-sqlite … tests/test_location_attestation.py tests/test_listing_translations.py` |
| 3 disposable PostgreSQL | guards, RLS, drift, migrations | `flock "$LOCK" bash dev/audit/runner.sh commerce-postgres <log> <junit> tests/test_consent_guard_postgres.py tests/test_m17_drift_postgres.py …` ; `… weespas-postgres … tests/postgres/test_m17_security_store.py …` |
| 4 component | vitest | `cd weespas-frontend && flock "$LOCK" node_modules/.bin/vitest run <files>` ; type check `flock "$LOCK" node_modules/.bin/tsc --noEmit` |
| 5 browser | the built app, disposable stack | `dev/audit/pe-audit run M17 --criterion AC-17A-1` (and AC-17B-1) — the tool starts `weespas-frontend/e2e/run-auth-e2e.sh` |
| 6 operational rehearsal | reference baseline, scan as inspector | `flock "$LOCK" ci/h17-reference-baseline.sh commerce /tmp/x/commerce.json` |

The milestone as a whole: `dev/audit/pe-audit sync M17` → `run M17 --only-stale` → `gate M17`.

## 3. What is NOT RUN and how to run it

Every criterion without a check (AC-17B-2, B-3, C-1 … C-4, C-6, D-3, D-5) has no automated check: its test must be
written first (see the acceptance matrix's "remaining" column). External criteria (A-4, B-4, C-8, D-7) need people
(OD-40, OD-42, OD-44, OD-45).

## 4. Clean-up

Disposable clusters stop when their script exits (`ci/lib.sh` traps). A killed run can leave `.ci-work/tmp/pe.*`
(remove it) and PostgreSQL processes listening on 127.0.0.1 high ports owned by `.ci-work` data directories (stop them
with `pg_ctl -D <dir>/data stop -m immediate`). Evidence directories under `~/.local/share/pe-evidence/` are kept —
never edited.
