# BIM pipeline — runtime security record (H16, hardening round of 2026-12-22)

What the BIM upload pipeline's RUNTIME does about a hostile file and a hostile worker, as built and as MEASURED on the
shared development host. Everything here was exercised on **synthetic** fixtures and development identities only; no
genuine owner BIM file exists. The engineering threshold is not Owner acceptance, and none of this is a penetration
test: it is the recorded behaviour of the code, with the command that reproduces each measurement.

Code: `ipc.py` (protocol), `sandbox.py` (OS boundary), `worker.py` (parent and child), `admission.py` (admission and
budgets), `recovery.py` + `__main__.py` (filesystem / database recovery), `twin/api/condition.py` (the route).
The limits and the budget derivation are in [`FIXTURES.md`](FIXTURES.md) ("Limits", "Admission and budgets").

## 1. Trust boundary

```
owner ─► Weespas API ─► twin API process ──pipes──► launcher ─► worker (process 1 of its own PID namespace)
          (attestation)   PARENT: trusted             waits       CHILD: treated as HOSTILE once it has read the file
```

The worker parses an untrusted file with a hand-written STEP / IFC reader and numpy. The design assumes that a file
may take control of the worker process, and arranges that a controlled worker can do nothing but (a) burn its own
bounded CPU / memory / scratch, and (b) send bytes to the parent, which interprets none of them as code and writes
only what passes the checks below.

## 2. The protocol between the API and the worker (BIM-H03)

Before this round: `multiprocessing.connection` (`send` / `recv`), i.e. **pickle** — a worker that answered with a
crafted pickle executed code in the API process (reproduced: evidence `h03-pickle-repro-before.log`). Now:

* **Frames.** `type (1 byte: "J" | "D")` + `length (4 bytes, big endian)` + payload, over two pipes. The length is
  checked against the limit of its type **before anything is read or allocated, on both sides**: control ≤ 1 MiB,
  data ≤ 1 MiB per frame.
* **Control messages** are JSON objects (`{"t": kind, …}`), parsed strictly (NaN / Infinity, duplicate keys and deep
  nesting refused) and checked against an explicit schema: known fields only, types, enumerations (stage names,
  outcomes, reason codes `bim.[a-z0-9_]+`), string / list / tree sizes (facts: ≤ 100 000 values, depth ≤ 12, strings
  ≤ 8 192), numeric ranges, SHA-256 shapes.
* **State.** `ipc.Sequence` is the parent's model of the worker: `ready` → for each of the six validation stages
  `start` then `done` (or `done / not_run` once a stage has not passed) → `validated` (whose status and reasons must
  FOLLOW from the stage records) → after the parent's `convert`: `start product`, `done`, then `product` + the files +
  `end`, or `product_failed`. Anything else — an unknown stage, a stage out of order, a "passed" for a stage that was
  never started or never asked for, a second `start` — is a violation.
* **Integrity.** The parent hashes the bytes it sends; the intake record and the verdict must carry that digest, and
  each stage's input digest must be the previous stage's output digest. Product files are named from a fixed set
  (`tileset.json`, `shell.glb`, `interior.glb`, `bim-manifest.json` — a path can not be expressed), their sizes must
  equal the announcement, and the **parent** computes their SHA-256 while writing them and compares it with the
  announced digests and the product stage's output digest. What is recorded in the database is what the parent wrote.
* **File content is raw.** The upload goes to the worker in data frames of 256 KiB read from the spooled file (the API
  process never holds the body); the worker reads it into ONE buffer of the announced size. Product files come back
  the same way. No base64, no text conversion, no second copy.
* **On a violation** the parent kills the worker's process group, reaps it, removes the job's work directory and
  records the upload as **quarantined** with `bim.internal_error`, the stage, and `detail: "protocol: …"`. Nothing of
  the worker's output is stored. The worker validates its job the same way (`ipc.check_job`) and exits on a violation.

