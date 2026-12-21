"""TEST-ONLY: the M14 discovery journey's two steps on the THROWAWAY stack of run-auth-e2e.sh (m14-discovery.e2e.cjs).

    python m14_discovery_fixture.py link <pg-port> <twin-state.json> <shop_id>...
    python m14_discovery_fixture.py synthetic <pg-port> <kind> <entity_id>

``link`` runs the EXISTING shop → building reference workflow (services/building_identity.py) for the named shops of
the run, exactly as an operator does — nothing is written to ``shops.wsp_id`` directly and no identity is invented:
  1. Commerce exports its reference bundle (``export_bundle``) — reduced to the named shops of THIS run, the body
     hash recomputed the way the exporter computes it (a subset of a genuine export, so other runs' shops are not
     touched);
  2. the twin side of the run resolves it against its registry (``python -m PE.twin.e2e.m12_twin_side link`` — the
     registry holds ONE development identity for a genuine M4 candidate footprint) and writes the result;
  3. Commerce applies the result (``apply_result``) in one transaction.
It prints the apply summary's counts (never an identifier list beyond the run's own shop ids).

``synthetic`` records one entity as development-generated in ``synthetic_provenance``, as the development seeder does
(the owner credential: the provisioning superuser of the throwaway cluster sets ``ROLE commerce_owner``), after
marking the throwaway database disposable (the seeder's guard).

Refuses anything but a loopback database named ``*_e2e`` and ``COMMERCE_ENV=production``. No file in the repository,
no standing database, no external call.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

HOST = "127.0.0.1"
DATABASE = "commerce_e2e"
MARKER = "pe-demo-seed:disposable (M14 discovery e2e, throwaway cluster)"


def _guard() -> None:
    if os.environ.get("COMMERCE_ENV", "").strip().lower() == "production":
        raise SystemExit("refused: COMMERCE_ENV=production")
    if not DATABASE.endswith("_e2e"):
        raise SystemExit("refused: not a throwaway e2e database")


def _engine(port: int):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    return create_engine(f"postgresql+psycopg2://weespas_e2e@{HOST}:{port}/{DATABASE}", poolclass=NullPool)


def link(port: int, state: Path, shop_ids: list[str]) -> int:
    from sqlalchemy.orm import Session
    from PE.commerce.services import building_identity as bi

    eng = _engine(port)
    try:
        with Session(eng) as db:
            bundle, _stats = bi.export_bundle(db, actor="m14 discovery e2e (throwaway stack)")
            db.rollback()
        wanted = set(shop_ids)
        bundle["references"] = [r for r in bundle["references"] if r["external_id"] in wanted]
        if {r["external_id"] for r in bundle["references"]} != wanted:
            raise SystemExit(f"refused: not every named shop is exportable ({len(bundle['references'])} of {len(wanted)})")
        bundle.pop("bundle_sha256", None)
        bundle["bundle_sha256"] = bi.body_sha256(bundle, "bundle_sha256")
        with tempfile.TemporaryDirectory(prefix="m14-link-") as tmp:
            b, r = Path(tmp) / "bundle.json", Path(tmp) / "result.json"
            bi.write_private(b, bundle)
            twin_py = os.environ.get("E2E_TWIN_PYTHON") or sys.executable
            out = subprocess.run([twin_py, "-m", "PE.twin.e2e.m12_twin_side", "link", "--state", str(state), str(b),
                                  "--out", str(r)], capture_output=True, text=True, timeout=300)
            if out.returncode != 0:
                raise SystemExit(f"twin link failed: {out.stderr.strip()[-400:]}")
            result = json.loads(r.read_text())
        with Session(eng) as db:
            summary = bi.apply_result(db, result, actor="m14 discovery e2e (throwaway stack)")
            db.commit()
    finally:
        eng.dispose()
    print(json.dumps({"twin_counts": result.get("counts"), "commerce": {k: summary.get(k) for k in
                                                                         ("status", "counts", "skipped_stale")}}))
    return 0


def synthetic(port: int, kind: str, entity_id: str) -> int:
    from sqlalchemy import text
    eng = _engine(port)
    try:
        with eng.begin() as c:
            c.execute(text(f"COMMENT ON DATABASE {DATABASE} IS '{MARKER}'"))
        with eng.begin() as c:
            c.execute(text("SET LOCAL ROLE commerce_owner"))
            c.execute(text("INSERT INTO synthetic_provenance (id, entity_kind, entity_id, seed_namespace, seed_run_id) "
                           "VALUES (:i, :k, :e, 'm14-e2e', 'm14-e2e-run')"),
                      {"i": str(uuid.uuid4()), "k": kind, "e": entity_id})
    finally:
        eng.dispose()
    print(json.dumps({"recorded": kind}))
    return 0


def main(argv: list[str]) -> int:
    _guard()
    if len(argv) >= 5 and argv[1] == "link" and argv[2].isdigit():
        return link(int(argv[2]), Path(argv[3]), argv[4:])
    if len(argv) == 5 and argv[1] == "synthetic" and argv[2].isdigit() and argv[3] in ("shop", "business", "listing"):
        return synthetic(int(argv[2]), argv[3], argv[4])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
