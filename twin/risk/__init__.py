"""M15 — integrated risk of one building with COVERAGE-AWARE composition (`PE.twin.risk`).

M15-REQ-2 (07 §2 M15 row): "integrated risk is never reported as safe from missing inputs". The specification fixes the
constraints and no formula, and those constraints are the composition rule — engineering's derived decision of
2026-12-22 (owner-decision register, "M15-RISK"), resting on:

  02 §4.4   a location whose analytical state is not validated* answers its COVERAGE STATE, never a value, and never
            "low risk" or "safe"; the legend tells "not observed" from a low value
  04 §7     "No observation is not low risk"; a null result is `not_observed`, never `low`
  04:239    a composite carries its model version, its inputs with their provenance and its coverage state, and is
            never a safety certification
  06 §6.3   every risk indicator shows its method, its observation dates, its coverage state and "screening indicator —
            not a safety certification"; never "safe" from absent data or flags
  ADR-0009  no data must never read as low risk

Hence, and nothing more:
  * every input is reported with its own coverage state, method, observation dates and provenance, at the scope it
    exists at (the building, or the county containing it);
  * an input counts as ASSESSED only when its coverage is validated* AND a value is served for this location;
  * the composite is a STATE — `not_assessable` (no input assessed), `incomplete` (some), `screening_complete` (all) —
    and the list of inputs that are missing and why. There is NO score, NO grade, NO weighting and NO "low", "safe"
    or "no risk" anywhere: no weighting is specified (inventing one would be an invented threshold), and the absence of
    an input is stated as an absence.
On the development tap every input is synthetic or unvalidated, so every building answers `not_assessable` — which is
the correct answer, and it is labelled as development data.
"""
from __future__ import annotations

from typing import Optional

from PE.twin import flood_contract as FC
from PE.twin import landslide_contract as LC
from PE.twin.api import flood as flood_api
from PE.twin.api import infrastructure as infra_api
from PE.twin.api import landslide as landslide_api
from PE.twin.condition import insar as insar_state
from PE.twin.condition import service as condition_service

CONTRACT = "pe-twin-integrated-risk/1"
MODEL_VERSION = "m15-coverage-composition/1"
VALIDATED = ("validated", "validated_with_limitations")
COMPOSITE_STATES = ("not_assessable", "incomplete", "screening_complete")
DISCLAIMER = ("Screening indicator — not a safety certification. It states what is and is not known about this building; "
              "an input that is missing, unvalidated or withheld is NOT evidence of low hazard, stability or safety.")
# words that may appear in a payload ONLY negated ("not a safety certification", "never 'stable'") — tested: a value
# judgement from absent evidence is never made
CLAIM_WORDS = ("safe", "safety", "stable", "low risk", "no risk", "no hazard", "sound")


def county_of(cur, asset_uid: str) -> Optional[dict]:
    """The county whose latest boundary version contains the building's current footprint centroid (point-in-polygon;
    never the nearest county)."""
    cur.execute("""
        SELECT u.code, u.name FROM v_asset_current_geometry g
          JOIN LATERAL (SELECT DISTINCT ON (b.admin_unit_uid) b.admin_unit_uid, b.geom FROM admin_boundary_version b
                         ORDER BY b.admin_unit_uid, b.version DESC) b ON ST_Contains(b.geom, ST_PointOnSurface(g.geom))
          JOIN admin_unit u ON u.admin_unit_uid = b.admin_unit_uid AND u.level = 'county'
         WHERE g.asset_uid = %s LIMIT 2""", (asset_uid,))
    rows = cur.fetchall()
    return {"code": rows[0][0], "name": rows[0][1]} if len(rows) == 1 else None


def _input(key: str, title: str, milestone: str, scope: str, coverage_state: str, value_status: str, method: str,
           detail: str, *, observed: Optional[dict] = None, provenance: Optional[list] = None, synthetic: bool = False,
           dependency: Optional[str] = None) -> dict:
    assessed = coverage_state in VALIDATED and value_status == "served"
    return {"input": key, "title": title, "source_milestone": milestone, "scope": scope, "coverage_state": coverage_state,
            "value_status": value_status, "assessed": assessed, "method": method, "detail": detail,
            "observed": observed or {"from": None, "to": None}, "provenance": provenance or [],
            "development_data": synthetic, "dependency": dependency,
            "missing_because": None if assessed else _why(coverage_state, value_status)}


def _why(state: str, value_status: str) -> str:
    if state in VALIDATED:
        return f"the input is {state} but no value is served for this location ({value_status})"
    return f"coverage state {state!r}: no validated value exists for this location"


