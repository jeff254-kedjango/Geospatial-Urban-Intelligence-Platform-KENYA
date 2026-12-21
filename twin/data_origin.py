"""The twin's record origin and process data mode (M13 H13.15, AC-13H-17) — ops/data_origin.py applied to the twin.

MODE. Derived from the EXISTING tap ``TWIN_ENV`` (OD-59 safe default: no other mode setting): ``production`` → ``real``;
``development`` → ``synthetic``; NOT SET → ``real`` (the strict default); anything else is refused. The twin API already
refuses an unset ``TWIN_ENV`` (twin/api/config.py); the reference command line (``link-references``) derives its mode
here, so an unset tap there runs in real mode.

ORIGIN of an identity. ``asset.origin_class`` (the ``data_origin`` enum): ``simulated`` → ``synthetic`` (a development
identity: twin/identity/development.py; the schema forces it for every non-real admission); ``satellite_derived`` /
``field_observation`` / ``external_reference`` → ``real``; anything else → ``unknown`` (never real).

REAL MODE refuses synthetic data at start-up (``check_database``: a database carrying the development-data marker) and
per operation (twin/identity/references.py: a reference that states the origin ``synthetic``, or names a simulated
identity for a record of stated origin; twin/api/discovery_eligibility.py: development identities are not eligible).
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

from PE.ops import data_origin as O
from PE.ops.data_origin import REAL, SYNTHETIC, UNKNOWN, DataModeRefused  # noqa: F401  (re-exported)

VARIABLE = "TWIN_ENV"
DEVELOPMENT_VALUES = ("development",)
REAL_ORIGIN_CLASSES = ("satellite_derived", "field_observation", "external_reference")
SYNTHETIC_ORIGIN_CLASSES = ("simulated",)


def process_mode(env: Optional[Mapping[str, str]] = None) -> str:
    env = os.environ if env is None else env
    raw = env.get(VARIABLE)
    return O.mode_for_tap(raw if raw is None or raw.strip() else None, variable=VARIABLE,
                          development_values=DEVELOPMENT_VALUES)


def identity_origin(origin_class) -> str:
    if origin_class in SYNTHETIC_ORIGIN_CLASSES:
        return SYNTHETIC
    if origin_class in REAL_ORIGIN_CLASSES:
        return REAL
    return UNKNOWN


def check_database(cur, mode: str, *, service: str = "twin") -> None:
    """Start-up of a REAL-mode process: a database marked for development data is refused (psycopg2 cursor)."""
    if mode != REAL:
        return
    cur.execute(O.MARKER_SQL)
    row = cur.fetchone()
    O.refuse_synthetic_database(mode, service=service, marker=row[0] if row else None)
