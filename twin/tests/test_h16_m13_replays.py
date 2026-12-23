"""M13 through the twin API on twin 0031 (the database serialises concurrent calls and answers a repeated request as a
REPLAY): what the API does with it (twin/api/inspection.py). Disposable PostgreSQL + PostGIS, the real restricted
credentials, a real evidence store; every account, credential, building and file is SYNTHETIC.

  * a replay — a repeated identical review, a second withdrawal, a transition repeated by the same actor with the same
    reason, an inspection submitted again with the same Idempotency-Key — answers the SAME success status as the
    original with `replay: true`, records nothing, stores and discards no evidence object, and its application audit
    event is `replay`, never a second `recorded`;
  * the optional precondition `if_latest_review` of a review: honoured, a stale one is 409 with a clear message, a
    malformed one 422;
  * SQLSTATE 0A000 (a professional-path function called outside READ COMMITTED — a deployment fault) is a 500 with an
    audit line, records nothing and leaves no object; the engine the API builds sets no isolation level."""
from __future__ import annotations

import datetime as dt
import inspect
import json
import logging
import uuid

from sqlalchemy import create_engine

from PE.twin import db as twin_db
from PE.twin.inspection import files as F
from PE.twin.inspection import store as ST

from . import api_support
from . import m13_support as S
from .api_support import keys  # noqa: F401
from .m13_support import INSPECTOR, OWNER, REVIEWER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m13_api import CSV, PDF, Pros, api, assign, b64, building, credential, err, submit  # noqa: F401

AUDIT = "twin.api.audit"


def events(caplog, name: str) -> list[dict]:
    return [e for e in (json.loads(r.getMessage()) for r in caplog.records if r.name == AUDIT) if e["event"] == name]


def objects(a) -> list[str]:
    return sorted(p.name for p in a.root.iterdir() if p.name != ST.LOCK_DIR)


def files() -> list[dict]:
    return [{"category": "site_photo", "content_base64": b64(F.jpeg_with_gps(None, None))},
            {"category": "inspection_report", "content_base64": b64(PDF)}, {"category": "measurement_record", "content_base64": b64(CSV)}]


def review(api, cred, sub=REVIEWER, **doc):
    body = {"decision": "suspended", "method": "document_review", "reason": "complaint received (TEST FIXTURE)", **doc}
    return api.client.post(f"/v1/professional/credentials/{cred}/reviews", headers=api.h(sub), json=body)