def _ground_movement(cur, asset_uid: str) -> dict:
    s = insar_state.building_state(cur, asset_uid)
    # publish_insar never records an InSAR generation as validated (M7 real-data validation is open): a measured
    # velocity is at most processed_awaiting_qc; a simulated one is no acquisition of the real world
    state = {"measured": "processed_awaiting_qc", "synthetic_only": "not_acquired", "no_linked_measurement": "unavailable"}[s["state"]]
    return _input("ground_movement", "Ground movement (InSAR)", "M7", "building", state,
                  "withheld" if s["state"] != "measured" else "not_validated",
                  f"InSAR {s['quantity']} ({s['unit']}) linked through the building's InSAR reference", s["detail"],
                  provenance=[{"generation": g} for g in s["generations"]], synthetic=s["state"] == "synthetic_only",
                  dependency=s["dependency"])


def _county_layers(entries: list, key: str, title: str, milestone: str, method: str, county: Optional[dict]) -> list:
    if county is None:
        return [_input(key, title, milestone, "county", "unavailable", "withheld", method,
                       "the building lies in no county of this twin database's boundaries: no coverage record applies")]
    out = []
    for e in entries:
        dims = e.get("dimensions") or {}
        times = [d.get("evaluated_at") for d in dims.values() if d.get("evaluated_at")]
        out.append(_input(f"{key}:{e['layer']}", f"{title} — {e['title']}", milestone, f"county {county['code']}",
                          e["state"], e.get("value_status", "withheld"), method,
                          e.get("value_reason") or e.get("reason") or "",
                          observed={"from": min(times) if times else None, "to": max(times) if times else None},
                          provenance=[{"evidence_ref": d.get("evidence_ref")} for d in dims.values() if d.get("evidence_ref")],
                          dependency=e.get("external_dependency")))
    return out


def _infrastructure(cur, county: Optional[dict]) -> list:
    if county is None:
        return []
    out = []
    for e in infra_api.coverage(cur, county=county["code"]):
        out.append(_input(f"infrastructure:{e['family']}", f"Critical infrastructure — {e['title']}", "M10",
                          f"county {county['code']}", e["state"], "withheld",
                          "infrastructure inventory coverage of the county (context, not a hazard value)",
                          e.get("reason") or "infrastructure records are context for exposure; no value is served per building",
                          dependency=e.get("external_dependency")))
    return out


def _condition(cur, asset_uid: str) -> dict:
    attrs = condition_service.public_condition(cur, asset_uid)
    recorded = [a for a in attrs if (a.get("current") or {}).get("value") is not None]
    verified = [a for a in recorded if (a.get("current") or {}).get("verified")]
    state = "validated_with_limitations" if verified else ("processed_awaiting_qc" if recorded else "not_acquired")
    return _input("building_condition", "Building condition (public statements)", "M12 / M13", "building", state,
                  "served" if verified else "withheld",
                  "public condition statements; professionally verified only through an M13 inspection",
                  f"{len(recorded)} public statement(s), {len(verified)} professionally verified — a statement that is "
                  "not verified is not condition evidence, and no statement is a structural-safety certification")


def assess(cur, asset_uid: str, *, development: bool) -> dict:
    county = county_of(cur, asset_uid)
    inputs = [_ground_movement(cur, asset_uid)]
    code = county["code"] if county else None
    flood = [{**e, **FC.disclosure(e["state"])} for e in flood_api.coverage(cur, county=code)] if code else []
    slide = [{**e, **LC.disclosure(e["state"])} for e in landslide_api.coverage(cur, county=code)] if code else []
    inputs += _county_layers(flood, "flood", "Flood screening", "M8", "regional flood screening layer of the county", county)
    inputs += _county_layers(slide, "landslide", "Landslide susceptibility", "M9",
                             "landslide susceptibility screening layer of the county", county)
    inputs += _infrastructure(cur, county)
    inputs.append(_condition(cur, asset_uid))
    assessed = [i for i in inputs if i["assessed"]]
    composite = ("not_assessable" if not assessed else "screening_complete" if len(assessed) == len(inputs) else "incomplete")
    return {"contract": CONTRACT, "model_version": MODEL_VERSION, "composite_state": composite,
            "composite_label": {"not_assessable": "Not assessable — no input is validated for this building",
                                "incomplete": "Incomplete — some inputs are missing or unvalidated",
                                "screening_complete": "Every input is validated (screening only)"}[composite],
            "inputs_assessed": len(assessed), "inputs_total": len(inputs),
            "missing": [{"input": i["input"], "because": i["missing_because"]} for i in inputs if not i["assessed"]],
            "inputs": inputs, "county": county, "disclaimer": DISCLAIMER,
            "composition_rule": "coverage-aware: an input counts only when validated and served for this location; the "
                                "composite is a state with the missing inputs listed — no score, no weighting, never "
                                "'safe' or 'low' from missing inputs (02 §4.4, 04 §7, 06 §6.3, ADR-0009)",
            "development_data": development}
