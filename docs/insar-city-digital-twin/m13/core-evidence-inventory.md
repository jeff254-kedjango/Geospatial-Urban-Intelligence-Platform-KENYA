# M13 Core — field evidence and professional verification: inventory and implementation (M13-CORE-1, M13-CORE-2)

> Engineering record, 2026-12-21 (wave 2, workstream m13-core). **Live status is only in
> [`milestones/STATUS.md`](../milestones/STATUS.md)**. Nothing here records an Owner decision, approval, designation or
> acceptance. Engineering threshold ≠ Owner acceptance ≠ real-world validation. Every account, credential, building, photo
> and document used by the tests is a SYNTHETIC development fixture, labelled "Development data" on every surface.

Sources: [07 §2](../07-milestone-dependencies-and-risk-register.md#2-milestone-mapping) M13 row ("credential records,
assignments, evidence workflow, object-storage evidence, general audit log in use; verification 05 §6.9; access-control
tests per category"); [05 §6.9](../05-performance-and-quality-specification.md#69-inspection-evidence-m13);
[06](../06-security-privacy-governance.md) §2 (C2 / C3 / C5), §3 (access categories), §4 (audit, evidence file safety),
§6.1 (credential verification), §6.2 (evidence states); R-04 (credential verification not automatable); OD-21 (the
adaptive data-contribution extension — open, not touched here).

## 1. Inventory BEFORE this work (tree of 2026-12-21, M12 PROCEED)

| Requirement / element | What existed | Where | Gap |
|---|---|---|---|
| Credential records (06 §6.1) | None. Weespas `professional` is an extra role granted by an admin without credential evidence; it is not in the session assertion (the role there is user / agent / staff / admin) | `weespas/models/user.py` (`UserRole.PROFESSIONAL`), `twin/api/auth.py` ("professional is not a reviewer role") | no body, registration number, method, verifier, expiry, re-verification |
| Inspector assignment (06 §3) | None | — | no time-boxed assignment of a professional to a building |
| Inspection evidence workflow | Generic field observations: `observation` + `field_observation_detail` (observer, free-text `credential_ref`, method, evidence JSON) + `observation_review` (06 §6.2 states, `decided_by` free text); M12 owner submissions carry evidence REFERENCES with a client-declared SHA-256 (files stay in the Weespas document store) | `twin/migrations/0002_assets_observations.sql`, `0016` (M7 CSV path writes `observation_review` 'submitted'), `0028` (`condition_submission.evidence`) | no inspection record with the 05 §6.9 required fields; no files held by the twin; hashes not computed by the twin |
| 05 §6.9 (1) required-field completeness | Not enforced (no inspection record) | — | — |
| 05 §6.9 (2) SHA-256 recorded at upload | M12: client-declared hash of a reference; BIM: the twin hashes the IFC it converts | `0028`, `twin/api/condition.py` | no evidence object store; no upload hash for inspection evidence |
| 05 §6.9 (3) credential verified before `professionally_verified` | Partly: condition attributes refuse `professionally_verified` (0028 trigger; `twin_professional_verification_available()` = false). **Not** enforced for any other `attribute_assertion`, for `observation_review` or for `provenance.review_state` — the registrar could write `professionally_verified` with no credential at all | `0028`, `0002`, `0001` | **open hole**: a record could declare professional verification |
| 05 §6.9 (4) photo GPS within 100 m, else flagged | None (the M12 BIM position check is 25 m, for IFC models only) | `twin/api/condition.py` | — |
| Object-storage evidence | BIM products only (`TWIN_BIM_ROOT`) | `twin/api/condition.py` | no store for inspection / credential evidence |
| General audit log in use | `restricted_access_audit` (0009), written by every audited path since 0018 / 0021 / 0026 / 0028 with the database-verified subject | `twin/migrations/0009…`, `0021…` | reused as is |
| Reviewer authority | `twin_operator_designation` (0021): Owner designations, migration-only, EMPTY | `0021`, `0022` | no `credential_review` capability |
| Professional judgements elsewhere | Weespas structural flags (CLEARED / UNSAFE) written by `require_certifier` (professional / authority / staff / admin) — no verified credential behind the professional role | `weespas/routers/structural_flags.py` | **not changed here**: see §6 (follow-up) |

## 2. What is built (twin migration 0029, the twin API, tests)

| Element | Implementation |
|---|---|
| Credential record | `professional_credential` (subject = the verified session, profession, body, registration number, expiry, development flag) + its document as a `credential_document` evidence file (C2) |
| Credential verification | `professional_credential_review` — decision verified / rejected / suspended / revoked, **method** `document_review` or `manual_register_lookup` (a person did it; there is no automatic method), reviewer = the verified session, reason, `reverify_by` (required for a verification, after today, not after the expiry). Only a **designated credential reviewer** decides: session role staff / admin AND an Owner designation `credential_review` in force (`twin_operator_designation`, migration-only, EMPTY in every real database). Never one's own credential (trigger). The same registration is never verified for two accounts. Every decision writes `restricted_access_audit` |
| Periodic re-verification, automatic suspension on lapse (06 §6.1) | `twin_credential_in_force()`: the latest review is `verified`, `reverify_by` has not passed, the credential has not expired. A lapsed, suspended or revoked credential issues nothing — no reviewer action is needed |
| Assignment | `inspection_assignment` — the building owner (M12 ownership link in force, i.e. a verified Weespas ownership attestation) assigns a professional, named by their credential, for a time box (`valid_until` required) with a scope; withdraw ends it at once. The professional submits and attests ON THAT credential: another credential of the same person does not stand in for a suspended or lapsed one. An institution's assignment (organisation agreement record) is not built |
| Inspection | `inspection_record` — asset (`asset_uid` + `wsp_id`, cross-checked), inspector (verified session), credential ref + the verification in force at submission, assignment, date (not in the future), method (controlled list), findings (10 – 5,000 characters), scope, idempotency key. Submitting needs an assignment in force AND a credential in force |
| Evidence files | `evidence_file` — category, data class (06 §2, derived), **SHA-256 computed by the twin API from the bytes received** (a declared hash that disagrees is refused), size, media type **read from the content** (JPEG / PNG / PDF / CSV; must fit the category), object-store key, GPS (from the JPEG's EXIF block, never from the client), location check. Object store: `TWIN_EVIDENCE_ROOT` (`twin/inspection/store.py`), write-once 0600 objects; **every download recomputes the hash** and refuses a mismatch (500 `evidence_integrity_failure`, audited) |
| Evidence states (06 §6.2) | `inspection_event` (append-only): submitted → under_review → professionally_verified \| rejected; submitted → rejected; professionally_verified → contested → under_review |
| Audit | every write and every C2 / C3 / C5 read through the eight SECURITY DEFINER functions writes `restricted_access_audit` in the same transaction; the API also emits its audit line |
| `professionally_verified` elsewhere | new guard triggers refuse it on `attribute_assertion`, `observation_review` and `provenance` for every writer, except a simulated record (never genuine, labelled simulated everywhere). 0028's `twin_professional_verification_available()` stays false: a condition assertion is never professionally verified |
| Two taps | development identities accepted on the development tap only (`TWIN_ENV`); every record carries `development_data`, every payload "Development data"; production refuses a development identity in the database |

### 2.1 The four 05 §6.9 requirements — how they are enforced

| 05 §6.9 | Threshold | Enforced by (whoever writes) | Proven by |
|---|---|---|---|
| Required-field completeness | 100 % | NOT NULL + CHECK on every field; a DEFERRED constraint trigger refuses to commit an inspection without ≥ 1 evidence file (binds the table owner too); a BEFORE INSERT trigger cross-checks `wsp_id`, credential, verification and assignment | `twin/tests/test_m13_evidence_quality.py` (§1 tests) |
| Evidence integrity | 100 % of files with SHA-256 at upload | `evidence_file.sha256` NOT NULL CHECK 64 hex; computed by the API from the bytes; append-only; download re-check | `test_m13_evidence_quality.py` (§2), `test_m13_api.py::test_integrity_declared_hash_media_type_and_tampering` |
| Credential verified before `professionally_verified` | 100 % | the transition function AND a trigger on `inspection_event`: the event names the verification it relies on — the latest review of the actor's OWN credential, `verified`, recorded before the event, in force now, verifier ≠ holder — and an assignment in force; guards on the three other tables | `test_m13_evidence_quality.py` (§3) |
| Location consistency | photo GPS within 100 m of the asset, else flagged | a BEFORE INSERT trigger computes `ST_Distance(geography)` from the photo position to the building's current geometry and sets `within_tolerance` / `flagged_beyond_tolerance` / `flagged_no_asset_geometry` / `no_gps` — caller values are overwritten; the flag count is recorded on every later state change | `test_m13_evidence_quality.py` (§4), `test_m13_api.py::test_the_inspection_journey_and_the_four_quality_rules_at_the_api` |

### 2.2 Access matrix per evidence category (M13-CORE-2)

The specification is `ACCESS_MATRIX` in `twin/inspection/contract.py`; the database functions implement it; the tests
check every (actor × category × action) cell. Actors: *holder* — the professional whose credential it is; *owner* — M12
ownership link in force; *assigned* — assignment in force AND credential verified and in force; *reviewer* — staff / admin
with an Owner designation `credential_review`. Everyone else — another owner, an unassigned or formerly assigned
professional, undesignated staff or admin, a signed-in stranger, no session — gets nothing, with one answer for "no such
record" and "not yours".

| Category | Class | Create | Read | Verify |
|---|---|---|---|---|
| `credential_document` | C2 | the holder (own credential only) | holder, reviewer | reviewer (never the holder) |
| `site_photo` | C3 | assigned | owner, assigned; reviewer only as a break-glass read with a reason (audited `evidence.file.read.break_glass`) | assigned (attests the inspection) |
| `inspection_report` | C5 | assigned | owner, assigned, reviewer | assigned |
| `measurement_record` | C5 | assigned | owner, assigned, reviewer | assigned |

No runtime credential reads (the API's read, review and contribution credentials) or writes (any) the six tables
directly; the registrar reads, as for every owner-controlled table of 0028. Only the review credential may EXECUTE the
eight functions. Tests: `twin/tests/test_m13_access_control.py`, `twin/tests/test_m13_api.py::test_per_category_access_at_the_api`.

### 2.3 API

`twin/api/inspection.py` (module docstring lists the nine routes). Body limits: `/v1/inspections` and
`/v1/professional/credentials` take files (≤ 5 MiB each, ≤ 8 MiB per inspection, ≤ 10 files); downloads carry
`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, `X-Evidence-SHA256`.

## 3. What stays EXTERNAL or an Owner item (safe defaults implemented)

| Item | Safe default implemented | Who |
|---|---|---|
| Verification against a professional body's register (EBK, BORAQS; DS-PRO-005 NOT ACQUIRED, R-04) | none automatic: a designated reviewer's recorded action with its method; `manual_register_lookup` is a person's statement, not an integration | external integration + Owner (source agreement) |
| Who is a credential reviewer | `twin_operator_designation` capability `credential_review` is EMPTY in every real database: nobody can verify a credential, so nothing can be professionally verified, until the Owner designates | Owner |
| Re-verification interval | not invented: the reviewer sets `reverify_by` (after today, not after expiry) | Owner / counsel (professional-record norms NOT VERIFIED, 06 §5) |
| Institutional assignments (06 §3 "by an institution") | not built: only the building owner assigns | product decision (organisation agreement record) |
| Malware scanning and EXIF stripping of evidence files (06 §4) | no scanner is called (no real external calls); files are served only to the matrix above, as attachments with `nosniff`; no public derivative exists, so nothing is stripped; originals retained | M16 (with the Commerce attachment quarantine, WP-C13) |
| Retention (06 §5: inspection evidence 7 years, provisional) | append-only tables and write-once objects: nothing is deletable by any runtime role | counsel |

## 4. User surface and browser evidence

Twin workbench (`InSAR-Final-main/frontend`), in the building inspector beside the M12 condition panel:
`InSAR-Final-main/frontend/src/components/condition/InspectionPanel.tsx` (client `InSAR-Final-main/frontend/src/lib/inspectionApi.ts`).
Nothing is requested on selection; every read is an explicit, audited action. It offers: record a credential with its
document; my credentials and their review state; the credential review queue (verify / reject / suspend, with the
method and the re-verification date); show the building's inspections (state, the credential and verification each
rests on, every file with its SHA-256 and location label — flagged photos in red); submit an inspection with photos
and a report (assigned professional); take under review / reject (reviewer); attest (assigned professional, only from
under review); contest (owner). Component tests: `InspectionPanel.test.tsx` (mocked client — not browser evidence).

Browser journey (real Chromium, real twin API and database functions, disposable stack, TEST session authority):
`twin/e2e/inspection.e2e.cjs` through `ci/test-twin-e2e.sh` — professional records a credential → an undesignated
staff member has no queue; the designated reviewer verifies → the owner assigns (API with an ownership attestation —
see the gap below) → the professional submits two photos (40 m and 800 m from the building; the second is flagged by
the database) and a report → reviewer takes it under review → professional attests → owner reads it, downloads every
file with its hash checked → a stranger is refused. The stack designates ONE synthetic reviewer (TEST FIXTURE) in its
throwaway database (`twin/e2e/stack.py` `m13_fixture`). Result: the M13-CORE-1 `browser` check in `milestones/STATUS.md`.

Gap: the owner's assignment has no screen. In a deployment the browser never holds a Weespas ownership attestation (as
for M12 owner writes); the Weespas property owner area must proxy it — not built here (Weespas scope).

## 5. Existing behaviour changed

- `twin/condition/vocabulary.py` `PROFESSIONAL_VERIFICATION.reason`: no longer says M13 is not installed; still
  `available: false` for condition assertions.
- Existing twin tests that pin the latest migration (28) were extended to 29 (`test_infrastructure_migration_0027.py`,
  `test_infrastructure_database.py`, `test_m12_migration_0028.py`) and the privilege-boundary matrix counts the six new
  restricted tables and eight new SECURITY DEFINER functions (`test_database_privilege_boundary.py`). No guard,
  threshold or assertion was weakened.

## 6. Follow-ups found (not done here)

- **Weespas structural flags** (`weespas/routers/structural_flags.py`): a `professional` may record CLEARED / UNSAFE
  without a verified credential. Direction: require a credential in force in the twin (through the session authority)
  before a professional's flag is accepted; until then those flags are not "professionally verified" in the 06 §6.2
  sense. Recorded for the M13 gap register; not changed in this workstream (Weespas scope).
- The Weespas `professional` role is not carried in the session assertion; the twin relies on the verified credential
  instead (stronger evidence). Carrying it would need a session-authority change.

## 7. Results

Recorded by `dev/audit/pe-audit run M13 --criterion M13-CORE-1` / `M13-CORE-2`; see `milestones/STATUS.md`. Development
evidence of this workstream: `~/.local/share/pe-evidence/2026-12-21-w2/m13-core/`.

## 8. Addition of 2026-12-21 (completion round) — the browser journey, the reviewer's evidence view, and real-world validation

*Dated addition; the sections above are kept as written. Live status is only in `milestones/STATUS.md`.*

### 8.1 Why the browser check failed, and what changed

The M13-CORE-1 `browser` check passed once (83 s) and then failed on the same tree. Two causes, both reproduced with
traces (`~/.local/share/pe-evidence/2026-12-21-m13-completion/professional-verification/`):

1. **Time budget.** The journey signs eight actors in, each loading the 3D workbench in software WebGL: 83 – 96 s
   measured against the 90 s default of `twin/e2e/playwright.config.cjs`. The journey now states its own budget
   (`test.setTimeout`), as the other long journeys of the suite do. No assertion, wait or threshold was relaxed.
2. **Host network.** On the shared development host the network address of `eth1` is removed and re-added every 10 – 40 s
   (netlink log kept with the evidence). Chromium aborts in-flight requests on an address change
   (`net::ERR_NETWORK_CHANGED`), so a page load of the development server could end blank ("Failed to fetch dynamically
   imported module"). This is a property of the host, not of the application; it is recorded as a limitation of every
   browser run made there.

Product changes made with it (the backend already returned these fields; no screen showed them — CLAUDE.md §5, no
orphaned capability):

- **The reviewer inspects the evidence it decides on.** Each credential in the review queue lists its supporting
  document(s) (media type, size, SHA-256). "Open document (recorded)" fetches the bytes through the existing audited route
  (`GET /v1/evidence/{file_uid}`), re-hashes them in the browser and states whether they match the SHA-256 recorded at
  upload, then offers them as a download. Nothing is fetched before the click.
- **The decision and its reason are readable.** The professional's own credential and the reviewer's queue show the last
  recorded decision, the reviewer's reason and the time, and say that the check was made by a person ("document reviewed"
  / "register looked up by hand") — **not an automatic register query**. A development credential carries the
  "Development data" chip in the professional's own list too.
- Files: `InSAR-Final-main/frontend/src/components/condition/InspectionPanel.tsx`; journeys
  `twin/e2e/inspection.e2e.cjs`.

### 8.2 What the browser journeys now drive

| Step of the workflow | Journey 1 (verify → inspect → attest → owner reads) | Journey 2 (reject, suspend, refusals) |
|---|---|---|
| Professional signs in, opens the area, records a credential with its document | yes | yes (a second professional) |
| Reviewer opens the case and inspects the evidence (document fetched, hash matches) | yes | yes |
| Decision **verify** (reason recorded) | yes | — |
| Decision **reject** (reason recorded; the credential leaves the queue) | — | yes |
| Decision **suspend** (a credential in force) | — | yes |
| Professional reads the outcome and the reason | yes (in force, "document reviewed") | yes (rejected; suspended) |
| An account that is not a designated reviewer attempts the decision | undesignated staff: no queue | stranger, undesignated staff, the holder itself, the building owner → 403; no session → 401; nothing recorded; nor can they read the document |
| A credential not in force is not treated as valid | — | an inspection on the rejected credential is refused |
| "Development data" shown; never presented as genuinely verified | yes | yes |

**Not driven, because it does not exist:** the contract defines the decisions verified / rejected / suspended / revoked
(`twin/inspection/contract.py` `REVIEW_DECISIONS`; 06 §6.1). There is **no "request further evidence" decision** in the
specification or the implementation, and none was invented. `revoked` is in the contract and the database and is tested
against the database (`twin/tests/test_m13_evidence_quality.py`); the screen offers verify / reject / suspend.

### 8.3 Professional verification (engineering) is not real-world validation

Everything above is **development-pathway evidence**: synthetic professionals, synthetic credentials and documents, a
development building identity, a TEST-FIXTURE reviewer designation in a throwaway database, a TEST session authority.
It satisfies the engineering criteria only. **No genuine credential has been verified and no real inspection has been
recorded. The real-world validation is NOT RUN** and stays open until each of the following exists — none of which
engineering can produce:

| # | Dependency | From whom | What it unblocks |
|---|---|---|---|
| 1 | A genuine registration document and registration number of a consenting, practising professional, with their authority to use it for this validation | the professional (through the Owner) | a genuine credential record |
| 2 | An authoritative source to check it against — the issuing body's public register or written confirmation (R-04; DS-PRO-005 in the data-source catalogue: Engineers Board of Kenya, BORAQS — expected, NOT ACQUIRED, NOT VERIFIED as sources). No register is queried automatically; a designated person looks it up and records `manual_register_lookup` | the issuing authority; the Owner for access | verification with provenance (source, issuing authority, method, verifier, time) |
| 3 | An Owner designation of a real credential reviewer (`twin_operator_designation`, capability `credential_review`) in a real database — empty everywhere today; engineering never writes one | Project Owner | an authorised reviewer decision |
| 4 | A genuine, admitted, real-data building identity (none exists: 0 genuine admissions) and its owner's verified Weespas ownership attestation | real-data admission (M5.1 population; Owner) | an assignment and an inspection of a real subject at a real location |
| 5 | A real inspection by that professional with genuine photographs (EXIF position) and report | the professional | inspection evidence linked to the professional, subject, location and review outcome |
| 6 | A production (or production-like, non-development) environment with the real session authority | Owner / operations | the production tap; development records are refused there |

What the software already guarantees for that validation, tested on disposable databases: source and issuing body are
recorded with every credential; every verification carries its method, verifier, reason and time; an expired, lapsed,
suspended, revoked, rejected or never-verified credential is not in force and issues nothing; a manual verification is
labelled as a person's check; every decision and every read of C2 / C3 / C5 evidence is audited; a synthetic record
cannot be presented as genuine (development flag in the database, label on every surface, refused on the production
tap).

OD-21 (the adaptive data-contribution placement), named as open in the sources line at the top of this record, was
**AGREED by the Owner on 2026-12-21** (owner-decision register, Update — 2026-12-21). It changes nothing here.
