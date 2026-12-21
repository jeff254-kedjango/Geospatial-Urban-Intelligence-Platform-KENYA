"""AC-C13-5, privacy half (15 §11 items 8 and 10): "Commerce privacy requirements all PASS" — every PRIV-SHOP row of
docs/privacy/privacy-traceability.md is IMPLEMENTED, or formally waived by the Owner.

Read-only, standard library: it reads the privacy register and fails, naming each row, while any PRIV-SHOP requirement
is not implemented. It never edits the register: a row changes only with its evidence, or with the Owner's decision
where the row waits for one (its last column). Run by `pe-audit run M13 --criterion AC-C13-5` (profile `plain`).
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
REGISTER = REPO / "docs" / "privacy" / "privacy-traceability.md"
# PRIV-SHOP-01 … -07 (docs/privacy/privacy-traceability.md; 15 §14.1)
EXPECTED = [f"PRIV-SHOP-{n:02d}" for n in range(1, 8)]


def _rows() -> dict[str, list[str]]:
    rows = {}
    for line in REGISTER.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*(PRIV-SHOP-\d\d)\s*\|", line)
        if m:
            rows[m.group(1)] = [c.strip() for c in line.strip().strip("|").split("|")]
    return rows


def test_every_commerce_privacy_requirement_is_listed():
    assert sorted(_rows()) == EXPECTED


def test_every_commerce_privacy_requirement_passes():
    open_rows = []
    for rid, cells in sorted(_rows().items()):
        status, decision = cells[-2], cells[-1]
        if not status.upper().startswith("IMPLEMENTED"):
            open_rows.append(f"{rid}: {status} (open decision: {decision or '—'}) — {cells[1]}")
    assert not open_rows, "Commerce privacy requirements that do not PASS:\n  " + "\n  ".join(open_rows)
