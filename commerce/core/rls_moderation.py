"""Row-level security of review moderation and disputes (M13 / WP-C13, AC-C13-2) — part of core/rls.py's set.

Plain literal SQL, as core/rls_acceptance.py. The tables: models/review_moderation.py; the workflow:
services/review_moderation.py; the safe default of OD-38 / Q-06 it implements: docs/commerce/review-moderation.md.

  review_reports            read: the reporter (its own reports); platform moderation (commerce_staff). append: the
                            reporter, into the OPEN case of the review it names (the ``review_moderation_flags``
                            view, below — a reporter may not read a case another person opened). APPEND-ONLY for
                            every role.
  review_moderation_cases   read: the parties — whoever opened it, whoever reported into it, the reviewer of the review,
                            the shop's seller account; platform moderation. open (insert): a signed-in person who is
                            not the reviewer, an OPEN case with no decision, whose review / shop / business columns are
                            those of the review. decide (update): platform moderation only. The guard
                            (``review_moderation_case_guard``) keeps what a case is about fixed, a decision never
                            rewritten, the visibility the one the decision names — changed afterwards ONLY by an
                            overturned dispute — and refuses every delete.
  review_disputes           read: whoever may read the case. open (insert): the reviewer of a HIDDEN review, or the
                            seller account of the shop of a KEPT one — once per case. resolve (update): platform
                            moderation only; the guard (``review_dispute_guard``) refuses the moderator who made the
                            decision, a rewrite of a resolved dispute and every delete.
  business_identity_events  (the existing audit log of the business) platform moderation appends the decision and the
                            dispute outcome rows of a review of the business — those events only — and reads them back.

The ``review_moderation_flags`` view (core/rls.py VIEWS) publishes, per review, whether it is hidden and the id of its
open case — nothing else of a case (no reporter, no reason, no moderator).
"""
from __future__ import annotations

_P = "(SELECT commerce_principal())"
_MY_SELLERS = f"(SELECT s.id FROM sellers s WHERE s.user_uuid = {_P})"  # nosec B608  # module constants only
AUDIT_EVENTS = ("review_moderation_decided", "review_dispute_resolved")
_AUDIT_EVENTS_SQL = "('review_moderation_decided', 'review_dispute_resolved')"

_CASE_PARTY = (
    f"opened_by = {_P} OR seller_id IN {_MY_SELLERS} "
    f"OR EXISTS (SELECT 1 FROM reviews r WHERE r.id = review_moderation_cases.review_id AND r.reviewer_uuid = {_P}) "
    f"OR EXISTS (SELECT 1 FROM review_reports rr WHERE rr.case_id = review_moderation_cases.id "
    f"AND rr.reporter_uuid = {_P})")
_CASE_OPEN = (
    f"opened_by = {_P} AND state = 'open' AND decision IS NULL AND decided_by IS NULL AND NOT hidden "
    "AND EXISTS (SELECT 1 FROM reviews r JOIN listings l ON l.id = r.listing_id JOIN shops sh ON sh.id = l.shop_id "
    "WHERE r.id = review_moderation_cases.review_id AND r.seller_id = review_moderation_cases.seller_id "
    "AND sh.id = review_moderation_cases.shop_id AND sh.business_id = review_moderation_cases.business_id "
    f"AND r.reviewer_uuid <> {_P})")
_REPORT_INTO_OPEN_CASE = (
    f"reporter_uuid = {_P} AND EXISTS (SELECT 1 FROM review_moderation_flags f "
    "WHERE f.open_case_id = review_reports.case_id AND f.review_id = review_reports.review_id)")
_DISPUTE_OPEN = (
    f"opened_by = {_P} AND state = 'open' AND outcome IS NULL AND resolved_by IS NULL "
    "AND EXISTS (SELECT 1 FROM review_moderation_cases c WHERE c.id = review_disputes.case_id "
    "AND c.review_id = review_disputes.review_id AND c.state = 'decided' AND ("
    "(review_disputes.opened_role = 'reviewer' AND c.decision = 'hide' "
    f"AND EXISTS (SELECT 1 FROM reviews r WHERE r.id = c.review_id AND r.reviewer_uuid = {_P})) "
    f"OR (review_disputes.opened_role = 'shop' AND c.decision = 'keep' AND c.seller_id IN {_MY_SELLERS})))")
