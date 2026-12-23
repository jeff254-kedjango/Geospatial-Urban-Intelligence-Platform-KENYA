"""`properties.is_engineer_certified` is DERIVED, never declared (hardening 2026-12-22, weespas-followup item 1).

The flag is a trust signal: it feeds the ranking (services/ranking.trust_signal, personalization's featured boost), a
search filter, an agent's statistics and a badge. Until this round the OWNING AGENT wrote it (the listing's create and
update routes): a self-declared "engineer certified". That is what the governance document forbids — only a qualified
professional certifies (06-security-privacy-governance.md §6.3), and "professionally verified" means a
credential-verified professional attested (§6.1, §6.2).

THE RULE. A listing is engineer certified exactly when

  * it is linked to a building by an authoritative link (`building_link.match_method` 'pip' or the confirmed link), and
  * the LATEST structural judgement recorded for that building (`structural_flag`, the P4a record: who, when, note,
    with its staff review alert) is CLEARED.

Who may record that judgement is the structural-flag door's rule (routers/structural_flags.py): a `professional` whose
credential is IN FORCE in the Twin, an authority, or staff / admin acting on their behalf. The structural flag row IS the
audit record (granted_by, created_at, note) — no second store, no schema change.

Nothing else writes the column: the listing routes ignore the field (PropertyService), and `reconcile` — run after a
flag is recorded, and periodically (`listings.reconcile_engineer_certification`) — sets it to the derived value. A
value an agent declared before this rule has no CLEARED judgement behind it and is therefore cleared by the first
reconcile: it is not carried into the ranking. Ties are read against the listing: when the newest judgements of a
building share a timestamp and one of them is not CLEARED, the building is not certified.
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session, aliased

from PE.weespas.models.insar_link import FLAG_CLEARED, BuildingLink, StructuralFlag
from PE.weespas.models.property import Property

logger = logging.getLogger("pe.audit.engineer_certification")

AUTHORITATIVE_LINK_METHODS = ("pip", "agent_confirmed")
# what one reconcile reports by id (the counts are always complete)
LOG_IDS_MAX = 200


def _certified_listing_ids():
    """SELECT of the listing ids that are certified by the rule above."""
    newer = aliased(StructuralFlag)
    cleared_and_latest = and_(
        StructuralFlag.aoi_code == BuildingLink.aoi_code,
        StructuralFlag.insar_building_id == BuildingLink.insar_building_id,
        StructuralFlag.state == FLAG_CLEARED,
        ~exists().where(and_(
            newer.aoi_code == StructuralFlag.aoi_code,
            newer.insar_building_id == StructuralFlag.insar_building_id,
            newer.state != FLAG_CLEARED,
            newer.created_at >= StructuralFlag.created_at,
        )),
    )
    return (
        select(BuildingLink.listing_id)
        .where(or_(BuildingLink.match_method.in_(AUTHORITATIVE_LINK_METHODS), BuildingLink.confirmed_by_agent.is_(True)))
        .where(exists().where(cleared_and_latest))
    )


def certified_ids(db: Session, listing_ids: Optional[Iterable[str]] = None) -> set[str]:
    stmt = _certified_listing_ids()
    if listing_ids is not None:
        ids = [str(i) for i in listing_ids]
        if not ids:
            return set()
        stmt = stmt.where(BuildingLink.listing_id.in_(ids))
    return {row[0] for row in db.execute(stmt)}


def reconcile(db: Session, listing_ids: Optional[Iterable[str]] = None) -> dict:
    """Set the column to the derived value (all listings, or the given ones). Idempotent; commits. `updated_at` is left
    as it was — a recomputed trust signal is not an edit of the listing and must not refresh its recency."""
    scope = None
    if listing_ids is not None:
        scope = [str(i) for i in listing_ids]
        if not scope:
            return {"granted": 0, "cleared": 0}
    certified = _certified_listing_ids()

    def _targets(condition):
        q = db.query(Property.id).filter(condition)
        if scope is not None:
            q = q.filter(Property.id.in_(scope))
        return [r[0] for r in q.all()]

    to_clear = _targets(and_(Property.is_engineer_certified.is_(True), ~Property.id.in_(certified)))
    to_grant = _targets(and_(or_(Property.is_engineer_certified.is_(False), Property.is_engineer_certified.is_(None)),
                             Property.id.in_(certified)))
    for ids, value in ((to_clear, False), (to_grant, True)):
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            # the derived condition again in the UPDATE: a judgement recorded between the read and the write decides
            cond = Property.id.in_(certified) if value else ~Property.id.in_(certified)
            db.query(Property).filter(Property.id.in_(chunk), cond).update(
                {Property.is_engineer_certified: value, Property.updated_at: Property.updated_at},
                synchronize_session=False)
    db.commit()
    if to_clear or to_grant:
        logger.info("engineer_certification.reconciled granted=%d cleared=%d granted_ids=%s cleared_ids=%s",
                    len(to_grant), len(to_clear), to_grant[:LOG_IDS_MAX], to_clear[:LOG_IDS_MAX])
    return {"granted": len(to_grant), "cleared": len(to_clear)}


def reconcile_building(db: Session, *, aoi_code: str, insar_building_id: int) -> dict:
    """After a judgement was recorded for one building: its linked listings only."""
    ids = [r[0] for r in db.query(BuildingLink.listing_id).filter(
        BuildingLink.aoi_code == aoi_code, BuildingLink.insar_building_id == int(insar_building_id)).all()]
    return reconcile(db, ids)
