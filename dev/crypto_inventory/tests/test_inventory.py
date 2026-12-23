"""AC-17D-1 / D-2 — the cryptographic inventory covers every call site, and every row is assessed.

    INV-1  the scan of the current tree finds NO cryptographic call site outside a reviewed row, and no row matches
           nothing (a stale row) — a new crypto call fails this test until it is inventoried
    INV-2  every row names algorithm, parameters, library, key location, lifecycle, category, quantum exposure,
           harvest-now-decrypt-later relevance and priority; the categories are kept apart (password hashing,
           symmetric, key establishment, digital signatures)
    INV-3  the scanner is not blind: planted calls of every kind are found and classified
"""
from __future__ import annotations

from pathlib import Path

from PE.dev.crypto_inventory import scan as S

REQUIRED = ("id", "category", "purpose", "algorithm", "parameters", "library", "key_location", "lifecycle",
            "quantum", "hndl", "priority")
CATEGORIES = {"password_hashing", "symmetric_mac", "symmetric_encryption", "key_establishment", "digital_signature",
              "hashing_integrity", "randomness", "non_security"}


def test_inv1_no_call_site_outside_the_inventory_and_no_stale_row():
    r = S.check()
    assert r["hits"] > 300
    assert r["uncovered"] == [], "\n".join(f"{h['kind']} {h['path']}:{h['line']} {h['text']}" for h in r["uncovered"])
    assert r["stale_rows"] == []


def test_inv2_every_row_is_assessed_and_the_four_categories_are_separate():
    rows = S.load_inventory()
    assert len({r["id"] for r in rows}) == len(rows)
    for r in rows:
        missing = [k for k in REQUIRED if not str(r.get(k, "")).strip()]
        assert not missing, (r["id"], missing)
        assert r["category"] in CATEGORIES, r["id"]
        assert r["quantum"] in ("vulnerable", "reduced", "none"), r["id"]
        assert r["priority"][:2] in ("P1", "P2", "P3", "P4"), r["id"]
    cats = {r["category"] for r in rows}
    assert {"password_hashing", "key_establishment", "digital_signature"} <= cats
    assert cats & {"symmetric_mac", "symmetric_encryption"}
    # what is quantum-vulnerable is exactly the public-key rows
    assert {r["category"] for r in rows if r["quantum"] == "vulnerable"} <= {"digital_signature", "key_establishment"}


def test_inv3_the_scanner_finds_and_classifies_planted_calls(tmp_path):
    root = tmp_path / "weespas" / "services"
    root.mkdir(parents=True)
    (root / "planted.py").write_text(
        "import jwt, hashlib, hmac, secrets\n"
        "a = jwt.encode({}, 'k', algorithm='HS256')\n"
        "b = hashlib.sha256(b'x')\n"
        "c = hmac.new(b'k', b'm', 'sha256')\n"
        "d = secrets.token_urlsafe(8)\n"
        "from cryptography.hazmat.primitives.asymmetric import mlkem\n"
        "from cryptography.fernet import Fernet\n"
        "pwd_context.verify('a', 'b')\n"
        "key = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n"
        "ctx = ssl.create_default_context()\n")
    kinds = [h.kind for h in S.scan(tmp_path)]
    assert kinds == ["jwt", "hash", "hmac", "random", "pq", "symmetric_encryption", "password", "asymmetric_key",
                     "tls"], kinds
