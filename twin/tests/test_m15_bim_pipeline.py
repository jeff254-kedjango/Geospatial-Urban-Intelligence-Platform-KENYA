"""M15 (H15-BIM) — the BIM pipeline as separate, recorded stages (AC-15H-1), external references / links / archives
refused (AC-15H-2), units and CRS explicit, residuals of the georeferenced control points MEASURED and REPORTED on
fixtures with known truth (AC-15H-3). Pure: no database, no network (a guard fails the test if a socket connects).

Every IFC file / archive here is a SYNTHETIC TEST FIXTURE (tests/m12_bim_fixtures.py, catalogue: twin/bim/FIXTURES.md);
nothing is evidence about a real building.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import socket

import numpy as np
import pytest

from PE.twin import bim
from PE.twin.bim import georef, stages
from PE.twin.tiles3d import geodesy

from . import m12_bim_fixtures as F

VARIANTS = F.invalid_variants()
NAMES = list(stages.VALIDATION_STAGES)

# every M12 reason code (and the M15 external-reference code) and the stage that must report it
CODE_STAGE = {
    "bim.empty": "intake", "bim.too_large": "intake", "bim.sha256_mismatch": "intake",
    "bim.unsupported_container": "profiling", "bim.binary_content": "profiling",
    "bim.not_step": "format_detection", "bim.unsupported_schema": "format_detection",
    "bim.parse_error": "parsing", "bim.limits_exceeded": "parsing", "bim.dangling_reference": "parsing",
    "bim.external_reference": "parsing", "bim.no_project": "parsing", "bim.no_building": "parsing",
    "bim.multiple_buildings": "parsing", "bim.identity_invalid": "parsing", "bim.units_missing": "parsing",
    "bim.units_unsupported": "parsing",
    "bim.geometry_unsupported": "geometry", "bim.geometry_invalid": "geometry", "bim.no_geometry": "geometry",
    "bim.no_exterior_shell": "geometry",
    "bim.georeferencing_missing": "georeferencing", "bim.crs_unsupported": "georeferencing",
    "bim.georeferencing_invalid": "georeferencing",
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Nothing is ever fetched: any attempt to open a connection or resolve a name fails the test."""
    calls = []

    def refuse(*a, **k):
        calls.append(a)
        raise AssertionError(f"the BIM pipeline tried to use the network: {a!r}")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield calls
    assert calls == []


def codes(v) -> list:
    return [r["code"] for r in v.reasons]


def by_stage(v) -> dict:
    return {s["stage"]: s for s in v.stages}


# ---------------------------------------------------------------------------------------------------------------------
# AC-15H-1: separate stages, a recorded and traceable outcome per stage
# ---------------------------------------------------------------------------------------------------------------------
def test_an_accepted_file_passes_six_separate_recorded_stages_with_chained_hashes():
    data = F.synthetic_ifc4()
    v = bim.validate(data)
    assert v.status == "accepted"
    assert [s["stage"] for s in v.stages] == NAMES and [s["seq"] for s in v.stages] == list(range(1, 7))
    sha = hashlib.sha256(data).hexdigest()
    previous = sha
    for s in v.stages:
        assert s["outcome"] == "passed" and s["reasons"] == [], s
        assert s["started_at"].endswith("Z") and s["duration_ms"] >= 0 and s["label"] == stages.STAGE_LABELS[s["stage"]]
        assert s["input_sha256"] == previous and len(s["output_sha256"]) == 64, s["stage"]
        previous = s["output_sha256"]
        json.dumps(s)
    st = by_stage(v)
    assert st["intake"]["output_sha256"] == sha == v.sha256 and st["intake"]["facts"]["bytes"] == len(data)
    assert st["profiling"]["output_sha256"] == hashlib.sha256(data.decode().encode()).hexdigest()
    assert st["profiling"]["facts"]["container"] is None and st["profiling"]["facts"]["opened"] is False
    assert st["format_detection"]["facts"]["schema"] == "IFC4"
    assert st["parsing"]["facts"]["length_unit"] == {"name": "METRE", "prefix": None, "to_metres": 1.0}
    assert st["geometry"]["facts"]["exterior_elements"] == 11 and st["geometry"]["facts"]["vertices"] > 0
    g = st["georeferencing"]["facts"]
    assert g["georeferencing"]["crs"] == "EPSG:32737" and g["height_reference"] == "ifc_declared_unverified"
    assert "not verified" in g["declared"]
    # the stage records hold no private text (names, authoring system, header description)
    blob = json.dumps(v.stages)
    for marker in F.MARKERS + (F.SYNTHETIC_NOTE, "PE synthetic fixture generator"):
        assert marker not in blob, marker


