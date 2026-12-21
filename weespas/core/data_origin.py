"""Weespas' process data mode (M13 H13.15, AC-13H-17) — ops/data_origin.py applied to Weespas.

MODE. Derived from the EXISTING tap ``APP_ENV`` (OD-59 safe default: no other mode setting): ``production`` (also the
field's default, and an empty value) → ``real``; ``development`` / ``test`` → ``synthetic``; anything else (e.g. a
"staging" nobody defined) refuses the start (main.py startup). Request-time code keeps reading an unknown value as
production (services/twin_identity_client.production — fail safe); only start-up refuses it.

REAL MODE refuses synthetic data at start-up — a database marked for development data (``pe-demo-seed:…``; every seeded
database carries it) — and per operation (routers/insar_discovery.py: development cards and identities are dropped, and
a shop is never placed in a building of another origin).
"""
from __future__ import annotations

from sqlalchemy import text

from PE.ops import data_origin as O
from PE.ops.data_origin import REAL, SYNTHETIC, UNKNOWN, DataModeRefused  # noqa: F401  (re-exported)
from PE.weespas.core.config import settings

VARIABLE = "APP_ENV"
DEVELOPMENT_VALUES = ("development", "test")


def process_mode() -> str:
    return O.mode_for_tap(settings.app_env, variable=VARIABLE, development_values=DEVELOPMENT_VALUES)


def check_startup(engine) -> str:
    """The mode (unknown APP_ENV → DataModeRefused); in real mode a database marked for development data is refused."""
    mode = process_mode()
    if mode == REAL and engine is not None and engine.dialect.name == "postgresql":
        with engine.connect() as conn:
            marker = conn.execute(text(O.MARKER_SQL)).scalar()
        O.refuse_synthetic_database(mode, service="weespas", marker=marker)
    return mode
