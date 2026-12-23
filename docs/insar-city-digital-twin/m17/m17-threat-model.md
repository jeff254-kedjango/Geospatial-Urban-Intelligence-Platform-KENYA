# M17-C1 — Platform threat model (2026-12-23)

> Status: [`STATUS.md`](../milestones/STATUS.md#M17) (generated). Work package **C1** of
> [24 §4.3](../24-m17-regional-accessibility-adaptive-security-pq-agility.md). Built from (1) the current tree at
> `46778b2` + the hardening round of 2026-12-23, (2) the security evidence of M7 – M15 and the two hardening rounds of
> 2026-12-22 / 23, (3) an external threat-landscape study for 2027 – 2046 (35 dated sources, digest in §2). **The
> M16 security review and penetration test do not exist yet** (M16 is executed last, Owner direction 2026-12-23): this
> model is refreshed against them then; until then AC-17C-8 (independent assessment) stays a release gate.
> No statement of immunity is made: PE is not "AI-proof", "unhackable", "quantum-safe" or "tamper-proof".

## 1. Assets, actors, trust boundaries

| Asset | Where | Worst plausible harm |
|---|---|---|
| Accounts and sessions (phone + OTP, password, device sessions, auth epoch) | Weespas (`users`, `auth_sessions`, Redis) | takeover → fraud, ownership change, stalking |
| Money state: orders, receipts, financial records, delegations, payment ledger | Commerce (`financial_*`, `shop_receipts`, `payment_ledger`) | theft, fake "paid" status, refund fraud |
| Tenant data: shops, catalogue, staff, customers, contact grants | Commerce (forced RLS per tenant) | cross-tenant extraction, scam targeting |
| Building identities, ownership links, condition, BIM, inspections, evidence files | Twin (PostGIS, definer functions, evidence store) | forged evidence, false ownership, burglary map |
| Location: session geo, shop-view positions, shop-floor shares, rides | Weespas, Commerce, Mobility | stalking, profiling (inventory: [m17-location-data-flow.md](m17-location-data-flow.md)) |
| Keys and secrets: JWT secret, RS256 issuer keys, assertion keys, service secrets, DB credentials | service processes, `pe_auth.issuer_key` (public halves only) | forged identities / statements across services |

**Actors:** anonymous internet (bots, scrapers, credential stuffers — AI-assisted), a signed-in customer, a shop
member (Owner / Manager / Staff), a building owner, a professional, a reviewer, a platform operator, a compromised
dependency or CI job, a compromised service process, an insider with a runtime database credential.

**Trust boundaries** (compartment map: [m17-compartment-map.md](m17-compartment-map.md)): browser ↔ gateway; gateway ↔
each API; service ↔ service (session authority introspection, `/internal/commerce`, twin attestation); API ↔ its
database (restricted runtime roles + RLS + database-verified assertions / statements); API ↔ worker processes (BIM
sandbox, Celery); service ↔ external providers (SMS, M-Pesa, eTIMS — fake adapters in every test).

## 2. The threat landscape 2027 – 2046 (digest of the external study)

Ranked for THIS platform (judgement on sourced evidence; sources in §6):

| # | Threat | Why here | Horizon |
|---|---|---|---|
| 1 | Account takeover via SIM swap / OTP interception / recovery abuse | phone + OTP is primary; Kenya SIM-swap fraud +327 % in 2025 (Interpol 2026, 2nd-hand) | now → long |
| 2 | AI-powered social engineering and impersonation (voice, chat, multilingual) | GSMA top fraud types; vishing the #2 initial vector (M-Trends 2026) | now → long |
| 3 | Broken access control, cross-tenant / object-level leaks through APIs | multi-tenant RLS + many APIs; OWASP A01 | now → long |
| 4 | Exploitation faster than patching (AI-accelerated) | mean time-to-exploit −7 days (M-Trends 2026) | now → long |
| 5 | Software supply chain (npm / PyPI / CI) | OWASP 2025 A03; Shai-Hulud, tj-actions | now → long |
| 6 | Payment / mobile-money fraud, fake confirmations | Commerce moves money | now → long |
| 7 | Insider abuse and collusion | GSMA's main insider scheme | now → long |
| 8 | Credential stuffing, bots, API scraping | 14 % of logins are takeover attempts (Imperva 2025, vendor) | now → mid |
| 9 | Forged / AI-generated property and inspection evidence | the twin's core value; document forgery +244 % (Entrust, vendor) | now → long |
| 10 | Location and ownership data enabling stalking or burglary | the twin links people and places | now → long |
| 11 | Malicious uploads (IFC, PDF, images) as code execution | parser-heavy features | now → long |
| 12 | Ransomware / data-theft extortion | > half of motivated attacks (MDDR 2025, vendor) | now → mid |
| 13 | Secret and key leakage → forged assertions | RS256 trust is central | now → long |
| 14 | DDoS on low-bandwidth users | records keep rising | now → long |
| 15 | Harvest-now-decrypt-later; future forgery of long-lived signatures | CRQC 28–49 % in 10 y, 51–70 % in 15 y (GRI 2025) | mid → long |

**What changes in the next 20 years (judgement):** attack speed and scale become machine-driven (AI vs AI); identity
moves to passkeys / wallets and recovery becomes the weakest link; evidence integrity (photos, documents) becomes a
primary attack surface; RSA / ECC signatures and key exchange are deprecated after 2030 and disallowed after 2035
(NIST IR 8547), so every long-lived signature and recorded TLS session made today is exposed; data-localisation law
tightens (Ethiopia 1321/2024, Kenya sectoral rules). The platform's answer is not prediction but **containment speed,
compartments, verifiable evidence and replaceable cryptography** — which is what M17-C/D build.

## 3. Abuse cases → control → test (C1's table; status on 2026-12-23)

Status words: PRESENT (control exists, test passes on the current tree) · PARTIAL · GAP (M17 builds it) ·
EXTERNAL (needs a third party; the software side is built with a fake adapter).

| ID | Abuse case | Prevention / detection | Test (current tree) | Status |
|---|---|---|---|---|
| AC-01 | Credential stuffing / password spray against login | per-IP and per-account limits (Redis); generic error | `weespas/tests/test_rate_limits.py`; M17 detection rule `credential_stuffing` | PARTIAL → detection added in M17-C4 |
| AC-02 | Account enumeration (login, OTP, reset, register) | uniform answers and timings | M17-C4 enumeration probe suite | GAP → M17-C4 |
| AC-03 | OTP brute force / SMS pumping | per-number and per-code attempt limits, short lifetime; delivery quota | `test_otp_service.py`, `test_h16b_otp_delivery.py` | PRESENT |
| AC-04 | SIM swap → takeover | sensitive-action freeze after a phone change; old-number notice; operator SIM-swap check | M17-C5 policy (`phone_change_freeze`); operator API | GAP (freeze) · EXTERNAL (operator API — fake adapter) |
| AC-05 | Session theft / replay | device sessions, auth-epoch revocation effective per request; short assertions with proof of possession | `test_session_revocation.py`; `ops/db/assertions.py` PoP | PRESENT |
| AC-06 | Lock-out attack (attacker drives failures to block the victim) | limits keyed on origin as well as account; a recovery path the attacker cannot block | M17-C5 lock-out resistance test | GAP → M17-C5 |
| AC-07 | Automated API probing / BOLA | default-deny routes, forced RLS, uniform 404 for unknown vs unauthorised | route-authorization tables; `test_tenant_isolation_*`; M17 detection rule `probing` | PRESENT + detection GAP |
| AC-08 | Cross-tenant extraction through Commerce | forced RLS with database-verified principal | `test_tenant_isolation_postgres.py`, `test_privilege_separation_postgres.py` | PRESENT |
| AC-09 | Forged consent / confirmation by a runtime credential | consent guard + Weespas-signed statement | `test_consent_guard_postgres.py` (2026-12-23) | PRESENT |
| AC-10 | Malicious IFC / document / image | BIM sandbox (namespaces, verified seccomp, budgets); evidence file parsers bounded; attachment quarantine | `test_h16_bim_*`, `test_bim_seccomp_verification.py`, `test_h16_m13_hostile_files.py` | PRESENT (malware scanner: EXTERNAL, M16) |
| AC-11 | Forged inspection evidence | server-computed hashes, database-computed GPS distance, professional credential + assignment | `test_m13_*`, `test_h16_db_*` | PARTIAL (no capture provenance / C2PA) |
| AC-12 | Supply-chain compromise | hash-locked constraints, CI security gates (secrets, deps, SAST) | `ci/security.sh` | PARTIAL (no SBOM / provenance signing) |
| AC-13 | Service-credential theft | per-service secrets, purpose-bound keys, runtime roles without BYPASSRLS | `test_privilege_separation_postgres.py`; M17-C2 credential-by-credential tests | PARTIAL → M17-C2 |
| AC-14 | Signing-key theft | key ids, revocation, purpose binding; rotation drills | M17-C3 drills | GAP → M17-C3 |
| AC-15 | Insider misuse (staff refund / export abuse) | permission engine with approvals; append-only financial records; delegation limits | Commerce WP-C10 suites | PRESENT; detection → M17-C4 |
| AC-16 | AI-assisted fraud against users (scam messages in local languages) | contact withheld by default; "we never ask for your PIN / OTP" in every security message (M17-A4) | M17-A4 catalogue test | GAP → M17-A4 |
| AC-17 | Prompt injection / unauthorised tool calls / model-generated bypass | **no AI feature exists** (scan §4); AI gate refuses one without the C8 conformance suite | M17-C8 AI gate test | NOT APPLICABLE + gate |
| AC-18 | Device location collected silently | explicit consent before any geolocation call | M17-B browser journey | GAP → M17-B |
| AC-19 | Downgrade to a weak algorithm | algorithm allow-list per purpose and version | M17-D6 tests | GAP → M17-D6 |
| AC-20 | Schema drift weakening RLS / privileges | scheduled drift scanner with alerts | M17-H17 | GAP → H17 |

## 4. AI-feature inventory (AC-17C-7)

Scanned 2026-12-23 over the whole tree (requirements / constraints / pyproject, every `package.json`, every `.py`,
`.ts`, `.tsx` outside `node_modules` and `.ci-work`) for language-model SDKs (OpenAI, Anthropic, Google GenAI,
LangChain, Llama, Transformers, Torch, TensorFlow, Cohere, Mistral, Ollama, vLLM, Vercel AI SDK) and model calls
(`chat.completions`, `messages.create`): **none**. AC-17C-7 is NOT APPLICABLE with that evidence; the guardrail
standard and its gate (M17-C8) make it impossible to add one silently.

## 5. What is decided here

- **No new authentication or permission system.** Every M17-C control reuses the session authority, the permission
  engine, the assertion verifier and the role models.
- **OD-43 safe default stands:** detection and alerting only; no automated restriction beyond the existing rate
  limits until the permitted responses are approved. The policy table and its lock-out resistance are built and
  tested in *shadow* mode (the decision is recorded, not enforced).
- **AI never grants, approves or changes authority or money** — enforced by the gate (no AI feature exists).

## 6. Sources (publisher, date)

M-Trends 2026 (Google/Mandiant, ~03-2026, vendor) · Verizon DBIR 2025 (04-2025) · Microsoft Digital Defense Report
2025 (10-2025, vendor) · ENISA Threat Landscape 2025 (10-2025) · INTERPOL Africa Cyberthreat Assessment 2025 (06-2025)
and 2026 (2nd-hand) · Communications Authority of Kenya sector statistics FY24/25, FY25/26 · GSMA Mobile Money Fraud
Typologies (03-2024) · Imperva Bad Bot Report 2025 / 2026 (vendor) · OWASP Top 10:2025, LLM Top 10 2025 · MITRE ATLAS ·
NIST FIPS 203 / 204 / 205 (08-2024), SP 800-63B-4 (07-2025), IR 8547 (draft 11-2024) · NSA CNSA 2.0 · NCSC UK PQC
migration timelines (03-2025) · Global Risk Institute Quantum Threat Timeline 2025 · Gidney arXiv:2505.15917 (05-2025)
· CISA npm supply-chain alert (09-2025) · CVE-2025-30066 · Kenya DPA 2019, Tanzania PDPA 2022, Ethiopia Proclamation
1321/2024, Somalia DPA 2023, DRC Code du numérique 2023, AU Malabo Convention · Entrust 2025 Identity Fraud Report
(vendor) · C2PA / Pixel content credentials (vendor) · EU AI Act Digital Omnibus (2nd-hand). Full URLs:
`~/.local/share/pe-evidence/2026-12-23-hardening/M17-research/threat-landscape-sources.md`. Several 2026 figures came
through secondary sites and are marked so; they are context, never an acceptance threshold.

## 7. Follow-up — 2026-12-23 (status changes; tests NOT RUN)

| ID | Change |
|---|---|
| AC-09 | the consent guard also refuses replay after a clear and row-scopes the rule-change notice; database failures are no longer reported as "pending" |
| AC-17 | an enforcement runtime exists (`ops/ai_guardrails/runtime.py`) — still NOT APPLICABLE: no AI entry point |
| AC-18 | done in the frontend and enforced by the servers per purpose (Weespas sessions; Commerce shop views via the account's choice); historical unconsented positions cleared |
| AC-19 | agility layer with downgrade refusal (`ops/crypto/agility.py`); not yet on a consuming service |
| AC-20 | the drift control is scheduled, covers all three databases, persists runs / events / alerts and alerts on staleness; no reviewed baseline yet (Owner) |
| AC-02, AC-06, AC-14 | unchanged — not built (detectors, lock-out resistance, key drills) |
