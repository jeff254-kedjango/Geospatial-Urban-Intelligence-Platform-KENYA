# M17 — acceptance traceability matrix (closure of 2026-12-24, tree `dbb3789` + working changes)

> Status: [`STATUS.md`](../milestones/STATUS.md#M17) (generated) — the ONLY place results live. This matrix is a
> static trace from each criterion (the milestone file's own ids and wording, [24 §2.4 – §5.4](../24-m17-regional-accessibility-adaptive-security-pq-agility.md);
> AC-17H-1 from the implementation plan) to its implementation, enforcement point, tests and remaining limitation.
> The **Result** column copies the audit tool's state on this tree at the time of writing (content-bound: a later
> change of a criterion's paths makes it STALE); the tool, not this table, is authoritative.
>
> Statuses: PASS · FAIL · PARTIAL (built, scope gap stated — the tool may still say PASS for what is wired) · NOT RUN
> (no automated check exists yet) · PENDING HUMAN REVIEW · NOT VERIFIED (external). Implementation progress ≠ test
> execution ≠ security verification ≠ Owner acceptance; nothing here is any of the last three.

| Criterion | Result (tool, 2026-12-24) | Implementation → enforcement point | Tests | Human / Owner | Remaining limitation |
|---|---|---|---|---|---|
| AC-17A-1 selector beside logo, five rows, a11y, pixel-unchanged | **PASS** (10 / 10, real built app on phone / tablet / desktop) | `LanguageSelector.tsx` in `Navbar.tsx` | vitest `LanguageSelector.test.tsx`; browser `m17-location.e2e.cjs` | — | no logo pixel-diff recorded |
| AC-17A-2 chosen before sign-in, survives, never inferred | **PASS** (20 / 20) | `I18nProvider.tsx`; `PUT /api/v1/me/locale` | vitest + LA-1 | — | no dedicated scan for IP / GPS inference (absence of any path) |
| AC-17A-3 0 untranslated keys, 0 hard-coded strings per screen | **PASS** (19 / 19) as wired · PARTIAL in scope | catalogue completeness; hard-coded ratchet (now Vite-native — the build's type check passes) | CAT-1; `hardcoded.test.ts` | — | 2 287 literal strings in 198 files remain (ratcheted, none added); the twin client does not use the catalogue |
| AC-17A-4 protected text human-reviewed | **PENDING HUMAN REVIEW** (external) | review ledger `i18n/review.py` (language + subject reviewers, versions, history); release gate on the ledger; production renders only approved text | RV-1 … RV-7 (PASS in targeted run) | **OD-40** reviewers | only en-KE ships; every other text is a machine draft |
| AC-17A-5 formatting, plurals, Ethiopic | **PASS** (17 / 17) as wired · PARTIAL | `catalogue.ts` (Intl), plural categories | CAT-5 | — | no glyph-rendering evidence on reference clients |
| AC-17A-6 translated listing shows original, provenance | **PASS** (14 / 14) | OD-41 decided (Owner direction 2026-12-24): `services/listing_translation.py`, `routers/listing_translations.py`, `listing_translations` (RLS, append-only), `ListingTranslation.tsx` | LT-1 … LT-8 (SQLite + PostgreSQL); vitest | translation provider (production: originals only) | browser journey not recorded |
| AC-17A-7 offline messages in stored language | **PASS** (32 / 32) as wired · PARTIAL | OTP / receipt / order / phone-visibility notifications from the catalogue | LA-2, LA-3 | OD-40 for non-source production text | push / WhatsApp adapters are fakes |
| AC-17A-8 sixth locale by catalogue only | **PASS** (17 / 17) | locales are files | CAT-4 | — | — |
| AC-17B-1 0 geolocation calls before Allow | **PASS** (12 / 12, instrumented browser, permission pre-granted and not) | `location/consent.ts`; dialog import fixed (`react-router`) | vitest `consent.test.tsx`; browser | — | — |
| AC-17B-2 Not now / manual keep journeys usable | **NOT RUN** (no check wired) | dialog choices; manual areas | browser spec exists, not wired | — | wire the journey check |
| AC-17B-3 VPN statements, every locale, reviewed | **NOT RUN** · PENDING HUMAN REVIEW | `location.notice.*` (privacy class) | — | OD-40 / OD-42 | translations unreviewed |
| AC-17B-4 notice ↔ data-flow trace, counsel | **PENDING HUMAN REVIEW** (external) | `docs/privacy/notices/location-notice.json` (versioned; statement → code / data / recipients / retention / withdrawal) | LN-1 … LN-4 (PASS in targeted run) | **counsel (OD-42)** | `pending_legal_review` |
| AC-17B-5 0 precise coordinates in logs / analytics | **PASS** (47 / 47) as wired · PARTIAL | server coarsening; access-log redaction (both services); client coarsens URLs | LB-2; TestM17Coarsening; `test_log_redaction.py` | — | no scan of a recorded journey's logs / analytics yet |
| AC-17B-6 revocation stops collection, retention honoured | **PASS** (37 / 37) | revocation deletes positions (all sessions; Commerce); ties resolve to the withdrawal | LB-4, LB-4b, LB-5; TestM17PositionNeedsConsent | — | retention of consented positions: OD-24 |
| AC-17B-7 no location disclosure without authority | **PASS** (16 / 16) as wired · PARTIAL | `/sessions/geo`, heartbeat refuse without a grant; Commerce stores only on a VERIFIED attestation | LB-1, LB-3, LB-6, LB-7; LA-1 … LA-5 | — | no access test over the whole route inventory |
| AC-17C-1 each credential reaches only its purpose | **NOT RUN** (no check wired) | role models; drift layer 1 every scan | privilege suites (not wired here) | — | cross-database credential matrix test not written |
| AC-17C-2 compromise of one compartment yields 0 others | **NOT RUN** | — | — | — | drills not built |
| AC-17C-3 key rotation / revocation drills | **NOT RUN** | key ring; LA-5 revocation | CA-3 | — | no drill on live key classes |
| AC-17C-4 detection per abuse case | **NOT RUN** · PARTIAL | security events / alerts; drift; AI denials; adaptive simulation records | SS, RT | OD-43 (false-positive rate) | abuse-case ↔ control mapping not complete |
| AC-17C-5 proportionate, lock-out resistant responses | **PASS** (74 / 74) | `services/adaptive_security.py` + DB rules; lock-out resistance on the real auth flow | AS-1 … AS-7; auth flows; SM-6 / SM-7 | **OD-43** thresholds | shipped policy monitors only (simulation) |
| AC-17C-6 isolation and byte-identical recovery | **NOT RUN** | — | — | — | drills not built |
| AC-17C-7 AI conformance or NOT APPLICABLE | **PASS** (20 / 20) | NOT APPLICABLE with evidence; runtime; architectural gate | AIG, AIA, RT | — | no live AI path exists |
| AC-17C-8 independent assessment | **NOT VERIFIED** (external) | — | — | **OD-44** | external |
| AC-17D-1 inventory covers 100 % | **PASS** (3 / 3) | inventory + scan (new rows: attestation, adaptive HMAC) | INV-1 | — | deployed-host libraries not scanned |
| AC-17D-2 assessed per category | **PASS** (3 / 3) | inventory rows (quantum classes normalised) | INV-2 | — | — |
| AC-17D-3 versioned identifiers, 0 code change to migrate | **NOT RUN** · PARTIAL | `ops/crypto/purposes.py` — the location attestation migrates by policy version + keys | LA, purposes tests | OD-45 | key-establishment hop not built; other purposes not integrated |
| AC-17D-4 downgrade refused | **PASS** (7 / 7) | `agility.verify` — now on a live path (Commerce attestation) | CA-1/2/4; LA-2 | — | — |
| AC-17D-5 PQ prototypes measured | **NOT RUN** | `dev/pq/prototype.py` (isolated) | — | — | measurements not recorded |
| AC-17D-6 rotation / revocation / rollback | **PASS** (7 / 7) as wired · PARTIAL | key ring + versioned policies | CA-2, CA-3 | OD-45 | no production purpose migrated |
| AC-17D-7 nothing PQ in production without review | **NOT VERIFIED** (external) | `check_production` refuses experimental algorithms | CA-5 | **OD-44 / OD-45** | external |
| AC-17H-1 scheduled drift control, every database, alerts | **PASS** (28 / 28) | `ops/db/drift.py` (8 statuses, review workflow, reference baselines) → Celery beat → store | DR-1 … DR-15; SS-1 … SS-9; SM-1 … SM-7 | **OD-63** reviewers; Owner provisions inspectors | every real baseline `pending_review` until reviewed |

Phone-visibility proof (§6 of the closure assignment — a contact-visibility control, not an AC-17 row): single-use,
generation- and business-bound, consumed in the database; `test_consent_guard_postgres.py` CG-0 … CG-16 **17 / 17 PASS**
(targeted run, evidence `2026-12-24-m17-closure/commerce/consent-guard-*`).
