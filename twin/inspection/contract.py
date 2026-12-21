"""The M13 contract: what every payload says, the evidence categories and who may create, read and verify each one.

The access matrix below is the SPECIFICATION the database functions of twin 0029 implement and the access-control
tests (twin/tests/test_m13_access_control.py) check, actor by actor and category by category. It is not consulted to
decide anything at run time — the database decides."""
from __future__ import annotations

CONTRACT = "pe-m13-inspection/1"
DEVELOPMENT_LABEL = "Development data"
DEVELOPMENT_NOTE = ("Development data: this building identity, credential or inspection belongs to the development pathway — "
                    "it is not evidence about a real building or a real professional registration.")
DISCLAIMER = ("An inspection records what a credential-verified professional observed, within the stated scope and method. "
              "It is not a structural-safety certification by this platform, not a regulatory determination and not a "
              "safety guarantee. Absence of an inspection is not evidence of good condition.")
VERIFICATION_NOTE = ("A credential is verified by a designated reviewer who checked the document or looked the registration up "
                     "by hand (the method is recorded). No professional register is queried automatically: that integration "
                     "is external and not built (R-04, DS-PRO-005).")

GPS_TOLERANCE_M = 100.0          # 05 §6.9 — the database holds the same value (twin_inspection_gps_tolerance_m())

PROFESSIONS = ("civil_engineer", "structural_engineer", "geotechnical_engineer", "architect", "quantity_surveyor",
               "building_surveyor", "other")
METHODS = ("visual_external", "visual_internal", "non_destructive_testing", "measured_survey", "document_review")
REVIEW_DECISIONS = ("verified", "rejected", "suspended", "revoked")
REVIEW_METHODS = ("document_review", "manual_register_lookup")
TRANSITIONS = ("under_review", "professionally_verified", "rejected", "contested")

EVIDENCE_STATE_LABELS = {
    "submitted": "Submitted — not verified",
    "under_review": "Under review — not verified",
    "professionally_verified": "Professionally verified",
    "contested": "Contested",
    "rejected": "Rejected",
}
LOCATION_LABELS = {
    "within_tolerance": "Photo position within 100 m of the building",
    "flagged_beyond_tolerance": "FLAGGED: photo position more than 100 m from the building",
    "flagged_no_asset_geometry": "FLAGGED: the building has no registered geometry to compare with",
    "no_gps": "No position in the file (nothing to compare)",
    "not_applicable": "Not an inspection photo",
}

# category → (data class 06 §2, accepted media types)
CATEGORIES = {
    "credential_document": ("C2", ("application/pdf", "image/jpeg", "image/png")),
    "site_photo": ("C3", ("image/jpeg", "image/png")),
    "inspection_report": ("C5", ("application/pdf",)),
    "measurement_record": ("C5", ("text/csv", "application/pdf")),
}
INSPECTION_CATEGORIES = ("site_photo", "inspection_report", "measurement_record")

# Who may CREATE, READ and VERIFY each category (06 §2 C2 / C3 / C5, §3 access categories, §6.2 evidence states).
# Actors: holder (the professional whose credential it is), owner (M12 ownership link in force), assigned (assignment in
# force + credential verified and in force), reviewer (session role staff / admin + Owner designation credential_review),
# everyone else (stranger, another owner, an unassigned or formerly assigned professional, undesignated staff): nothing.
ACCESS_MATRIX = {
    "credential_document": {"create": ("holder",), "read": ("holder", "reviewer"), "verify": ("reviewer",),
                            "note": "verify = the reviewer's decision on the credential; never by its holder"},
    "site_photo": {"create": ("assigned",), "read": ("owner", "assigned", "reviewer_break_glass"),
                   "verify": ("assigned",),
                   "note": "C3: a reviewer reads a photo only as a break-glass read with a reason (audited)"},
    "inspection_report": {"create": ("assigned",), "read": ("owner", "assigned", "reviewer"), "verify": ("assigned",),
                          "note": "C5: verify = attest the inspection professionally_verified (credential in force)"},
    "measurement_record": {"create": ("assigned",), "read": ("owner", "assigned", "reviewer"), "verify": ("assigned",),
                           "note": "C5"},
}

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_FILES = 10
# the JSON bodies carry base64 (4/3) plus the declaration
MAX_BODY_BYTES = MAX_TOTAL_BYTES * 4 // 3 + 64 * 1024