def test_a_repeated_review_withdrawal_and_transition_are_replays_with_the_same_status_and_no_second_recorded_event(api, building, caplog):
    w = building
    cred = credential(api)
    assert assign(api, w, cred).status_code == 201
    uid = submit(api, w, cred, files()).json()["inspection"]["inspection_uid"]
    caplog.set_level(logging.INFO, logger=AUDIT)
    count = lambda sql: api.ops.scalar(sql)  # noqa: E731

    # a transition repeated by the same actor with the same reason
    caplog.clear()
    t = [api.client.post(f"/v1/inspections/{uid}/transitions", headers=api.h(REVIEWER), json={"to": "under_review", "reason": "completeness checked (TEST)"})
         for _ in range(3)]
    assert [r.status_code for r in t] == [200, 200, 200], [r.text for r in t]
    assert [bool(r.json()["transition"].get("replay")) for r in t] == [False, True, True]
    assert {r.json()["transition"]["state"] for r in t} == {"under_review"}
    assert count("SELECT count(*) FROM inspection_event WHERE state = 'under_review'") == 1
    assert [e["outcome"] for e in events(caplog, "inspection.state")] == ["recorded", "replay", "replay"]
    # ... by ANOTHER actor or with another reason it is not a replay
    other = api.client.post(f"/v1/inspections/{uid}/transitions", headers=api.h(REVIEWER), json={"to": "under_review", "reason": "another reason (TEST)"})
    assert other.status_code == 422, other.text

    # a repeated identical review by the same reviewer
    caplog.clear()
    r = [review(api, cred) for _ in range(3)]
    assert [x.status_code for x in r] == [201, 201, 201], [x.text for x in r]
    assert [bool(x.json()["review"].get("replay")) for x in r] == [False, True, True]
    assert len({x.json()["review"]["review_uid"] for x in r}) == 1
    assert count("SELECT count(*) FROM professional_credential_review WHERE decision = 'suspended'") == 1
    assert [e["outcome"] for e in events(caplog, "professional.credential")] == ["recorded", "replay", "replay"]
    assert count("SELECT count(*) FROM restricted_access_audit WHERE action = 'professional.credential.suspended'") == 1
    assert review(api, cred, decision="verified", method="manual_register_lookup", reason="complaint closed (TEST FIXTURE)", reverify_by=str(S.TODAY + dt.timedelta(days=300))).status_code == 201

    # a second withdrawal
    caplog.clear()
    wd = [api.client.post(f"/v1/assets/{w}/inspection-assignments", headers=api.h(OWNER, wsp=w),
                          json={"action": "withdraw", "credential_uid": cred, "scope": "work finished (TEST)"}) for _ in range(2)]
    assert [x.status_code for x in wd] == [201, 201], [x.text for x in wd]
    assert [bool(x.json()["assignment"].get("replay")) for x in wd] == [False, True]
    assert len({x.json()["assignment"]["assignment_uid"] for x in wd}) == 1
    assert count("SELECT count(*) FROM inspection_assignment WHERE action = 'withdraw'") == 1
    assert [e["outcome"] for e in events(caplog, "inspection.assignment")] == ["recorded", "replay"]


def test_an_inspection_submitted_again_is_a_replay_that_stores_and_discards_nothing(api, building, caplog):
    w = building
    cred = credential(api)
    assert assign(api, w, cred).status_code == 201
    caplog.set_level(logging.INFO, logger=AUDIT)
    key, body = "insp-" + uuid.uuid4().hex, files()
    first = submit(api, w, cred, body, idempotency_key=key)
    assert first.status_code == 201 and first.json()["inspection"]["replay"] is False
    stored = {name: (api.root / name).stat().st_mtime_ns for name in objects(api)}
    again = [submit(api, w, cred, body, idempotency_key=key) for _ in range(3)]
    for r in again:
        assert r.status_code == 201 and r.json()["inspection"]["replay"] is True, r.text
        assert r.json()["inspection"]["inspection_uid"] == first.json()["inspection"]["inspection_uid"]
        assert sorted(f["file_uid"] for f in r.json()["inspection"]["files"]) == sorted(f["file_uid"] for f in first.json()["inspection"]["files"])
        assert all("location_label" in f and "flagged" in f for f in r.json()["inspection"]["files"])
    assert {name: (api.root / name).stat().st_mtime_ns for name in objects(api)} == stored      # nothing re-stored, nothing discarded
    assert api.ops.scalar("SELECT count(*) FROM inspection_record") == 1
    assert api.ops.scalar("SELECT count(*) FROM restricted_access_audit WHERE action = 'inspection.submitted'") == 1
    got = events(caplog, "inspection.submitted")
    assert [e["outcome"] for e in got] == ["recorded", "replay", "replay", "replay"] and [e.get("replay") for e in got] == [None, True, True, True]


