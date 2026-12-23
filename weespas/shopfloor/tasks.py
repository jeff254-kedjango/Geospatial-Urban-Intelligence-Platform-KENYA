"""Shop-floor periodic work (Celery beat → the `default` queue).

`shopfloor.rescan_attachments` — every 10 minutes: scan again the attachments that are still quarantined because the
scanner was unavailable when they were uploaded (shopfloor/attachments.py `rescan_pending`: bounded, idempotent, fail
closed). A clean one is released and delivered; an infected one stays quarantined for ever.

THE DATABASE PATH. The verdict is written under the scanner principal of ONE attachment (`sf_scanner`,
shopfloor/security.py), which the database admits for the API credential only. Where this task runs with that
credential (a single-role installation, development, the test suites) it records verdicts. Under the separated
credential model the worker credential is NOT admitted today: every attachment is then counted `not_visible`, nothing
is released, and the run says so in its log — admitting the worker credential in `sf_scanner` is a database change
(an Alembic revision), recorded for the owner of the Weespas revisions.
"""
from __future__ import annotations

import logging

from PE.weespas.core.celery_app import celery_app
from PE.weespas.core.database import SessionLocal
from PE.weespas.shopfloor import attachments

logger = logging.getLogger(__name__)


@celery_app.task(name="shopfloor.rescan_attachments", acks_late=True)
def rescan_attachments() -> dict:
    db = SessionLocal()
    try:
        counts = attachments.rescan_pending(db)
        if counts["not_visible"] and not (counts["released"] or counts["infected"] or counts["still_unscanned"]
                                          or counts["final"]):
            logger.warning("shopfloor.attachment_rescan.not_admitted examined=%d — this process's database "
                           "credential is not admitted as the scanner principal: nothing was rescanned",
                           counts["examined"])
        return counts
    finally:
        db.close()
