"""Hardening round 2026-12-22 (weespas-hunt): listing images and avatars — hostile input, partial failure and
simultaneous uploads, through the real routes on a throwaway PostgreSQL and a private media directory.

INVARIANTS
  * the bytes of an "image" upload ARE an image of an accepted format, within a pixel bound — decided on the header,
    at the door and again in the worker, before anything is decoded (a 10 MB PNG can declare 80 megapixels);
  * every file under the media root belongs to a committed row: a batch that is refused, or whose commit fails,
    leaves nothing behind;
  * a listing has ONE main image and distinct positions, however many uploads arrive together;
  * simultaneous avatar uploads end with the row naming a file that exists, and a transcode that finished late
    never brings an older picture back.
"""
from __future__ import annotations

import io
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from PE.weespas.core.database import get_authority_db, get_db
from PE.weespas.main import app
from PE.weespas.middleware.admission import AdmissionLimit
from PE.weespas.models.property import PropertyImage
from PE.weespas.models.user import User, UserRole
from PE.weespas.routers import me as me_router, media as media_router
from PE.weespas.services import image_processing, session_service
from PE.weespas.services.auth_service import create_access_token
from tests.auth_helpers import make_user
from tests.building_identity_helpers import make_agent, make_listing

API = "/api/v1"


def _png(size=(32, 32), mode="RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size).save(out, format="PNG")
    return out.getvalue()


# 9000 x 9000 = 81 megapixels in ~10 kB of PNG: ~243 MB once converted to RGB. Under Pillow's own warning
# threshold (89 MP), so nothing but an explicit bound stops it.
BOMB = _png((9000, 9000), "1")


@pytest.fixture
def world(pg, auth_redis, tmp_path, monkeypatch):
    _, _, SM = pg

    def _override():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    app.dependency_overrides[get_authority_db] = _override
    images, avatars = tmp_path / "images", tmp_path / "avatars"
    images.mkdir()
    avatars.mkdir()
    monkeypatch.setattr(media_router, "IMAGE_DIR", images)
    monkeypatch.setattr(me_router, "AVATAR_DIR", avatars)
    monkeypatch.setattr(image_processing, "SessionLocal", SM)
    if app.middleware_stack is None:
        app.middleware_stack = app.build_middleware_stack()
    layer = app.middleware_stack
    while layer is not None and not isinstance(layer, AdmissionLimit):
        layer = getattr(layer, "app", None)
    saved, layer.max_inflight = layer.max_inflight, 64     # all the actors inside the application at once
    with SM() as db:
        agent = make_agent(db)
        user = make_user(db, role=UserRole.AGENT, roles=["agent"])
        user.agent_id = agent.id
        db.commit()
        listing = make_listing(db, agent=agent).id
        sid = session_service.create_session(db, user.id, user_agent="h16-media").id
        headers = {"Authorization": f"Bearer {create_access_token(user.id, 'agent', int(user.auth_epoch or 0), sid)}"}
        uid = user.id
    try:
        yield dict(SM=SM, headers=headers, listing=listing, uid=uid, images=images, avatars=avatars)
    finally:
        layer.max_inflight = saved
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_authority_db, None)


def _together(n, fn):
    barrier = threading.Barrier(n, timeout=120)

    def run(i):
        barrier.wait()
        return fn(i)

    with ThreadPoolExecutor(n) as pool:
        return [f.result() for f in [pool.submit(run, i) for i in range(n)]]


def _upload(client, w, files):
    return client.post(f"{API}/properties/{w['listing']}/images", headers=w["headers"],
                       files=[("files", (name, data, ctype)) for name, data, ctype in files])


def _files(directory) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_a_file_that_is_not_an_accepted_image_is_refused_and_nothing_is_stored(world):
    w = world
    client = TestClient(app, raise_server_exceptions=False)
    for label, data in (("not an image at all", b"<?php echo 'x'; ?>" * 100),
                        ("a decompression bomb (81 MP in 10 kB)", BOMB),
                        ("another format under an accepted name", _gif())):
        r = _upload(client, w, [("photo.png", data, "image/png")])
        assert r.status_code == 400, f"{label}: {r.status_code} {r.text[:200]}"
    assert _files(w["images"]) == []
    with w["SM"]() as db:
        assert db.query(PropertyImage).count() == 0


def _gif() -> bytes:
    out = io.BytesIO()
    Image.new("P", (8, 8)).save(out, format="GIF")
    return out.getvalue()


