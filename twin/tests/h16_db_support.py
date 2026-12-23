"""Hardening round 2026-12-22 (twin 0031): REAL concurrent database sessions against a disposable twin database.

`race()` runs N calls at once: one thread and one connection each, as the API's audited credential (twin_reviewer) under
a database assertion of the acting SYNTHETIC account — exactly what the twin API does per request. Every session opens
its transaction and presents its assertion first, then all wait on one barrier, so the function calls themselves
overlap. A test asserts on the COMMITTED rows (read afterwards with the migration credential), never on return values
alone. Every account, building, credential, file and product here is a TEST FIXTURE."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from . import m12_support as S12
from . import m13_support as S13
from .conftest import TwinDB, provision, twin_assertion

ROUNDS = 20                       # every race is repeated at least this often
ACTORS = 12                       # simultaneous sessions per race (10 – 20)
DEADLOCK, SERIALIZATION = "40P01", "40001"


@dataclass
class Job:
    subject: Optional[str]
    role: str
    sql: str
    params: dict
    hold_s: float = 0.0           # keep the transaction open this long after the call (a slow commit)
    delay_s: float = 0.0          # start this long after the barrier
    eng: object = None            # another credential's engine (e.g. the migration credential); default: race()'s


@dataclass
class Result:
    ok: bool
    value: object = None
    pgcode: Optional[str] = None
    message: str = ""

    def __repr__(self) -> str:   # pragma: no cover — failure messages only
        return f"ok({self.value})" if self.ok else f"err({self.pgcode}: {self.message[:120]})"


def race(eng, jobs: list[Job], *, timeout_s: float = 60.0) -> list[Result]:
    """Run every job at once (one session each); returns the results in job order."""
    out: list[Optional[Result]] = [None] * len(jobs)
    barrier = threading.Barrier(len(jobs))

    def run(i: int, job: Job) -> None:
        try:
            with (job.eng or eng).connect() as conn:
                tx = conn.begin()
                try:
                    if job.subject is not None:
                        A.establish(conn, twin_assertion(job.subject, job.role), A.AUD_TWIN)
                    barrier.wait(timeout=timeout_s)
                    if job.delay_s:
                        time.sleep(job.delay_s)
                    done = conn.execute(text(job.sql), job.params)
                    value = done.scalar() if done.returns_rows else None      # (an INSERT of the migration credential returns none)
                    if job.hold_s:
                        time.sleep(job.hold_s)
                    tx.commit()
                    out[i] = Result(True, value)
                except DBAPIError as exc:
                    tx.rollback()
                    out[i] = Result(False, None, getattr(exc.orig, "pgcode", None), str(exc.orig).splitlines()[0] if str(exc.orig) else "")
        except Exception as exc:                          # a broken barrier, a connection failure: reported, never lost
            out[i] = Result(False, None, "client", f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=run, args=(i, j), daemon=True) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout_s + 30)
    assert all(not t.is_alive() for t in threads), "a session did not finish (blocked?)"
    assert all(r is not None for r in out)
    assert not [r for r in out if not r.ok and r.pgcode == "client"], out
    return out   # type: ignore[return-value]


def codes(results: list[Result]) -> list[Optional[str]]:
    return sorted({r.pgcode for r in results if not r.ok}, key=str)


def no_deadlock_or_serialization_failure(results: list[Result]) -> None:
    bad = [r for r in results if not r.ok and r.pgcode in (DEADLOCK, SERIALIZATION)]
    assert not bad, bad


def q(db, sql: str, **kw):
    e = db.migration_engine()
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def one(db, sql: str, **kw):
    return q(db, sql, **kw)[0][0]


def module_db(cluster) -> TwinDB:
    name = "twin_" + uuid.uuid4().hex[:10]
    provision(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    # H16_DB_TARGET=30 reproduces the defects: the same tests against the schema BEFORE twin 0031 (they then FAIL)
    target = os.environ.get("H16_DB_TARGET", "").strip()
    db.migrate(int(target) if target else None)
    return db


def j(doc) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"))


# ---- the calls, as jobs --------------------------------------------------------------------------------------------------
def bim_record_job(wsp_id: str, doc: dict, subject: str = S12.OWNER, **kw) -> Job:
    return Job(subject, "user", "SELECT twin_bim_record(:w, CAST(:d AS jsonb), :r)",
               {"w": wsp_id, "d": json.dumps(doc), "r": "req-h16-bim-" + uuid.uuid4().hex[:8]}, **kw)


def bim_withdraw_job(wsp_id: str, product_uid: str, subject: str = S12.OWNER, **kw) -> Job:
    return Job(subject, "user", "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE withdrawal', :r)",
               {"w": wsp_id, "p": product_uid, "r": "req-h16-wd-" + uuid.uuid4().hex[:8]}, **kw)


def attest_job(wsp_id: str, subject: str = S12.OWNER, *, prop: str = "prop-0001", seconds: int = 3600, **kw) -> Job:
    return Job(subject, "user", "SELECT twin_condition_owner_attest(:w, :p, :h, :s, true, :r)",
               {"w": wsp_id, "p": prop, "h": uuid.uuid4().hex * 2, "s": seconds, "r": "req-h16-attest"}, **kw)


def condition_submit_job(wsp_id: str, doc: dict, subject: str = S12.OWNER, **kw) -> Job:
    return Job(subject, "user", "SELECT twin_condition_submit(:w, CAST(:d AS jsonb), :r)",
               {"w": wsp_id, "d": j(doc), "r": "req-h16-submit"}, **kw)


def review_job(credential_uid: str, decision: str = "verified", *, reviewer: str = S13.REVIEWER, role: str = "staff",
               reason: str = "TEST FIXTURE review", reverify_days: int = 365, extra: Optional[dict] = None,
               method: str = "manual_register_lookup", **kw) -> Job:
    """(method: a race is not about M13-H14 — the register look-up needs no document read; test_h16_db_review_rules.py
    covers document_review.)"""
    import datetime as dt
    doc = {"decision": decision, "method": method, "reason": reason, **(extra or {})}
    if decision == "verified":
        doc["reverify_by"] = str(dt.date.today() + dt.timedelta(days=reverify_days))
    return Job(reviewer, role, "SELECT twin_professional_credential_review(CAST(:c AS uuid), CAST(:d AS jsonb), :r)",
               {"c": credential_uid, "d": j(doc), "r": "req-h16-review-" + uuid.uuid4().hex[:8]}, **kw)


def assign_job(wsp_id: str, credential_uid: str, *, action: str = "assign", valid_until: Optional[str] = None,
               scope: str = "external walls and roof (TEST FIXTURE)", owner: str = S12.OWNER, **kw) -> Job:
    doc = {"action": action, "credential_uid": credential_uid, "scope": scope}
    if action == "assign":
        doc["valid_until"] = valid_until
    return Job(owner, "user", "SELECT twin_inspection_assign(:w, CAST(:d AS jsonb), true, :r)",
               {"w": wsp_id, "d": j(doc), "r": "req-h16-assign-" + uuid.uuid4().hex[:8]}, **kw)


def submit_job(wsp_id: str, doc: dict, subject: str = S13.INSPECTOR, **kw) -> Job:
    return Job(subject, S13.PRO_ROLE, "SELECT twin_inspection_submit(:w, CAST(:d AS jsonb), true, :r)",
               {"w": wsp_id, "d": j(doc), "r": "req-h16-inspect-" + uuid.uuid4().hex[:8]}, **kw)


def transition_job(inspection_uid: str, to: str, subject: str = S13.INSPECTOR, *, role: str = S13.PRO_ROLE,
                   reason: str = "TEST FIXTURE transition", **kw) -> Job:
    return Job(subject, role, "SELECT twin_inspection_transition(CAST(:i AS uuid), :t, :why, :r)",
               {"i": inspection_uid, "t": to, "why": reason, "r": "req-h16-transition-" + uuid.uuid4().hex[:8]}, **kw)


def as_the_api_would(doc: dict) -> dict:
    """The same inspection as `doc`, as a RETRY reaches the database: the API issues a new inspection_uid and stores the
    files again (new file_uid / storage_key per request, twin/api/inspection.py) — the content is unchanged."""
    out = dict(doc)
    out["inspection_uid"] = str(uuid.uuid4())
    out["files"] = [{**f, "file_uid": str(uuid.uuid4()), "storage_key": str(uuid.uuid4())} for f in doc["files"]]
    return out


# ---- what is committed ---------------------------------------------------------------------------------------------------
def bim_chain(db, wsp_id: str) -> list[dict]:
    """The accepted / withdrawn rows of a building in the order the database decides the current product by."""
    rows = q(db, """SELECT b.product_uid::text, b.status, b.ifc_sha256, b.converter, b.converter_version, b.profile,
                           b.supersedes_product_uid::text, b.recorded_at
                      FROM bim_product b JOIN asset a USING (asset_uid)
                     WHERE a.wsp_id = :w AND b.status IN ('accepted', 'withdrawn') ORDER BY b.recorded_at, b.product_uid""", w=wsp_id)
    keys = ("product_uid", "status", "ifc_sha256", "converter", "converter_version", "profile", "supersedes", "recorded_at")
    return [dict(zip(keys, r)) for r in rows]


def bim_chain_problems(chain: list[dict]) -> list[str]:
    """What makes a chain NOT a history some sequence of single calls could have produced."""
    out = []
    content = lambda r: (r["ifc_sha256"], r["converter"], r["converter_version"], r["profile"])   # noqa: E731
    for prev, row in zip([None] + chain[:-1], chain):
        if row["status"] == "withdrawn":
            if prev is None or prev["status"] != "accepted" or prev["product_uid"] != row["supersedes"]:
                out.append(f"withdrawal {row['product_uid']} does not withdraw the product that was current before it")
        elif prev is not None and prev["status"] == "accepted" and content(prev) == content(row):
            out.append(f"accepted {row['product_uid']} repeats the current product {prev['product_uid']} (same bytes, converter, profile)")
    return out


LEGAL_TRANSITIONS = {("submitted", "under_review"), ("contested", "under_review"), ("under_review", "professionally_verified"),
                     ("under_review", "rejected"), ("submitted", "rejected"), ("professionally_verified", "contested")}


def event_chain(db, inspection_uid: str) -> list[str]:
    return [r[0] for r in q(db, "SELECT state FROM inspection_event WHERE inspection_uid = CAST(:i AS uuid) "
                                "ORDER BY recorded_at, event_uid", i=inspection_uid)]


def event_chain_problems(chain: list[str]) -> list[str]:
    out = [] if chain[:1] == ["submitted"] else [f"the history does not start as submitted: {chain}"]
    out += [f"{a} → {b} is not a transition of the evidence states" for a, b in zip(chain, chain[1:]) if (a, b) not in LEGAL_TRANSITIONS]
    return out


def verifications_resting_on_a_superseded_review(db) -> list[tuple]:
    """05 §6.9 (3) on the committed rows: every professionally_verified event rests on the review that was the LATEST
    review of that credential when the event was recorded, and on an assignment row that was the latest of (building,
    professional) then. Returns the events that do not."""
    return q(db, """
        SELECT e.event_uid::text, e.recorded_at, 'credential review superseded at ' || x.recorded_at::text
          FROM inspection_event e
          JOIN professional_credential_review x ON x.credential_uid = e.credential_uid
           AND x.review_uid <> e.credential_review_uid AND x.recorded_at < e.recorded_at
           AND x.recorded_at > (SELECT r.recorded_at FROM professional_credential_review r WHERE r.review_uid = e.credential_review_uid)
         WHERE e.state = 'professionally_verified'
        UNION ALL
        SELECT e.event_uid::text, e.recorded_at, 'assignment superseded at ' || y.recorded_at::text
          FROM inspection_event e
          JOIN inspection_record rec USING (inspection_uid)
          JOIN inspection_assignment y ON y.asset_uid = rec.asset_uid AND y.professional_subject = e.actor_subject
           AND y.assignment_uid <> e.assignment_uid AND y.recorded_at < e.recorded_at
           AND y.recorded_at > (SELECT s.recorded_at FROM inspection_assignment s WHERE s.assignment_uid = e.assignment_uid)
         WHERE e.state = 'professionally_verified'""")


def inspections_submitted_on_a_superseded_assignment_or_review(db) -> list[tuple]:
    """Every inspection was submitted while its assignment row and its credential review were the latest ones."""
    return q(db, """
        SELECT rec.inspection_uid::text, 'assignment superseded at ' || y.recorded_at::text
          FROM inspection_record rec
          JOIN inspection_assignment y ON y.asset_uid = rec.asset_uid AND y.professional_subject = rec.inspector_subject
           AND y.assignment_uid <> rec.assignment_uid AND y.recorded_at < rec.submitted_at
           AND y.recorded_at > (SELECT s.recorded_at FROM inspection_assignment s WHERE s.assignment_uid = rec.assignment_uid)
        UNION ALL
        SELECT rec.inspection_uid::text, 'credential review superseded at ' || x.recorded_at::text
          FROM inspection_record rec
          JOIN professional_credential_review x ON x.credential_uid = rec.credential_uid
           AND x.review_uid <> rec.credential_review_uid AND x.recorded_at < rec.submitted_at
           AND x.recorded_at > (SELECT r.recorded_at FROM professional_credential_review r WHERE r.review_uid = rec.credential_review_uid)""")


def decisions_by_a_reviewer_not_designated_then(db) -> list[tuple]:
    """Every credential review and every reviewer transition was recorded while the reviewer's designation was in force:
    the latest designation row recorded before it is a 'designate'."""
    return q(db, """
        WITH acts AS (
            SELECT 'review ' || review_uid::text AS what, reviewer_subject AS subject, recorded_at FROM professional_credential_review
            UNION ALL
            SELECT 'transition ' || event_uid::text, actor_subject, recorded_at FROM inspection_event WHERE actor_capacity = 'credential_reviewer')
        SELECT a.what, a.subject, a.recorded_at FROM acts a
         WHERE coalesce((SELECT d.action FROM twin_operator_designation d
                          WHERE d.subject = a.subject AND d.capability = 'credential_review' AND d.recorded_at < a.recorded_at
                          ORDER BY d.recorded_at DESC, d.designation_uid DESC LIMIT 1), 'none') <> 'designate'""")
