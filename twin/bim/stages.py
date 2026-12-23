"""M15 (H15-BIM, AC-15H-1 … 4): the BIM pipeline as SEPARATE STAGES, each with a recorded, traceable outcome.

    intake → profiling → format_detection → parsing → geometry → georeferencing → product → persistence

Each stage yields one record

    {"stage", "seq", "outcome": passed | failed | quarantined | skipped | not_run, "reasons": [...], "facts": {...},
     "started_at", "duration_ms", "input_sha256", "output_sha256"}

and a stage after a failed / quarantined stage is recorded as `not_run` (it never ran). `failed` is the stage form of the
file outcome "rejected" (well-formed content outside the profile); `quarantined` keeps its M12 meaning (the bytes cannot
be trusted as what they claim, or a resource limit was reached). The reason codes are those of M12 (twin/bim
REASON_CODES) plus the pipeline codes below; nothing is renamed.

The first six stages are pure (bytes in, facts / model out) and run here — in `PE.twin.bim.validate` in-process, and in
the worker subprocess of `PE.twin.bim.worker` under per-stage time limits and a memory cap. The registered-footprint
check and residual measurement of the georeferencing stage need the twin database and are added by the API
(twin/api/condition.py); `product` runs in the worker; `persistence` is the API's call of twin_bim_record.

Hashes: input_sha256 of a stage is the output_sha256 of the stage before it. intake: the received bytes; profiling:
the decoded text (UTF-8, without a byte-order mark and leading blank space); format_detection: the same text (the
header is only read); parsing: the normalised entity table ("#id=TYPE" lines, ascending id); geometry: the model
geometry in metres (float64 vertices + int64 triangles); georeferencing: the placed float32 tile positions + triangles +
anchor; product: the product manifest (bim-manifest.json); persistence: the canonical JSON of the stage records it
stored.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone

from . import ifc, step

PIPELINE_ID = "pe-bim-pipeline/1"
STAGES = ("intake", "profiling", "format_detection", "parsing", "geometry", "georeferencing", "product", "persistence")
WORKER_STAGES = STAGES[:7]
VALIDATION_STAGES = STAGES[:6]
OUTCOMES = ("passed", "failed", "quarantined", "skipped", "not_run")
STAGE_LABELS = {
    "intake": "Upload received (size, SHA-256)",
    "profiling": "File classified (container, encoding)",
    "format_detection": "Format detected (STEP header, IFC schema)",
    "parsing": "Parsed and normalised (entities, references, units)",
    "geometry": "Geometry validated",
    "georeferencing": "Georeferenced (CRS, placement, registered footprint)",
    "product": "3D Tiles product built and verified",
    "persistence": "Recorded with provenance",
}
# pipeline reason codes (M15): a resource limit is a quarantine (the file is kept isolated, not processed further)
LIMIT_CODES = ("bim.time_limit", "bim.memory_limit", "bim.output_too_large")
EXTERNAL_REFERENCE_CODE = "bim.external_reference"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EXPORT = "export the model from the authoring tool as an IFC2x3 or IFC4 STEP file (.ifc) and upload that file"
SCHEMAS = ("IFC2X3", "IFC4")

# the IfcExternalReference family (IFC2X3 TC1 and IFC4 ADD2) — never followed, refused by name
EXTERNAL_ALWAYS = ("IFCEXTERNALREFERENCE", "IFCDOCUMENTREFERENCE", "IFCLIBRARYREFERENCE",
                   "IFCEXTERNALLYDEFINEDHATCHSTYLE", "IFCEXTERNALLYDEFINEDSURFACESTYLE",
                   "IFCEXTERNALLYDEFINEDTEXTFONT")
EXTERNAL_IF_LOCATION = {"IFCCLASSIFICATIONREFERENCE": 0}        # entity -> index of Location (IfcURIReference)
EXTERNAL_URL_ENTITIES = ("IFCIMAGETEXTURE",)                     # an image by URL (IFC2X3 UrlReference / IFC4 URLReference)
EXTERNAL_HEADER_ENTITIES = ("SCHEMA_POPULATION",)                # ISO 10303-21 ed. 3: lists external data files
MAX_LISTED_EXTERNAL = 50


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_sha256(obj) -> str:
    return sha256_hex(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii"))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def record(name: str, outcome: str, *, reasons=None, facts=None, started_at=None, duration_ms=None,
           input_sha256=None, output_sha256=None) -> dict:
    if name not in STAGES or outcome not in OUTCOMES:
        raise ValueError(f"unknown stage / outcome {name!r} / {outcome!r}")
    return {"stage": name, "seq": STAGES.index(name) + 1, "label": STAGE_LABELS[name], "outcome": outcome,
            "reasons": list(reasons or []), "facts": dict(facts or {}), "started_at": started_at,
            "duration_ms": duration_ms, "input_sha256": input_sha256, "output_sha256": output_sha256}


def not_run(name: str) -> dict:
    return record(name, "not_run")


def outcome_of(status: str) -> str:
    """File status of a reason set -> stage outcome."""
    return {"accepted": "passed", "rejected": "failed", "quarantined": "quarantined"}[status]


class StageResult:
    __slots__ = ("outcome", "reasons", "facts", "output_sha256")

    def __init__(self, outcome: str, reasons=None, facts=None, output_sha256=None):
        self.outcome, self.reasons, self.facts, self.output_sha256 = outcome, list(reasons or []), dict(facts or {}), \
            output_sha256


def _q(code: str, message: str, facts=None) -> StageResult:
    return StageResult("quarantined", [{"code": code, "message": message}], facts)


def _header_text(v, n: int = 200):
    if isinstance(v, list):
        v = " ".join(x for x in v if isinstance(x, str))
    if not isinstance(v, str):
        return None
    s = "".join(ch if ch.isprintable() else " " for ch in v).strip()
    return s[:n] if s else None


class Run:
    """The state one file carries through the pure stages. `facts` keeps the M12 `Validation.facts` (header facts and
    the model analysis — including private header / name facts the API never records); stage records carry only
    non-private facts."""

    def __init__(self, content: bytes, *, declared_sha256=None, filename=None, max_bytes: int):
        self.content = content
        self.declared_sha256 = declared_sha256
        # the upload's name is used ONLY to classify the file; it never names anything on disk
        self.name = (filename or "").strip().lower()
        self.max_bytes = max_bytes
        self.size = len(content)
        self.sha256 = None
        self.text = None
        self.header = None
        self.schema = None
        self.header_facts: dict = {}
        self.parsed = None
        self.analysis = None
        self.facts: dict = {}
        self.status = None
        self.reasons: list = []
        self.model = None


# ---- the pure stages ---------------------------------------------------------------------------------------------
def intake(run: Run) -> StageResult:
    run.sha256 = sha256_hex(run.content)
    return intake_verdict(run.size, run.sha256, run.declared_sha256, run.max_bytes)


def intake_verdict(size: int, sha256: str, declared_sha256, max_bytes: int) -> StageResult:
    """The intake decision from the size and the digest alone (the worker's parent uses it for a file over the size
    limit, which is never sent to a worker)."""
    facts = {"bytes": size, "sha256": sha256, "max_bytes": max_bytes,
             "declared_sha256": "absent" if declared_sha256 is None else "checked"}
    if size == 0:
        return _q("bim.empty", f"the upload is empty (0 bytes); {_EXPORT}", facts)
    if size > max_bytes:
        return _q("bim.too_large", f"the file is {size} bytes; the limit is {max_bytes} bytes — export a single "
                                   f"building at a lower level of detail, without embedded documents or textures",
                  facts)
    if declared_sha256 is not None:
        d = declared_sha256
        declared = d.strip().lower() if isinstance(d, str) else ""
        if not _SHA256.match(declared) or declared != sha256:
            facts["declared_sha256"] = "mismatch"
            return _q("bim.sha256_mismatch", "the SHA-256 of the received bytes is not the one declared for the upload; "
                                             "the file changed in transit — upload it again", facts)
        facts["declared_sha256"] = "matched"
    return StageResult("passed", facts=facts, output_sha256=sha256)


def profiling(run: Run) -> StageResult:
    """Classify the bytes WITHOUT opening them: a container (zip / ifcZIP / gzip / ifcXML) is never unpacked — so no
    archive member, path, link or external reference inside it is ever read or written."""
    content, name = run.content, run.name
    head = content[:1024].lstrip(b"\xef\xbb\xbf \t\r\n")
    container = None
    if content[:4] in (b"PK\x03\x04", b"PK\x05\x06") or name.endswith((".ifczip", ".zip")):
        container = "zip"
    elif content[:2] == b"\x1f\x8b" or name.endswith(".gz"):
        container = "gzip"
    facts = {"container": container, "opened": False}
    if container is not None:
        return _q("bim.unsupported_container", f"the file is a compressed container (ifcZIP / zip / gzip), which is not "
                                               f"opened here; {_EXPORT}", facts)
    if head[:5].lower() == b"<?xml" or head[:4].lower() in (b"<ifc", b"<iso") or name.endswith((".ifcxml", ".xml")):
        facts["container"] = "xml"
        return _q("bim.unsupported_container", f"the file is ifcXML, which is not supported; {_EXPORT}", facts)
    if b"\x00" in content:
        return _q("bim.binary_content", f"the file contains NUL bytes: it is not an IFC STEP text file; {_EXPORT}",
                  {**facts, "encoding": "binary"})
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return _q("bim.binary_content", f"the file is not ASCII / UTF-8 text; {_EXPORT} (non-ASCII characters must be "
                                        f"written with STEP \\X2\\ escapes)", {**facts, "encoding": "not_utf8"})
    if any(ord(ch) < 32 and ch not in "\t\n\r\f" for ch in set(text)) or "\x7f" in text:
        return _q("bim.binary_content", f"the file contains control characters: it is not an IFC STEP text file; "
                                        f"{_EXPORT}", {**facts, "encoding": "control_characters"})
    bom = text.startswith("\ufeff")
    run.text = text.lstrip("\ufeff \t\r\n\f")
    facts.update(encoding="utf-8", byte_order_mark=bom, characters=len(run.text))
    return StageResult("passed", facts=facts, output_sha256=sha256_hex(run.text.encode("utf-8")))


def format_detection(run: Run) -> StageResult:
    text, name = run.text, run.name
    if not text.startswith(step.MAGIC) or (name and not name.endswith(".ifc")):
        return _q("bim.not_step", f"the file is not an ISO 10303-21 STEP file named *.ifc (it must start with "
                                  f"'ISO-10303-21;'); {_EXPORT}")
    try:
        header = step.parse_header(text)
    except step.StepError as exc:
        fix = ("export a simpler model (one building, lower level of detail)" if exc.code == "bim.limits_exceeded"
               else "the file is damaged or truncated — export it again and upload the new file")
        return _q(exc.code, f"{exc.message}; {fix}", {"format": "ISO 10303-21"})
    for required in ("FILE_DESCRIPTION", "FILE_NAME", "FILE_SCHEMA"):
        if required not in header:
            return _q("bim.parse_error", f"the HEADER section has no {required}; the file is damaged or truncated — "
                                         f"export it again and upload the new file", {"format": "ISO 10303-21"})
    run.header = header
    fd, fn, fs = header["FILE_DESCRIPTION"], header["FILE_NAME"], header["FILE_SCHEMA"]
    run.header_facts = {"file_description": _header_text(fd[0] if fd else None),
                        # FILE_NAME(name, time_stamp, author, organization, preprocessor_version, originating_system,
                        # authorization): only the originating system is kept; author / organisation never are
                        "originating_system": _header_text(fn[5] if len(fn) > 5 else None, 80)}
    schemas = fs[0] if fs and isinstance(fs[0], list) else []
    declared = schemas[0].strip().upper() if len(schemas) == 1 and isinstance(schemas[0], str) else None
    facts = {"format": "ISO 10303-21", "header_entities": sorted(header)[:16], "schema": declared}
    out = sha256_hex(text.encode("utf-8"))
    if declared not in SCHEMAS:
        shown = ", ".join(_header_text(s, 30) or "?" for s in schemas) or "none"
        facts["schema"] = None
        run.facts.update(run.header_facts)
        return StageResult("failed", [{
            "code": "bim.unsupported_schema",
            "message": f"FILE_SCHEMA is {shown}; this profile supports IFC2X3 and IFC4 only (not IFC4X1 / IFC4X3 or "
                       f"other STEP schemas) — export as IFC2x3 or IFC4"}], facts)
    run.schema = declared
    return StageResult("passed", facts=facts, output_sha256=out)


def _location(v) -> str | None:
    if isinstance(v, step.Typed):
        v = v.value
    return v if isinstance(v, str) and v.strip() else None


def external_references(parsed, header: dict) -> list:
    """Every reference to something outside the file — refused by name (bim.external_reference), never fetched."""
    reasons = []
    for hname in EXTERNAL_HEADER_ENTITIES:
        if hname in (header or {}):
            reasons.append({"code": EXTERNAL_REFERENCE_CODE,
                            "message": f"the STEP header has {hname}, which names external data files; external files "
                                       f"are never read — export one self-contained IFC file without references to "
                                       f"other files", "entity": f"HEADER {hname}"})
    for i in sorted(parsed.entities):
        ent = parsed.entities[i]
        t = ent.type
        what = None
        if t in EXTERNAL_ALWAYS:
            what = "refers to a document, library or style outside the file"
        elif t in EXTERNAL_IF_LOCATION and _location(ent.args[EXTERNAL_IF_LOCATION[t]]
                                                     if len(ent.args) > EXTERNAL_IF_LOCATION[t] else None):
            what = "points to a classification source outside the file (Location)"
        elif t in EXTERNAL_URL_ENTITIES and ent.args and _location(ent.args[-1]):
            what = "loads an image from a URL"
        elif t == "IFCDOCUMENTINFORMATION" and len(ent.args) > 3 and _location(ent.args[3]) and \
                isinstance(ent.args[3], (str, step.Typed)):
            what = "points to a document location outside the file"
        if what:
            reasons.append({"code": EXTERNAL_REFERENCE_CODE, "entity": ifc.label(ent),
                            "message": f"the {t} entity {what}; external references are never followed or fetched — "
                                       f"remove document / library / classification links, URL textures and externally "
                                       f"defined styles from the export and upload again"})
            if len(reasons) >= MAX_LISTED_EXTERNAL:
                break
    return reasons


def parsing(run: Run) -> StageResult:
    try:
        parsed = step.parse(run.text)
    except step.StepError as exc:
        fix = ("export a simpler model (one building, lower level of detail)" if exc.code == "bim.limits_exceeded"
               else "the file is damaged or truncated — export it again and upload the new file")
        return _q(exc.code, f"{exc.message}; {fix}")
    run.text = None                                               # the parsed table replaces the text
    run.parsed = parsed
    run.facts.update(run.header_facts)
    run.facts["schema"] = run.schema
    lines = "\n".join(f"#{i}={parsed.entities[i].type}" for i in sorted(parsed.entities))
    facts = {"entities": len(parsed.entities), "dangling_references": 0, "external_references": 0}
    out = sha256_hex(lines.encode("ascii", "replace"))
    dangling = []
    for i in sorted(parsed.entities):
        ent = parsed.entities[i]
        for ref in step.iter_refs(ent.args):
            if ref.id not in parsed.entities:
                dangling.append({"code": "bim.dangling_reference", "entity": ifc.label(ent),
                                 "message": f"the entity refers to #{ref.id}, which the file does not define; the "
                                            f"export is incomplete — export the model again"})
                break
        if len(dangling) >= ifc.MAX_REASON_ENTITIES:
            break
    if dangling:
        facts["dangling_references"] = len(dangling)
        return StageResult("failed", dangling, facts)
    external = external_references(parsed, run.header)
    if external:
        facts["external_references"] = len(external)
        return StageResult("failed", external, facts)
    try:
        run.analysis = ifc.analyse(parsed, run.schema)
        reasons = run.analysis.normalise()
    except Exception as exc:        # a structure this reader did not foresee: fail closed, never half-process
        return _internal(exc)
    finally:
        if run.analysis is not None:
            run.facts.update(run.analysis.facts)
    lu = run.facts.get("length_unit")
    facts.update(length_unit=lu, storeys=len(run.facts.get("storeys") or []),
                 project=bool(run.facts.get("project_global_id")), building=bool(run.facts.get("building_global_id")))
    if reasons:
        return StageResult("failed", reasons, facts)
    return StageResult("passed", facts=facts, output_sha256=out)


def _internal(exc: BaseException) -> StageResult:
    return _q("bim.internal_error",
              f"the converter could not interpret the structure of this file ({type(exc).__name__}); it is kept "
              f"isolated and nothing was converted — report it to the operator, or export the model again with the "
              f"exporter's standard IFC2x3 / IFC4 coordination settings")


def geometry(run: Run) -> StageResult:
    a = run.analysis
    try:
        reasons = a.geometry()
    except Exception as exc:
        return _internal(exc)
    finally:
        run.facts.update(a.facts)
    f = run.facts
    facts = {"elements": sum((f.get("element_counts") or {}).values()), "element_counts": f.get("element_counts"),
             "exterior_elements": f.get("exterior_elements"), "interior_elements": f.get("interior_elements"),
             "unsupported": len(f.get("unsupported") or [])}
    if reasons:
        return StageResult("failed", reasons, facts)
    facts["model_extent_m"] = round(float(a.extent), 3)
    facts["vertices"], facts["triangles"] = int(len(a.world)), int(len(a.tris))
    h = hashlib.sha256()
    h.update(a.world.astype("<f8").tobytes())
    h.update(a.tris.astype("<i8").tobytes())
    return StageResult("passed", facts=facts, output_sha256=h.hexdigest())


GEOREF_LABEL = "declared by the file; not verified against a survey"


def georeferencing(run: Run) -> StageResult:
    a = run.analysis
    try:
        reasons = a.georeference()
    except Exception as exc:
        return _internal(exc)
    finally:
        run.facts.update(a.facts)
    f = run.facts
    facts = {"length_unit": f.get("length_unit"), "georeferencing": f.get("georeferencing"),
             "height_reference": "ifc_declared_unverified", "declared": GEOREF_LABEL}
    if reasons:
        return StageResult("failed", reasons, facts)
    m = a.model
    facts.update(anchor=f.get("anchor"), footprint_lonlat_bbox=f.get("footprint_lonlat_bbox"),
                 height_range_m=f.get("height_range_m"), outline_vertices=len(f.get("footprint_outline_lonlat") or []))
    h = hashlib.sha256()
    h.update(m.positions.astype("<f4").tobytes())
    h.update(m.triangles.astype("<i8").tobytes())
    h.update(json.dumps(m.anchor, sort_keys=True).encode())
    run.model = m
    return StageResult("passed", facts=facts, output_sha256=h.hexdigest())


FUNCTIONS = {"intake": intake, "profiling": profiling, "format_detection": format_detection, "parsing": parsing,
             "geometry": geometry, "georeferencing": georeferencing}


def run_stages(run: Run, names=VALIDATION_STAGES, *, on_start=None, on_done=None, hook=None) -> list:
    """Run the named pure stages in order; stop at the first that does not pass (the rest: not_run). Sets run.status /
    run.reasons (the M12 outcome) and returns the stage records. `hook(stage)` (tests only) runs inside each stage."""
    records, previous_out, stopped = [], None, False
    for name in names:
        if stopped:
            rec = not_run(name)
            records.append(rec)
            if on_done:
                on_done(rec)
            continue
        if on_start:
            on_start(name)
        started, t0 = now_iso(), time.perf_counter()
        try:
            if hook is not None:
                hook(name)
            res = FUNCTIONS[name](run)
        except MemoryError:
            res = _q("bim.memory_limit", f"the {name.replace('_', ' ')} stage needed more memory than the pipeline's "
                                         f"limit; the file is kept isolated and nothing was converted — export a "
                                         f"simpler model (one building, lower level of detail)")
            res.reasons[0]["stage"] = name
        rec = record(name, res.outcome, reasons=res.reasons, facts=res.facts, started_at=started,
                     duration_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                     input_sha256=run.sha256 if name == "intake" else previous_out,
                     output_sha256=res.output_sha256 if res.outcome == "passed" else None)
        records.append(rec)
        if on_done:
            on_done(rec)
        previous_out = res.output_sha256
        if res.outcome != "passed":
            stopped = True
            run.status = "quarantined" if res.outcome == "quarantined" else "rejected"
            run.reasons = list(res.reasons)
    if not stopped:
        run.status, run.reasons = "accepted", []
    return records


def ledger_sha256(stages: list) -> str:
    """The digest the persistence stage records over the stage records before it (re-checked when read)."""
    return canonical_sha256([s for s in stages if s.get("stage") != "persistence"])


def georeference_view(facts: dict | None, stages: list | None) -> dict:
    """The payload vocabulary of the georeference (both screens). Never 'correct', 'verified' or 'accurate': the
    residuals are MEASURED against the registered footprint and reported; no accuracy is claimed (OD-61 option (a))."""
    facts = facts or {}
    geo = next((s for s in (stages or []) if s.get("stage") == "georeferencing"), None)
    gfacts = (geo or {}).get("facts") or {}
    residuals = gfacts.get("residuals")
    declared = gfacts.get("georeferencing") or facts.get("georeferencing")
    if residuals:
        status = "residuals_measured"
    elif declared:
        status = "declared_unverified"
    else:
        status = "not_georeferenced"
    return {"status": status, "accuracy_claim": "none",
            "method": (declared or {}).get("method"), "crs": (declared or {}).get("crs"),
            "height_reference": "ifc_declared_unverified" if declared else None,
            "registered_footprint_check": gfacts.get("registered_footprint_check"),
            "residuals": residuals,
            "label": RESIDUAL_LABEL if residuals else GEOREF_LABEL if declared else "no georeferencing was resolved"}


RESIDUAL_LABEL = "measured against the registered footprint — not an accuracy claim"
