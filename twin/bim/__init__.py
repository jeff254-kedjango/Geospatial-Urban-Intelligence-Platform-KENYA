"""M12 — BIM / IFC ingestion (`PE.twin.bim`): validate an uploaded IFC file against a small, declared, tested profile
and convert accepted content to OGC 3D Tiles 1.1 with the conventions and the validator of `twin/tiles3d`.

    validation = validate(content, declared_sha256=..., filename=...)
    if validation.status == "accepted":
        product = convert(validation, out_dir, product_id="...")
        verify_product(out_dir)

Outcomes of `validate` (never an exception for bad content):
  quarantined — the bytes cannot be trusted as what they claim (digest mismatch, not ISO 10303-21 clear text, a
                container, binary content, over a size / structure limit, a STEP syntax error). Keep the original
                isolated; do not process it.
  rejected    — well-formed STEP outside the supported profile, or failing a check. All or nothing: nothing of a
                rejected file is converted, and every reason says what the owner should change.
  accepted    — everything checked; `validation.model` is what `convert` writes.

M15 (H15-BIM): `validate` runs the pure pipeline STAGES of stages.py (intake, profiling, format detection, parsing /
normalisation, geometry, georeferencing) and keeps their ledger in `validation.stages`; the API runs them — and the
product stage — in a worker subprocess under per-stage time limits and a memory cap (worker.py). External references
(IfcExternalReference family, URL textures, …) are refused (bim.external_reference), never fetched.

No IFC toolkit is used (none is installed): `step.py` reads the exchange structure, `ifc.py` the profile below.
Anything outside the profile is rejected by name — see `describe_profile()`.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import georef, ifc, stages, step
from .product import (CONVERTER, MANIFEST_FORMAT, MANIFEST_NAME, PROFILE_ID, TILE_FORMAT, BimError, ConversionFailed,
                      Product, convert, verify_product)

MAX_BYTES = 32 * 1024 * 1024
SCHEMAS = stages.SCHEMAS
QUARANTINE_CODES = ("bim.too_large", "bim.empty", "bim.not_step", "bim.sha256_mismatch", "bim.binary_content",
                    "bim.unsupported_container", "bim.parse_error", "bim.limits_exceeded", "bim.internal_error")
REJECT_CODES = ("bim.unsupported_schema", "bim.dangling_reference", "bim.external_reference", "bim.no_project",
                "bim.no_building", "bim.multiple_buildings", "bim.identity_invalid", "bim.units_missing", "bim.units_unsupported",
                "bim.georeferencing_missing", "bim.crs_unsupported", "bim.georeferencing_invalid",
                "bim.geometry_unsupported", "bim.geometry_invalid", "bim.no_geometry", "bim.no_exterior_shell")
REASON_CODES = QUARANTINE_CODES + REJECT_CODES
# M15: the pipeline's resource limits (worker.py) — quarantined, naming the stage; not a property of the file's content
LIMIT_CODES = stages.LIMIT_CODES

__all__ = ["PROFILE_ID", "MAX_BYTES", "REASON_CODES", "QUARANTINE_CODES", "REJECT_CODES", "LIMIT_CODES", "Validation",
           "Product",
           "BimError", "ConversionFailed", "describe_profile", "validate", "convert", "verify_product"]


@dataclass
class Validation:
    status: str                       # 'accepted' | 'rejected' | 'quarantined'
    reasons: list                     # [{'code', 'message', 'entity'?}]
    sha256: str
    bytes: int
    facts: dict = field(default_factory=dict)
    model: object | None = None
    stages: list = field(default_factory=list)      # M15: the stage ledger (twin/bim/stages.py)


def describe_profile() -> dict:
    """The supported profile, machine-readable. It states what is implemented and tested — nothing more."""
    return {
        "profile": PROFILE_ID,
        "converter": dict(CONVERTER),
        "encoding": "ISO 10303-21 clear text (.ifc), UTF-8 / ASCII; one DATA section",
        "schemas": list(SCHEMAS),
        "limits": {"max_bytes_default": MAX_BYTES, "max_entities": step.MAX_ENTITIES,
                   "max_list_nesting": step.MAX_DEPTH, "max_string_length": step.MAX_STRING,
                   "max_elements": ifc.MAX_ELEMENTS, "max_vertices": ifc.MAX_VERTICES,
                   "max_triangles": ifc.MAX_TRIANGLES, "max_model_extent_m": ifc.MAX_EXTENT_M,
                   "max_distance_from_model_origin_m": ifc.MAX_OFFSET_M,
                   "max_placement_chain": ifc.MAX_PLACEMENT_CHAIN, "max_mapped_item_nesting": ifc.MAX_MAPPED_DEPTH,
                   "max_listed_problem_elements": ifc.MAX_REASON_ENTITIES},
        "units": {"length": "IfcSIUnit LENGTHUNIT METRE, prefix none / MILLI / CENTI / DECI (exactly one length unit)",
                  "plane_angle": "IfcSIUnit RADIAN, or IfcConversionBasedUnit 'DEGREE' with factor pi/180; may be "
                                 "absent (no angle measure is read by this profile)",
                  "rejected": "conversion-based length units (foot, inch), other SI prefixes, several length units"},
        "spatial_structure": {"project": "exactly one IfcProject with a valid GlobalId",
                              "building": "exactly one IfcBuilding with a valid GlobalId",
                              "site": "optional (required for site-reference georeferencing)",
                              "storeys": "IfcBuildingStorey, ordered by Elevation; an element's storey is found "
                                         "through IfcRelContainedInSpatialStructure / IfcRelAggregates, else none",
                              "element_identity": "every converted element has a valid GlobalId, unique in the file"},
        "georeferencing": {
            "options": [
                {"method": "map_conversion", "schema": "IFC4",
                 "entities": "IfcMapConversion (Eastings, Northings, OrthogonalHeight, XAxisAbscissa, XAxisOrdinate, "
                             "Scale) + IfcProjectedCRS",
                 "crs": sorted(georef.SUPPORTED_CRS), "requires": "project length unit METRE; MapUnit absent or SI "
                                                                  "METRE; Scale absent or within "
                                                                  f"{ifc.MAP_SCALE_RANGE[0]} – {ifc.MAP_SCALE_RANGE[1]} "
                                                                  "(applied to x and y only)",
                 "math": "inverse Transverse Mercator per vertex (Krüger series to n^4), WGS 84"},
                {"method": "site_reference", "schema": "IFC2X3, IFC4 (used when no IfcMapConversion is present)",
                 "entities": "IfcSite RefLatitude, RefLongitude (degrees, minutes, seconds[, millionths]), "
                             "RefElevation (required); IfcGeometricRepresentationContext.TrueNorth (default +Y)",
                 "math": "the model's world origin is the reference point; local east-north-up tangent frame"}],
            "envelope_lonlat": list(georef.KENYA_ENVELOPE),
            "world_coordinate_system": "must be the identity placement",
            "rejected": "no georeferencing; any other CRS (no datum shift is performed, e.g. Arc 1960 / EPSG:21037); "
                        "positions outside the Kenya envelope",
            "vertical": "heights are used as the file declares them and are NOT verified against any datum "
                        "(height_reference = ifc_declared_unverified)"},
        "placement": "IfcLocalPlacement chains (PlacementRelTo) with IfcAxis2Placement3D / 2D; IfcGridPlacement is "
                     "rejected",
        "elements": {"converted": list(ifc.ELEMENT_TYPES),
                     "rejected": "any other entity that carries an IfcProductDefinitionShape (IfcSite / IfcBuilding / "
                                 "IfcBuildingStorey geometry, distribution elements, annotations, grids …); any file "
                                 "with IfcOpeningElement or IfcRelVoidsElement (openings are not subtracted)"},
        "geometry": {
            "representations": "IfcShapeRepresentation with identifier 'Body' (all items converted); 'Axis', "
                               "'FootPrint', 'Box' are ignored as alternative views; any other identifier is rejected",
            "items": {
                "IfcExtrudedAreaSolid": "SweptArea IfcRectangleProfileDef, IfcArbitraryClosedProfileDef or "
                                        "IfcArbitraryProfileDefWithVoids (.AREA.) whose curves are IfcPolyline or "
                                        "IfcIndexedPolyCurve over IfcCartesianPointList2D with IfcLineIndex segments "
                                        "(or none); Position, ExtrudedDirection (not in the profile plane), Depth > 0",
                "IfcFacetedBrep": "IfcClosedShell of IfcFace with IfcFaceOuterBound / IfcFaceBound (inner loops) of "
                                  "IfcPolyLoop; faces planar within 1 mm; the shell must be closed and consistently "
                                  "oriented (inward-facing shells are turned over)",
                "IfcTriangulatedFaceSet": "IFC4; IfcCartesianPointList3D + CoordIndex (1-based); Normals ignored; "
                                          "PnIndex rejected; winding as exported",
                "IfcPolygonalFaceSet": "IFC4; IfcIndexedPolygonalFace and IfcIndexedPolygonalFaceWithVoids; PnIndex "
                                       "rejected",
                "IfcMappedItem": "IfcRepresentationMap of the items above; MappingTarget "
                                 "IfcCartesianTransformationOperator3D with translation and, optionally, all three "
                                 "axes as a right-handed orthonormal frame; Scale 1 only"},
            "rejected": "everything else, by entity type: IfcBooleanResult / IfcBooleanClippingResult, CSG solids, "
                        "IfcSweptDiskSolid, IfcRevolvedAreaSolid, IfcAdvancedBrep, IfcFaceBasedSurfaceModel, "
                        "IfcShellBasedSurfaceModel, curved or parametric profiles (IfcCircleProfileDef, "
                        "IfcIShapeProfileDef …), arcs (IfcArcIndex, IfcTrimmedCurve, IfcCompositeCurve)",
            "numerics": "finite coordinates; no zero-area triangle (also after float32 storage); model extent and "
                        "distance from the model origin within the limits"},
        "exterior_shell": {
            "shell": "IfcRoof; IfcSlab with PredefinedType ROOF or BASESLAB; IfcWall, IfcWallStandardCase, IfcSlab, "
                     "IfcCurtainWall, IfcColumn, IfcBeam whose Pset_*Common has IsExternal = IfcBoolean(.T.) through "
                     "IfcRelDefinesByProperties on the element itself",
            "interior": "everything else, including elements whose IsExternal is absent, false, contradictory, or "
                        "stated only on the element's type (fail closed)",
            "required": "at least one shell element (else bim.no_exterior_shell)"},
        "output": {"standard": "OGC 3D Tiles 1.1; glTF 2.0 (GLB) with EXT_mesh_features and EXT_structural_metadata",
                   "tile_format": TILE_FORMAT, "manifest": MANIFEST_NAME, "manifest_format": MANIFEST_FORMAT,
                   "files": ["tileset.json", "shell.glb", "interior.glb (omitted when empty)", MANIFEST_NAME],
                   "frame": "local east-north-up at the anchor, tile transform to ECEF; glTF axes x east, y up, "
                            "z -north; region bounding volumes",
                   "element_metadata": ["element_index", "ifc_type", "storey_index", "element_class"],
                   "never_copied": "names, descriptions, GlobalIds, property values, FILE_NAME author / organisation, "
                                   "owner history, colours and materials"},
        "external_references": {
            "refused": "every entity of the IfcExternalReference family (IfcExternalReference, IfcDocumentReference, "
                       "IfcLibraryReference, IfcExternallyDefinedHatchStyle / SurfaceStyle / TextFont), "
                       "IfcClassificationReference with a Location, IfcImageTexture with a URL, IfcDocumentInformation "
                       "with a Location, a STEP header SCHEMA_POPULATION (external data files)",
            "code": stages.EXTERNAL_REFERENCE_CODE, "fetched": "never — nothing outside the uploaded bytes is read",
            "archives": "zip / ifcZIP / gzip / ifcXML are quarantined unopened (bim.unsupported_container): no member, "
                        "path or link inside them is read or written"},
        "pipeline": _pipeline_description(),
        "outcomes": {"quarantined": list(QUARANTINE_CODES), "rejected": list(REJECT_CODES)},
    }


def _pipeline_description() -> dict:
    from . import worker
    return {"id": stages.PIPELINE_ID, "stages": [{"stage": s, "label": stages.STAGE_LABELS[s]} for s in stages.STAGES],
            "outcomes": list(stages.OUTCOMES), "limit_codes": list(LIMIT_CODES),
            "limits": worker.Limits.default().describe(),
            "georeference": {"statuses": ["not_georeferenced", "declared_unverified", "residuals_measured"],
                             "accuracy_claim": "none", "residuals": stages.RESIDUAL_LABEL}}


def validate(content: bytes, *, declared_sha256: str | None = None, filename: str | None = None,
             max_bytes: int = MAX_BYTES, hook=None) -> Validation:
    """Check an uploaded file through the pure pipeline stages (intake … georeferencing, twin/bim/stages.py), in this
    process. Never raises for bad content; see the module docstring for the three outcomes. `validation.stages` is the
    stage ledger (one record per stage; the stages after the first that did not pass are `not_run`). The API runs the
    same stages in a worker under time and memory limits (twin/bim/worker.py)."""
    if not isinstance(content, (bytes, bytearray, memoryview)):
        raise TypeError("content must be bytes")
    run = stages.Run(bytes(content), declared_sha256=declared_sha256, filename=filename, max_bytes=max_bytes)
    ledger = stages.run_stages(run, hook=hook)
    return Validation(run.status, run.reasons, run.sha256, run.size, run.facts, run.model, ledger)
