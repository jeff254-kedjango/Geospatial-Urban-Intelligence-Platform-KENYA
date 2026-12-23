"""M13 database operations: each call is ONE transaction on the review credential under the session authority's database
assertion, executing one of the eight audited SECURITY DEFINER functions of twin 0029. The database decides who may do
what; this module only carries the call and turns a refusal into a typed exception — and says, for a failure, whether
the transaction can have been committed (CommitUncertain) or cannot (everything else)."""
from __future__ import annotations

import json
from typing import Optional

from PE.ops.db import assertions


class Refused(Exception):
    """The database refused. `kind`: forbidden | invalid | conflict | not_found."""

    def __init__(self, kind: str, message: str, pgcode: Optional[str] = None):
        super().__init__(message)
        self.kind, self.message, self.pgcode = kind, message, pgcode


class Misconfigured(Exception):
    """The database refused the CALL ITSELF, not the request: the M13 functions serialise on a lock and decide on what is
    committed once they hold it, so they run only in a READ COMMITTED transaction (twin 0031; SQLSTATE 0A000). Reaching
    this means the engine was built with another isolation level — a deployment fault, never a client's."""


_PG_KINDS = {"42501": "forbidden", "28000": "forbidden", "22023": "invalid", "22P02": "invalid", "22007": "invalid",
             "22008": "invalid", "23514": "invalid", "23502": "invalid", "23503": "invalid", "23505": "conflict",
             "23001": "conflict", "P0002": "not_found"}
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


class CommitUncertain(Exception):
    """The function ran and COMMIT was sent, but its acknowledgement did not arrive (the connection failed, the server
    was stopped): the transaction may or may not be durable. `result` is what the function returned. The caller must
    NOT undo anything a committed row would refer to (an evidence object) until it has found out — and if it cannot
    find out, it keeps it (twin/api/inspection.py; the reconciler removes true orphans after the grace period)."""

    def __init__(self, result, cause: BaseException):
        super().__init__("the outcome of the commit is not known: " + type(cause).__name__)
        self.result, self.cause = result, cause


# SQLSTATE classes after which a COMMIT's outcome is NOT known although the server said something: the connection or
# the server went away while the commit was being processed (08 connection exception, 57 operator intervention,
# 58 system error, XX internal error). Every other SQLSTATE at COMMIT is the server's answer "rolled back".
_UNCERTAIN_CLASSES = ("08", "57", "58", "XX")


def _commit(conn) -> None:
    """The one place a professional-path transaction is committed (tests inject failures here)."""
    conn.commit()


def _rolled_back(exc: BaseException) -> bool:
    """True when the server ANSWERED the COMMIT with an error that means the transaction was rolled back."""
    code = getattr(getattr(exc, "orig", exc), "pgcode", None)
    return bool(code) and code[:2] not in _UNCERTAIN_CLASSES


def _call(engine, db_assertion: Optional[str], sql: str, params: tuple):
    """ONE transaction: the session assertion, the function, COMMIT. Three outcomes, never confused:
      * an exception before COMMIT was sent (no connection, the function refused, the connection failed while it ran):
        nothing was committed — the server rolls back a transaction whose COMMIT it never received;
      * the value: committed;
      * CommitUncertain: COMMIT was sent and no usable answer came back."""
    from sqlalchemy.exc import DBAPIError
    try:
        with engine.connect() as conn:
            if db_assertion is not None:
                assertions.establish(conn, db_assertion, assertions.AUD_TWIN)
            result = conn.exec_driver_sql(sql, params).scalar()
            try:
                _commit(conn)
            except BaseException as exc:
                if _rolled_back(exc):
                    raise
                raise CommitUncertain(result, exc) from exc
            return result
    except DBAPIError as exc:
        if getattr(getattr(exc, "orig", exc), "pgcode", None) == "0A000":
            raise Misconfigured("the professional path was called outside a READ COMMITTED transaction") from None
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
