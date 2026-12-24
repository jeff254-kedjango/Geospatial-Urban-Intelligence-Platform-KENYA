"""M17 closure (2026-12-24, §9.2 / §9.4) — the translation review ledger (i18n/review.py), with ISOLATED test reviewers
(test-only approvals, a temporary ledger directory — no real reviewer is named or implied).

    RV-1  every shipped catalogue starts as drafts; machine drafts stay drafts; a machine never approves
    RV-2  general message: submitted → review_pending; a language reviewer's approval → approved (with a version)
    RV-3  protected message: needs a language AND a subject / legal reviewer, different people
    RV-4  a change of the source or of the translation → superseded (the approval does not carry over)
    RV-5  a rejection is the latest decision → rejected; history is appended, never rewritten
    RV-6  test-only approvals count only in test mode, never in production; production renders the approved English
          fallback for anything not approved
    RV-7  coverage: every locale × interface × class is counted; the release gate refuses an unapproved protected
          message of a shipped locale
"""
from __future__ import annotations

import json

import pytest

from PE import i18n as I
from PE.i18n import check as C
from PE.i18n import review as R

LOC = "sw-TZ"
LANG = "TEST-ONLY language reviewer (sw-TZ)"
SUBJ = "TEST-ONLY subject reviewer (privacy)"


def _key(cls):
    return next(k for k, m in I.catalogues()[I.SOURCE_LOCALE]["messages"].items() if m.get("class") == cls)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "reviews"


def test_rv1_drafts_and_no_machine_approval(root):
    key = _key("general")
    assert R.state(LOC, key, root=root)["state"] == "draft"
    R.record(LOC, key, "drafted", by="engineering", origin="machine", root=root)
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "draft"
    for by, origin in (("machine", "human"), ("A Person", "machine")):
        with pytest.raises(ValueError, match="machine"):
            R.record(LOC, key, "approved", by=by, role="language", origin=origin, root=root)
    assert not (R.REVIEWS / f"{LOC}.json").exists()                 # the shipped ledger records no approval


def test_rv2_general_message_lifecycle(root):
    key = _key("general")
    R.record(LOC, key, "submitted", by="TEST-ONLY submitter", root=root)
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "review_pending"
    R.record(LOC, key, "approved", by=LANG, role="language", test_only=True, root=root)
    s = R.state(LOC, key, root=root, accept_test_only=True)
    assert s["state"] == "approved" and len(s["approval_version"]) == 16


def test_rv3_protected_needs_two_different_reviewers(root):
    key = _key("privacy")
    R.record(LOC, key, "approved", by=LANG, role="language", test_only=True, root=root)
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "review_pending"
    with pytest.raises(ValueError, match="different people"):
        R.record(LOC, key, "approved", by=LANG, role="subject", test_only=True, root=root)
    R.record(LOC, key, "approved", by=SUBJ, role="subject", test_only=True, root=root)
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "approved"


def test_rv4_a_change_supersedes_the_approval(root, monkeypatch):
    key = _key("general")
    R.record(LOC, key, "approved", by=LANG, role="language", test_only=True, root=root)
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "approved"
    monkeypatch.setattr(R, "text_version", lambda loc, k: "changed-text-000")
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "superseded"
    monkeypatch.undo()
    monkeypatch.setattr(R, "source_version", lambda k: "changed-source-0")
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "superseded"


def test_rv5_rejection_and_append_only_history(root):
    key = _key("general")
    R.record(LOC, key, "approved", by=LANG, role="language", test_only=True, root=root)
    R.record(LOC, key, "rejected", by="TEST-ONLY second reviewer", role="language", note="wrong register",
             test_only=True, root=root)
    assert R.state(LOC, key, root=root, accept_test_only=True)["state"] == "rejected"
    events = json.loads((root / f"{LOC}.json").read_text())["entries"][key]
    assert [e["event"] for e in events] == ["approved", "rejected"] and all(e["at"] and e["source_version"]
                                                                            for e in events)


def test_rv6_test_only_approvals_never_reach_production(root, monkeypatch):
    key = _key("general")
    R.record(LOC, key, "approved", by=LANG, role="language", test_only=True, root=root)
    assert R.state(LOC, key, root=root)["state"] == "draft"                  # not in an operational read
    assert not R.test_mode({"PE_I18N_TEST_MODE": "1", "APP_ENV": "production"})
    monkeypatch.setattr(R, "REVIEWS", root)
    assert not R.presentable(LOC, key, production=True)
    src = I.catalogues()[I.SOURCE_LOCALE]["messages"][key]["text"]
    monkeypatch.setattr(I, "shipped", lambda: ["en-KE", LOC])                # even if the locale were shipped
    assert I.t(key, LOC, production=True) == I._format(src, "en-KE", {})     # the approved English fallback
    assert R.presentable(LOC, key, production=False)                          # development shows the (labelled) draft


def test_rv7_coverage_and_release_gate(root, monkeypatch):
    cov = R.coverage(root=root)
    assert set(cov) == {loc for loc, c in I.catalogues().items() if loc != I.SOURCE_LOCALE and not c["meta"].get("pseudo")}
    total = sum(n for ifc in cov[LOC].values() for cls in ifc.values() for n in cls.values())
    assert total == len(I.catalogues()[I.SOURCE_LOCALE]["messages"])
    monkeypatch.setattr(I, "shipped", lambda: ["en-KE", LOC])
    gate = C.findings(release=True)
    assert any(f.startswith(f"RELEASE GATE: {LOC}") and "not approved" in f for f in gate)
    monkeypatch.setattr(I, "shipped", lambda: ["en-KE"])
    assert [f for f in C.findings(release=True) if f.startswith("RELEASE GATE")] == []
