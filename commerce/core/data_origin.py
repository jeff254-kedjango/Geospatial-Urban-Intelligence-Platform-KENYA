"""Commerce's record origin and process data mode (M13 H13.15, AC-13H-17) — ops/data_origin.py applied to Commerce.

MODE. Derived from the EXISTING tap ``COMMERCE_ENV`` (OD-59 safe default: no other mode setting). ``production`` →
``real``; ``development`` / ``test`` → ``synthetic``; NOT SET → ``real`` (the default is the strict mode: the field's
own default "development" does not count — only a value the environment or commerce/.env states does); anything else is
refused at start-up (main.py lifespan, the building_references command line).

ORIGIN of a record. The authority is the durable development-data contract (models/development.py): a business, shop,
listing … recorded in ``synthetic_provenance`` is ``synthetic``; one not recorded there is ``real`` (only the
development seeder writes that table, and only in a database marked for development data). A provenance table that
cannot be read gives ``unknown`` for every record — never real. A SHOP's origin is its own and its business's together:
when they differ the shop is ``mismatch`` — never linked to a building, never eligible.

REAL MODE refuses synthetic data at start-up (``check_startup``: the database marker, recorded synthetic rows) and per
operation (``refuse_unless_permitted``; the reference workflow, the by-building and discovery reads exclude it).
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from sqlalchemy import and_, column, exists, or_, select, table, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core.config import settings
from PE.ops import data_origin as O
from PE.ops.data_origin import MISMATCH, REAL, SYNTHETIC, UNKNOWN, DataModeRefused  # noqa: F401  (re-exported)

logger = logging.getLogger(__name__)

VARIABLE = "COMMERCE_ENV"
DEVELOPMENT_VALUES = ("development", "test")
_provenance = table("synthetic_provenance", column("entity_kind"), column("entity_id"))


def tap_value() -> Optional[str]:
    """COMMERCE_ENV as STATED (environment or commerce/.env) — None when nobody set it (the field default is not a
    statement)."""
    return settings.commerce_env if "commerce_env" in settings.model_fields_set else None


def process_mode() -> str:
    """``real`` | ``synthetic`` — or DataModeRefused for an unknown tap value. (A value assigned to the settings object
    later is a statement too: pydantic records every assignment in ``model_fields_set``.)"""
    return O.mode_for_tap(tap_value(), variable=VARIABLE, development_values=DEVELOPMENT_VALUES)


def is_real_mode() -> bool:
    return process_mode() == REAL


def _guarded(db: Session, run):
    if db.get_bind().dialect.name == "postgresql":
        with db.begin_nested():
            return run()
    return run()


# Row-level security hides rows SILENTLY: a role without a policy on synthetic_provenance reads zero rows, and every
# synthetic record would then look real. Whether this session can see every provenance row is therefore asked of the
# catalogue first (RLS off, the session bypasses it, it owns the table without FORCE, or a SELECT policy names one of
# its roles or PUBLIC).
_VISIBLE_SQL = """
SELECT NOT c.relrowsecurity
       OR r.rolbypassrls
       OR (pg_has_role(current_user, c.relowner, 'USAGE') AND NOT c.relforcerowsecurity)
       OR EXISTS (SELECT 1 FROM pg_policies p
                   WHERE p.schemaname = n.nspname AND p.tablename = c.relname AND p.cmd IN ('SELECT', 'ALL')
                     AND p.permissive = 'PERMISSIVE'
                     AND EXISTS (SELECT 1 FROM unnest(p.roles) AS x(role)
                                  WHERE CASE WHEN x.role = 'public' THEN true
                                             ELSE pg_has_role(current_user, x.role, 'USAGE') END))
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_roles r ON r.rolname = current_user
 WHERE c.oid = to_regclass('synthetic_provenance')
"""


def provenance_visible(db: Session) -> bool:
    """Can this session see EVERY synthetic_provenance row? SQLite has no row security: yes."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    try:
        return bool(_guarded(db, lambda: db.execute(text(_VISIBLE_SQL)).scalar()))
    except DBAPIError:
        return False


