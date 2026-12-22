"""M15 — the 4D twin: an asset's history and its state at an instant (`PE.twin.history`).

The record of real changes, not an animation (02 §7.3). Two times, never conflated (04 §6):

  valid time   when a fact was true in the world        (valid_from / valid_to)
  record time  when Weespas knew it                     (recorded_at / superseded_at)

so every read answers "what did we believe at `known_at` about `valid_at`". The database does the selection — the
functions of twin migration 0030 (`twin_attribute_belief`, `twin_geometry_belief`, `twin_coverage_belief`) — and the
current value is the same rule at (now, now) (`v_attribute_current` is defined on it), so a past instant and the
present can never disagree about the rule, only about the facts.

Every function here takes a cursor of the API's READ credential: row-level security applies as it does to every read —
a dwelling's rows (twin 0018) and an owner's private assertions (0028) are not visible through any instant. A
comparison is computed from the stored versions of the two instants; nothing is interpolated.

What is NOT bi-temporal in the schema, and is said so in every payload that touches it (`limits`):
  * `asset.status` / `asset.valid_to` are updated in place (0002 trg_asset_guard). The identity's state at an instant
    is therefore read from the lineage events KNOWN at `known_at` and EFFECTIVE by `valid_at`, which are append-only.
  * `asset_xref` carries valid time only: a reference's record time is its `valid_from`.
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Optional

CONTRACT = "pe-twin-history/1"

# 04 §3.4 — the lineage events after which an identity is no longer current
ENDING_EVENTS = ("split", "merge", "demolished", "replaced_by", "retirement")
LIMITS = (
    "the identity's own status is stored without record time; its state at an instant is read from the lineage events "
    "known then (append-only)",
    "a source reference's record time is its valid_from (asset_xref has valid time only)",
    "rows this reader may not see (dwellings, an owner's private records) are absent at every instant, as they are now",
)
HISTORY_MAX = 500          # P-03: a per-asset payload stays bounded (≤ 200 KB); the oldest events are dropped first


def _iso(v):
    return v.isoformat() if isinstance(v, (dt.datetime, dt.date)) else v


def instants(valid_at: Optional[dt.datetime], known_at: Optional[dt.datetime], now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """Both instants, defaulted to now and made timezone-aware (a naive instant is UTC)."""
    def aware(x):
        if x is None:
            return now
        return x if x.tzinfo else x.replace(tzinfo=dt.timezone.utc)
    return aware(valid_at), aware(known_at)


def attributes_at(cur, asset_uid: str, valid_at: dt.datetime, known_at: dt.datetime) -> list[dict]:
    cur.execute("""
        SELECT b.attribute, b.value, b.unit, b.confidence, b.evidence_state, b.origin_class::text, b.tier, b.has_conflict,
               b.live_assertions, b.valid_from, b.valid_to, b.recorded_at, b.assertion_uid::text, pr.source_id,
               pr.review_state, pr.rests_on_simulation
          FROM twin_attribute_belief(%(v)s, %(k)s) b LEFT JOIN provenance pr ON pr.provenance_uid = b.provenance_uid
         WHERE b.asset_uid = %(u)s ORDER BY b.attribute""", {"v": valid_at, "k": known_at, "u": asset_uid})
    cols = ("attribute", "value", "unit", "confidence", "evidence_state", "origin_class", "precedence_tier", "has_conflict",
            "live_assertions", "valid_from", "valid_to", "recorded_at", "assertion_uid", "source_id",
            "provenance_review_state", "rests_on_simulation")
    out = []
    for r in cur.fetchall():
        d = dict(zip(cols, r))
        if d["source_id"] is None:
            d["provenance"] = "PROVENANCE MISSING"
        if d["confidence"] is None:
            d["confidence"] = "UNKNOWN"                        # 04 §5: unknown is never 1
        out.append(d)
    return out


def geometry_at(cur, asset_uid: str, valid_at: dt.datetime, known_at: dt.datetime) -> Optional[dict]:
    cur.execute("""
        SELECT g.version, ST_AsGeoJSON(g.geom, 7)::json, encode(sha256(ST_AsEWKB(g.geom)), 'hex'), ST_Area(g.geom::geography),
               g.valid_from, g.valid_to, g.recorded_at, g.superseded_at, g.provenance_uid::text
          FROM twin_geometry_belief(%(v)s, %(k)s) g WHERE g.asset_uid = %(u)s""", {"v": valid_at, "k": known_at, "u": asset_uid})
    r = cur.fetchone()
    if r is None:
        return None
    return dict(zip(("version", "geometry", "geometry_sha256", "area_m2", "valid_from", "valid_to", "recorded_at",
                     "superseded_at", "provenance_uid"), r))


def identity_at(cur, asset_uid: str, valid_at: dt.datetime, known_at: dt.datetime) -> dict:
    """Whether the identity existed (was issued) at known_at, was valid at valid_at, and which lineage events were known
    then — the identity's state as the registry believed it."""
    cur.execute("SELECT wsp_id, kind, created_at, valid_from, valid_to FROM asset WHERE asset_uid = %s", (asset_uid,))
    wsp_id, kind, created_at, valid_from, valid_to = cur.fetchone()
    cur.execute("""
        SELECT l.event_type, l.effective_date, l.recorded_at,
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (l.to_assets) ORDER BY 1)
          FROM asset_lineage l
         WHERE %(u)s::uuid = ANY (l.from_assets || l.to_assets) AND l.recorded_at <= %(k)s
         ORDER BY l.recorded_at, l.event_seq""", {"u": asset_uid, "k": known_at})
    events = [dict(zip(("event_type", "effective_date", "recorded_at", "to"), r)) for r in cur.fetchall()]
    vdate = valid_at.date()
    ended_by = next((e for e in events if e["event_type"] in ENDING_EVENTS
                     and (e["effective_date"] is None or e["effective_date"] <= vdate)), None)
    issued = created_at <= known_at
    if not issued:
        state = "not_yet_issued"
    elif ended_by is not None:
        state = "ended"
    elif valid_from is not None and valid_from > vdate:
        state = "not_yet_valid"
    else:
        state = "current"
    return {"wsp_id": wsp_id, "kind": kind, "state": state, "issued_at": created_at,
            "ended_by": ended_by, "lineage_events_known": events}


