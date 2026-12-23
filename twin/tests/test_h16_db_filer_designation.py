"""Hardening 2026-12-22, second pass (twin 0031): the removal of a designation racing a FILED row of the 0021 paths.
twin_verified_filer_check (the BEFORE INSERT trigger of adjudication_request — capability identity_review — and of
contribution_submission — data_contribution) read the designation and let the row through with nothing in between;
it now takes the filer's designation lock first, the lock the designation's own INSERT takes. Proven here on the
contribution path (one trigger function serves both tables; the capability is its argument): a withdrawal whose
transaction is still open stops the submission filed meanwhile. Every account and file is a TEST FIXTURE."""
from __future__ import annotations

import threading
import time

from sqlalchemy import text

from PE.twin.contributions import service as S

from .api_support import keys  # noqa: F401
from .contribution_support import capi_no_worker, contributor_engine, observation_declaration  # noqa: F401
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401

FILER = "weespas-eng-0199"
DESIGNATION = ("INSERT INTO twin_operator_designation (subject, capability, action, designated_by, approval_reference) "
               "VALUES (:s, 'data_contribution', :a, 'TEST FIXTURE: stands in for the Project Owner (synthetic account)', 'TEST-ONLY')")


def file(engine, dataset_key: str) -> dict:
    return S.submit(engine, contributor_subject=FILER, contributor_role="user", authorization_evidence={"test": True},
                    declaration=observation_declaration(dataset_key=dataset_key), content=b"record_id\nSYN-1\n", filename="c.csv",
                    content_type="text/csv", declared_sha256=None, request_id="req-h16-filer")


def test_the_designation_lock_of_the_filer_check_is_the_lock_of_the_designation_insert(capi_no_worker):
    db = capi_no_worker.ops.db
    assert capi_no_worker.ops.scalar("SELECT hashtextextended('twin.h16.designation:' || :s, 0) = twin_h16_lock_key('designation', :s)", s=FILER) is True
    src = capi_no_worker.ops.scalar("SELECT prosrc FROM pg_proc WHERE proname = 'twin_verified_filer_check'")
    assert "hashtextextended('twin.h16.designation:' || (c ->> 'sub'), 0)" in src
    # both tables' triggers call that one function
    assert capi_no_worker.ops.rows("SELECT c.relname FROM pg_trigger g JOIN pg_class c ON c.oid = g.tgrelid JOIN pg_proc p ON p.oid = g.tgfoid "
                                   "WHERE p.proname = 'twin_verified_filer_check' ORDER BY 1") == [("adjudication_request",), ("contribution_submission",)]
    assert db is not None


def test_a_submission_filed_while_the_contributors_designation_is_being_withdrawn_waits_and_is_refused(capi_no_worker):
    a = capi_no_worker
    db = a.ops.db
    owner, engine = db.migration_engine(), contributor_engine(db)
    out: dict = {}
    try:
        with owner.begin() as c:
            c.execute(text(DESIGNATION), {"s": FILER, "a": "designate"})
        assert file(engine, "synthetic-h16-before")["replay"] is False              # designated: the filing works

        def withdraw():
            with owner.begin() as c:
                c.execute(text(DESIGNATION), {"s": FILER, "a": "withdraw"})
                out["withdrawn_at"] = time.monotonic()
                time.sleep(0.8)                                                     # the withdrawal is slow to commit

        def submit():
            time.sleep(0.25)
            try:
                out["filed"] = file(engine, "synthetic-h16-during")
            except Exception as exc:                                                # noqa: BLE001 — asserted below
                out["error"] = exc
            out["answered_at"] = time.monotonic()
        threads = [threading.Thread(target=withdraw), threading.Thread(target=submit)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
    finally:
        engine.dispose()
        owner.dispose()
    assert "filed" not in out and isinstance(out.get("error"), S.SubmissionNotAuthorised) and "not designated" in str(out["error"]), out
    assert out["answered_at"] - out["withdrawn_at"] >= 0.75                         # it WAITED for the withdrawal's commit
    assert a.ops.rows("SELECT dataset_key FROM contribution_submission WHERE contributor_subject = :s ORDER BY 1", s=FILER) == [("synthetic-h16-before",)]
    # every submission of that contributor was filed while the designation was in force
    assert a.ops.scalar("""SELECT count(*) FROM contribution_submission s
                            WHERE s.contributor_subject = :s AND coalesce((SELECT d.action FROM twin_operator_designation d
                                  WHERE d.subject = s.contributor_subject AND d.capability = 'data_contribution' AND d.recorded_at < s.submitted_at
                                  ORDER BY d.recorded_at DESC, d.designation_uid DESC LIMIT 1), 'none') <> 'designate'""", s=FILER) == 0