def test_the_same_bytes_give_the_same_stage_hashes():
    a, b = bim.validate(F.synthetic_ifc2x3()), bim.validate(F.synthetic_ifc2x3())
    assert [s["output_sha256"] for s in a.stages] == [s["output_sha256"] for s in b.stages]
    c = bim.validate(F.synthetic_ifc2x3(lat=-1.2922))                        # moved 11 m: same geometry, other placement
    assert by_stage(c)["geometry"]["output_sha256"] == by_stage(a)["geometry"]["output_sha256"]
    assert by_stage(c)["georeferencing"]["output_sha256"] != by_stage(a)["georeferencing"]["output_sha256"]


@pytest.mark.parametrize("code", sorted(VARIANTS))
def test_every_reason_code_is_reported_by_its_own_stage_and_later_stages_did_not_run(code):
    assert set(CODE_STAGE) == set(VARIANTS)
    x = VARIANTS[code]
    v = bim.validate(x["content"], **x["kwargs"])
    st = by_stage(v)
    where = CODE_STAGE[code]
    k = NAMES.index(where)
    expect = "quarantined" if x["status"] == "quarantined" else "failed"
    assert st[where]["outcome"] == expect, (code, v.stages)
    assert st[where]["reasons"] == v.reasons and code in [r["code"] for r in st[where]["reasons"]]
    assert all(st[n]["outcome"] == "passed" for n in NAMES[:k]), (code, [st[n]["outcome"] for n in NAMES])
    for n in NAMES[k + 1:]:
        assert st[n]["outcome"] == "not_run" and st[n]["reasons"] == [] and st[n]["started_at"] is None, (code, n)
    assert st[where]["output_sha256"] is None                                  # a stage that did not pass has no output


def test_an_upload_is_never_an_import_and_a_conversion_is_never_a_correct_georeference():
    """The vocabulary of the stages: there is no 'imported' stage outcome in validation, and the georeference view
    never says correct / verified / accurate (OD-61 option (a): residuals reported, no accuracy claimed)."""
    v = bim.validate(F.synthetic_ifc4())
    view = stages.georeference_view(v.facts, v.stages)
    assert view["status"] == "declared_unverified" and view["accuracy_claim"] == "none" and view["residuals"] is None
    assert view["label"] == stages.GEOREF_LABEL
    blob = json.dumps(view).lower().replace("not verified", "").replace("unverified", "")
    for word in ("correct", "verified", "accurate"):
        assert word not in blob, word
    missing = bim.validate(VARIANTS["bim.georeferencing_missing"]["content"])
    assert stages.georeference_view(missing.facts, missing.stages)["status"] == "not_georeferenced"
    measured = stages.georeference_view({}, [{"stage": "georeferencing", "facts": {"residuals": {"hausdorff_m": 1.0}}}])
    assert measured["status"] == "residuals_measured" and measured["label"] == stages.RESIDUAL_LABEL
    assert "not an accuracy claim" in stages.RESIDUAL_LABEL


# ---------------------------------------------------------------------------------------------------------------------
# AC-15H-2: external references, links and archives are refused; nothing is fetched or unpacked
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("entity", sorted(F.EXTERNAL_ENTITIES))
def test_every_external_reference_is_refused_by_name_and_never_fetched(entity, no_network):
    v = bim.validate(F.external_reference_ifc(entity))
    assert v.status == "rejected" and codes(v) == ["bim.external_reference"], v.reasons
    r = v.reasons[0]
    assert r["entity"].endswith(" " + entity) and entity in r["message"] and "never followed or fetched" in r["message"]
    assert F.EXTERNAL_URL not in json.dumps(v.reasons) and "example.invalid" not in json.dumps(v.stages)
    st = by_stage(v)
    assert st["parsing"]["outcome"] == "failed" and st["parsing"]["facts"]["external_references"] == 1
    assert st["geometry"]["outcome"] == "not_run" and v.model is None
    assert no_network == []


