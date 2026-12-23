"""M17-D1 — find every cryptographic call site in the tree and check it against the reviewed inventory.

    python -m PE.dev.crypto_inventory.scan            # report: hits per kind, every hit not covered by a row
    python -m PE.dev.crypto_inventory.scan --json     # the same, machine-readable

The inventory is `dev/crypto_inventory/inventory.toml` (one row per USE: algorithm, parameters, library, key location,
lifecycle, category, quantum exposure, priority) and its `match` entries (a path glob + a kind). AC-17D-1: the scan
finds NO cryptographic call absent from the inventory, and no row matches nothing (a stale row). Test:
`dev/crypto_inventory/tests/test_inventory.py`. Production code only (tests, fixtures and benches are excluded).
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INVENTORY = Path(__file__).with_name("inventory.toml")

# kind → regex. Ordered: the first kind that matches a line names the hit.
KINDS: tuple[tuple[str, re.Pattern], ...] = tuple((k, re.compile(p)) for k, p in (
    ("pq", r"\b(mlkem|mldsa|slhdsa|ML-KEM|ML-DSA|SLH-DSA|X25519MLKEM768)\b"),
    ("jwt", r"\bjwt\.(encode|decode|get_unverified_header|PyJWKClient)\b|\bjose\b"),
    ("password", r"\bbcrypt\b|\bpasslib\b|CryptContext|pwd_context\.(verify|hash)|\bscrypt\b|\bargon2\b|pbkdf2"),
    ("symmetric_encryption", r"\bFernet\b|\bAESGCM\b|\bChaCha20|\bAES\b|algorithms\.AES|\bencrypt\("),
    ("asymmetric_key", r"rsa\.generate_private_key|ec\.generate_private_key|Ed25519PrivateKey|load_pem_private_key|"
                       r"load_pem_public_key|serialization\.load_|\bgenpkey\b|rsa_keygen|PKCS1v15"),
    ("hmac", r"\bhmac\.(new|digest|compare_digest)\b"),
    ("tls", r"\bssl\.(create_default_context|SSLContext|PROTOCOL_)|\bsslmode\b|ssl_certificate|ssl_protocols|"
            r"ssl_ciphers|\bverify-full\b"),
    ("random", r"\bsecrets\.(token_\w+|choice|randbelow|randbits|SystemRandom)\b|\bos\.urandom\b|"
               r"crypto\.getRandomValues|crypto\.randomUUID|gen_random_bytes"),
    ("hash", r"\bhashlib\.\w+\(|\bsha(1|224|256|384|512)\(|\bdigest\(\s*['\"]?\w|\bmd5\(|createHash\(|"
             r"crypto\.subtle\.digest|\bencode\(sha256"),
))
SOURCE_SUFFIXES = {".py", ".sql", ".ts", ".tsx", ".js", ".cjs", ".sh", ".conf"}
EXCLUDE = ("*/tests/*", "*/test_*", "*.test.ts", "*.test.tsx", "*/e2e/*", "*/node_modules/*", ".ci-work/*",
           "dev/bench/*", "dev/crypto_inventory/*", "*/test-utils/*", "*/fixtures/*", "docs/*", "*/__pycache__/*",
           "dev/seed/tests/*", "*/conftest.py", "*_support.py")
ROOTS = ("weespas", "commerce", "twin", "InSAR-Final-main/backend", "mobility", "ops", "dev", "ci", "deploy",
         "weespas-frontend/src", "InSAR-Final-main/frontend/src")


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    kind: str
    text: str


def _excluded(rel: str) -> bool:
    return any(fnmatch.fnmatch(rel, g) for g in EXCLUDE)


def scan(repo: Path = REPO) -> list[Hit]:
    hits: list[Hit] = []
    for root in ROOTS:
        base = repo / root
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix not in SOURCE_SUFFIXES:
                continue
            rel = p.relative_to(repo).as_posix()
            if _excluded(rel):
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                s = line.strip()
                if not s or s.startswith(("#", "//", "--", "*", '"""')):
                    continue
                for kind, rx in KINDS:
                    if rx.search(line):
                        hits.append(Hit(rel, n, kind, s[:160]))
                        break
    return hits


def load_inventory(path: Path = INVENTORY) -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8")).get("use", [])


def covered(hit: Hit, rows: list[dict]) -> list[str]:
    out = []
    for row in rows:
        for m in row.get("match", []):
            if m["kind"] == hit.kind and fnmatch.fnmatch(hit.path, m["path"]):
                out.append(row["id"])
                break
    return out


def check(repo: Path = REPO) -> dict:
    rows = load_inventory()
    hits = scan(repo)
    uncovered = [h for h in hits if not covered(h, rows)]
    used = {rid for h in hits for rid in covered(h, rows)}
    stale = [r["id"] for r in rows if r.get("match") and r["id"] not in used]
    kinds: dict[str, int] = {}
    for h in hits:
        kinds[h.kind] = kinds.get(h.kind, 0) + 1
    return {"hits": len(hits), "by_kind": kinds, "rows": len(rows),
            "uncovered": [h.__dict__ for h in uncovered], "stale_rows": stale}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.dev.crypto_inventory.scan")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--hits", action="store_true", help="list every hit (review aid)")
    a = ap.parse_args(argv)
    if a.hits:
        for h in scan():
            print(f"{h.kind:22} {h.path}:{h.line}  {h.text}")
        return 0
    r = check()
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        print(f"{r['hits']} cryptographic call sites, {r['rows']} inventory rows; by kind: {r['by_kind']}")
        for h in r["uncovered"]:
            print(f"UNCOVERED {h['kind']:22} {h['path']}:{h['line']}  {h['text']}")
        for s in r["stale_rows"]:
            print(f"STALE ROW {s} (matches no call site)")
    return 0 if not r["uncovered"] and not r["stale_rows"] else 1


if __name__ == "__main__":
    sys.exit(main())
