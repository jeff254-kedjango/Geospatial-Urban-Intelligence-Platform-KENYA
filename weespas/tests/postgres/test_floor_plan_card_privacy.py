"""The listing card's "Floor plan" label (PRIV-PROP-02) — the server half of its acceptance requirements, on a real
PostgreSQL server under the real role model (the API credential, row-level security forced on the document tables).

The card (weespas-frontend/src/hooks/useFloorPlan.ts) makes exactly two calls when a visitor points at / taps the
label: the list (`GET /properties/{id}/documents`) and, when that names a floor plan this caller may open, the file
(`GET …/documents/{doc}/file`). For every kind of visitor — anonymous, a signed-in user who is not interested, an
interested user (saved the listing), the owner — and every sharing choice — public, interested users only, private,
none — this module checks:

  * the owner's decision is applied (`can_access`): nobody but the owner reaches a private plan; an interested-only
    plan reaches eligible interested users and the owner; a deleted plan reaches nobody;
  * every authorised view is recorded: each list and each file download the card makes is one row of
    `property_document_access_log`, with the caller's principal and account and the outcome (and every refusal);
  * a plan the caller may not have is indistinguishable from no plan at all: the same status, body and headers for
    the list, and for the file the same 404 as a document that never existed.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text

from PE.weespas.models.analytics import Favorite

from tests.building_identity_helpers import make_listing
from tests.property_document_helpers import API, PNG, T0

from .test_privilege_separation import _drop
from .test_property_document_events_guard import _open_world

VOLATILE = {"date", "x-request-id"}


def _upload(w, listing, visibility, *, content=PNG, mime="image/png", title="Ground floor") -> str:
    w.act_as(w.owner)
    r = w.client.post(f"{API}/properties/{listing.id}/documents",
                      data={"kind": "floor_plan", "visibility": visibility, "acknowledged": "true", "title": title},
                      files={"file": ("plan.png", content, mime)})
    assert r.status_code == 201, r.text
    w.settle()
    return r.json()["id"]


@pytest.fixture(scope="module")
def world(pg_cluster, tmp_path_factory):
    mp = pytest.MonkeyPatch()
    w = _open_world(pg_cluster, tmp_path_factory.mktemp("card") / "private_documents", mp)
    try:
        w.clock.set(T0)
        db = w.db
        w.listings = {
            "int": w.listing,
            "pub": make_listing(db, agent=w.owner_agent, title="Public plan"),
            "priv": make_listing(db, agent=w.owner_agent, title="Private plan"),
            "none": make_listing(db, agent=w.owner_agent, title="No plan"),
        }
        w.lid = {k: v.id for k, v in w.listings.items()}
        # an older interested-only plan the owner deleted: still in the owner's list (flagged), nobody's file
        old = _upload(w, w.listings["int"], "interested", title="Old plan")
        w.act_as(w.owner)
        assert w.client.delete(f"{API}/properties/{w.lid['int']}/documents/{old}").status_code == 204
        w.settle()
        w.docs = {"int": _upload(w, w.listings["int"], "interested"), "pub": _upload(w, w.listings["pub"], "public"),
                  "priv": _upload(w, w.listings["priv"], "private"), "deleted": old}
        # the interested user saved the interested and the private listing (World already saved MAIN = "int")
        db.add(Favorite(user_id=w.saver.id, property_id=w.lid["priv"]))
        db.commit()
        w.settle()
        w.users = {"anonymous": None, "user": w.user, "saver": w.saver, "owner": w.owner}
        w.uid = {k: (u.id if u is not None else None) for k, u in w.users.items()}
        w.settle()
        yield w
    finally:
        w.close()
        mp.undo()
        _drop(pg_cluster, w.sep)


def _log_since(w, t0) -> list[tuple]:
    eng = create_engine(w.sep.admin_url)
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text(
                "SELECT principal, actor_user_id, property_id, document_id, action, outcome, detail "
                "FROM property_document_access_log WHERE occurred_at >= :t ORDER BY occurred_at, id"), {"t": t0})]
    finally:
        eng.dispose()


def _now(w):
    eng = create_engine(w.sep.admin_url)
    try:
        with eng.connect() as c:
            return c.execute(text("SELECT clock_timestamp()")).scalar()
    finally:
        eng.dispose()


def _card(w, listing_key: str):
    """Exactly what the card does: the list, then the file of the first floor plan it names (an image first) that is
    not flagged deleted. Returns (what the card can show, the plan's id or None)."""
    lid = w.lid[listing_key]
    r = w.client.get(f"{API}/properties/{lid}/documents")
    assert r.status_code == 200, r.text
    plans = [d for d in r.json() if d["kind"] == "floor_plan" and not d.get("deleted")]
    plan = next((d for d in plans if d["mime_type"].startswith("image/")), plans[0] if plans else None)
    if plan is None:
        w.settle()
        return "none", None
    f = w.client.get(f"{API}/properties/{lid}/documents/{plan['id']}/file")
    assert f.status_code == 200, (listing_key, f.status_code, f.text)
    assert f.headers["content-type"].split(";")[0] == plan["mime_type"]
    w.settle()
    return "plan", plan["id"]


# who → listing → what the card shows: the approved policy, written out independently of the code
EXPECTED = {
    "anonymous": {"pub": "plan", "int": "none", "priv": "none", "none": "none"},
    "user": {"pub": "plan", "int": "none", "priv": "none", "none": "none"},
    "saver": {"pub": "plan", "int": "plan", "priv": "none", "none": "none"},
    "owner": {"pub": "plan", "int": "plan", "priv": "plan", "none": "none"},
}


@pytest.mark.parametrize("who", list(EXPECTED))
def test_the_card_shows_what_the_owner_shares_and_every_view_is_recorded(world, who):
    w = world
    w.act_as(w.users[who])
    t0 = _now(w)
    seen, fetched = {}, {}
    for key in ("pub", "int", "priv", "none"):
        seen[key], fetched[key] = _card(w, key)
    assert seen == EXPECTED[who]
    # the deleted plan is never the one the card fetches (the owner's list names it, flagged)
    assert w.docs["deleted"] not in fetched.values()
    rows = _log_since(w, t0)
    principal = "public" if who == "anonymous" else "user"
    actor = w.uid[who]
    lists = [r for r in rows if r[4] == "list"]
    downloads = [r for r in rows if r[4] == "download"]
    # one list row per card, with the caller and the outcome
    assert sorted(r[2] for r in lists) == sorted(w.lid.values()), lists
    assert all(r[0] == principal and r[1] == actor and r[5] == "allowed" for r in lists), lists
    # one download row per file the card fetched — the document, the caller, the outcome and why it was allowed
    expected_downloads = sorted(doc for doc in fetched.values() if doc)
    assert sorted(r[3] for r in downloads) == expected_downloads, downloads
    assert all(r[0] == principal and r[1] == actor and r[5] == "allowed" for r in downloads), downloads
    if who == "owner":
        assert {r[6] for r in downloads} == {"owner"}
    else:
        assert {r[6] for r in downloads} <= {"public", "interested"}
    shown = {r[2]: r[6] for r in lists}
    if who != "owner":
        assert shown[w.lid["priv"]] == "shown=0" and shown[w.lid["none"]] == "shown=0"


def _answer(w, url):
    r = w.client.get(url)
    w.settle()
    headers = {k.lower(): v for k, v in r.headers.items() if k.lower() not in VOLATILE}
    return r.status_code, r.content, headers


@pytest.mark.parametrize("who", ["anonymous", "user", "saver"])
def test_a_withheld_plan_answers_exactly_like_no_plan(world, who):
    w = world
    w.act_as(w.users[who])
    ghost = str(uuid.uuid4())
    none_list = _answer(w, f"{API}/properties/{w.lid['none']}/documents")
    assert none_list[0] == 200 and none_list[1] == b"[]"
    # private: the list does not mention it; the file is the 404 of a document that does not exist
    assert _answer(w, f"{API}/properties/{w.lid['priv']}/documents") == none_list
    ghost_file = _answer(w, f"{API}/properties/{w.lid['none']}/documents/{ghost}/file")
    assert ghost_file[0] == 404 and ghost_file[1] == b'{"detail":"Document not found"}'
    assert _answer(w, f"{API}/properties/{w.lid['priv']}/documents/{w.docs['priv']}/file") == ghost_file
    assert _answer(w, f"{API}/properties/{w.lid['priv']}/documents/{ghost}/file") == ghost_file
    # a deleted plan: the same
    assert _answer(w, f"{API}/properties/{w.lid['int']}/documents/{w.docs['deleted']}/file") == ghost_file
    if who != "saver":       # interested users only, for a caller who is not an eligible interested user
        assert _answer(w, f"{API}/properties/{w.lid['int']}/documents") == none_list
        assert _answer(w, f"{API}/properties/{w.lid['int']}/documents/{w.docs['int']}/file") == ghost_file


def test_a_refused_file_is_recorded_with_the_caller(world):
    w = world
    w.act_as(w.user)
    t0 = _now(w)
    assert w.client.get(f"{API}/properties/{w.lid['priv']}/documents/{w.docs['priv']}/file").status_code == 404
    w.settle()
    rows = _log_since(w, t0)
    assert ("user", w.uid["user"], w.lid["priv"], w.docs["priv"], "download", "refused",
            "not_found_or_not_permitted") in rows