Tests: `twin/tests/test_h16_bim_ipc.py` (a fake hostile worker per case: oversized / truncated / never-ending frames,
wrong types, unknown stage, stage out of order, unasked "passed", a path as an output name, wrong digests, a pickle,
an endless stream, a process left in the group).

Memory, measured (31 MiB upload refused at profiling, fresh process; `test_a_maximum_size_upload_costs_the_api_process_no_copy_of_the_file`
and the same script against the tree before this round):

| | API process: growth for one upload | worker: peak RSS |
|---|---|---|
| before (pickle; body held by `request.body()`) | **+62.1 MiB** (the body 31 MiB + its pickle 31 MiB) | 129.3 MiB |
| now (raw frames; body spooled to disk) | **+0.0 MiB** | 67.2 MiB (one copy of the file) |

## 3. The worker's operating-system boundary (BIM-H04)

### Measured before this round (HEAD 228cf93; `sandbox.probe()` run inside the worker's context; evidence `h04-probe-before.log`)

The worker was an ordinary child of the API process, same user, nothing else:

| | before |
|---|---|
| uid / namespaces | the API's uid; the API's PID, network, mount, IPC, UTS and user namespaces |
| visible processes | every process of the host visible to that user (30 in the measuring session) |
| readable | `/proc/<API pid>/environ` (**the API's environment — database URL, secrets**), `~/.pgpass`, any key file the API can read, `/etc/passwd`, the whole source tree |
| writable | `/tmp`, the home directory, the BIM root (every published product), the source tree |
| network | all interfaces; connected to a loopback service at the first attempt (the database listens there) |
| actions | `fork`, threads, `exec`, **signalling the API process**, creating symlinks: all allowed |
| limits | `RLIMIT_AS` only; no CPU, file-size, process or descriptor limit |
| NoNewPrivs / seccomp / capabilities | whatever the API process had (the Owner observed NoNewPrivs = 0 on the host; the measuring session itself runs under a tool sandbox with NoNewPrivs = 1 and one seccomp filter, so those two values of the "before" log are the session's, not the pipeline's) |

### Now (`TWIN_BIM_SANDBOX`; `twin/bim/sandbox.py`; measured by `twin/tests/test_h16_bim_sandbox.py`)

Measured on the development host (x86-64, Linux 6.6 / WSL2, unprivileged user namespaces allowed), from INSIDE the
worker (`sandbox.probe`, hook "probe") and from outside (`/proc/<pid>/status` of the running worker):

| | now (sandbox complete) |
|---|---|
| report | `user_namespace, pid_namespace, network_namespace, mount_namespace, filesystem_view, no_new_privs, capabilities_dropped, seccomp, rlimits`: all true; `missing: []` |
| uid / namespaces | the API's uid mapped onto itself (never root, not even inside); **process 1 of its own PID namespace** (`NSpid: <host pid> 1`); own network, mount, IPC, UTS namespaces |
| visible processes | **0** (there is no `/proc` in its view; `kill` of the API's pid: EPERM) |
| filesystem | `/` holds `home` (only the path to the Python runtime and `PE/twin`, read-only) and `work`; `/etc/passwd`, `/etc/shadow`, `~/.ssh`, `~/.pgpass`, `~/.bashrc`, `/proc/*/environ`, the API's key file, `deploy/*.env*`, `/var/run/docker.sock`: **absent** |
| writable | `/work` only — a tmpfs of the output limit + 4 MiB, invisible outside the namespace; `/` EROFS; `/tmp`, the BIM root, the source tree: ENOENT |
| network | `socket()`: EPERM (seccomp); behind it a network namespace with a DOWN loopback only; the Docker socket: unreachable |
| actions | `fork`: EPERM; thread: refused; `exec`: EPERM; signal to the API: EPERM; `symlink`: EPERM |
| capabilities | CapInh = CapPrm = CapEff = CapBnd = CapAmb = 0 (capget / prctl inside; `/proc` outside) |
| NoNewPrivs / seccomp | 1 / 2 (filter), one filter more than the API process |
| threads | 1 (the boot line keeps the twin package's thread-starting import — duckdb — out of the worker; a second thread makes the report incomplete) |
| limits | `RLIMIT_AS` (memory cap), `CPU` = total budget (+2 s hard), `FSIZE` = output limit, `NOFILE` 64, `NPROC` 0, `CORE` 0; nice +10 |

Degraded (`preferred`, namespaces refused — simulated by the tests): no-new-privs, no capability, `RLIMIT_NPROC 0`, the
rlimits and seccomp still hold (`fork` / `exec` / `socket` / signal to the API: refused); the host's files that the
API's user can read ARE readable (asserted, not hidden), and the disk quota is the parent's watch (0.25 s), not a tmpfs.

Evidence: `h04-probe-before.log`, `h04-probe-after.log` (`python -m PE.twin.bim sandbox-probe --mode required`),
junit properties `h16_sandbox_report`, `h16_sandbox_probe`, `h16_sandbox_proc_status` of `final-regression-*.junit.xml`
under `~/.local/share/pe-evidence/2026-12-22-hardening/bim-runtime/`.

What an unprivileged process can NOT do for itself, and is therefore the deployment's (`deploy/twin-api.service.example`):
a memory / CPU **cgroup** for the whole service (the worker's limits are rlimits: address space, CPU seconds, file
size, processes, descriptors), an allow-list seccomp profile (the worker's own filter is a deny-list: every system
call the worker has no use for that reaches another process, the network, the mount table, identity or kernel
interfaces answers EPERM — it is defence in depth behind the namespaces, not the boundary).

### The system-call filter is verified by its effect (hardening 2026-12-23)

Before, `is_complete` accepted `seccomp = "unsupported_architecture"`: on any machine but x86-64, `required` ran
workers with NO system-call filter and called the sandbox complete, pointing at the unit's `SystemCallFilter` as the
alternative — which nothing checked. Now:

* the architecture is detected explicitly (`sandbox.architecture()`: machine, pointer width, the seccomp ABI); the
  worker's filter and its probes exist for **x86-64 only**;
* after the filter step the worker makes 13 denied system calls with arguments an UNFILTERED kernel answers with
  EBADF / EFAULT / EINVAL / ESRCH / ENOTSUP (or, for a `personality` query, success). `seccomp_verified` is true only
  when every one answers EPERM — whoever installed the filter. A filter that merely exists proves nothing: the
  development host's test process runs under an inherited seccomp filter (mode 2) that denies none of the 13
  (`tests/test_bim_seccomp_verification.py` SV-4 / SV-6, recorded in its log);
* `complete` requires `seccomp_verified`; an unsupported architecture is INCOMPLETE and `required` refuses (the API's
  start-up self-test, the unit's `ExecStartPre`, and every job);
* the unit's `SystemCallFilter` is **not** an alternative: the API it confines must fork, exec, unshare, mount and
  kill to run workers, so a unit-level filter leaves exactly those open inside the worker — SV-5 installs such a
  filter in the API process and shows the worker without its own filter is refused (execve / clone3 / unshare not
  denied), and complete with it. The unit's filter stays as defence in depth for the API process itself;
* readiness (`/readyz/bim` → `checks.sandbox`) reports the EFFECTIVE state: the architecture, the verified filter,
  and the last real worker (`last_worker`) — a worker that comes up incomplete after start-up makes a `required`
  host not ready (SV-7).

**Supported deployments:** Linux x86-64 with a 64-bit Python, unprivileged user namespaces allowed for the service
account, systemd ≥ 247 for the unit in `deploy/twin-api.service.example` (its `ExecStartPre` runs the worker preflight
under the unit's own restrictions; its `ExecStartPost` runs `python -m PE.twin.bim ready-check`). Any other
architecture: unsupported — adding one needs its filter table, its probe table and a run of the SV suite on that
hardware. The host smoke test is `deploy/smoke/twin-api-unit-smoke.sh` (S1 – S5; NOT RUN — no deployment host yet).

### `TWIN_BIM_SANDBOX = required | preferred`

* `required` (default when `TWIN_ENV=production`): the API **refuses to start** when a worker cannot establish the
  sandbox in full (`worker.selftest`), and a worker whose report is incomplete is killed before it is given the file.
* `preferred` (default in development): what the kernel allows is applied; what it refuses is logged at start-up and
  recorded in every product's pipeline record (`pipeline.worker.sandbox`). Without user namespaces the worker still
  has no-new-privs, no capability, `RLIMIT_NPROC 0`, the rlimits and (x86-64) the seccomp filter — so no fork, no
  exec, no socket, no signal to the API — but it shares the API's filesystem view and PID namespace: it can READ what
  the API's user can read. That is why production requires the full sandbox or the unit's / container's isolation.

Reproduce on any host: `python -m PE.twin.bim sandbox-probe --mode required` (prints the report and the probe; exit 1
when incomplete).

## 4. Admission, memory, CPU, output, disk (BIM-H05 … H09)

See `admission.py` and `FIXTURES.md` "Admission and budgets". In short: a host-wide flock semaphore under
`<TWIN_BIM_ROOT>/.pe-bim/admission/` (slots + queue places, released by the kernel on any death of the holder);
refusal with 503 + `Retry-After` **before the body is read**; the body spooled to disk; `RLIMIT_CPU`, nice, one thread;
the aggregate output limit enforced while writing — by the converter, by the size of the worker's scratch tmpfs, and
by the parent, which is the only writer of the product store.

## 5. Filesystem / database atomicity and recovery (BIM-H11)

The order of an accepted upload, and what each interruption leaves, is the docstring of `recovery.py`. Rules:

1. A product directory is published (atomic rename by the parent) BEFORE its row is committed, under a marker
   (`.pe-bim/pending/<product_uid>`) that the API process holds locked for the life of the job.
2. The API deletes a published directory only on a **definite** "not recorded": the database refused the record (the
   transaction rolled back), or the record call answered that another product is the current one for these bytes.
3. On any other failure of the record call the API **asks again** on a fresh transaction. `twin_bim_record` answers
   `replay` for a product it already recorded; an answer naming this very `product_uid` means "committed". If no
   answer can be had, the directory and its marker are KEPT and the caller gets 503 `bim_record_uncertain`.
4. The reconciler decides the rest, with the database:

```
python -m PE.twin.bim reconcile            # dry run: what it would do (exit 1 when there is anything to do or report)
python -m PE.twin.bim reconcile --apply    # removes orphans older than --grace-s (900 s) that no live job holds;
                                           # clears stale markers; REPORTS committed products whose directory is
                                           # missing or fails verify_product — it never changes a row
```

   It needs `TWIN_BIM_ROOT` and `TWIN_MIGRATION_DATABASE_URL` (one READ ONLY transaction: `bim_product` is readable by
   no API credential, C3). Run it after every unclean stop of the API, after a restore, and periodically (a timer).
5. At start-up the API itself removes what dead jobs left in `.pe-bim/work` and stale markers without a directory,
   and reports directories it cannot decide (`GET /readyz/bim` → `checks.recovery.undecided_directories`).
6. Reads never trust the directory: `GET …/bim/tiles/<name>` serves a file only if its SHA-256 equals the recorded one
   (503 `bim_product_unavailable` otherwise).

**Backup / restore.** A row and its directory must come from the same point in time: back up `TWIN_BIM_ROOT` with the
twin database; after a restore run the reconciler — a directory newer than the database is an orphan (removed), a row
newer than the directory backup is reported as missing (restore that directory; nothing else repairs it).

Tests: `twin/tests/test_h16_bim_recovery.py` (each failure order injected through the real API on a disposable
PostgreSQL; a real SIGKILL of a job holder; the operator command).

## 6. Database connections (BIM-H10) — the reconciliation

Per **process**, from the code (pool + overflow = the most connections the process can hold):

| process | engines (pool + overflow) | steady | peak |
|---|---|---|---|
| twin API (`twin/api/app.py create_app`) | read 10 + 10, reviewer 2 + 2, contributor 2 + 2 | 14 | **28** |
| twin worker / CLI (`twin/db.py runtime_engine` default) | 5 + 5 | 5 | 10 |
| Weespas API (`weespas/core/database.py`) | request 10 + 20, authority 20 + 0 | 30 | 50 |
| Weespas authority app (`--workers 2` in `deploy/weespas.env.prod.example`) | 20 + 0 per worker | 40 | 40 |
| Commerce API (`commerce/core/database.py`) | 10 + 20 | 10 | 30 |

`deploy/` states a process count only for the Weespas authority (2). With ONE process of each service and one twin
worker on ONE PostgreSQL cluster (as the development host is laid out): steady 14 + 5 + 30 + 40 + 10 = **99**, peak
28 + 10 + 50 + 40 + 30 = **158**, before Celery workers — against PostgreSQL's default `max_connections = 100`
(97 for ordinary roles). Every additional twin API process adds 28 at peak. The pools are therefore NOT reconciled
with the server's budget at the defaults; a pool that cannot get a connection waits (`TWIN_CONNECT_TIMEOUT_S`, 5 s)
and answers 503, so the failure mode is refusal, not corruption.

The BIM route itself needs at most 2 connections at a time per upload (read: building and footprint; reviewer:
attestation, then the record), each held for one statement; with the admission control at most `slots` uploads of a
host are in the pipeline, so BIM adds no multiplier of its own.

Safe setting (operator): `max_connections ≥ Σ over processes of peak + superuser_reserved_connections + monitoring`,
or put PgBouncer (transaction pooling is NOT compatible with the session-level `SET ROLE` / assertions used here —
session pooling only) in front. What remains to do in code, outside this module's ownership: make the three twin API
pool sizes settings (`twin/api/app.py` passes the constants 10 / 2 / 2 to `twin/db.py runtime_engine`) and add a
start-up check `processes × peak ≤ max_connections − reserved` (the API can `SHOW max_connections` with its read
credential). Verify on the host:

```
psql -Atc "SHOW max_connections; SHOW superuser_reserved_connections;
           SELECT usename, application_name, count(*) FROM pg_stat_activity GROUP BY 1, 2 ORDER BY 3 DESC"
```

## 7. Deployment (BIM-H12 / H13)

* `deploy/insar-gateway.conf`: an explicit location for the Weespas BIM door (`^/api/v1/properties/[^/]+/bim$`:
  `client_max_body_size 33m`, request buffering on, `proxy_read_timeout 150s`) — nginx's defaults (1 MiB, 60 s) would
  refuse every real model and cut off every large conversion — and the same for the twin's own route in the
  (commented, Owner-gated) twin block. Never a global raise.
* `deploy/twin.env.prod.example`: `TWIN_BIM_ROOT`, `TWIN_BIM_SANDBOX`, the limits, the admission settings, with their
  meaning and the commands above.
* `deploy/twin-api.service.example`: the unit-level hardening and what it must leave to the worker.
* Readiness: `GET /readyz/bim` (unauthenticated, internal like `/readyz`; cached 5 s): 503 when `TWIN_BIM_ROOT` is set
  and missing / not writable, the free space is below the reserve, or the sandbox is incomplete under `required`;
  200 `not_configured` when BIM ingestion is switched off. In production the API refuses to start on an unusable root.

**Not verifiable from the repository — verify on the host** (no nginx, no production unit and no production volume
exist here):

```
nginx -t -c /etc/nginx/nginx.conf                                # the two BIM locations parse; no duplicate location
curl -sS -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Length: 34603009' https://api.<host>/api/v1/properties/x/bim   # 413 from nginx
systemd-analyze security twin-api.service
python -m PE.twin.bim sandbox-probe --mode required              # under the unit's user and restrictions
python -m PE.twin.bim limits                                     # the budget this host resolves to
curl -fsS http://127.0.0.1:8005/readyz/bim
findmnt -T "$TWIN_BIM_ROOT"                                      # a local filesystem (flock), not NFS
```