def state(cur, asset_uid: str, valid_at: dt.datetime, known_at: dt.datetime) -> dict:
    ident = identity_at(cur, asset_uid, valid_at, known_at)
    if ident["state"] == "not_yet_issued":
        attrs, geom = [], None                                # nothing was recorded about an identity not yet issued
    else:
        attrs, geom = attributes_at(cur, asset_uid, valid_at, known_at), geometry_at(cur, asset_uid, valid_at, known_at)
    return {"contract": CONTRACT, "as_of": {"valid_at": valid_at, "known_at": known_at}, "identity": ident,
            "geometry": geom, "attributes": attrs,
            "note": "what the twin believed at known_at about valid_at; an attribute that is absent was not observed — "
                    "absence is never 'low' or 'safe'", "limits": list(LIMITS)}


def history(cur, asset_uid: str, *, since: Optional[dt.datetime] = None, until: Optional[dt.datetime] = None,
            limit: int = HISTORY_MAX) -> dict:
    """Every recorded change of the asset, by RECORD time, each with its valid time: geometry versions recorded and
    superseded, attribute assertions recorded and superseded, lineage events, InSAR observations recorded for the
    building records that refer to it. `since` / `until` bound the record time."""
    params = {"u": asset_uid, "s": since, "t": until}
    window = "(%(s)s::timestamptz IS NULL OR at >= %(s)s) AND (%(t)s::timestamptz IS NULL OR at <= %(t)s)"
    cur.execute(f"""
        SELECT * FROM (
          SELECT v.recorded_at AS at, 'geometry_recorded' AS kind, v.version::text AS ref, NULL::text AS attribute,
                 NULL::jsonb AS value, NULL::text AS unit, v.valid_from, v.valid_to, v.provenance_uid::text AS provenance_uid,
                 NULL::text AS origin_class, NULL::text AS evidence_state
            FROM asset_geometry_version v WHERE v.asset_uid = %(u)s
          UNION ALL
          SELECT v.superseded_at, 'geometry_superseded', v.version::text, NULL, NULL, NULL, v.valid_from, v.valid_to,
                 v.provenance_uid::text, NULL, NULL
            FROM asset_geometry_version v WHERE v.asset_uid = %(u)s AND v.superseded_at IS NOT NULL
          UNION ALL
          SELECT a.recorded_at, 'assertion_recorded', a.assertion_uid::text, a.attribute, a.value, a.unit, a.valid_from,
                 a.valid_to, a.provenance_uid::text, a.origin_class::text, a.evidence_state
            FROM attribute_assertion a WHERE a.asset_uid = %(u)s
          UNION ALL
          SELECT a.superseded_at, 'assertion_superseded', a.assertion_uid::text, a.attribute, a.value, a.unit, a.valid_from,
                 a.valid_to, a.provenance_uid::text, a.origin_class::text, a.evidence_state
            FROM attribute_assertion a WHERE a.asset_uid = %(u)s AND a.superseded_at IS NOT NULL
          UNION ALL
          SELECT l.recorded_at, 'lineage_' || l.event_type, l.event_uid::text, NULL, NULL, NULL,
                 l.effective_date::timestamptz, NULL, NULL, NULL, NULL
            FROM asset_lineage l WHERE %(u)s::uuid = ANY (l.from_assets || l.to_assets)
          UNION ALL
          SELECT o.recorded_at, 'observation_recorded', o.observation_uid::text, o.quantity, to_jsonb(o.value), o.unit,
                 coalesce(o.observed_at, lower(o.observed_range)), upper(o.observed_range), o.provenance_uid::text,
                 o.origin_class::text, NULL
            FROM asset_xref x JOIN observation o ON o.subject_ref = x.external_id
            JOIN provenance p ON p.provenance_uid = o.provenance_uid
            JOIN dataset_generation g ON g.generation_uid = p.generation_uid
           WHERE x.asset_uid = %(u)s AND x.source_id = 'insar.building_id'
             AND g.source_system = 'insar' AND g.external_generation_id = x.source_version
        ) e WHERE {window}
        ORDER BY at, kind, ref""", params)           # nosec B608 — `window` is a constant
    cols = ("at", "kind", "ref", "attribute", "value", "unit", "valid_from", "valid_to", "provenance_uid", "origin_class",
            "evidence_state")
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    truncated = len(rows) > limit
    rows = rows[-limit:]                                  # the most recent `limit` events, oldest first
    return {"contract": CONTRACT, "events": rows, "count": len(rows), "truncated": truncated,
            "window": {"since": since, "until": until, "axis": "record time"},
            "note": "the record of real changes by the time Weespas recorded them, each with the period it describes; "
                    "nothing is interpolated", "limits": list(LIMITS)}