_DISPUTE_VISIBLE = "EXISTS (SELECT 1 FROM review_moderation_cases c WHERE c.id = review_disputes.case_id)"

# (table, policy name, command, USING, WITH CHECK, to)
MODERATION_POLICIES: tuple[tuple, ...] = (
    ("review_reports", "pe_reporter_select", "SELECT", f"reporter_uuid = {_P}", None, "app"),
    ("review_reports", "pe_reporter_insert", "INSERT", None, _REPORT_INTO_OPEN_CASE, "app"),
    ("review_reports", "pe_staff_select", "SELECT", "true", None, "staff"),

    ("review_moderation_cases", "pe_party_select", "SELECT", _CASE_PARTY, None, "app"),
    ("review_moderation_cases", "pe_reporter_insert", "INSERT", None, _CASE_OPEN, "app"),
    ("review_moderation_cases", "pe_staff_select", "SELECT", "true", None, "staff"),
    ("review_moderation_cases", "pe_staff_update", "UPDATE", "true", "true", "staff"),

    ("review_disputes", "pe_party_select", "SELECT", _DISPUTE_VISIBLE, None, "app"),
    ("review_disputes", "pe_party_insert", "INSERT", None, _DISPUTE_OPEN, "app"),
    ("review_disputes", "pe_staff_select", "SELECT", "true", None, "staff"),
    ("review_disputes", "pe_staff_update", "UPDATE", "true", "true", "staff"),

    ("business_identity_events", "pe_staff_moderation_select", "SELECT", f"event IN {_AUDIT_EVENTS_SQL}", None,
     "staff"),
    ("business_identity_events", "pe_staff_moderation_insert", "INSERT", None,
     f"event IN {_AUDIT_EVENTS_SQL} AND actor_kind = 'platform'", "staff"),
)

# (table, trigger, function, pg_trigger.tgtype) — registered in ops/db/privileges.py COMMERCE.guards.
MODERATION_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("review_reports", "trg_review_reports_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("review_moderation_cases", "trg_review_moderation_cases_guard", "review_moderation_case_guard", 1 | 2 | 8 | 16),
    ("review_moderation_cases", "trg_review_moderation_cases_no_truncate", "commerce_append_only", 2 | 32),
    ("review_disputes", "trg_review_disputes_guard", "review_dispute_guard", 1 | 2 | 8 | 16),
    ("review_disputes", "trg_review_disputes_no_truncate", "commerce_append_only", 2 | 32),
)

MODERATION_GUARD_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE FUNCTION review_moderation_case_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'review moderation: a case is never deleted' USING ERRCODE = '42501';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.review_id IS DISTINCT FROM OLD.review_id
       OR NEW.seller_id IS DISTINCT FROM OLD.seller_id OR NEW.shop_id IS DISTINCT FROM OLD.shop_id
       OR NEW.business_id IS DISTINCT FROM OLD.business_id OR NEW.opened_by IS DISTINCT FROM OLD.opened_by
       OR NEW.opened_at IS DISTINCT FROM OLD.opened_at THEN
        RAISE EXCEPTION 'review moderation: what a case is about never changes' USING ERRCODE = '42501';
    END IF;
    IF OLD.state = 'decided' THEN
        IF NEW.state IS DISTINCT FROM OLD.state OR NEW.decision IS DISTINCT FROM OLD.decision
           OR NEW.decision_reason IS DISTINCT FROM OLD.decision_reason OR NEW.decided_by IS DISTINCT FROM OLD.decided_by
           OR NEW.decided_role IS DISTINCT FROM OLD.decided_role OR NEW.decided_at IS DISTINCT FROM OLD.decided_at THEN
            RAISE EXCEPTION 'review moderation: a decision is never rewritten' USING ERRCODE = '42501';
        END IF;
        IF NEW.hidden IS DISTINCT FROM OLD.hidden AND NOT (NEW.hidden = (OLD.decision = 'keep') AND EXISTS (
               SELECT 1 FROM review_disputes d WHERE d.case_id = OLD.id AND d.state = 'resolved'
               AND d.outcome = 'overturned')) THEN
            RAISE EXCEPTION 'review moderation: the visibility of a decided review changes only by an overturned dispute'
                USING ERRCODE = '42501';
        END IF;
    ELSIF NEW.state = 'decided' AND NEW.hidden IS DISTINCT FROM (NEW.decision = 'hide') THEN
        RAISE EXCEPTION 'review moderation: a decision sets the visibility it names' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
