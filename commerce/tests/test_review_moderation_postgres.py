"""AC-C13-2 (M13 / WP-C13) on PostgreSQL as production provisions it — the database itself enforces moderation.

A production-provisioned database (tests/operations_pg_support.py: owner / migrator / restricted runtime role / the
purpose roles, installed by the migration path, no test-harness policy). Everything is seeded THROUGH THE API by the
persons themselves on ``commerce_app`` (each request its own verified principal) and the platform routes on the
``commerce_staff`` purpose role. Then the policies and guards of core/rls_moderation.py are probed directly:

  * commerce_app sees exactly the cases / reports / disputes its principal is a party to — nobody else's;
  * a person cannot open a decided case, file a report into a case that is not open, dispute a decision that did not
    go against them, or decide anything (no update policy);
  * commerce_staff reads everything, but no role rewrites a decision or an outcome, deletes a case or a report, flips
    a decided review's visibility without an overturned dispute, or lets the deciding moderator adjudicate;
  * on the business audit log commerce_staff appends only the two moderation events, as ``platform``;
  * the ``review_moderation_flags`` view publishes three columns and cannot be written through.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import tenancy

from .governance_support import API, auth, business, idem, shop
from .operations_pg_support import build_database, drop_database, establish, scalar, serving
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER, BUYER, REPORTER, STRANGER = "mpg-owner", "mpg-buyer", "mpg-reporter", "mpg-stranger"
MOD1, MOD2 = "mpg-moderator-1", "mpg-moderator-2"
TABLES = ("review_moderation_cases", "review_reports", "review_disputes")


def ok(r, status=200):
    assert r.status_code == status, f"{r.status_code}: {r.text}"
    return r.json()


@pytest.fixture(scope="module")
def it():
    db = build_database("cmod")
    try:
        tenancy.override_purpose_engines({"staff": db.engine("commerce_staff")})
        with serving(db) as clients:
            c = clients()
            biz = business(c, OWNER, "Moderation PG Traders")
            sh = shop(c, OWNER, "Moderation PG shop", biz["business_id"])
            listing = ok(c.post(f"{API}/shops/{sh['id']}/listings", json={
                "title": "Kettle", "price_cents": 10000, "stock_qty": 9, "pricing_mode": "fixed"},
                headers=auth(OWNER)), 201)
            db.reviews = []
            for n in range(2):
                order = ok(c.post(f"{API}/orders", json={"listing_id": listing["id"]},
                                  headers={**auth(BUYER + str(n)), **idem(uuid.uuid4().hex)}), 201)
                ok(c.post(f"{API}/orders/{order['id']}/settle", headers={**auth(BUYER + str(n)), **idem(uuid.uuid4().hex)}))
                db.reviews.append(ok(c.post(f"{API}/orders/{order['id']}/review", json={"rating": 1, "body": f"bad {n}"},
                                            headers=auth(BUYER + str(n))), 201)["id"])
            # review 0: reported, hidden, disputed by its reviewer, overturned by ANOTHER moderator
            db.case0 = ok(c.post(f"{API}/reviews/{db.reviews[0]}/reports", json={"reason": "abusive"},
                                 headers=auth(REPORTER)), 201)["case_id"]
            ok(c.post(f"{API}/moderation/review-cases/{db.case0}/decision",
                      json={"decision": "hide", "reason": "abuse"}, headers=auth(MOD1, role="staff")))
            db.dispute0 = ok(c.post(f"{API}/me/review-moderation/{db.case0}/dispute", json={"statement": "true"},
                                    headers=auth(BUYER + "0")), 201)["id"]
            refused = c.post(f"{API}/moderation/review-disputes/{db.dispute0}/outcome",
                             json={"outcome": "overturned", "reason": "mine"}, headers=auth(MOD1, role="staff"))
            assert refused.status_code == 403
            ok(c.post(f"{API}/moderation/review-disputes/{db.dispute0}/outcome",
                      json={"outcome": "overturned", "reason": "receipt"}, headers=auth(MOD2, role="admin")))
            # review 1: reported, still open
            db.case1 = ok(c.post(f"{API}/reviews/{db.reviews[1]}/reports", json={"reason": "spam"},
                                 headers=auth(REPORTER)), 201)["case_id"]
            db.business_id, db.shop_id = biz["business_id"], sh["id"]
            # the public list (as anybody, on commerce_app): both shown, review 1 marked under review
            page = ok(c.get(f"{API}/sellers/{listing['seller_id']}/reviews", headers=auth(STRANGER)))
            assert sorted((i["id"], i["under_review"]) for i in page["items"]) == \
                sorted([(db.reviews[0], False), (db.reviews[1], True)])
        yield db
    finally:
        tenancy.override_purpose_engines({})
        drop_database(db)


def _counts(it, principal) -> dict:
    with it.engine("commerce_app").connect() as conn:
        with conn.begin():
            establish(it, conn, principal)
            return {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in TABLES}  # nosec B608


def test_the_moderation_rows_reached_the_database_through_the_api(it):
    assert scalar(it, "SELECT count(*) FROM review_moderation_cases") == 2
    assert scalar(it, "SELECT count(*) FROM business_identity_events WHERE event IN "
                      "('review_moderation_decided', 'review_dispute_resolved') AND actor_kind = 'platform'") == 2
    assert scalar(it, "SELECT hidden FROM review_moderation_cases WHERE id = :c", c=it.case0) is False
    # every platform operation recorded its purpose under the staff role (AC-C8-8)
    assert scalar(it, "SELECT count(*) FROM service_purpose_records WHERE purpose = 'staff' "
                      "AND operation LIKE 'review_moderation.%'") >= 3


@pytest.mark.parametrize("who, expected", [
    (None, {"review_moderation_cases": 0, "review_reports": 0, "review_disputes": 0}),
    (STRANGER, {"review_moderation_cases": 0, "review_reports": 0, "review_disputes": 0}),
    (REPORTER, {"review_moderation_cases": 2, "review_reports": 2, "review_disputes": 1}),
    (BUYER + "0", {"review_moderation_cases": 1, "review_reports": 0, "review_disputes": 1}),
    (BUYER + "1", {"review_moderation_cases": 1, "review_reports": 0, "review_disputes": 0}),
    (OWNER, {"review_moderation_cases": 2, "review_reports": 0, "review_disputes": 1}),
], ids=["no-principal", "stranger", "reporter", "reviewer-0", "reviewer-1", "shop"])
def test_commerce_app_sees_exactly_the_cases_its_principal_is_a_party_to(it, who, expected):
    assert _counts(it, who) == expected


def _refused_as_app(it, principal, sql, **params):
    with pytest.raises(DBAPIError) as exc:
        with it.engine("commerce_app").connect() as conn:
            with conn.begin():
                establish(it, conn, principal)
                conn.execute(text(sql), params)
    assert exc.value.orig.pgcode == "42501", exc.value


def test_a_person_cannot_decide_open_a_decided_case_misfile_a_report_or_dispute_what_is_not_theirs(it):
    # no update policy for a person: an UPDATE of a case reaches no row
    with it.engine("commerce_app").connect() as conn:
        with conn.begin():
            establish(it, conn, OWNER)
            n = conn.execute(text("UPDATE review_moderation_cases SET decision = 'hide', decision_reason = 'x', "
                                  "decided_by = :o, decided_at = now(), state = 'decided', hidden = true "
                                  "WHERE id = :c"), {"o": OWNER, "c": it.case1}).rowcount
            assert n == 0
    # a case opened already decided / hidden, or by its own reviewer
    _refused_as_app(it, STRANGER, "INSERT INTO review_moderation_cases (id, review_id, seller_id, shop_id, business_id, "
                    "opened_by, state, hidden) SELECT 'x1', r.id, r.seller_id, :s, :b, :p, 'open', true "
                    "FROM reviews r WHERE r.id = :r", s=it.shop_id, b=it.business_id, p=STRANGER, r=it.reviews[0])
    _refused_as_app(it, BUYER + "0", "INSERT INTO review_moderation_cases (id, review_id, seller_id, shop_id, "
                    "business_id, opened_by, state, hidden) SELECT 'x2', r.id, r.seller_id, :s, :b, :p, 'open', false "
                    "FROM reviews r WHERE r.id = :r", s=it.shop_id, b=it.business_id, p=BUYER + "0", r=it.reviews[0])
    # a report into a case that is not open (case 0 is decided)
    _refused_as_app(it, STRANGER, "INSERT INTO review_reports (id, review_id, case_id, reporter_uuid, reason) "
                    "VALUES ('x3', :r, :c, :p, 'spam')", r=it.reviews[0], c=it.case0, p=STRANGER)
    # a report in another person's name
    _refused_as_app(it, STRANGER, "INSERT INTO review_reports (id, review_id, case_id, reporter_uuid, reason) "
                    "VALUES ('x4', :r, :c, 'someone-else', 'spam')", r=it.reviews[1], c=it.case1)
    # a dispute by someone the decision did not go against (the shop, of a hidden review) — and by a stranger
    for who, role in ((OWNER, "shop"), (STRANGER, "reviewer")):
        _refused_as_app(it, who, "INSERT INTO review_disputes (id, case_id, review_id, opened_by, opened_role, "
                        "statement, respond_by, state) VALUES (:i, :c, :r, :p, :role, 'no', now(), 'open')",
                        i="x5" + who, c=it.case0, r=it.reviews[0], p=who, role=role)


def _refused_as(it, role, sql, **params) -> str:
    with pytest.raises(DBAPIError) as exc:
        with it.engine(role).connect() as conn:
            with conn.begin():
                conn.execute(text(sql), params)
    return str(exc.value.orig)


def _refused_or_no_row(it, role, sql, **params) -> None:
    """Refused by a guard / privilege, or — a DELETE no policy of the role admits (commerce_staff) — reaching no row."""
    try:
        with it.engine(role).connect() as conn:
            with conn.begin():
                n = conn.execute(text(sql), params).rowcount
    except DBAPIError:
        return
    assert n == 0, f"{role}: {sql} changed {n} row(s)"


def test_no_role_rewrites_a_decision_or_an_outcome_or_deletes_moderation_history(it):
    for role in ("commerce_staff", "owner"):
        for sql in ("UPDATE review_moderation_cases SET decision_reason = 'rewritten' WHERE id = :c",
                    "UPDATE review_moderation_cases SET decision = 'keep' WHERE id = :c",
                    "DELETE FROM review_moderation_cases WHERE id = :c",
                    "UPDATE review_disputes SET outcome = 'upheld' WHERE case_id = :c",
                    "DELETE FROM review_disputes WHERE case_id = :c",
                    "UPDATE review_reports SET reason = 'other' WHERE case_id = :c",
                    "DELETE FROM review_reports WHERE case_id = :c"):
            _refused_or_no_row(it, role, sql, c=it.case0)
    assert scalar(it, "SELECT decision_reason FROM review_moderation_cases WHERE id = :c", c=it.case0) == "abuse"
    assert scalar(it, "SELECT outcome FROM review_disputes WHERE case_id = :c", c=it.case0) == "overturned"


def test_the_visibility_of_a_decided_review_changes_only_by_an_overturned_dispute_and_the_decider_never_adjudicates(it):
    with it.engine("commerce_staff").connect() as conn:
        with conn.begin():
            conn.execute(text("UPDATE review_moderation_cases SET state = 'decided', decision = 'keep', "
                              "decision_reason = 'fine', decided_by = :m, decided_at = now() WHERE id = :c"),
                         {"m": MOD1, "c": it.case1})
    # kept (no dispute): hiding it now is refused
    msg = _refused_as(it, "commerce_staff", "UPDATE review_moderation_cases SET hidden = true WHERE id = :c",
                      c=it.case1)
    assert "overturned dispute" in msg
    # a decision that names hide but leaves it visible is refused
    with it.engine("commerce_app").connect() as conn:
        with conn.begin():
            establish(it, conn, OWNER)
            conn.execute(text("INSERT INTO review_disputes (id, case_id, review_id, opened_by, opened_role, statement, "
                              "respond_by, state) VALUES ('d-pg-1', :c, :r, :o, 'shop', 'unfair', now(), 'open')"),
                         {"c": it.case1, "r": it.reviews[1], "o": OWNER})
    msg = _refused_as(it, "commerce_staff", "UPDATE review_disputes SET state = 'resolved', outcome = 'upheld', "
                      "outcome_reason = 'mine', resolved_by = :m, resolved_at = now() WHERE id = 'd-pg-1'", m=MOD1)
    assert "does not adjudicate" in msg
    with it.engine("commerce_staff").connect() as conn:
        with conn.begin():
            conn.execute(text("UPDATE review_disputes SET state = 'resolved', outcome = 'overturned', "
                              "outcome_reason = 'competitor', resolved_by = :m, resolved_at = now() "
                              "WHERE id = 'd-pg-1'"), {"m": MOD2})
            conn.execute(text("UPDATE review_moderation_cases SET hidden = true WHERE id = :c"), {"c": it.case1})
    assert scalar(it, "SELECT hidden FROM review_moderation_cases WHERE id = :c", c=it.case1) is True


def test_staff_appends_only_moderation_events_to_the_business_audit_log(it):
    insert = ("INSERT INTO business_identity_events (id, business_id, shop_id, actor, actor_kind, event, detail) "
              "VALUES (:i, :b, :s, :a, :k, :e, '{}')")
    _refused_as(it, "commerce_staff", insert, i="e1", b=it.business_id, s=it.shop_id, a=MOD1, k="platform",
                e="business_created")
    _refused_as(it, "commerce_staff", insert, i="e2", b=it.business_id, s=it.shop_id, a=MOD1, k="owner",
                e="review_moderation_decided")
    with it.engine("commerce_staff").connect() as conn:
        seen = {r[0] for r in conn.execute(text("SELECT DISTINCT event FROM business_identity_events"))}
    assert seen == {"review_moderation_decided", "review_dispute_resolved"}      # no other event of any business
    # and the audit rows are append-only for staff too
    _refused_as(it, "commerce_staff", "UPDATE business_identity_events SET detail = '{}' WHERE event = "
                "'review_moderation_decided'")


def test_the_flags_view_publishes_three_columns_and_takes_no_write(it):
    with it.engine("commerce_app").connect() as conn:
        cols = [r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'review_moderation_flags' "
            "ORDER BY ordinal_position"))]
        assert cols == ["review_id", "open_case_id", "hidden"]
    for sql in ("UPDATE review_moderation_flags SET hidden = 0",
                "DELETE FROM review_moderation_flags",
                "INSERT INTO review_moderation_flags (review_id, open_case_id, hidden) VALUES ('x', 'y', 1)"):
        _refused_as(it, "commerce_app", sql)
