"""Is the caller's professional credential IN FORCE in the Twin? (hardening 2026-12-22, weespas-followup item 1.)

The Weespas `professional` role is admin-granted with no credential evidence (06-security-privacy-governance.md §6.1);
the Twin holds the credential records, their review by a designated reviewer, the re-verification date and the lapse
(M13, twin migration 0029). A professional's structural judgement is therefore accepted only when the Twin says, for
THIS caller, that a credential is in force:

    GET {TWIN_API_URL}/v1/professional/me      with the caller's own short-lived telemetry-scoped session token (the
                                               one every server-side Twin read mints: sub + device session + account
                                               epoch — services/twin_identity_client.mint_identity_token). The Twin
                                               answers the caller's OWN credentials, each with `in_force`.

FAIL CLOSED: no Twin configured, unreachable, timed out, a refused token, an unreadable or differently shaped answer ⇒
`TwinConditionError` (503 / 504 / 502) — never "accepted". `in_force` must be the JSON boolean true. THE TWO-TAP RULE:
a production Weespas does not accept a development credential (`development_data`), whatever else the answer says.
Bounded like the other Twin reads (connect / read timeout, no retry, no redirect); the token reaches no response or log.
"""
from __future__ import annotations

from typing import Optional

from PE.weespas.services import twin_condition_client as base
from PE.weespas.services import twin_identity_client as tic

NO_CREDENTIAL = "no-credential-in-force"


def credential_in_force(sub: str, sid: Optional[str], epoch: int) -> dict:
    """The caller's credential in force (its Twin record), or TwinConditionError(403, NO_CREDENTIAL) when there is
    none; any other TwinConditionError means the Twin could not answer."""
    if not base.configured():
        raise base.TwinConditionError(503, "twin-not-configured",
                                      "Professional credentials cannot be checked on this deployment yet")
    headers = {"Authorization": f"Bearer {tic.mint_identity_token(str(sub), sid, int(epoch))}",
               "Accept": "application/json"}
    resp = base._request("GET", "/v1/professional/me", headers=headers)
    if resp.status_code != 200:
        # a refusal of OUR token or an outage of the Twin: neither says anything about the credential
        raise base.TwinConditionError(503, "twin-unavailable",
                                      "The credential registry is temporarily unavailable; try again shortly")
    try:
        body = resp.json()
    except ValueError:
        body = None
    rows = body.get("credentials") if isinstance(body, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise base.TwinConditionError(502, "twin-malformed", "The credential registry returned an unreadable answer")
    production = tic.production()
    for row in rows:
        if row.get("in_force") is not True:
            continue
        if production and (row.get("development_data") or body.get("development_data")):
            continue
        return row
    raise base.TwinConditionError(403, NO_CREDENTIAL,
                                  "Recording a structural judgement needs a professional credential that is verified "
                                  "and in force. Submit your credential for verification first.")
