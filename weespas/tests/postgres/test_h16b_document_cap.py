"""Hardening round 2026-12-22 (weespas-followup, item 8): the per-listing document cap holds under simultaneous uploads.

A listing holds at most PROPERTY_DOCUMENT_MAX_PER_LISTING documents. The upload counted the listing's documents and
then inserted: twenty uploads arriving at one below the cap each counted "room for one" and all were stored. The
count and the insert are now made under the listing's row lock (FOR NO KEY UPDATE, held to the commit).

PostgreSQL with the documents' row security, as the API credential (the role-separated database of
test_property_document_events_guard.py); every request has its own database session and its own copy of the caller;
twenty real threads released by one barrier. Synthetic listing and files.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.user import User
from PE.weespas.services.auth_service import get_current_user, get_current_user_optional

from tests.property_document_helpers import PDF
from .test_h16_weespas_races import _admission_limit
from .test_privilege_separation import fresh_separated  # noqa: F401  (fixture)
from .test_property_document_events_guard import own_world  # noqa: F401  (fixture)

ACTORS = 20


def test_twenty_simultaneous_document_uploads_at_one_below_the_cap_admit_exactly_one(own_world, monkeypatch):  # noqa: F811
    w = own_world
    cap = 3
    monkeypatch.setattr(settings, "property_document_max_per_listing", cap)
    for n in range(cap - 1):
        w.upload("private", title=f"plan {n}")
    url = w.url()
    owner_id = w.owner_id

    # from here on: one session per request (the fixture's single shared session cannot serve parallel requests)
    engine = create_engine(w.sep.url(w.sep.app), pool_size=ACTORS, max_overflow=ACTORS)
    Session = sessionmaker(bind=engine, autoflush=False)

    def _db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    def _user(session=Depends(get_db)) -> User:
        return session.get(User, owner_id)

    saved = {dep: app.dependency_overrides.get(dep) for dep in (get_db, get_current_user, get_current_user_optional)}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _user
    app.dependency_overrides[get_current_user_optional] = _user
    admission = _admission_limit()
    inflight, admission.max_inflight = admission.max_inflight, 4 * ACTORS      # all twenty inside the application
    barrier = threading.Barrier(ACTORS, timeout=120)

    def upload(i):
        client = TestClient(app)
        barrier.wait()
        return client.post(url, data={"kind": "floor_plan", "visibility": "private", "acknowledged": "true",
                                      "title": f"parallel {i}"},
                           files={"file": (f"plan-{i}.pdf", PDF, "application/pdf")})
    try:
        with ThreadPoolExecutor(ACTORS) as pool:
            answers = [f.result() for f in [pool.submit(upload, i) for i in range(ACTORS)]]
    finally:
        admission.max_inflight = inflight
        for dep, value in saved.items():
            if value is None:
                app.dependency_overrides.pop(dep, None)
            else:
                app.dependency_overrides[dep] = value
        engine.dispose()

    codes = sorted(r.status_code for r in answers)
    admin = create_engine(w.sep.admin_url)
    try:
        with admin.connect() as c:
            held = c.execute(text("SELECT count(*) FROM property_documents WHERE property_id = :p AND deleted_at IS NULL"),
                             {"p": w.listing_id}).scalar()
    finally:
        admin.dispose()
    assert held == cap, f"{held} documents on a listing whose cap is {cap}: {codes}"
    assert codes == [201] + [409] * (ACTORS - 1), codes
    refused = next(r for r in answers if r.status_code == 409)
    assert refused.json()["detail"]["code"] == "document_limit_reached"