def test_a_refused_batch_leaves_no_file_behind(world):
    """Two good images, then a bad one: the request is refused as a whole — no row, and no file of it either
    (the two good files used to stay on disk for ever: public under /uploads, referenced by nothing)."""
    w = world
    client = TestClient(app, raise_server_exceptions=False)
    r = _upload(client, w, [("a.png", _png(), "image/png"), ("b.png", _png(), "image/png"),
                            ("c.png", b"not an image", "image/png")])
    assert r.status_code == 400, r.text
    assert _files(w["images"]) == [], "files of a refused upload were left under the media root"
    r = _upload(client, w, [("a.png", _png(), "image/png"), ("b.txt", b"x", "text/plain")])
    assert r.status_code == 400
    assert _files(w["images"]) == []


def test_a_very_long_file_name_is_stored_truncated_not_an_error_with_an_orphan(world):
    w = world
    client = TestClient(app, raise_server_exceptions=False)
    r = _upload(client, w, [("n" * 300 + ".png", _png(), "image/png")])
    assert r.status_code == 201, r.text
    with w["SM"]() as db:
        row = db.query(PropertyImage).one()
        assert len(row.original_filename) == 255
    assert len(_files(w["images"])) == 1


def test_simultaneous_uploads_give_one_main_image_and_distinct_positions(world):
    w = world
    client = TestClient(app, raise_server_exceptions=False)
    answers = _together(10, lambda i: _upload(client, w, [(f"{i}-a.png", _png(), "image/png"),
                                                          (f"{i}-b.png", _png(), "image/png")]))
    assert [r.status_code for r in answers] == [201] * 10, [r.text[:120] for r in answers if r.status_code != 201]
    with w["SM"]() as db:
        rows = db.query(PropertyImage).filter(PropertyImage.property_id == w["listing"]).all()
    assert len(rows) == 20
    assert sum(1 for r in rows if r.is_main) == 1, f"{sum(1 for r in rows if r.is_main)} main images"
    assert sorted(r.order for r in rows) == list(range(20)), sorted(r.order for r in rows)
    assert len(_files(w["images"])) == 20


def test_the_worker_refuses_to_decode_what_the_door_would_refuse(world, tmp_path):
    """A file written by an older release (or by hand) reaches the worker without passing the door."""
    refused = getattr(image_processing, "ImageRefused", Exception)
    bomb = tmp_path / "bomb.png"
    bomb.write_bytes(BOMB)
    with pytest.raises(refused):
        image_processing._optimize_one(str(bomb))
    assert not bomb.with_suffix(".webp").exists()
    eps = tmp_path / "picture.png"
    eps.write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n")
    with pytest.raises(refused):
        image_processing._optimize_one(str(eps))


def test_simultaneous_avatar_uploads_end_on_a_file_that_exists(world):
    w = world
    client = TestClient(app, raise_server_exceptions=False)
    for _ in range(5):
        answers = _together(8, lambda i: client.post(f"{API}/me/avatar", headers=w["headers"],
                                                     files={"file": (f"me-{i}.png", _png(), "image/png")}))
        assert [r.status_code for r in answers] == [201] * 8, [r.text[:120] for r in answers if r.status_code != 201]
        with w["SM"]() as db:
            avatar = db.get(User, w["uid"]).avatar
        name = avatar.rsplit("/", 1)[-1]
        assert _files(w["avatars"]) == [name], f"the row names {name}; on disk: {_files(w['avatars'])}"


def test_a_transcode_that_finishes_late_does_not_bring_the_older_avatar_back(world):
    w = world
    client = TestClient(app, raise_server_exceptions=False)
    first = client.post(f"{API}/me/avatar", headers=w["headers"], files={"file": ("one.png", _png(), "image/png")})
    old_source = w["avatars"] / first.json()["url"].rsplit("/", 1)[-1]
    kept = old_source.read_bytes()
    second = client.post(f"{API}/me/avatar", headers=w["headers"], files={"file": ("two.png", _png(), "image/png")})
    assert first.status_code == second.status_code == 201
    old_source.write_bytes(kept)                           # the worker had the first upload's file open
    assert image_processing.process_avatar_image.run(str(old_source), w["uid"]) == "superseded"
    with w["SM"]() as db:
        assert db.get(User, w["uid"]).avatar == second.json()["url"]
    # the current upload's own transcode still applies
    current = w["avatars"] / second.json()["url"].rsplit("/", 1)[-1]
    assert image_processing.process_avatar_image.run(str(current), w["uid"]) == "ok"
    with w["SM"]() as db:
        assert db.get(User, w["uid"]).avatar.endswith(".webp")