CREATE OR REPLACE FUNCTION review_dispute_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'review dispute: a dispute is never deleted' USING ERRCODE = '42501';
    END IF;
    IF OLD.state = 'resolved' THEN
        RAISE EXCEPTION 'review dispute: a recorded outcome is never rewritten' USING ERRCODE = '42501';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.case_id IS DISTINCT FROM OLD.case_id
       OR NEW.review_id IS DISTINCT FROM OLD.review_id OR NEW.opened_by IS DISTINCT FROM OLD.opened_by
       OR NEW.opened_role IS DISTINCT FROM OLD.opened_role OR NEW.statement IS DISTINCT FROM OLD.statement
       OR NEW.opened_at IS DISTINCT FROM OLD.opened_at OR NEW.respond_by IS DISTINCT FROM OLD.respond_by THEN
        RAISE EXCEPTION 'review dispute: what a dispute says never changes' USING ERRCODE = '42501';
    END IF;
    IF NEW.state = 'resolved' AND NEW.resolved_by IS NOT DISTINCT FROM (
           SELECT c.decided_by FROM review_moderation_cases c WHERE c.id = NEW.case_id) THEN
        RAISE EXCEPTION 'review dispute: the moderator who made the decision does not adjudicate its dispute'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_review_reports_append_only'
                      AND tgrelid = 'review_reports'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_review_reports_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON review_reports FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_review_moderation_cases_guard'
                      AND tgrelid = 'review_moderation_cases'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_review_moderation_cases_guard BEFORE UPDATE OR DELETE
            ON review_moderation_cases FOR EACH ROW EXECUTE FUNCTION review_moderation_case_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_review_moderation_cases_no_truncate'
                      AND tgrelid = 'review_moderation_cases'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_review_moderation_cases_no_truncate BEFORE TRUNCATE
            ON review_moderation_cases FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_review_disputes_guard'
                      AND tgrelid = 'review_disputes'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_review_disputes_guard BEFORE UPDATE OR DELETE
            ON review_disputes FOR EACH ROW EXECUTE FUNCTION review_dispute_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_review_disputes_no_truncate'
                      AND tgrelid = 'review_disputes'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_review_disputes_no_truncate BEFORE TRUNCATE
            ON review_disputes FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
END $$
""",
)

# SQLite (development / tests): no row security; the history rules as triggers (who may do what is the service's).
MODERATION_SQLITE_DDL: tuple[str, ...] = (
    "CREATE TRIGGER IF NOT EXISTS trg_review_reports_no_update BEFORE UPDATE ON review_reports "
    "BEGIN SELECT RAISE(ABORT, 'review_reports: append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_review_reports_no_delete BEFORE DELETE ON review_reports "
    "BEGIN SELECT RAISE(ABORT, 'review_reports: append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_review_moderation_cases_no_delete BEFORE DELETE ON review_moderation_cases "
    "BEGIN SELECT RAISE(ABORT, 'review moderation: a case is never deleted'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_review_moderation_cases_decided BEFORE UPDATE ON review_moderation_cases "
    "WHEN OLD.state = 'decided' AND (NEW.state IS NOT OLD.state OR NEW.decision IS NOT OLD.decision "
    "OR NEW.decision_reason IS NOT OLD.decision_reason OR NEW.decided_by IS NOT OLD.decided_by "
    "OR NEW.decided_at IS NOT OLD.decided_at OR NEW.review_id IS NOT OLD.review_id) "
    "BEGIN SELECT RAISE(ABORT, 'review moderation: a decision is never rewritten'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_review_disputes_no_delete BEFORE DELETE ON review_disputes "
    "BEGIN SELECT RAISE(ABORT, 'review dispute: a dispute is never deleted'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_review_disputes_resolved BEFORE UPDATE ON review_disputes "
    "WHEN OLD.state = 'resolved' "
    "BEGIN SELECT RAISE(ABORT, 'review dispute: a recorded outcome is never rewritten'); END",
)