def test_a_header_that_names_external_files_is_refused():
    v = bim.validate(F.schema_population_ifc())
    assert v.status == "rejected" and codes(v) == ["bim.external_reference"]
    assert v.reasons[0]["entity"] == "HEADER SCHEMA_POPULATION" and "external" in v.reasons[0]["message"]


@pytest.mark.parametrize("entity", sorted(F.INTERNAL_LOOKALIKES))
def test_lookalikes_without_a_location_or_url_are_not_external(entity):
    v = bim.validate(F.external_reference_ifc(body=F.INTERNAL_LOOKALIKES[entity]))
    assert v.status == "accepted", v.reasons


def test_a_step_reference_section_is_not_read():
    """ISO 10303-21 ed. 3 REFERENCE / ANCHOR sections (URIs to other files) are outside the grammar: quarantined."""
    data = F.synthetic_ifc4().replace(b"ENDSEC;\nDATA;", b"ENDSEC;\nREFERENCE;\n#1=<https://example.invalid/x.ifc#2>;\n"
                                                         b"ENDSEC;\nDATA;", 1)
    v = bim.validate(data)
    assert v.status == "quarantined" and codes(v) == ["bim.parse_error"] and by_stage(v)["parsing"]["outcome"] == "quarantined"


@pytest.mark.parametrize("name", sorted(F.archive_variants()))
def test_archives_are_quarantined_unopened_and_nothing_is_written(name, tmp_path, monkeypatch, no_network):
    """Path-traversal members, symlink members, ifcZIP and gzip: quarantined at profiling WITHOUT being opened —
    no member is read, extracted, followed or written, here or anywhere."""
    content, filename = F.archive_variants()[name]
    monkeypatch.chdir(tmp_path)
    before = sorted(p for p in tmp_path.rglob("*"))
    import gzip
    import zipfile
    opened = []

    def never(*a, **k):
        opened.append(a)
        raise AssertionError("an archive was opened")
    monkeypatch.setattr(zipfile.ZipFile, "__init__", never)
    monkeypatch.setattr(gzip, "decompress", never)
    monkeypatch.setattr(gzip.GzipFile, "__init__", never)
    for kw in ({"filename": filename}, {}):
        v = bim.validate(content, **kw)
        assert (v.status, codes(v)) == ("quarantined", ["bim.unsupported_container"]), (name, v.reasons)
        st = by_stage(v)
        assert st["intake"]["outcome"] == "passed" and st["profiling"]["outcome"] == "quarantined"
        assert st["profiling"]["facts"]["opened"] is False and st["profiling"]["facts"]["container"] in ("zip", "gzip")
        assert all(st[n]["outcome"] == "not_run" for n in NAMES[2:]) and v.facts == {}
    assert opened == [] and sorted(p for p in tmp_path.rglob("*")) == before
    assert not os.path.exists("/tmp/pe-m15-traversal.ifc") and not os.path.exists("/etc/x.ifc")


def test_the_archive_fixtures_really_are_hostile():
    """The negative fixtures are what they claim (read here, by the test, never by the pipeline)."""
    import io
    import zipfile
    import gzip
    a = F.archive_variants()
    with zipfile.ZipFile(io.BytesIO(a["zip_path_traversal"][0])) as z:
        assert [i.filename for i in z.infolist()] == ["../../etc/x.ifc", "../../../tmp/pe-m15-traversal.ifc"]
    with zipfile.ZipFile(io.BytesIO(a["zip_symlink_member"][0])) as z:
        link = z.infolist()[0]
        assert (link.external_attr >> 16) & 0o170000 == 0o120000 and z.read(link) == b"/etc/passwd"
    assert gzip.decompress(a["gzip"][0]).startswith(b"ISO-10303-21;") and a["ifczip"][1].endswith(".ifczip")


# ---------------------------------------------------------------------------------------------------------------------
# AC-15H-3: units and CRS explicit; an unresolved spatial reference fails explicitly, in its stage
# ---------------------------------------------------------------------------------------------------------------------
def _mut(data: bytes, old: bytes, new: bytes) -> bytes:
    assert old in data, old
    return data.replace(old, new, 1)