def test_the_optional_precondition_of_a_review_is_honoured_and_a_stale_one_is_a_conflict(api, building):
    cred = credential(api, verify=False)
    api.authority.account("weespas-user-0042", "staff")
    S.designate_reviewer(api.ops.db, "weespas-user-0042")
    # two reviewers looked at the PENDING credential; the first decision is recorded, the second was made on stale ground
    a = review(api, cred, decision="rejected", reason="document unreadable (TEST FIXTURE)", if_latest_review="none")
    assert a.status_code == 201, a.text
    b = review(api, cred, sub="weespas-user-0042", decision="verified", reason="register looked up (TEST FIXTURE)",
               reverify_by=str(S.TODAY + dt.timedelta(days=300)), if_latest_review="none")
    assert err(b) == (409, "conflict") and "another decision" in b.json()["error"]["message"], b.text
    assert api.ops.scalar("SELECT count(*) FROM professional_credential_review") == 1
    # deciding on the decision that IS the latest works; on an older one it does not
    latest = a.json()["review"]["review_uid"]
    c = review(api, cred, sub="weespas-user-0042", decision="verified", method="manual_register_lookup", reason="register looked up (TEST FIXTURE)",
               reverify_by=str(S.TODAY + dt.timedelta(days=300)), if_latest_review=latest)
    assert c.status_code == 201 and c.json()["review"]["in_force"] is True, c.text
    assert err(review(api, cred, decision="revoked", reason="stale ground (TEST FIXTURE)", if_latest_review=latest)) == (409, "conflict")
    assert err(review(api, cred, decision="revoked", reason="unknown ground (TEST FIXTURE)", if_latest_review=str(uuid.uuid4()))) == (409, "conflict")
    for bad in ("latest", "", 7, ["none"], "not-a-uuid"):
        assert err(review(api, cred, decision="revoked", reason="malformed (TEST FIXTURE)", if_latest_review=bad))[0] == 422, bad
    assert review(api, cred, decision="suspended", reason="without a precondition (TEST FIXTURE)").status_code == 201      # optional
    assert api.ops.scalar("SELECT count(*) FROM professional_credential_review") == 3


def test_a_call_outside_read_committed_is_an_internal_error_with_an_audit_line_and_records_nothing(ops, keys, tmp_path, monkeypatch, caplog):
    root = tmp_path / "evidence"
    root.mkdir()
    good = Pros(ops, keys, root)
    S.designate_reviewer(ops.db)
    w = ops.admit(ops.candidate("FAR")).wsp_id
    cred = credential(good)
    assert assign(good, w, cred).status_code == 201
    uid = submit(good, w, cred, files()).json()["inspection"]["inspection_uid"]
    with good.review_engine.connect() as c:                             # what the API's engine runs in
        assert c.exec_driver_sql("SHOW transaction_isolation").scalar() == "read committed"
    good.close()
    assert "isolation_level" not in inspect.getsource(twin_db.runtime_engine)        # the deployment's engine sets none
    # a deployment fault: the review engine built SERIALIZABLE
    monkeypatch.setattr(api_support, "reviewer_engine", lambda db: create_engine(db.url(db.model.submitter_roles[0]), isolation_level="SERIALIZABLE"))
    bad = Pros(ops, keys, root)
    try:
        tables = ("professional_credential_review", "inspection_assignment", "inspection_record", "inspection_event", "evidence_file")
        counts = lambda: {t: ops.scalar(f"SELECT count(*) FROM {t}") for t in tables}  # noqa: E731
        before, stored = counts(), objects(bad)
        caplog.set_level(logging.INFO, logger=AUDIT)
        attempts = {
            "inspection.submit": submit(bad, w, cred, files()),
            "professional.credential.review": review(bad, cred),
            "inspection.state.under_review": bad.client.post(f"/v1/inspections/{uid}/transitions", headers=bad.h(REVIEWER),
                                                             json={"to": "under_review", "reason": "isolation (TEST)"}),
            "inspection.assign": bad.client.post(f"/v1/assets/{w}/inspection-assignments", headers=bad.h(OWNER, wsp=w),
                                                 json={"action": "withdraw", "credential_uid": cred, "scope": "isolation (TEST)"}),
        }
        for action, r in attempts.items():
            assert err(r) == (500, "internal_error"), (action, r.status_code, r.text)
            assert "READ COMMITTED" not in r.text and "isolation" not in r.text      # the fault is not explained to a client
        denied = events(caplog, "request.denied")
        assert sorted(e["action"] for e in denied if e["reason"] == "database_isolation_level") == sorted(attempts), denied
        assert counts() == before and objects(bad) == stored
    finally:
        bad.close()
