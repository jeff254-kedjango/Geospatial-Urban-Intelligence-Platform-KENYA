# M17 — implementation record (started 2026-12-23)

> Status: [`STATUS.md`](../milestones/STATUS.md#M17) (generated — the results of every criterion live there, never here).
> Specification: [24](../24-m17-regional-accessibility-adaptive-security-pq-agility.md); milestone file
> [`M17.toml`](../milestones/M17.toml). **Order (Owner direction 2026-12-23):** M16 (production readiness) is executed
> LAST; M17 started on 2026-12-23 depending on M10, M12 and M13 — the prerequisites 24 §6 names (receipt / notification text; shop-floor location use and attachment quarantine; evidence quarantine). Corrected in the follow-up of 2026-12-23: the first version said M11 / M14 / M15, which §6 does not support. Nothing here declares Weespas production-ready, and the
> engineering threshold is not Owner acceptance.

## Phase 17.0 — investigation (done)

| Document | Work package | What it establishes |
|---|---|---|
| [m17-threat-model.md](m17-threat-model.md) | C1 | assets, actors, trust boundaries; the 2027–2046 landscape (35 dated sources); 20 abuse cases → control → test with status; the AI-feature inventory (none) |
| [m17-compartment-map.md](m17-compartment-map.md) | C2 | every database credential, signing key, purpose binding and service edge with its blast radius; six findings (CF-1 … CF-6) |
| [m17-location-data-flow.md](m17-location-data-flow.md) | B1 | nine location sources / hops with precision, storage, purpose; the OpenStreetMap tile processor; six findings |
| `dev/crypto_inventory/inventory.toml` + scanner | D1 / D2 | 15 reviewed rows covering all 415 cryptographic call sites of the tree; category, quantum exposure, HNDL relevance, priority per row |
| [m17-ai-guardrail-standard.md](m17-ai-guardrail-standard.md) | C8 | the rules and conformance suite any AI feature must pass; enforced by a CI gate |
| `dev/pq/prototype.py` | D3 – D5 | the installed stack: OpenSSL 3.5.10 under the services' Python (ML-KEM / ML-DSA available), system OpenSSL 3.0.2; SLH-DSA unsupported; measured sizes and latencies (evidence `M17-D/pq-prototype.json`) |

## Phases 17.1 / 17.2 — what is built (engineering, synthetic / development data)

| WP | Built | Tests |
|---|---|---|
| A1 | ONE catalogue format shared by the frontends and the Python services (`i18n/catalogues/*.json`); locales ARE the files; class (general / security / privacy / financial / legal / contractual) and review status per message; CLDR plurals (`Intl.PluralRules` in the browser, the same categories server-side); locale-aware number / currency / date helpers; `<html lang dir>`; Ethiopic font stack | `i18n/tests/test_catalogues.py`; `LanguageSelector.test.tsx` |
| A2 | the LAN selector beside the logo (button + listbox, keyboard and screen reader); device choice before sign-in, the ACCOUNT's choice after (`users.preferred_locale`, `PUT /api/v1/me/locale`); never inferred | `LanguageSelector.test.tsx`; `test_m17_location_and_locale.py` LA-1; browser `m17-location.e2e.cjs` |
| A3 | first tranche converted (selector, location dialog, Privacy Notice page); a hard-coded-string scan (0 on the inventoried screens) and a RATCHET for every other file | `weespas-frontend/src/i18n/hardcoded.test.ts` |
| A4 / A7 | the one-time-code SMS from the catalogue in the recipient's stored language; production never sends an unreviewed protected translation | `test_m17_location_and_locale.py` LA-2 |
| A5 | the release gate (`python -m PE.i18n.check --release`): a shipped locale with an unreviewed protected message is refused; `i18n/shipped.json` = en-KE only (OD-40: no reviewer named) | `test_catalogues.py` CAT-3 |
| A8 | the pseudo-locale `en-XA` (a catalogue file); a sixth real locale added by file only | CAT-4 |
| B2 – B5 | the silent on-load read REMOVED; the `/trade` mount read made passive; storefront distances and the shop heartbeat gated on consent; consent per purpose (discovery / shop_insights), per device and per account, append-only (`location_consent_events`, Alembic `d0e1f2a3b4c5`); the server refuses a location without a current grant and stores it at 2 decimals; revocation deletes the stored positions; Commerce rounds viewer positions too; manual areas without device coordinates | `test_m17_location_and_locale.py` LB-1 … LB-7; `consent.test.tsx`; `test_shop_views.py::TestM17Coarsening`; browser `m17-location.e2e.cjs` |
| B6 | a `/privacy` page (the location part, from the same messages; it says the complete notice is still being finalised — OD-22 / counsel) | — |
| C1 / C2 / C8 | documents above; the AI gate | `ops/ai_guardrails/test_ai_gate.py` |
| D6 (part) | CF-1 fixed: the listing blur has its own secret (`GEO_FUZZ_SECRET`) — rotation of the session key no longer moves blurred markers | `test_m17_location_and_locale.py::test_cf1_…` |
| H17 | `ops/db/drift.py`: scheduled drift control over every role-modelled database, read-only credential (refuses a write-capable one), reviewed baseline, attributable idempotent alerts | `commerce/tests/test_m17_drift_postgres.py` DR-1 … DR-6 |

## Not built yet (the honest remainder — engineering)

- **A:** the rest of the product's screens (ratcheted, not converted); notification / receipt templates and API errors
  as catalogue messages; the logo pixel-diff; Ethiopic glyph check on the reference clients; the twin web client's use
  of the shared catalogues.
- **B:** the log / analytics scan of a journey (AC-17B-5); an access test over the whole route inventory (AC-17B-7).
- **C:** C3 rotation / revocation drills for every key class; C4 cross-service security event record and detectors;
  C5 adaptive policy table (shadow mode — OD-43 safe default); C6 containment drills; the cross-database credential
  matrix test promised by the compartment map.
- **D:** D6 purpose policy with downgrade refusal applied to a consuming service; D7 – D9 lifecycle and rollback
  tests on a migrated purpose.

## External / Owner (cannot be produced by engineering)

OD-40 named human reviewers per language (protected text is never shipped unreviewed meanwhile) · OD-41 listing
translation (originals only meanwhile) · OD-42 final notice wording with counsel (AC-17B-4) · OD-43 adaptive responses
(detection only meanwhile) · OD-44 independent security and cryptographic reviewers (AC-17C-8, AC-17D-7) · OD-45 any
PQ migration approval (prototypes stay outside production) · the twin unit smoke test on a real host.

## Follow-up hardening — 2026-12-23 (on `a1477e5`, uncommitted; NO test was run in this follow-up)

Traceability of every criterion: [m17-acceptance-matrix.md](m17-acceptance-matrix.md). Retained: the purpose-specific
consent model, the account locale and OTP integration, the inventory, the prototypes, the drift scanner's design.

| Area | What changed | Why |
|---|---|---|
| Dependencies | M17 depends on **M10, M12, M13** (24 §6: receipt / notification text; shop-floor location use and attachment quarantine; evidence quarantine) — 07 graph, 07 table row, 24 note, `M17.toml` | the first version said M11 / M14 / M15, which §6 does not support; M16 stays last and is not a prerequisite |
| Location (B) | every location request names its purpose; the dialog is purpose-aware (`discovery`, `shop_insights`); an account withdrawal closes every session of the account; Commerce stores a shop-view position only when Weespas confirms the ACCOUNT allowed `shop_insights` (new internal door `/internal/commerce/location-consent/state`), never for an anonymous viewer, clears a refusing viewer's positions, and offers `DELETE /shops/me/view-locations` (called by Weespas on withdrawal); `ck_shop_view_location_needs_basis`; new search-log centres coarsened | server-side enforcement of each purpose; a frontend flag was the only control for shop_insights |
| Historical cleanup | Weespas migration **e1f2a3b4c5d6** (single head after `d0e1f2a3b4c5`): clears `user_sessions` browser coordinates whose latest discovery decision is not `granted`; count recorded in `privacy_cleanup_events`. Commerce `_apply_m17_location_cleanup`: clears shop-view positions without a basis, logs the count, adds the CHECK | positions collected silently before M17 had no consent; nothing else is touched; no consent is fabricated |
| Gap fixed from `a1477e5` | `location_consent_events` was append-only by trigger but not registered in `ops/db/privileges.py` (start-up would not have noticed it missing) — now an append-only table with its guard | registration = verification |
| Phone grant | the consent guard refuses a statement issued before the row's last clearing (`phone_confirmation_cleared_at`, database-stamped) or before the acceptance; the rule-change notice confirms only a follow from before the rule, created before the statement; `_record_confirmation` re-raises database failures (only 42501 / 28000 are "not confirmed") and answers concurrent confirmations deterministically | replay, row scope, honest failures |
| H17 | `ops/db/drift.py` rewritten: layer 1 = the role-model audit + verifier + each service's row-security rules; layer 2 = a content-addressed, reviewer-attributed baseline (owners, policies, table / column grants, schema CREATE, function EXECUTE / SECURITY DEFINER / search_path, roles, memberships, default ACLs, extensions); seven statuses; inspector refusal (writes, reads business data, memberships, ownership, definer EXECUTE); `inspector-sql`; Celery beat `security.drift_scan` over all three databases → `security_scan_runs`, `security_events`, `security_alerts` (dedup, resolve, re-open, staleness) | the scanner only checked RLS / policies / definers / table grants and only when run by hand |
| AI (C8) | `ops/ai_guardrails/runtime.py` — the mandatory enforcement point (default deny, no authority tools, model output never carries authority, the actor's own permission at execution, digest-bound single-use human approvals, budgets, suspension, redacted audit); Weespas stores `ai_tool_approvals` + audit in `security_events`; the gate requires a feature to name the runtime | a written standard and a CI gate were not an execution control; no AI entry point exists (NOT APPLICABLE stands, with the runtime ready) |
| Crypto (D) | `ops/crypto/agility.py` — algorithm registry, versioned per-purpose policies with windows, alg-bound kid key ring, rotation / revocation, downgrade refusal, tagged digests, production refusal of prototypes; inventory rows for it and for the prototypes (the scan found `a1477e5`'s prototype file uninventoried) | agility as code with lifecycle tests; prototypes stay labelled |
| Locale (A) | catalogue grown 30 → 62 source messages; the three server notification families render in the recipient's language (source byte-identical, drift-tested); navbar labels and a profile language setting use the catalogue; the missing hard-coded-string baseline generated (2 287 strings / 198 files) and its absence made a failure | the selector existed; most of the product did not use the catalogue |
| Test lock | default `~/.local/share/pe-test-coordination/host-wide.lock` (`dev/audit/execute.py`, CLAUDE.md §4, every documented command) | a sandboxed session's `/tmp` is private: the old lock excluded nobody |

**Mechanical churn noted (not reverted):** the `a1477e5` diff of `weespas/services/property_service.py` (≈ 2 100
lines) is line endings only (CRLF / a lone CR → LF) plus trailing whitespace: `git diff -w --ignore-cr-at-eol
46778b2 a1477e5 -- weespas/services/property_service.py` is empty. `weespas/models/property.py`: trailing whitespace only.

## Closure round — 2026-12-24 (M17 — Final Integration, Security Hardening and Testing Readiness)

Source-level findings, corrections, pre-existing defects fixed and the six Commerce candidates resolved:
[m17-closure-findings.md](m17-closure-findings.md). Runbooks: [operational](m17-operational-runbooks.md) ·
[tests](m17-test-runbook.md). Decisions: owner-decision register "Update — 2026-12-24 (M17 closure)" (OD-41 decided by
the Owner's direction; OD-63, OD-64 opened; OD-40, OD-42 – OD-45 materials prepared). New this round: the single-use,
generation-bound phone-grant proof (§6), the H17 review workflow and catalogue (§5, migration `f2a3b4c5d6e7` on the
single head), crypto agility on the location attestation (§7), the architectural AI gate (§8), the translation review
ledger and OD-41 listing translations (§9), log redaction and notice versioning (§10), the adaptive-security engine
(§11). Results: [STATUS.md](../milestones/STATUS.md#M17) only.
