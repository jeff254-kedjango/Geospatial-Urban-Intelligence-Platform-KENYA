# M13 evidence store — operations

What an operator must know to run, back up, restore and reconcile the evidence files of M13 (credential documents,
site photos, inspection reports, measurement records). Code: `twin/inspection/store.py`, `reconcile.py`,
`twin/api/inspection.py`. Tests: `twin/tests/test_h16_m13_evidence_store.py`.

## 1. What is where

| Thing | Where | Authority |
|---|---|---|
| The record of a file: category, data class, SHA-256, size, media type, `storage_key`, location check | `evidence_file` (twin database, twin 0029) | the database |
| The bytes | one file per object, named by its `storage_key` (a UUID), in `TWIN_EVIDENCE_ROOT` | the object store |
| Interrupted writes | `.<key>.<random>.part` in the root | never evidence |
| Submission locks | `TWIN_EVIDENCE_ROOT/.locks/00 … ff` (empty files, `flock`) | never evidence; do not back up |

Settings: `TWIN_EVIDENCE_ROOT` (required for the M13 write and download routes), `TWIN_EVIDENCE_ORPHAN_GRACE_S`
(default 86400, minimum 300), `TWIN_API_LIMIT_DIR` (the per-subject limits shared by the API processes of the host).

## 2. Guarantees and what they rest on

- **Permissions.** The root is `0700` and every object `0600`, owned by the account the API runs as. A production
  API (`TWIN_ENV=production`) **refuses to start** when the root is reachable by another account or is not its own; a
  development API tightens the root to `0700`. A symbolic link is not accepted as the root. Encryption at rest is the
  volume's (06 §4).
- **Written once, durably, or not at all.** Temporary file → `fsync` → hard link to the final name (never an
  overwrite) → `fsync` of the directory. A full disk, a read-only or missing root or an I/O error removes the temporary
  file, answers `503 evidence_store_unavailable` and records nothing.
- **The store and the database cannot commit together.** The API stores the objects first and records the rows after.
  A row never exists before its object. For each submission:
  - the database refused, or failed before `COMMIT` was sent → the objects this request created are removed;
  - committed → the objects stay;
  - `COMMIT` sent and no answer → the API asks the database on a fresh connection whether the record exists; if yes it
    answers the success; if it cannot tell (or does not see it) it answers `503` and **keeps** the objects. The client
    retries with the same `Idempotency-Key`: an inspection's identifiers and storage keys are derived from the session
    subject, the key and the content, so the retry names the same record and the same objects (`200`, replay).
  - An object a committed row may refer to is never deleted by the API. What is left over is an **orphan**, removed by
    the reconciler after the grace period.
- **Reads are checked.** Every download recomputes the SHA-256; a missing or altered object answers
  `500 evidence_integrity_failure` (and an `evidence.integrity` audit event) — never other bytes.
- **One host.** The submission lock (`flock`) and the shared rate limit are per host. Several API processes on one
  host share them. Running API processes on several hosts over one shared root is not supported by this design: the
  locks would not exclude across hosts (the reconciler would still report any damage).

- **The backend is a directory.** The target architecture names an S3-compatible object store for evidence files
  (02 §2; the provider is open, ADR-0005). When it is chosen, `EvidenceStore` is the one class to replace; the
  protocol above does not change (store-if-absent per key, read-and-verify, list for the reconciler).

## 3. Readiness

`GET /readyz/evidence` (not routed by the gateway; no session): `200 {"status": "ready"}` when the root exists, is
private, is writable and has room for two full submissions, and the professional write path is configured; otherwise
`503` with `checks.evidence_store.state` = `not configured | root_missing… | not_writable | read_only | storage_full`
(`unavailable` in production — the reason is in the log). `checks.rate_limit.shared_across_processes` says whether
`TWIN_API_LIMIT_DIR` is in use.

## 4. The reconciler

```
python -m PE.twin.inspection reconcile                 # report only
python -m PE.twin.inspection reconcile --apply         # also remove orphans and temporary files past the grace period
python -m PE.twin.inspection reconcile --json          # the full report
python -m PE.twin.inspection reconcile --no-hash       # sizes only (does not re-read every object)
python -m PE.twin.inspection reconcile --store-only    # no database: permissions, temporary and foreign files
```

Run it from the directory that contains the checkout, as the account that owns the root, with `TWIN_EVIDENCE_ROOT`
and `TWIN_MIGRATION_DATABASE_URL` (the rows are read with the migration credential in a READ ONLY transaction: no
runtime credential may read `evidence_file`). The API process does not hold that credential; at start-up it runs the
store-only half and logs `twin.api.evidence_store.startup …`.

| Finding | Meaning | `--apply` | Exit |
|---|---|---|---|
| `orphans` | an object no row refers to (a transaction that did not commit; a process killed between the store and the database) | removed when older than the grace period; younger ones are kept | 0 |
| `temp` | an interrupted write | removed when older than the grace period | 0 |
| `missing` | a row whose object is not in the store | **never repaired** | **2** |
| `corrupt` | a row whose object has another size or SHA-256 | **never touched** | **2** |
| `foreign` | a file the store did not create | never touched | 0 |
| `permissions` | the root is not `0700`, an object is not `0600` / not this account's | reported | 0 |

Exit 3: the root or the database could not be read. The directory is listed first and the rows are read after, so an
upload in flight is at worst a young orphan (kept), never a false `missing`.

Schedule: report-only daily (alert on exit 2 or 3); `--apply` weekly.

## 5. Backup and restore

A backup of M13 is **the twin database AND the evidence root**. Neither is usable alone: rows without objects are
evidence that cannot be read; objects without rows are orphans.

- **Order.** Take the database backup **first**, then copy the root (`rsync -a --exclude .locks --exclude '.*.part'`
  or a volume snapshot). Objects are never modified or overwritten, and a row never precedes its object, so a root
  copied *after* the database backup contains every object that backup's rows refer to (plus, possibly, newer objects:
  orphans relative to that backup — harmless, removed by the reconciler after the grace period).
  The reverse order (root first) can lose objects whose rows are in the backup.
- **Restore.** Restore the database, restore the root to the same path with the same owner and modes (`0700` /
  `0600`), then run `python -m PE.twin.inspection reconcile` **before** starting the API:
  - exit 0 → consistent; `--apply` later clears the orphans;
  - exit 2 → the listed `missing` / `corrupt` objects must be restored from another copy of the root. Until then a
    read of such a file answers `evidence_integrity_failure`; nothing else is affected. Do not delete rows
    (the tables are append-only) and do not copy other bytes under a missing key.
- **Retention.** Originals are retained (06 §4); nothing in the API or the reconciler deletes an object a row refers
  to. Retention periods and deletion on request are Owner / legal decisions and are not implemented here.
- Backups of the root carry C2 / C3 / C5 data: encrypt them as the database backups are (`ops/backup`).

## 6. Disk full, read-only, missing root

Uploads answer `503 evidence_store_unavailable` (`Retry-After: 30`), nothing is recorded, nothing is left behind;
`/readyz/evidence` answers 503; downloads of existing objects keep working when the root is readable. The API never
creates the root itself: a missing root (an unmounted volume) must not be silently replaced by an empty directory.
