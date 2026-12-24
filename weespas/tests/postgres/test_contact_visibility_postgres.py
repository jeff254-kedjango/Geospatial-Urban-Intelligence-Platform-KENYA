"""Contact visibility on PostgreSQL under the REAL role model (revision c7d8e9f0a1b2; models/contact_visibility.py,
services/contact_visibility.py — Owner direction of 2026-12-22).

Each database is provisioned and installed by the project's migration process (owner / migrator / API / worker /
authority / backup — tests/postgres/test_privilege_separation.py), and the service runs AS the API credential:

  * a fresh install carries ``phone_visibility_grants``, is at the head, starts, and the role-model audit is clean;
  * THE UPGRADE from the previous revision (b6c7d8e9f0a1) of a database with existing people — some with the old
    account setting ON, some who blocked a shop — creates exactly what a fresh install has, carries every standing
    customer block over as 'blocked', clears the retired setting for everybody, creates NO active grant (nobody has
    seen the notice), keeps every user, and is idempotent;
  * 20 simultaneous reports of ONE subscription: one grant row, one notification, nobody fails;
  * a grant racing the person's block, 20 rounds: whatever the order, the block stands afterwards and no number is
    served; neither side fails;
  * account erasure is not refused by this table (ON DELETE CASCADE, catalog).
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from PE.ops.db import privileges as P

from .test_privilege_separation import _boot, _drop, _env, _migrate, _run, fresh_separated  # noqa: F401
from .rewind import remove_m17_objects

REVISION, PREVIOUS = "c7d8e9f0a1b2", "b6c7d8e9f0a1"
TREE_HEAD = "f2a3b4c5d6e7"  # 2026-12-24: the M17 closure; before:          # 2026-12-23: M17 and its hardening follow this revision
TABLE = "phone_visibility_grants"


def _users(sep, n: int, *, sharing: tuple = ()) -> list[str]:
    """People written as the API credential (the way sign-up writes them); ``sharing``: the indexes whose row still
    carries the retired account setting."""
    from PE.weespas.models.user import User, UserRole
    eng = create_engine(sep.url(sep.app))
    ids = []
    with sessionmaker(bind=eng)() as db:
        for i in range(n):
            uid = f"cv-{uuid.uuid4().hex[:10]}"
            user = User(id=uid, name=f"Person {i}", email=f"{uid}@cv.test",
                        phone="+254177" + f"{uuid.uuid4().int % 10**6:06d}", hashed_password="x", role=UserRole.USER)
            user.share_phone_with_shops = i in sharing
            db.add(user)
            ids.append(uid)
        db.commit()
    eng.dispose()
    return ids


def _shape(sep):
    with create_engine(sep.admin_url).connect() as c:
        cols = c.execute(text("""SELECT column_name, data_type, is_nullable, column_default, character_maximum_length
                                   FROM information_schema.columns WHERE table_name = :t ORDER BY 1"""),
                         {"t": TABLE}).all()
        cons = c.execute(text("""SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
                                  WHERE conrelid = :t ::regclass ORDER BY 1"""), {"t": TABLE}).all()
        idx = c.execute(text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = :t ORDER BY 1"),
                        {"t": TABLE}).all()
        owner = c.execute(text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = :t AND relkind = 'r'"),
                          {"t": TABLE}).scalar()
        rls = c.execute(text("SELECT relrowsecurity FROM pg_class WHERE relname = :t"), {"t": TABLE}).scalar()
    return [tuple(r) for r in cols], [tuple(r) for r in cons], [tuple(r) for r in idx], owner.endswith(
        "_weespas_owner"), rls


def test_a_fresh_install_has_the_table_starts_and_complies_with_the_role_model(fresh_separated):
    sep = fresh_separated()
    with create_engine(sep.admin_url).connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == TREE_HEAD
        assert P.audit(c, sep.model) == []
    cols, cons, idx, owned, rls = _shape(sep)
    assert [c[0] for c in cols] == sorted(["user_id", "party_kind", "party_id", "state", "subscription_ref",
                                           "notice_version", "party_name", "accepted_at", "granted_at", "ended_at",
                                           "updated_at"])
    assert not any("phone" in c[0] for c in cols)                    # it holds no phone number
    names = dict(cons)
    assert {"ck_phone_visibility_party_kind", "ck_phone_visibility_state",
            "ck_phone_visibility_active_complete"} <= set(names)
    assert "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE" in names.values()
    assert any(n == "idx_phone_visibility_party" for n, _d in idx)
    assert owned is True and rls is False
    r = _boot(sep)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]


def test_the_upgrade_carries_blocks_over_clears_the_retired_setting_and_exposes_nobody(fresh_separated):
    fresh, upgraded = fresh_separated(), fresh_separated()
    people = _users(upgraded, 6, sharing=(0, 1, 2))          # three had the old setting ON, three OFF
    with create_engine(upgraded.admin_url).begin() as c:     # … as the previous release left the database
        c.execute(text(f"DROP TABLE {TABLE}"))
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
        remove_m17_objects(c)                                    # (2026-12-24) the later revisions' objects too
        # person 0 and person 3 blocked a shop; person 1 only muted one; a SHOP blocked person 4
        for shop, person, by, kind in (("shop-x", people[0], "customer", "block"),
                                       ("shop-y", people[3], "customer", "block"),
                                       ("shop-x", people[1], "customer", "mute"),
                                       ("shop-x", people[4], "shop", "block")):
            c.execute(text("INSERT INTO sf_blocks (shop_id, customer_user_id, blocked_by, kind, actor_user_id, "
                           "created_at) VALUES (:s, :u, :b, :k, :u, now())"),
                      {"s": shop, "u": person, "b": by, "k": kind})
    assert _boot(upgraded).returncode == 3                   # this release refuses the previous schema
    r = _migrate(upgraded, "upgrade")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    assert _shape(upgraded) == _shape(fresh)
    with create_engine(upgraded.admin_url).connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == TREE_HEAD
        assert P.audit(c, upgraded.model) == []
        # every user is still there, and nobody carries the retired setting any more
        assert c.execute(text("SELECT count(*) FROM users WHERE id = ANY(:i)"), {"i": people}).scalar() == 6
        assert c.execute(text("SELECT count(*) FROM users WHERE share_phone_with_shops")).scalar() == 0
        # exactly the standing CUSTOMER blocks were carried over; nobody has an active grant
        rows = c.execute(text(f"SELECT user_id, party_kind, party_id, state, subscription_ref, granted_at "
                              f"FROM {TABLE} ORDER BY party_id")).all()
        assert [tuple(r) for r in rows] == [(people[0], "shop", "shop-x", "blocked", None, None),
                                            (people[3], "shop", "shop-y", "blocked", None, None)]
        assert c.execute(text(f"SELECT count(*) FROM {TABLE} WHERE state = 'active'")).scalar() == 0
    assert _boot(upgraded).returncode == 0

    # what the upgrade means, through the service, AS THE API CREDENTIAL: the three who had the setting ON and the
    # three who had it OFF are served nothing; a carried-over block refuses a grant
    from PE.weespas.services import contact_visibility as cv
    eng = create_engine(upgraded.url(upgraded.app))
    Session = sessionmaker(bind=eng)
    with Session() as db:
        answered = cv.contacts(db, shop_id="shop-x", masked=[], full=[(p, "sub-any") for p in people])
        assert len(answered) == 6 and all(a["phone"] is None and a["phone_masked"] is None for a in answered)
        assert cv.grant(db, user_id=people[0], shop_id="shop-x", shop_name="X", subscription_ref="s-new",
                        notice_version="2026-12-22", accepted_at=datetime.now(timezone.utc),
                        event_id="pv-grant:s-new") == cv.ST_BLOCKED
        # the runtime role's privileges on the new table came with the upgrade
        assert cv.grant(db, user_id=people[5], shop_id="shop-x", shop_name="X", subscription_ref="s-5",
                        notice_version="2026-12-22", accepted_at=datetime.now(timezone.utc),
                        event_id="pv-grant:s-5") == cv.ST_GRANTED
        served = cv.contacts(db, shop_id="shop-x", masked=[], full=[(people[5], "s-5")])
        assert served[0]["phone"].startswith("+254177")
    eng.dispose()
    # idempotent: the same revision again over the upgraded data changes nothing
    with create_engine(upgraded.admin_url).begin() as c:
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
        remove_m17_objects(c)                                    # (2026-12-24) the later revisions' objects too
    r = _migrate(upgraded, "upgrade")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    assert _shape(upgraded) == _shape(fresh)
    with create_engine(upgraded.admin_url).connect() as c:
        assert c.execute(text(f"SELECT state, count(*) FROM {TABLE} GROUP BY 1 ORDER BY 1")).all() == [
            ("active", 1), ("blocked", 2)]
        # account erasure: the foreign key cascades (the users row itself is guarded elsewhere — the pinned gap of
        # test_property_document_events_guard.py — so the catalog is what is asserted)
        assert c.execute(text("SELECT confdeltype FROM pg_constraint WHERE conrelid = :t ::regclass "
                              "AND contype = 'f'"), {"t": TABLE}).scalar() == "c"


def _together(n: int, work) -> list:
    barrier, results = threading.Barrier(n), [None] * n

    def run(i):
        try:
            barrier.wait(timeout=60)
            results[i] = work(i)
        except Exception as exc:                              # noqa: BLE001 - reported to the asserting test
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    return results


def test_simultaneous_grants_and_a_grant_racing_a_block_on_the_runtime_role(fresh_separated):
    from PE.weespas.models.contact_visibility import PhoneVisibilityGrant
    from PE.weespas.models.notification import Notification
    from PE.weespas.services import contact_visibility as cv

    sep = fresh_separated()
    people = _users(sep, 21)
    eng = create_engine(sep.url(sep.app), pool_size=24, max_overflow=0)
    Session = sessionmaker(bind=eng)
    now = datetime.now(timezone.utc)

    def grant(person, ref):
        with Session() as db:
            return cv.grant(db, user_id=person, shop_id="shop-a", shop_name="Duka A", subscription_ref=ref,
                            notice_version="2026-12-22", accepted_at=now, event_id=f"pv-grant:{ref}")

    # 20 deliveries of the SAME subscription at the same instant
    results = _together(20, lambda i: grant(people[0], "sub-same"))
    assert results == [cv.ST_GRANTED] * 20, results
    with Session() as db:
        assert db.query(PhoneVisibilityGrant).filter(PhoneVisibilityGrant.user_id == people[0]).count() == 1
        assert db.query(Notification).filter(Notification.user_id == people[0]).count() == 1

    # a grant racing the person's own block, 20 different people: the block always stands afterwards
    def block(person):
        with Session() as db:
            cv.on_customer_block(db, person, "shop-a", True)
            db.commit()
            return "blocked"

    failures = []
    for n, person in enumerate(people[1:]):
        ref = f"sub-race-{n}"
        results = _together(6, lambda i: block(person) if i == 0 else grant(person, ref))
        with Session() as db:
            row = db.get(PhoneVisibilityGrant, (person, "shop", "shop-a"))
            served = cv.contacts(db, shop_id="shop-a", masked=[], full=[(person, ref)])
        bad = [r for r in results if isinstance(r, Exception)]
        if bad or row is None or row.state != "blocked" or served[0]["phone"] is not None \
                or not set(results) <= {"blocked", cv.ST_GRANTED, cv.ST_BLOCKED}:
            failures.append({"round": n, "results": [repr(r) for r in results], "state": getattr(row, "state", None)})
    assert not failures, failures[:5]
    eng.dispose()


# ----------------------------- the four one-row-only backstops (unique partial indexes) -----------------------------

BACKSTOPS = ("uq_role_apps_one_pending", "uq_deletion_requests_one_pending", "uq_property_images_one_main",
             "uq_sf_calls_one_live")


def _backstops(sep) -> list:
    with create_engine(sep.admin_url).connect() as c:
        return [tuple(r) for r in c.execute(text("SELECT indexname, tablename, indexdef FROM pg_indexes "
                                                 "WHERE indexname = ANY(:n) ORDER BY 1"), {"n": list(BACKSTOPS)})]


def test_a_fresh_install_has_the_four_backstops(fresh_separated):
    sep = fresh_separated()
    found = _backstops(sep)
    assert [name for name, _t, _d in found] == sorted(BACKSTOPS)
    defs = {name: definition for name, _t, definition in found}
    assert all(d.startswith("CREATE UNIQUE INDEX") for d in defs.values())
    assert "(applicant_id, role_requested)" in defs["uq_role_apps_one_pending"] and "pending" in defs[
        "uq_role_apps_one_pending"]
    assert "(target_user_id)" in defs["uq_deletion_requests_one_pending"]
    assert "(property_id)" in defs["uq_property_images_one_main"] and "WHERE is_main" in defs[
        "uq_property_images_one_main"]
    assert "(conversation_id)" in defs["uq_sf_calls_one_live"] and "ringing" in defs["uq_sf_calls_one_live"]


def test_the_upgrade_resolves_existing_duplicates_keeping_the_oldest_then_installs_the_backstops(fresh_separated):
    from datetime import timedelta

    from sqlalchemy.exc import IntegrityError

    from PE.weespas.models.deletion_request import DeletionRequest
    from PE.weespas.models.property import Property, PropertyCategory, PropertyImage, PropertyListingType
    from PE.weespas.models.role_application import RoleApplication
    from PE.weespas.shopfloor import models as sf

    fresh, upgraded = fresh_separated(), fresh_separated()
    u0, u1, u2 = _users(upgraded, 3)
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    at = lambda minutes: t0 + timedelta(minutes=minutes)                        # noqa: E731
    admin = create_engine(upgraded.admin_url)
    with admin.begin() as c:                                 # … as the previous release left the database
        for index in BACKSTOPS:
            c.execute(text(f"DROP INDEX {index}"))
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
        remove_m17_objects(c)                                    # (2026-12-24) the later revisions' objects too
    tag = uuid.uuid4().hex[:6]
    with sessionmaker(bind=admin)() as db:                   # the duplicates an unguarded writer could have left
        db.add_all([
            # u0 applied for 'agent' three times while one was pending; one older application was approved
            RoleApplication(id="ra-old-approved", applicant_id=u0, role_requested="agent", message="m",
                            status="approved", created_at=at(0)),
            RoleApplication(id="ra-1", applicant_id=u0, role_requested="agent", message="first", created_at=at(1)),
            RoleApplication(id="ra-2", applicant_id=u0, role_requested="agent", message="second", created_at=at(2)),
            RoleApplication(id="ra-3", applicant_id=u0, role_requested="agent", message="third", created_at=at(3)),
            RoleApplication(id="ra-staff", applicant_id=u0, role_requested="staff", message="other role",
                            created_at=at(4)),
            RoleApplication(id="ra-u1", applicant_id=u1, role_requested="agent", message="another person",
                            created_at=at(5)),
            # two pending deletion requests for u0; two whose target is already erased (NULL): not duplicates
            DeletionRequest(id="dr-1", target_user_id=u0, requested_by_id=u2, reason="first", created_at=at(1)),
            DeletionRequest(id="dr-2", target_user_id=u0, requested_by_id=u2, reason="second", created_at=at(2)),
            DeletionRequest(id="dr-done", target_user_id=u0, requested_by_id=u2, reason="old", status="rejected",
                            created_at=at(0)),
            DeletionRequest(id="dr-null-1", target_user_id=None, requested_by_id=u2, reason="erased a",
                            created_at=at(3)),
            DeletionRequest(id="dr-null-2", target_user_id=None, requested_by_id=u2, reason="erased b",
                            created_at=at(4)),
            DeletionRequest(id="dr-u1", target_user_id=u1, requested_by_id=u2, reason="single", created_at=at(5)),
        ])
        cat = PropertyCategory(id=f"cat-{tag}", name=f"Backstop {tag}", slug=f"backstop-{tag}")
        db.add(cat)
        db.flush()
        db.add_all([Property(id=f"prop-a-{tag}", title="Two main images", price=1,
                             listing_type=PropertyListingType.RENT, category_id=cat.id),
                    Property(id=f"prop-b-{tag}", title="One main image", price=1,
                             listing_type=PropertyListingType.RENT, category_id=cat.id)])
        db.flush()
        db.add_all([
            PropertyImage(id="img-a1", property_id=f"prop-a-{tag}", url="/uploads/images/a1.webp", is_main=True,
                          order=1, created_at=at(1)),
            PropertyImage(id="img-a2", property_id=f"prop-a-{tag}", url="/uploads/images/a2.webp", is_main=True,
                          order=0, created_at=at(2)),
            PropertyImage(id="img-a3", property_id=f"prop-a-{tag}", url="/uploads/images/a3.webp", is_main=False,
                          order=2, created_at=at(3)),
            PropertyImage(id="img-b1", property_id=f"prop-b-{tag}", url="/uploads/images/b1.webp", is_main=True,
                          order=0, created_at=at(1)),
        ])
        db.add_all([sf.Conversation(id="conv-1", shop_id="shop-x", customer_user_id=u0),
                    sf.Conversation(id="conv-2", shop_id="shop-x", customer_user_id=u1)])
        db.flush()
        ring = at(600)
        db.add_all([
            sf.Call(id="call-1", conversation_id="conv-1", shop_id="shop-x", customer_user_id=u0,
                    state="ringing", created_at=at(1), ring_expires_at=ring),
            sf.Call(id="call-2", conversation_id="conv-1", shop_id="shop-x", customer_user_id=u0,
                    state="connected", created_at=at(2), ring_expires_at=ring),
            sf.Call(id="call-3", conversation_id="conv-1", shop_id="shop-x", customer_user_id=u0,
                    state="ended", created_at=at(0), ring_expires_at=ring, ended_at=at(0), ended_by="customer"),
            sf.Call(id="call-4", conversation_id="conv-2", shop_id="shop-x", customer_user_id=u1,
                    state="accepted", created_at=at(1), ring_expires_at=ring),
        ])
        db.commit()
    counts_before = {}
    with admin.connect() as c:
        for table in ("role_applications", "deletion_requests", "property_images", "sf_calls"):
            counts_before[table] = c.execute(text(f"SELECT count(*) FROM {table}")).scalar()

    r = _migrate(upgraded, "upgrade")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    assert _backstops(upgraded) == _backstops(fresh)                      # the same four indexes as a fresh install
    with admin.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == TREE_HEAD
        assert P.audit(c, upgraded.model) == []
        for table, n in counts_before.items():                            # nothing was deleted
            assert c.execute(text(f"SELECT count(*) FROM {table}")).scalar() == n, table
        apps = {r[0]: (r[1], r[2], r[3] is not None) for r in c.execute(text(
            "SELECT id, status, review_note, reviewed_at FROM role_applications"))}
        assert apps["ra-1"] == ("pending", None, False)                   # the OLDEST pending one is kept
        for later in ("ra-2", "ra-3"):
            assert apps[later][0] == "rejected" and "duplicate of an earlier pending application" in apps[later][1]
            assert apps[later][2] is True
        assert apps["ra-staff"][0] == "pending" and apps["ra-u1"][0] == "pending"
        assert apps["ra-old-approved"][0] == "approved"
        dels = {r[0]: (r[1], r[2]) for r in c.execute(text("SELECT id, status, review_note FROM deletion_requests"))}
        assert dels["dr-1"] == ("pending", None)
        assert dels["dr-2"][0] == "rejected" and "duplicate of an earlier pending deletion request" in dels["dr-2"][1]
        assert dels["dr-null-1"][0] == dels["dr-null-2"][0] == dels["dr-u1"][0] == "pending"
        assert dels["dr-done"] == ("rejected", None)
        mains = dict(c.execute(text("SELECT id, is_main FROM property_images")).all())
        assert mains == {"img-a1": True, "img-a2": False, "img-a3": False, "img-b1": True}
        calls = {r[0]: tuple(r[1:]) for r in c.execute(text(
            "SELECT id, state, ended_by, end_reason, ended_at IS NOT NULL FROM sf_calls"))}
        assert calls["call-1"] == ("ringing", None, None, False)          # the oldest live call is kept
        assert calls["call-2"] == ("failed", "system", "duplicate-live-call", True)
        assert calls["call-3"][:2] == ("ended", "customer") and calls["call-4"][0] == "accepted"
    assert _boot(upgraded).returncode == 0

    # the backstops hold against a writer that bypasses the application's locks
    with sessionmaker(bind=admin)() as db:
        for row in (RoleApplication(applicant_id=u0, role_requested="agent", message="again"),
                    DeletionRequest(target_user_id=u0, requested_by_id=u2, reason="again"),
                    PropertyImage(property_id=f"prop-a-{tag}", url="/uploads/images/a9.webp", is_main=True),
                    sf.Call(conversation_id="conv-1", shop_id="shop-x", customer_user_id=u0, state="ringing",
                            created_at=at(9), ring_expires_at=at(600))):
            db.add(row)
            try:
                db.commit()
                raise AssertionError(f"a second {type(row).__name__} was accepted")
            except IntegrityError as exc:
                db.rollback()
                assert any(name in str(exc.orig) for name in BACKSTOPS), str(exc.orig)[:200]
        # … and admit what they must: another role, an erased target, a non-main image, a call after the live one ended
        db.add_all([RoleApplication(applicant_id=u1, role_requested="staff", message="fine"),
                    DeletionRequest(target_user_id=None, requested_by_id=u2, reason="fine"),
                    PropertyImage(property_id=f"prop-a-{tag}", url="/uploads/images/a8.webp", is_main=False)])
        db.execute(text("UPDATE sf_calls SET state = 'ended', ended_at = now(), ended_by = 'customer' "
                        "WHERE id = 'call-1'"))
        db.add(sf.Call(conversation_id="conv-1", shop_id="shop-x", customer_user_id=u0, state="ringing",
                       created_at=at(10), ring_expires_at=at(600)))
        db.commit()

    # idempotent: the same revision again resolves nothing more and keeps the indexes
    with admin.begin() as c:
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
        remove_m17_objects(c)                                    # (2026-12-24) the later revisions' objects too
        snapshot = [tuple(r) for r in c.execute(text("SELECT id, status FROM role_applications ORDER BY id"))]
    r = _migrate(upgraded, "upgrade")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    with admin.connect() as c:
        assert [tuple(r) for r in c.execute(text("SELECT id, status FROM role_applications ORDER BY id"))] == snapshot
    assert _backstops(upgraded) == _backstops(fresh)
    admin.dispose()