def recorded(db: Session, wanted: dict[str, Iterable[str]]) -> Optional[set[tuple[str, str]]]:
    """The (kind, id) pairs of ``wanted`` recorded as synthetic; None when the provenance cannot be read or this session
    cannot see every provenance row (UNKNOWN — never read as "none recorded")."""
    if not provenance_visible(db):
        logger.warning("record origin unknown: this session cannot see every synthetic_provenance row")
        return None
    p = _provenance.c
    clauses = []
    for kind, ids in wanted.items():
        ids = sorted({str(i) for i in ids if i})
        for lo in range(0, len(ids), 500):
            clauses.append(and_(p.entity_kind == kind, p.entity_id.in_(ids[lo:lo + 500])))
    try:
        if not clauses:
            _guarded(db, lambda: db.execute(select(p.entity_id).limit(1)).all())
            return set()
        out: set[tuple[str, str]] = set()
        for lo in range(0, len(clauses), 20):
            stmt = select(p.entity_kind, p.entity_id).where(or_(*clauses[lo:lo + 20]))
            out |= {(str(k), str(i)) for k, i in _guarded(db, lambda s=stmt: db.execute(s).all())}
        return out
    except DBAPIError as exc:
        logger.warning("record origin unreadable (%s)", type(getattr(exc, "orig", exc)).__name__)
        return None


def shop_origins(db: Session, shops: Iterable[tuple[str, str]]) -> dict[str, dict]:
    """shop id → {"shop": origin, "business": origin, "origin": real | synthetic | mismatch | unknown} for
    (shop_id, business_id) pairs. Read-only."""
    pairs = [(str(s), str(b) if b is not None else None) for s, b in shops]
    rec = recorded(db, {"shop": [s for s, _ in pairs], "business": [b for _, b in pairs if b]})
    out = {}
    for s, b in pairs:
        if rec is None:
            so = bo = UNKNOWN
        else:
            so = SYNTHETIC if ("shop", s) in rec else REAL
            bo = UNKNOWN if b is None else (SYNTHETIC if ("business", b) in rec else REAL)
        out[s] = {"shop": so, "business": bo, "origin": combined_shop_origin(so, bo)}
    return out


def combined_shop_origin(shop_origin: str, business_origin: str) -> str:
    if UNKNOWN in (O.origin_of(shop_origin), O.origin_of(business_origin)):
        return UNKNOWN
    return shop_origin if shop_origin == business_origin else MISMATCH


def synthetic_shop_clause(shop_id_col, business_id_col):
    """SQL: the shop or its business is recorded as synthetic (for exclusion in real mode)."""
    p = _provenance.c
    return or_(exists(select(p.entity_id).where(p.entity_kind == "shop", p.entity_id == shop_id_col)),
               exists(select(p.entity_id).where(p.entity_kind == "business", p.entity_id == business_id_col)))


def refuse_unless_permitted(origin: str, *, what: str, mode: Optional[str] = None) -> None:
    """Per operation: in real mode only a real record proceeds (synthetic, mismatched and unknown are refused)."""
    mode = mode or process_mode()
    if mode == REAL and origin != REAL:
        raise DataModeRefused(f"{what}: origin {origin} is refused in real mode (production): only real records")


def check_startup(engine) -> str:
    """Start-up (main.py, after the schema step): the mode (unknown tap value → DataModeRefused) and, in real mode, a
    database marked for development data or holding synthetic records is refused. Returns the mode."""
    mode = process_mode()
    if mode != REAL:
        return mode
    with engine.connect() as conn:
        marker = conn.execute(text(O.MARKER_SQL)).scalar() if conn.dialect.name == "postgresql" else None
        try:
            rows = conn.execute(text("SELECT count(*) FROM synthetic_provenance")).scalar() or 0
        except DBAPIError as exc:
            raise DataModeRefused("commerce: the data mode is real but synthetic_provenance cannot be read "
                                  f"({type(getattr(exc, 'orig', exc)).__name__}): the origin of records is unknown — "
                                  "refusing to start") from None
    O.refuse_synthetic_database(mode, service="commerce", marker=marker, synthetic_records=int(rows))
    return mode
