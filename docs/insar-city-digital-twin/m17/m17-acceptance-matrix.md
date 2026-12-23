# M17 — acceptance traceability matrix (follow-up of 2026-12-23, tree `a1477e5` + working changes)

> Status: [`STATUS.md`](../milestones/STATUS.md#M17) (generated) — the ONLY place results live. This matrix is a
> static trace from each criterion (the milestone file's own ids and wording, [24 §2.4 – §5.4](../24-m17-regional-accessibility-adaptive-security-pq-agility.md);
> AC-17H-1 from the implementation plan) to its implementation, enforcement point, boundary, user-visible surface,
> automated tests, required human review and remaining limitation.
>
> **Honest status: 0 of 27 blocking engineering criteria are PASS. Every test named below is NOT RUN on this tree**
> (the host's memory pressure stopped the last runs; this follow-up deliberately ran no test). The 4 external
> criteria (AC-17A-4, AC-17B-4, AC-17C-8, AC-17D-7) are NOT VERIFIED / NEEDS OWNER DECISION. Implementation progress
> ≠ test execution ≠ security verification ≠ Owner acceptance; nothing here is any of the last three.

Legend — **Impl.**: DONE (the mechanism exists end to end) · PART (exists, scope gap stated) · NONE. **Test**: the
automated check wired in `M17.toml` (all NOT RUN).

| Criterion | Impl. | Implementation → runtime enforcement point | Boundary | User-visible | Tests (NOT RUN) | Human / Owner | Remaining limitation |
|---|---|---|---|---|---|---|---|
| AC-17A-1 selector beside logo, five rows, a11y, pixel-unchanged | PART | `LanguageSelector.tsx` in `Navbar.tsx` after the logo link | frontend | yes | `LanguageSelector.test.tsx`; browser `m17-location.e2e.cjs` | — | no logo pixel-diff recorded |
| AC-17A-2 chosen before sign-in, survives, never inferred | DONE | `I18nProvider.tsx` (device → account); `PUT /api/v1/me/locale` (`routers/me.py`, catalogue-validated) | Weespas API | yes (selector, profile setting) | `LanguageSelector.test.tsx`; `test_m17_location_and_locale.py` LA-1 | — | code-scan for IP / GPS inference is the absence of any such path (no dedicated scan test) |
| AC-17A-3 0 untranslated keys, 0 hard-coded strings per screen | PART | catalogue completeness (`python -m PE.i18n.check`); hard-coded scan + ratchet (`hardcoded.ts`, baseline) | build | partly | `i18n/tests/test_catalogues.py`; `hardcoded.test.ts` | — | **2 287 literal strings in 198 files are not converted** (ratcheted); only the selector, location dialog, privacy page and profile language setting are inventoried at 0; the twin client does not use the catalogue yet |
| AC-17A-4 protected text human-reviewed | gate DONE | release gate `python -m PE.i18n.check --release`; production `t()` never returns an unreviewed protected translation | build + runtime | — | `test_catalogues.py` CAT-3 / CAT-6 | **OD-40: named reviewers** | every non-source message is a machine draft; only en-KE ships |
| AC-17A-5 formatting, plurals, Ethiopic | PART | `catalogue.ts` (Intl), `i18n/__init__.py` plural categories; Ethiopic font stack | frontend + server | yes | `test_catalogues.py` CAT-5 | — | no glyph-rendering evidence on reference clients; currency / measurement table not exercised in a browser |
| AC-17A-6 translated listing shows original, provenance | NONE | — | — | — | — | **OD-41** (safe default: originals only — in force) | not built (blocked on OD-41) |
| AC-17A-7 offline messages in stored language | PART | `sms_service.otp_message`; receipt / order / phone-visibility notifications via `services/i18n_text.py` | Weespas services | yes (SMS, inbox) | `test_m17_location_and_locale.py` LA-2, LA-3 | reviewers (OD-40) for non-source text in production | push / WhatsApp adapters are fakes; security notices other than OTP are not yet catalogue messages |
| AC-17A-8 sixth locale by catalogue only | DONE | locales ARE the files (`i18n/catalogues`) | build | — | CAT-4 | — | — |
| AC-17B-1 0 geolocation calls before Allow | DONE | silent reads removed; every caller names its purpose (`location/consent.ts`); passive mounts never prompt | frontend | yes | `consent.test.tsx`; browser `m17-location.e2e.cjs` | — | — |
| AC-17B-2 Not now / manual keep journeys usable | DONE | dialog choices; `AREAS` manual centres | frontend | yes | browser `m17-location.e2e.cjs` | — | area list is a fixed set (no geocoder) |
| AC-17B-3 VPN statements, every locale, reviewed | PART | catalogue messages `location.notice.*` (class privacy) | frontend | yes | `consent.test.tsx`, browser | **OD-40 / OD-42** wording review | translations unreviewed |
| AC-17B-4 notice ↔ data-flow trace, counsel | trace DONE | `m17-location-data-flow.md` | docs | — | — | **counsel (OD-42)** | external |
| AC-17B-5 0 precise coordinates in logs / analytics | PART | server coarsening at 2 decimals: `/sessions/geo`, the Commerce heartbeat, and (follow-up) new `search_logs` centres (`analytics_service.log_search`) | Weespas, Commerce | — | LB-2, LB-11; `test_shop_views.py` TestM17Coarsening | — | historical `search_logs` centres are NOT altered (mixed provenance — not established as browser-derived); nearby-search coordinates are still query parameters (access logs); no log scan of a journey |
| AC-17B-6 revocation stops collection, retention honoured | DONE | `location_consent.record` (all sessions of the account; positions deleted); Commerce `DELETE /shops/me/view-locations` + heartbeat self-clear; historical cleanup (Weespas `e1f2a3b4c5d6`, Commerce `_apply_m17_location_cleanup`) | Weespas + Commerce DB | yes (Turn off) | LB-4, LB-5, LB-8, LB-10; `test_live_viewers.py` TestM17PositionNeedsConsent; `test_m17_security_store.py` SM-2 | — | the retention schedule for consented positions is OD-24 (session lifetime) |
| AC-17B-7 no location disclosure without authority | PART | `/sessions/geo` and the Commerce heartbeat refuse / drop positions without a current grant (account-verified for shop_insights via `/internal/commerce/location-consent/state`); `ck_shop_view_location_needs_basis` | Weespas API + Commerce DB | — | LB-1, LB-3, LB-6, LB-7, LB-9; TestM17PositionNeedsConsent | — | no access test over the whole route inventory |
| AC-17C-1 each credential reaches only its purpose | PART | role models + assertion purposes (`m17-compartment-map.md`); drift layer 1 audits them every scan | DB | — | existing privilege-separation suites; `test_m17_drift_postgres.py` | — | the cross-database credential matrix test is not written |
| AC-17C-2 compromise of one compartment yields 0 others | NONE | — | — | — | — | — | drills not built |
| AC-17C-3 key rotation / revocation drills | PART | `ops/crypto/agility.py` key ring; `ops/db` assertion-key revoke | crypto layer | — | `ops/crypto/test_agility.py` CA-3 | — | no drill on the live key classes |
| AC-17C-4 detection per abuse case | PART | security event store + alerts (`services/security_events.py`); drift detection; AI denials | Weespas DB | — | `test_m17_security_scan.py`, `test_runtime.py` | OD-43 | credential-stuffing / enumeration / probing detectors not built |
| AC-17C-5 proportionate, lock-out resistant responses | NONE | — (OD-43 safe default: detection only) | — | — | — | **OD-43** | not built |
| AC-17C-6 isolation and byte-identical recovery | NONE | — | — | — | — | — | drills not built |
| AC-17C-7 AI conformance or NOT APPLICABLE | DONE (NOT APPLICABLE + runtime) | no AI entry point exists (gate AIG-1); `ops/ai_guardrails/runtime.py` is the mandatory enforcement point; `ai_tool_approvals` guard | runtime + Weespas DB | — | `test_ai_gate.py`; `test_runtime.py`; SM-3 | — | the runtime protects no live path because none exists |
| AC-17C-8 independent assessment | — | — | — | — | — | **OD-44** | external |
| AC-17D-1 inventory covers 100 % | DONE | `dev/crypto_inventory` (17 rows; static scan: 0 uncovered on this tree) | code | — | `test_inventory.py` INV-1 | — | deployed-host libraries (nginx OpenSSL, libpq) are not scanned |
| AC-17D-2 assessed per category | DONE | inventory rows | docs/code | — | INV-2 | — | — |
| AC-17D-3 versioned identifiers, 0 code change to migrate | PART | `ops/crypto/agility.py` (policy versions, alg-bound kids, tagged digests) | crypto layer | — | `test_agility.py` CA-2, CA-6 | OD-45 | **not wired into a consuming service**; hash chains in place do not yet carry the tag |
| AC-17D-4 downgrade refused, checks unchanged | PART | `agility.verify` | crypto layer | — | CA-1, CA-2, CA-4 | — | not yet on a service's live path |
| AC-17D-5 PQ prototypes measured | PART | `dev/pq/prototype.py` (ISOLATED; the HKDF combiner is a demonstration, not a standard hybrid) | — | — | (measurement script; last run killed for memory) | — | measurements not recorded on this tree; SLH-DSA unsupported |
| AC-17D-6 rotation / revocation / rollback on a migrated purpose | PART | key ring + versioned policies | crypto layer | — | CA-2, CA-3 | OD-45 | no purpose migrated |
| AC-17D-7 nothing PQ in production without review | gate DONE | `check_production` refuses an experimental algorithm without OD-45 + review | crypto layer | — | CA-5 | **OD-44 / OD-45** | external |
| AC-17H-1 scheduled drift control, every database, alerts | DONE (untested) | `ops/db/drift.py` (two layers, reviewed baselines, inspector refusal, seven statuses) → Celery beat `security.drift_scan` → `security_scan_runs` / `security_events` / `security_alerts` | every DB (read-only inspector) + Weespas store | — | `test_m17_drift_postgres.py` DR-1 … DR-11; `test_m17_security_scan.py`; `test_m17_security_store.py` | Owner: provision the inspector roles, review and commit the three baselines, run beat | **no reviewed baseline exists yet** (a scan reports MISSING_BASELINE, never CLEAN, until the Owner-reviewed files are committed) |

Phone-visibility confirmation (a WP-C13 / contact-visibility control, hardened in this follow-up — not an AC-17 row):
`commerce/core/rls_contact_visibility.py` (row-scoped statement checks, replay refusal after a clear, rule-change
notice only for pre-rule follows), `commerce/services/contact_visibility.py` (a database failure is no longer reported
as "pending"); tests `test_consent_guard_postgres.py` CG-0 … CG-12 (NOT RUN).
