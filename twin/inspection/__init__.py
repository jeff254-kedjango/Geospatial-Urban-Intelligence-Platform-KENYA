"""M13 — field intelligence and professional verification (twin migration 0029).

    contract.py   the contract texts, the evidence categories and their access matrix (06 §2, §3), the limits
    files.py      what an uploaded file IS: its media type from its bytes, its SHA-256, the GPS position in a JPEG's EXIF
    store.py      the object store of evidence files: written once durably or not at all, 0700 / 0600, content checked
                  against the recorded SHA-256 on every read
    reconcile.py  the store against the rows: orphans, temporary files, missing and corrupt objects
                  (python -m PE.twin.inspection reconcile [--apply]; OPERATIONS.md: backup, restore, readiness)
    service.py    the database operations: the eight audited SECURITY DEFINER functions of twin 0029

A credential is verified by a designated reviewer's recorded action — never automatically; no professional register is
consulted (an external integration that is not built, R-04). Professional verification is recorded on inspections; it
is not a structural-safety certification and not a regulatory determination (06 §6.3).
"""
from .contract import CONTRACT, DEVELOPMENT_LABEL  # noqa: F401