def _value_key(v):
    return json.dumps(v, sort_keys=True, default=str)


def compare(cur, asset_uid: str, a: dt.datetime, b: dt.datetime, known_at: dt.datetime) -> dict:
    """The difference between what was believed (at `known_at`) about two valid instants, computed from the versions —
    02 §7.3: side-by-side, never a visual interpolation."""
    sa, sb = state(cur, asset_uid, a, known_at), state(cur, asset_uid, b, known_at)
    va = {x["attribute"]: x for x in sa["attributes"]}
    vb = {x["attribute"]: x for x in sb["attributes"]}
    changes = []
    for name in sorted(set(va) | set(vb)):
        x, y = va.get(name), vb.get(name)
        if x and not y:
            change = "no_longer_recorded"
        elif y and not x:
            change = "newly_recorded"
        elif _value_key(x["value"]) != _value_key(y["value"]) or x["unit"] != y["unit"]:
            change = "changed"
        elif x["assertion_uid"] != y["assertion_uid"]:
            change = "same_value_other_assertion"
        else:
            change = "unchanged"
        changes.append({"attribute": name, "change": change,
                        "from": None if not x else {k: x[k] for k in ("value", "unit", "assertion_uid", "precedence_tier", "evidence_state")},
                        "to": None if not y else {k: y[k] for k in ("value", "unit", "assertion_uid", "precedence_tier", "evidence_state")}})
    ga, gb = sa["geometry"], sb["geometry"]
    if ga is None and gb is None:
        geom = {"change": "no_geometry"}
    elif ga is None or gb is None:
        geom = {"change": "newly_recorded" if ga is None else "no_longer_recorded"}
    else:
        geom = {"change": "unchanged" if ga["geometry_sha256"] == gb["geometry_sha256"] else "changed",
                "from_version": ga["version"], "to_version": gb["version"],
                "area_m2_from": ga["area_m2"], "area_m2_to": gb["area_m2"], "area_m2_delta": gb["area_m2"] - ga["area_m2"]}
    return {"contract": CONTRACT, "known_at": known_at, "from_valid_at": a, "to_valid_at": b,
            "identity": {"from": sa["identity"]["state"], "to": sb["identity"]["state"]},
            "geometry": geom, "attributes": changes,
            "note": "computed from the stored versions at the two instants; nothing is interpolated",
            "limits": list(LIMITS)}


def layer_state(cur, layer: str, valid_at: dt.datetime, known_at: dt.datetime) -> list[dict]:
    """The coverage of `layer` per admin unit and dimension, as believed at `known_at` about `valid_at` (02 §7.3
    GET /layers/{id}/state). A unit without a record at that instant is absent — the caller states the default."""
    cur.execute("""
        SELECT u.code, u.name, c.dimension::text, c.state::text, c.fraction, c.rests_on_simulation, c.evaluated_at,
               c.recorded_at, c.evidence_ref, c.limitations
          FROM twin_coverage_belief(%(v)s, %(k)s) c JOIN admin_unit u USING (admin_unit_uid)
         WHERE c.layer = %(l)s ORDER BY u.code, c.dimension""", {"v": valid_at, "k": known_at, "l": layer})
    cols = ("admin_unit", "admin_unit_name", "dimension", "state", "fraction", "rests_on_simulation", "evaluated_at",
            "recorded_at", "evidence_ref", "limitations")
    return [dict(zip(cols, r)) for r in cur.fetchall()]
