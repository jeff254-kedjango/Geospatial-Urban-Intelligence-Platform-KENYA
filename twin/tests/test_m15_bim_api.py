"""M15 (H15-BIM) through the twin API, against a disposable PostgreSQL + PostGIS database with the real restricted
credentials: the per-stage record is persisted with every submission (accepted, rejected, quarantined) and read back
identically by its owner (AC-15H-1 / 4); the vocabulary never reports an upload as an import or a conversion as a correct
georeference (AC-15H-1); residuals against the REGISTERED footprint are measured and reported, not claimed (AC-15H-3);
limits quarantine with the stage named and leave nothing stored or running; archives and hostile filenames never reach
the disk (AC-15H-2).

Every IFC file / archive is a SYNTHETIC fixture (tests/m12_bim_fixtures.py; catalogue twin/bim/FIXTURES.md); building
identities are development identities. No genuine owner BIM file was processed: none exists.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from PE.twin import bim
from PE.twin.bim import stages, worker

from . import m12_bim_fixtures as F
from .api_support import keys, mint  # noqa: F401
from .m12_support import OWNER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m12_api import Owners, err
from .test_m12_bim_api import api, bim_root, building, details, products_on_disk, upload  # noqa: F401

ALL = list(stages.STAGES)


def names(ledger) -> list:
    return [s["stage"] for s in ledger]


def outcomes(ledger) -> dict:
    return {s["stage"]: s["outcome"] for s in ledger}


def stored_pipeline(api, product_uid: str) -> dict:
    return api.ops.rows("SELECT facts -> 'pipeline' FROM bim_product WHERE product_uid = CAST(:u AS uuid)", u=product_uid)[0][0]


def worker_processes() -> list[int]:
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if b"worker._child" in Path(f"/proc/{d}/cmdline").read_bytes():
                    out.append(int(d))
            except OSError:
                pass
    return out


def registered_ring(api, wsp: str) -> list:
    raw = api.ops.rows("""SELECT ST_AsGeoJSON(v.geom) FROM asset a JOIN asset_geometry_version v USING (asset_uid)
                           WHERE a.wsp_id = :w AND v.superseded_at IS NULL""", w=wsp)[0][0]
    g = json.loads(raw)
    coords = g["coordinates"][0] if g["type"] == "Polygon" else g["coordinates"][0][0]
    return [tuple(c[:2]) for c in coords]


# ---------------------------------------------------------------------------------------------------------------------
def test_an_accepted_upload_records_every_stage_and_its_owner_reads_the_same_record_back(api, building, bim_root):
    w = building["wsp_id"]
    content = F.ifc_at_lonlat(building["lon"], building["lat"])
    r = upload(api, w, content)
    assert r.status_code == 201, r.text
    out = r.json()
    # the vocabulary: uploaded, imported (accepted AND stored), converted — and a georeference that is measured, not claimed
    assert (out["uploaded"], out["imported"], out["converted"], out["withdrawn"]) == (True, True, True, False)
    geo = out["georeference"]
    assert geo["status"] == "residuals_measured" and geo["accuracy_claim"] == "none"
    assert geo["label"] == "measured against the registered footprint — not an accuracy claim"
    res = geo["residuals"]
    assert res["crs"] == "EPSG:32737" and res["centroid_offset_m"] >= 0 and res["hausdorff_m"] >= 0
    assert "not an accuracy claim" in res["label"] and geo["registered_footprint_check"]["within_tolerance"] is True
    text = json.dumps(geo).lower().replace("not verified", "").replace("unverified", "")
    assert "correct" not in text and "verified" not in text and "accurate" not in text
    # the stage ledger: all eight stages, chained hashes, the source hash, the product's manifest, the persistence digest
    ledger = out["stages"]
    assert names(ledger) == ALL and set(outcomes(ledger).values()) == {"passed"}
    sha = hashlib.sha256(content).hexdigest()
    assert ledger[0]["input_sha256"] == ledger[0]["output_sha256"] == sha == out["ifc_sha256"]
    for a, b in zip(ledger[:6], ledger[1:7]):
        assert b["input_sha256"] == a["output_sha256"], b["stage"]
    assert ledger[6]["output_sha256"] == hashlib.sha256((bim_root / out["product_uid"] / "bim-manifest.json").read_bytes()).hexdigest()
    assert ledger[7]["facts"]["function"] == "twin_bim_record" and ledger[7]["input_sha256"] == stages.ledger_sha256(ledger)
    assert out["ledger_intact"] is True and out["pipeline"]["id"] == stages.PIPELINE_ID
    assert out["pipeline"]["limits"]["total_time_limit_s"] == 90.0 and out["pipeline"]["worker"]["isolated_process"] is True
    # persisted with the product and returned to its owner (GET) — identical, record by record
    view = api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()
    cur = view["current"]
    assert cur["product_uid"] == out["product_uid"] and cur["stages"] == ledger and cur["ledger_intact"] is True
    assert (cur["uploaded"], cur["imported"], cur["converted"]) == (True, True, True) and cur["georeference"] == geo
    assert cur["ifc_sha256"] == sha and "pipeline" not in cur["facts"] and cur["pipeline"]["id"] == stages.PIPELINE_ID
    assert stored_pipeline(api, out["product_uid"])["stages"] == ledger                    # the database row itself
    # the product files: re-read and checked against their recorded checksums (as M12), and the ledger names them
    product_facts = ledger[6]["facts"]
    assert product_facts["files"] == cur["product_files"] and product_facts["verified"] is True
    for name, meta in cur["product_files"].items():
        got = api.get(f"/v1/assets/{w}/bim/tiles/{name}", headers=api.as_(OWNER))
        assert got.status_code == 200 and hashlib.sha256(got.content).hexdigest() == meta["sha256"], name
    assert bim.verify_product(bim_root / out["product_uid"])["ok"] is True
    # private text never enters the stage record
    blob = json.dumps(ledger)
    for marker in F.MARKERS:
        assert marker not in blob, marker


def test_a_tampered_stage_record_is_detected_when_read(api, building):
    w = building["wsp_id"]
    out = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"])).json()
    cur = api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()["current"]
    from PE.twin.api.condition import _ledger_intact
    assert _ledger_intact(cur["stages"]) is True
    forged = json.loads(json.dumps(cur["stages"]))
    forged[4]["outcome"] = "skipped"
    assert _ledger_intact(forged) is False and _ledger_intact(forged[:-1]) is False and _ledger_intact(None) is None
    assert out["ledger_intact"] is True


@pytest.mark.parametrize("code,stage,status", [
    ("bim.crs_unsupported", "georeferencing", "rejected"),
    ("bim.external_reference", "parsing", "rejected"),
    ("bim.no_exterior_shell", "geometry", "rejected"),
    ("bim.binary_content", "profiling", "quarantined"),
    ("bim.sha256_mismatch", "intake", "quarantined"),
])
def test_rejected_and_quarantined_uploads_keep_their_stage_record_and_name_the_failed_stage(api, building, bim_root, code, stage, status):
    w = building["wsp_id"]
    x = F.invalid_variants()[code]
    r = upload(api, w, x["content"], sha=x["kwargs"].get("declared_sha256", "auto"))
    assert r.status_code == 422 and r.json()["error"]["code"] == f"bim_{status}"
    d = details(r)
    ledger = d["stages"]
    assert names(ledger) == ALL
    k = ALL.index(stage)
    assert [s["outcome"] for s in ledger[:k]] == ["passed"] * k
    assert ledger[k]["outcome"] == ("quarantined" if status == "quarantined" else "failed")
    assert code in [x["code"] for x in ledger[k]["reasons"]] and ledger[k]["reasons"] == d["reasons"]
    assert [s["outcome"] for s in ledger[k + 1:7]] == ["not_run"] * (6 - k)
    assert ledger[7]["outcome"] == "passed"                                   # the refusal itself is recorded
    assert (d["uploaded"], d["imported"], d["converted"]) == (True, False, False)
    assert products_on_disk(bim_root) == []
    view = api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()
    (p,) = view["products"]
    assert p["stages"] == ledger and p["ledger_intact"] is True and (p["uploaded"], p["imported"]) == (True, False)
    assert p["georeference"]["accuracy_claim"] == "none"


def test_a_model_elsewhere_fails_georeferencing_with_its_residuals_measured(api, building, bim_root):
    w = building["wsp_id"]
    r = upload(api, w, F.ifc_at_lonlat(building["lon"] + 0.01, building["lat"]))        # about 1.1 km east
    assert r.status_code == 422
    d = details(r)
    geo_stage = outcomes(d["stages"])
    assert geo_stage["georeferencing"] == "failed" and geo_stage["product"] == "not_run"
    g = next(s for s in d["stages"] if s["stage"] == "georeferencing")
    assert g["reasons"][0]["code"] == "bim.identity_position_mismatch"
    check = g["facts"]["registered_footprint_check"]
    assert check["within_tolerance"] is False and 1000 < check["distance_m"] < 1200 and check["tolerance_m"] == 25.0
    assert 1000 < g["facts"]["residuals"]["centroid_offset_m"] < 1200
    assert d["georeference"]["status"] == "residuals_measured" and d["georeference"]["accuracy_claim"] == "none"
    assert products_on_disk(bim_root) == []


def test_residuals_against_the_registered_footprint_are_measured_on_fixtures_with_known_truth(api, building, record_testsuite_property):
    """Known truth: a model whose slab outline IS the registered footprint (residual 0, up to the convex hull of a
    non-convex footprint), and the same model moved 3 m east in the grid. Measured by the API, reported per stage."""
    w = building["wsp_id"]
    ring = registered_ring(api, w)
    same = upload(api, w, F.footprint_ifc(ring))
    assert same.status_code == 201, same.text
    r0 = same.json()["georeference"]["residuals"]
    convex = abs(r0["registered_area_m2"] - r0["model_outline_area_m2"]) < 0.01 * r0["registered_area_m2"]
    moved = upload(api, w, F.footprint_ifc(ring, shift=(3.0, 0.0)))
    assert moved.status_code == 201, moved.text
    r3 = moved.json()["georeference"]["residuals"]
    for label, r in (("same", r0), ("moved_3m_east", r3)):
        for k in ("centroid_offset_m", "hausdorff_m", "registered_area_m2", "model_outline_area_m2", "overlap_area_m2"):
            record_testsuite_property(f"m15_footprint_residual_{label}_{k}", str(r[k]))
    record_testsuite_property("m15_footprint_registered_vertices", str(len(ring)))
    record_testsuite_property("m15_footprint_registered_convex", str(convex))
    print(f"M15 residual footprint same: {r0}\nM15 residual footprint moved 3 m east: {r3}")
    if convex:
        assert r0["centroid_offset_m"] < 0.05 and r0["hausdorff_m"] < 0.05, r0
        assert abs(r3["centroid_offset_m"] - 3.0) < 0.05 and abs(r3["hausdorff_m"] - 3.0) < 0.1, r3
    else:
        assert r0["centroid_offset_m"] < r3["centroid_offset_m"] and r3["hausdorff_m"] > 0
    assert r3["label"] == "measured against the registered footprint — not an accuracy claim"


def test_a_stage_over_its_time_limit_is_quarantined_through_the_api_and_nothing_is_stored_or_left_running(ops, keys, tmp_path, monkeypatch):
    root = tmp_path / "bim-products"
    root.mkdir()
    a = Owners(ops, keys, env={"TWIN_BIM_ROOT": str(root), "TWIN_BIM_STAGE_TIMEOUTS": "geometry=2"})
    try:
        w = ops.admit(ops.candidate("FAR")).wsp_id
        lon, lat = ops.rows("""SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset x
                                 JOIN asset_geometry_version v USING (asset_uid) WHERE x.wsp_id = :w AND v.superseded_at IS NULL""", w=w)[0]
        monkeypatch.setattr(worker, "TEST_HOOK", {"stage": "geometry", "action": "sleep", "seconds": 60})
        r = upload(a, w, F.ifc_at_lonlat(float(lon), float(lat)))
        assert r.status_code == 422 and r.json()["error"]["code"] == "bim_quarantined"
        d = details(r)
        assert [x["code"] for x in d["reasons"]] == ["bim.time_limit"] and d["reasons"][0]["stage"] == "geometry"
        assert outcomes(d["stages"])["geometry"] == "quarantined" and outcomes(d["stages"])["product"] == "not_run"
        assert d["imported"] is False and d["uploaded"] is True
        assert products_on_disk(root) == [] and worker_processes() == []
        assert ops.scalar("SELECT count(*) FROM bim_product WHERE status = 'accepted'") == 0
        assert ops.scalar("SELECT count(*) FROM bim_product WHERE status = 'quarantined'") == 1
        monkeypatch.setattr(worker, "TEST_HOOK", {"stage": "product", "action": "conversion_failed"})
        r = upload(a, w, F.ifc_at_lonlat(float(lon), float(lat)))
        assert [x["code"] for x in details(r)["reasons"]] == ["bim.conversion_failed"] and products_on_disk(root) == []
    finally:
        a.close()


@pytest.mark.parametrize("name", sorted(F.archive_variants()))
def test_archives_are_quarantined_unopened_and_nothing_is_written_under_the_bim_root(api, building, bim_root, tmp_path, name):
    content, filename = F.archive_variants()[name]
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    r = upload(api, building["wsp_id"], content, filename=filename)
    assert r.status_code == 422 and details(r)["status"] == "quarantined"
    d = details(r)
    assert [x["code"] for x in d["reasons"]] == ["bim.unsupported_container"]
    assert outcomes(d["stages"])["profiling"] == "quarantined"
    prof = next(s for s in d["stages"] if s["stage"] == "profiling")
    assert prof["facts"]["opened"] is False
    assert products_on_disk(bim_root) == [] and sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before
    assert not os.path.exists("/tmp/pe-m15-traversal.ifc") and not os.path.exists("/etc/x.ifc")


def test_the_upload_filename_never_names_anything_on_disk(api, building, bim_root, tmp_path):
    w = building["wsp_id"]
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*") if not p.is_relative_to(bim_root))
    r = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"]), filename="../../../escape-pe-m15.ifc")
    assert r.status_code == 201, r.text
    out = r.json()
    assert products_on_disk(bim_root) == [out["product_uid"]]
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*") if not p.is_relative_to(bim_root)) == before
    assert not list(tmp_path.parent.glob("**/escape-pe-m15.ifc")) and "escape-pe-m15" not in json.dumps(out)