@pytest.mark.parametrize("case,code,stage,needle", [
    ("no unit assignment", "bim.units_missing", "parsing", "no unit assignment"),
    ("no length unit", "bim.units_missing", "parsing", "no length unit"),
    ("feet", "bim.units_unsupported", "parsing", "FOOT"),
    ("kilometres", "bim.units_unsupported", "parsing", "KILO"),
    ("no georeferencing", "bim.georeferencing_missing", "georeferencing", "nowhere on Earth"),
    ("Arc 1960 / UTM 37S", "bim.crs_unsupported", "georeferencing", "EPSG:21037"),
    ("a CRS named by text only", "bim.crs_unsupported", "georeferencing", "WGS 84 / UTM zone 37S"),
    ("map unit in millimetres", "bim.georeferencing_invalid", "georeferencing", "MapUnit"),
    ("map conversion scale used as a unit conversion", "bim.georeferencing_invalid", "georeferencing", "Scale"),
    ("map conversion of a millimetre model", "bim.georeferencing_invalid", "georeferencing", "METRE"),
    ("only one axis of the map conversion", "bim.georeferencing_invalid", "georeferencing", "XAxisAbscissa"),
    ("not UTM coordinates", "bim.georeferencing_invalid", "georeferencing", "not UTM coordinates"),
    ("outside Kenya", "bim.georeferencing_invalid", "georeferencing", "outside Kenya"),
])
def test_an_unresolved_spatial_reference_fails_explicitly_in_its_stage(case, code, stage, needle):
    ifc4 = F.synthetic_ifc4()
    project = next(l for l in ifc4.split(b"\n") if b"=IFCPROJECT(" in l)
    data = {
        "no unit assignment": lambda: _mut(ifc4, project, project[: project.rindex(b",")] + b",$);"),
        "no length unit": lambda: _mut(ifc4, b"IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)", b"IFCSIUNIT(*,.TIMEUNIT.,$,.SECOND.)"),
        "feet": lambda: F.synthetic_ifc4(length_unit="FOOT"),
        "kilometres": lambda: _mut(ifc4, b"IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)", b"IFCSIUNIT(*,.LENGTHUNIT.,.KILO.,.METRE.)"),
        "no georeferencing": lambda: F.synthetic_ifc4(georef_method=None),
        "Arc 1960 / UTM 37S": lambda: F.synthetic_ifc4(crs_name="EPSG:21037"),
        "a CRS named by text only": lambda: F.synthetic_ifc4(crs_name="WGS 84 / UTM zone 37S"),
        "map unit in millimetres": lambda: _feet_map_unit(ifc4),
        "map conversion scale used as a unit conversion": lambda: F.synthetic_ifc4(scale=0.001),
        "map conversion of a millimetre model": lambda: F.build("IFC4", unit_prefix="MILLI"),
        "only one axis of the map conversion": lambda: _one_axis(ifc4),
        "not UTM coordinates": lambda: F.synthetic_ifc4(easting=36.8, northing=-1.29),
        "outside Kenya": lambda: F.synthetic_ifc4(easting=500000.0, northing=9000000.0),
    }[case]()
    v = bim.validate(data)
    st = by_stage(v)
    assert v.status == "rejected" and codes(v) == [code], (case, v.reasons)
    assert st[stage]["outcome"] == "failed" and needle in st[stage]["reasons"][0]["message"], (case, st[stage])
    assert all(st[n]["outcome"] == "not_run" for n in NAMES[NAMES.index(stage) + 1:])
    assert v.model is None and "anchor" not in v.facts


def _feet_map_unit(ifc4: bytes) -> bytes:
    line = next(l for l in ifc4.split(b"\n") if b"=IFCPROJECTEDCRS(" in l)
    unit = b"#999001=IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.);"
    return _mut(ifc4, line, unit + b"\n" + line.replace(b",'37S',$)", b",'37S',#999001)"))


def _one_axis(ifc4: bytes) -> bytes:
    line = next(l for l in ifc4.split(b"\n") if b"=IFCMAPCONVERSION(" in l)
    parts = line.split(b",")
    parts[5] = b"$"
    return _mut(ifc4, line, b",".join(parts))


