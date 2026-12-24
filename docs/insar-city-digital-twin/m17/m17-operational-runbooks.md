# M17 — operational runbooks (closure, 2026-12-24)

> Every command here is **prepared by engineering and run by the Owner / an operator**. A session never writes,
> migrates or provisions the standing databases (CLAUDE.md §3). Everything marked *disposable* runs on a throwaway
> cluster (`ci/lib.sh`) under the shared lock. Nothing here is an approval; approvals are recorded by the named people.
> Status lives in [`STATUS.md`](../milestones/STATUS.md#M17). The engineering threshold is not Owner acceptance.

## 1. H17 — provision the inspector on a standing database (Owner)

The inspector is a dedicated LOGIN role per database: NOINHERIT, no attribute, CONNECT, USAGE on the service schema
and on `pe_auth` (the verifier's PUBLIC readiness probe), EXECUTE on `pe_auth.version()` and SELECT on the service's
bookkeeping tables only (`alembic_version` for Weespas; `twin_schema_migrations`, `twin_database_identity` for Twin;
none for Commerce). It can read no business data and execute no SECURITY DEFINER function beyond what PUBLIC may.

```
python -m PE.ops.db.drift inspector-sql --service commerce --database commerce     # prints the SQL; review it
psql "<superuser connection to that database>" -v ON_ERROR_STOP=1 -f <the printed SQL>
# set its password out of band (never in a file under the repository), store it in the scheduler's secret store
python -m PE.ops.db.drift scan --service commerce --url "postgresql+psycopg2://commerce_drift_inspector@HOST/commerce"
```

The first scan must refuse nothing (`inspector_unfit` → the role holds more than the list above: revoke it). Without
an approved baseline the scan answers `baseline_missing` / `pending_review` — never `clean`.

## 2. H17 — generate and review a baseline

1. *Disposable* reference instance from the role model and migrations, and the proposal:
   `flock "$PE_TEST_LOCK" ci/h17-reference-baseline.sh commerce ops/db/drift-baselines/commerce.json`
   → `pending_review`, with database identity, baseline version, schema fingerprint, catalogue version, role-model
   digest, provenance (source, tree, generator, time) and hash.
2. The **custodian of that database** reviews the proposal against the role model (`ops/db/privileges.py`) and the
   migrations it was built from, then records the decision:
   `python -m PE.ops.db.drift review --baseline ops/db/drift-baselines/commerce.json --reviewer "<name>" --role custodian --decision approve|reject --note "<why>"`
3. The **independent security reviewer** does the same with `--role security_reviewer`. The generator can never
   review; one person cannot hold both roles; every decision is appended (never rewritten).
4. The reviewers must be designated in `ops/db/drift-reviewers.json` (the Owner's decision, OD-63) — until then a
   review by anyone else does not count and the scan stays `pending_review`.
5. The file is committed through ordinary code review. `python -m PE.ops.db.drift review-status --baseline …` shows
   the state. A later migration changes the schema fingerprint → `baseline_stale` → repeat from step 1 with
   `--supersedes <the previous snapshot_sha256>`.

## 3. H17 — activate the scheduled scanner

The Weespas Celery beat task `security.drift_scan` (weespas/services/security_scan_tasks.py) scans every database each
interval. Configure, per database: `SECURITY_DRIFT_URL_<SERVICE>` (the inspector URL), `SECURITY_DRIFT_BASELINE_<SERVICE>`
(the approved baseline file), `SECURITY_DRIFT_PREFIX_<SERVICE>` (role prefix, normally empty), and
`SECURITY_DRIFT_INTERVAL_MIN` / `SECURITY_DRIFT_STALE_AFTER_MIN`. A database without a URL is recorded `not_scanned` and
alerted — never silently skipped. `PE_DRIFT_TEST_MODE` must be unset in operation (test-only approvals are refused in
production regardless). Per-database status: `python -m PE.ops.db.drift report` (same inputs), or the latest rows of
`security_scan_runs`; open alerts in `security_alerts`.

## 4. H17 — drift simulation, recovery and clean-up (*disposable only*)

`commerce/tests/test_m17_drift_postgres.py` is the simulation: it injects each kind of drift (PUBLIC grant,
database-level grant, column grant, RLS disabled / unforced, policy dropped / changed / added, SECURITY DEFINER added /
unpinned, membership, ownership, extension) into a disposable database, asserts the finding, and restores. Recovery
on a real database is the reverse statement **plus re-applying the role model's grants** (an ownership round trip
moves ACL entries with the owner — the test shows the sweeper losing its grant):
`python -m PE.ops.db provision --service <svc> --database <db>` (idempotent) as the Owner, then a scan. Alerts resolve
on the next complete scan; the failed / drift runs stay in `security_scan_runs` (append-only history).
Clean-up of disposable clusters is automatic (`ci/lib.sh` stops them on exit); a crashed run leaves
`.ci-work/tmp/pe.*` directories that may be deleted.

## 5. Key rotation and revocation (agility framework)

Purposes and their policies: `ops/crypto/purposes.py`. Integrated real paths: `attestation.location_consent`
(Weespas signs, Commerce verifies) and `statement.phone_visibility` (Weespas signs, PostgreSQL verifies — RS256 only).
Rotation: generate a new key pair (`python -m PE.ops.db.assertion_keys generate`), register the new public key under a
**new kid** in the verifier (Commerce: `WEESPAS_ATTESTATION_PUBLIC_KEY_PATH` / `_KID`; database statements:
`python -m PE.ops.db assertion-key-register`), switch the signer, then revoke the old kid after the token lifetime
(attestations 120 s; statements ≤ 300 s). A policy change (e.g. ES256 preferred) is a new policy **version** in
`purposes.py` and keys — never a change in the consuming code; a rollback is again a newer version. Experimental /
post-quantum algorithms are refused in production by code (OD-45 open).

## 6. Translation review (OD-40)

`python -m PE.i18n.review coverage` (per locale × interface × class), `status --locale sw-TZ`, then by the designated
reviewers: `submit`, `approve --role language`, and for a protected message also `approve --role subject` by a
different person; `reject --note`. A changed source or translation supersedes the approval. Production renders only
approved translations (otherwise the approved English source). The release gate: `python -m PE.i18n.check --release`.
A locale is added to `i18n/shipped.json` only when the gate passes for it.

## 7. Privacy notice review (OD-42)

`docs/privacy/notices/location-notice.json` holds the notice version (equal to `NOTICE_VERSION` in
`weespas/services/location_consent.py`), its status (`pending_legal_review`) and every statement's mapping to code,
data, recipients, retention and withdrawal. Counsel reviews the statements and the mapping; the Owner records the
decision (counsel, decision, date) in the file's `review` block and the register. A wording change is a new version:
new `NOTICE_VERSION`, new catalogue text, a new history row — a choice made under an older version no longer counts.

## 8. Adaptive-security policy activation (OD-43)

The shipped policy (`DEFAULT_POLICY`, simulation, no thresholds) records what it would decide at the real sign-in path
— read `adaptive_security_decisions` to measure. Activation: (1) the Owner approves thresholds and the action per
rule (OD-43); (2) engineering writes a new policy **version** with those values and `mode="operational"`,
`activation="<the register entry>"`; (3) it is run first in `enforcement_test` mode on synthetic subjects; (4) holds and
restrictions are reviewed by people (`review`: upheld / false_positive / modified / lifted); the false-positive report
(`false_positive_report`) is read before widening. Authority and financial operations are never performed or approved
automatically — at most held for a person.
