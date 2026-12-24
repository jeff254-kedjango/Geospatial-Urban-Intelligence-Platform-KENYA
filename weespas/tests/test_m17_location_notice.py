"""M17 closure (2026-12-24, §10.1; OD-42; AC-17B-3 / AC-17B-4 preparation) — the location notice is a versioned,
counsel-ready record (docs/privacy/notices/location-notice.json) whose every statement maps to code, data, recipients,
retention and withdrawal. Engineering evidence only: counsel review is open (pending_legal_review), never claimed.

    LN-1  the record's version is the code's NOTICE_VERSION; its status is pending_legal_review with no counsel named
    LN-2  every statement names a catalogue message of the notice that exists, and code paths that exist
    LN-3  every statement maps to rows of the data-flow inventory that exist (m17-location-data-flow.md)
    LN-4  every privacy-class notice message the person reads before choosing is covered by a statement
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from PE import i18n as I
from PE.weespas.services import location_consent as LC

REPO = Path(__file__).resolve().parents[2]
DOC = json.loads((REPO / "docs/privacy/notices/location-notice.json").read_text(encoding="utf-8"))
FLOW = (REPO / "docs/insar-city-digital-twin/m17/m17-location-data-flow.md").read_text(encoding="utf-8")


def test_ln1_versioned_and_not_claimed_reviewed():
    assert DOC["version"] == LC.NOTICE_VERSION
    assert DOC["status"] == "pending_legal_review" and DOC["status"] in DOC["statuses"]
    assert DOC["review"]["counsel"] is None and DOC["review"]["decision"] is None
    assert DOC["history"][-1]["version"] == DOC["version"]


def test_ln2_statements_name_real_messages_and_code():
    src = I.catalogues()[I.SOURCE_LOCALE]["messages"]
    for s in DOC["statements"]:
        assert s["key"] in src, s["key"]
        for path in s["code"]:
            assert (REPO / path).exists(), (s["key"], path)
        for field in ("claim", "retention", "withdrawal"):
            assert s[field].strip(), (s["key"], field)


def test_ln3_statements_map_to_the_data_flow_inventory():
    rows = set(re.findall(r"^\| (L\d+) \|", FLOW, re.M))
    for s in DOC["statements"]:
        assert s["data_flow_rows"] and set(s["data_flow_rows"]) <= rows, s["key"]


def test_ln4_every_notice_statement_the_person_reads_is_mapped():
    src = I.catalogues()[I.SOURCE_LOCALE]["messages"]
    read_before_choosing = {k for k, m in src.items() if k.startswith("location.notice.") and m["class"] == "privacy"
                            and k != "location.notice.title"} | {"location.purpose.shop_insights.body", "location.revoked"}
    assert read_before_choosing <= {s["key"] for s in DOC["statements"]}