def test_the_units_and_crs_used_are_stated_in_the_stage_record():
    v = bim.validate(F.synthetic_ifc2x3(unit_prefix="MILLI"))
    st = by_stage(v)
    assert st["parsing"]["facts"]["length_unit"] == {"name": "METRE", "prefix": "MILLI", "to_metres": 0.001}
    g = st["georeferencing"]["facts"]
    assert g["length_unit"]["to_metres"] == 0.001 and g["georeferencing"]["method"] == "site_reference"
    m = by_stage(bim.validate(F.ifc_at_lonlat(35.2, -0.5)))["georeferencing"]["facts"]["georeferencing"]
    assert m["method"] == "map_conversion" and m["crs"] == "EPSG:32736"


# ---------------------------------------------------------------------------------------------------------------------
# AC-15H-3: residuals of georeferenced control points MEASURED against known truth and REPORTED (junit properties)
# ---------------------------------------------------------------------------------------------------------------------
CONTROL = [(0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0)]       # the base slab corners of the fixture (model metres)
CONTROL_POINTS = [(36.8219, -1.2921), (39.6682, -4.0435), (34.7680, -0.0917), (35.9, 0.5), (36.0, 3.1)]


def _stored_lonlat(model):
    p = model.positions.astype(np.float64)
    enu = np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1)
    lon, lat, _h = geodesy.ecef_to_geodetic(georef.frame_to_ecef(enu, model.frame))
    return np.asarray(lon), np.asarray(lat)


@pytest.mark.parametrize("lon,lat", CONTROL_POINTS)
def test_map_conversion_control_point_residuals_are_measured_against_known_truth(lon, lat, record_testsuite_property):
    """Known truth: the fixture's model origin is the grid point (e0, n0) of (lon, lat) and its slab corners the grid
    points (e0 + x, n0 + y) (map conversion unrotated, scale 1). Measured: each corner as the tiles will hold it
    (float32 ENU at the anchor -> geodetic -> UTM grid), its distance to the truth."""
    v = bim.validate(F.ifc_at_lonlat(lon, lat))
    assert v.status == "accepted"
    crs = v.facts["georeferencing"]["crs"]
    e0, n0 = (float(x) for x in georef.utm_south_forward(lon, lat, crs))
    plon, plat = _stored_lonlat(v.model)
    E, N = georef.utm_south_forward(plon, plat, crs)
    residuals = []
    for x, y in CONTROL:
        d = np.hypot(np.asarray(E) - (e0 + x), np.asarray(N) - (n0 + y))
        residuals.append(float(d.min()))
    anchor = v.facts["anchor"]
    ea, na = georef.utm_south_forward(anchor["lon"], anchor["lat"], crs)
    anchor_residual = float(math.hypot(float(ea) - e0, float(na) - n0))
    record_testsuite_property(f"m15_control_residual_max_m ifc_at_lonlat({lon}, {lat}) {crs}", f"{max(residuals):.9f}")
    record_testsuite_property(f"m15_anchor_residual_m ifc_at_lonlat({lon}, {lat}) {crs}", f"{anchor_residual:.9f}")
    print(f"M15 residual ifc_at_lonlat({lon}, {lat}) {crs}: control max {max(residuals):.6f} m, anchor {anchor_residual:.9f} m")
    assert max(residuals) < 0.005 and anchor_residual < 1e-6, (residuals, anchor_residual)


def test_site_reference_control_point_residuals_are_measured_against_known_truth(record_testsuite_property):
    """Known truth: IfcSite reference point = the anchor; the model's +Y is true north; corners at (x, y) metres east /
    north of it. Measured: each corner as stored, in the anchor's east-north frame."""
    v = bim.validate(F.synthetic_ifc2x3(unit_prefix="MILLI"))
    p = v.model.positions.astype(np.float64)
    east, north = p[:, 0], -p[:, 2]
    residuals = [float(np.hypot(east - x, north - y).min()) for x, y in CONTROL]
    record_testsuite_property("m15_control_residual_max_m synthetic_ifc2x3 site reference", f"{max(residuals):.9f}")
    print(f"M15 residual synthetic_ifc2x3 site reference: control max {max(residuals):.6f} m")
    assert max(residuals) < 0.001, residuals
