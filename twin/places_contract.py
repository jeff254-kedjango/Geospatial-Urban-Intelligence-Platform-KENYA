"""M14 — the per-feature licence gate of THIRD-PARTY places (M14-REQ-1, DS-COM-001; 2026-12-20). Standard library only.

M14 owns third-party place and service discovery under its own source licensing (OD-39, decided option A); Commerce's
own shops are WP-C7 / WP-C11 and are NOT places of this contract. 07 §2 (M14 row) requires a licence check on 100 % of
features. 03 §I records the one candidate source:

    DS-COM-001  Overture places (Overture Maps Foundation) — NOT ACQUIRED; licence PER FEATURE (``sources[].license``):
                CDLA-Permissive-2.0 / Apache 2.0 / CC0 as recorded (S) — "per-record check required".

Rules this module enforces (and nothing else may publish a place):

  1. NOTHING IS PUBLISHABLE WITHOUT A VERIFIED, ACQUIRED SOURCE. A source becomes usable only through ``SourceRecord``
     values with ``acquired`` true, ``licence_verified`` true, a non-empty set of VERIFIED feature licences and a
     recorded authorisation reference — data a reviewed change supplies, never a default. ``REGISTERED_SOURCES`` is
     EMPTY in this version: DS-COM-001 is not acquired, its licence terms are not verified, no Owner authorisation to
     acquire it is recorded. The gate therefore refuses every feature (``places-unavailable``), and that is the state
     ``GET /v1/places/status`` (twin/api/places.py) and every screen report.
  2. EVERY FEATURE IS CHECKED (100 %). ``licence_check`` returns one verdict per input feature, in order; a feature is
     publishable only when EVERY entry of its ``sources`` names a registered source dataset AND carries a licence in
     that source's verified set (exact identifier after normalisation). A missing, empty, unknown or unverified licence,
     a feature with no ``sources``, an unregistered dataset, a source that is not acquired / not verified → refused,
     with the reason. ``checked`` always equals the number of features; ``publish`` returns only the passed ones.
  3. SYNTHETIC IS SYNTHETIC. A development fixture place (tests only) must say ``synthetic: true``; it is publishable
     only on the development tap and only labelled "Development data"; the production tap refuses it whatever its
     licence says. A synthetic source is never a registered real source.
  4. NO FABRICATION. The gate never invents a licence, a source, a place or a building link: a place is a POINT of a
     third-party record — it is never linked to a building by this module (a building link is the identity registry's).

The real-data part of M14-REQ-1 (a licensed dataset acquired and every one of its features checked) stays NOT
VERIFIED / BLOCKED until: the licence terms of DS-COM-001 are verified (legal review), the Project Owner authorises the
acquisition, and the dataset is registered by a reviewed change.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

CONTRACT = "pe-places-licence-gate/1"
DEVELOPMENT_LABEL = "Development data"

# 03 §I DS-COM-001 as recorded (S = from the source's documentation, NOT verified by PE). Informational: these are NOT
# verified licences and do not make any feature publishable.
SOURCE_CATALOGUE: dict[str, dict[str, Any]] = {
    "DS-COM-001": {
        "name": "Overture places", "publisher": "Overture Maps Foundation",
        "reference": "docs/insar-city-digital-twin/03-data-source-catalogue.md (DS-COM-001)",
        "acquisition": "NOT ACQUIRED", "licence_basis": "per feature (sources[].license)",
        "licences_as_recorded": ["CDLA-Permissive-2.0", "Apache-2.0", "CC0-1.0"],
        "licence_verified": False, "owner_authorisation": None,
        "blocked_on": ("licence terms of DS-COM-001 verified (legal review); the Project Owner's authorisation to "
                       "acquire; registration of the dataset by a reviewed change"),
    },
}


@dataclass(frozen=True)
class SourceRecord:
    """A registered third-party place source — supplied only by a reviewed change once acquired and verified."""
    source_id: str
    datasets: frozenset[str]                    # the dataset names a feature's sources[].dataset may carry
    verified_licences: frozenset[str]           # normalised licence identifiers whose terms were verified
    acquired: bool
    licence_verified: bool
    authorisation: Optional[str]                # the recorded authorisation reference (an Owner decision id)
    synthetic: bool = False                     # a TEST fixture source: never a real source
    attribution: Optional[str] = None


# EMPTY in this version (rule 1): DS-COM-001 is not acquired and not verified.
REGISTERED_SOURCES: tuple[SourceRecord, ...] = ()

_NORMALISE = re.compile(r"[\s_]+")


def normalise_licence(value: Any) -> Optional[str]:
    """A licence identifier compared exactly after trimming, case-folding and turning spaces / underscores into '-'."""
    if not isinstance(value, str):
        return None
    v = _NORMALISE.sub("-", value.strip()).casefold()
    return v or None


@dataclass
class Verdict:
    index: int
    feature_id: Optional[str]
    publishable: bool
    reasons: list[str] = field(default_factory=list)
    licences: list[str] = field(default_factory=list)
    development_data: bool = False

    def out(self) -> dict:
        return {"index": self.index, "feature_id": self.feature_id, "publishable": self.publishable,
                "reasons": list(self.reasons), "licences": list(self.licences),
                "development_data": self.development_data}


def _usable(src: SourceRecord, *, production: bool) -> list[str]:
    why = []
    if not src.acquired:
        why.append("source-not-acquired")
    if not src.licence_verified:
        why.append("source-licence-not-verified")
    if not src.verified_licences:
        why.append("no-verified-licence")
    if not src.authorisation:
        why.append("no-authorisation")
    if src.synthetic and production:
        why.append("synthetic-source-refused")
    return why


def check_feature(i: int, feature: Any, sources: Iterable[SourceRecord], *, production: bool) -> Verdict:
    """The licence verdict of ONE feature (rule 2)."""
    by_dataset: dict[str, SourceRecord] = {}
    for s in sources:
        for d in s.datasets:
            by_dataset[d] = s
    if not isinstance(feature, Mapping):
        return Verdict(i, None, False, ["feature-malformed"])
    fid = feature.get("id") if isinstance(feature.get("id"), str) else None
    v = Verdict(i, fid, False)
    synthetic = feature.get("synthetic") is True
    v.development_data = synthetic
    if synthetic and production:
        v.reasons.append("synthetic-feature-refused")
    entries = feature.get("sources")
    if not isinstance(entries, list) or not entries:
        v.reasons.append("no-sources")
        return v
    for e in entries:
        if not isinstance(e, Mapping):
            v.reasons.append("source-entry-malformed")
            continue
        src = by_dataset.get(e.get("dataset")) if isinstance(e.get("dataset"), str) else None
        lic = normalise_licence(e.get("license"))
        if lic is None:
            v.reasons.append("licence-missing")
        else:
            v.licences.append(lic)
        if src is None:
            v.reasons.append("source-not-registered")
            continue
        v.reasons.extend(r for r in _usable(src, production=production) if r not in v.reasons)
        if src.synthetic and not synthetic:
            v.reasons.append("synthetic-source-unlabelled")
        if lic is not None and lic not in {normalise_licence(x) for x in src.verified_licences}:
            v.reasons.append("licence-not-verified")
    v.reasons = list(dict.fromkeys(v.reasons))
    v.publishable = not v.reasons
    return v


def licence_check(features: Iterable[Any], *, production: bool,
                  sources: Optional[Iterable[SourceRecord]] = None) -> dict:
    """Every feature checked (rule 2): ``{"contract", "checked", "passed", "refused", "coverage", "verdicts"}`` with
    ``coverage`` = checked / total (1.0 by construction; 1.0 for an empty input, which publishes nothing)."""
    srcs = tuple(REGISTERED_SOURCES if sources is None else sources)
    feats = list(features)
    verdicts = [check_feature(i, f, srcs, production=production) for i, f in enumerate(feats)]
    passed = sum(1 for v in verdicts if v.publishable)
    return {"contract": CONTRACT, "environment": "production" if production else "development",
            "total": len(feats), "checked": len(verdicts), "passed": passed, "refused": len(verdicts) - passed,
            "coverage": 1.0 if not feats else len(verdicts) / len(feats), "verdicts": [v.out() for v in verdicts]}


def publish(features: Iterable[Any], *, production: bool, sources: Optional[Iterable[SourceRecord]] = None) -> list[dict]:
    """The ONLY way a place leaves PE: the features that passed the gate, each with its licences and — on the
    development tap — a synthetic one labelled "Development data". Never a building link."""
    feats = list(features)
    report = licence_check(feats, production=production, sources=sources)
    out = []
    for v, f in zip(report["verdicts"], feats):
        if not v["publishable"]:
            continue
        place = {k: f[k] for k in ("id", "name", "category", "lon", "lat") if k in f}
        place["licences"] = v["licences"]
        place["building_link"] = None                       # rule 4: a place is a point, never a building claim
        if v["development_data"]:
            place["label"] = DEVELOPMENT_LABEL
            place["development_data"] = True
        out.append(place)
    return out


def status(*, production: bool) -> dict:
    """What M14 can publish now — the state every surface reports."""
    usable = [s for s in REGISTERED_SOURCES if not _usable(s, production=production)]
    return {
        "contract": CONTRACT, "environment": "production" if production else "development",
        "available": bool(usable),
        "reason": None if usable else ("no licensed third-party places dataset is acquired: DS-COM-001 (Overture places) "
                                       "is NOT ACQUIRED and its per-feature licences are NOT VERIFIED — no place is "
                                       "published (unavailable is not 'no places')"),
        "registered_sources": [s.source_id for s in usable],
        "catalogue": [{"source_id": k, **{f: v[f] for f in ("name", "publisher", "acquisition", "licence_basis",
                                                             "licences_as_recorded", "licence_verified", "blocked_on")}}
                      for k, v in SOURCE_CATALOGUE.items()],
        "gate": {"rule": "every feature is checked; a feature is publishable only when every one of its sources is a "
                         "registered, acquired, licence-verified, authorised source and carries a verified licence",
                 "coverage_required": "100 % of features (07 §2 M14 row)"},
        "building_rule": "a third-party place is a point; it is never linked to a building by this gate",
    }
