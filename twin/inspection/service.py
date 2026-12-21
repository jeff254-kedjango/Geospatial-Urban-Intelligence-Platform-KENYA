"""M13 database operations: each call is ONE transaction on the review credential under the session authority's database
assertion, executing one of the eight audited SECURITY DEFINER functions of twin 0029. The database decides who may do
what; this module only carries the call and turns a refusal into a typed exception."""
from __future__ import annotations

import json
from typing import Optional

from PE.ops.db import assertions


class Refused(Exception):
    """The database refused. `kind`: forbidden | invalid | conflict | not_found | unsupported."""

    def __init__(self, kind: str, message: str, pgcode: Optional[str] = None):
        super().__init__(message)
        self.kind, self.message, self.pgcode = kind, message, pgcode


_PG_KINDS = {"42501": "forbidden", "28000": "forbidden", "22023": "invalid", "22P02": "invalid", "22007": "invalid",
             "22008": "invalid", "23514": "invalid", "23502": "invalid", "23503": "invalid", "23505": "conflict",
             "23001": "conflict", "P0002": "not_found", "0A000": "unsupported"}
_PREFIXES = ("twin professional: ", "twin inspection: ", "twin evidence: ")


def _refusal(exc) -> Optional[Refused]:
    orig = getattr(exc, "orig", exc)
    code = getattr(orig, "pgcode", None)
    kind = _PG_KINDS.get(code or "")
    if kind is None:
        return None
    msg = getattr(getattr(orig, "diag", None), "message_primary", None) or "The request was refused"
    if code in ("23502", "23503"):
        msg = "a required field is missing or names a record that does not exist"
    for p in _PREFIXES:
        msg = msg.replace(p, "")
    return Refused(kind, msg, code)


def _call(engine, db_assertion: Optional[str], sql: str, params: tuple):
    from sqlalchemy.exc import DBAPIError
    try:
        with engine.begin() as conn:
            if db_assertion is not None:
                assertions.establish(conn, db_assertion, assertions.AUD_TWIN)
            return conn.exec_driver_sql(sql, params).scalar()
    except DBAPIError as exc:
        refused = _refusal(exc)
        if refused is not None:
            raise refused from None
        raise


def _j(doc: dict) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str)


def credential_submit(engine, a, document: dict, *, allow_development: bool, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_professional_credential_submit(CAST(%s AS jsonb), %s, %s)",
                 (_j(document), allow_development, request_id))


def credential_review(engine, a, credential_uid: str, document: dict, *, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_professional_credential_review(CAST(%s AS uuid), CAST(%s AS jsonb), %s)",
                 (credential_uid, _j(document), request_id))


def assign(engine, a, wsp_id: str, document: dict, *, allow_development: bool, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_inspection_assign(%s, CAST(%s AS jsonb), %s, %s)",
                 (wsp_id, _j(document), allow_development, request_id))


def submit(engine, a, wsp_id: str, document: dict, *, allow_development: bool, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_inspection_submit(%s, CAST(%s AS jsonb), %s, %s)",
                 (wsp_id, _j(document), allow_development, request_id))


def transition(engine, a, inspection_uid: str, to: str, reason: str, *, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_inspection_transition(CAST(%s AS uuid), %s, %s, %s)",
                 (inspection_uid, to, reason, request_id))


def read(engine, a, wsp_id: str, *, reason: str, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_inspection_read(%s, %s, %s)", (wsp_id, reason, request_id))


def file_access(engine, a, file_uid: str, *, reason: str, break_glass: bool, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_evidence_file_access(CAST(%s AS uuid), %s, %s, %s)",
                 (file_uid, reason, break_glass, request_id))


def professional_read(engine, a, section: str, *, reason: str, request_id: str) -> dict:
    return _call(engine, a, "SELECT twin_professional_read(%s, %s, %s)", (section, reason, request_id))
