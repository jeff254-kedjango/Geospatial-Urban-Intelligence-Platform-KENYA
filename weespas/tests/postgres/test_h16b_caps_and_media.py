"""Hardening round 2026-12-22 (weespas-followup, item 8): caps that hold under simultaneous requests, and public
pictures that carry no location — through the real routes on a throwaway PostgreSQL, a real Redis and a private
media directory.

INVARIANTS
  * an account holds at most 25 saved searches — also when twenty requests arrive at one below the cap at the same
    instant (count-then-insert let them all in); the per-listing document cap: test_h16b_document_cap.py;
  * an account uploads at most TRADE_MEDIA_DAILY_IMAGES trade images a day — reserved atomically, so twenty
    simultaneous uploads at one below the allowance admit exactly one; a refused upload gives its reservation back;
  * a file under /uploads that came through a listing-image, trade-image or avatar upload carries no EXIF (GPS,
    device, time), XMP, IPTC, comment or trailer: the upload as it arrived is never written to disk.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from PE.weespas.core.config import settings
from PE.weespas.main import app
from PE.weespas.models.saved_search import SavedSearch
from PE.weespas.routers import media as media_router
from PE.weespas.services import entitlement_service as ent

from tests.h16b_images import jpeg_with_everything, metadata_left, plain_png, png_with_metadata, webp_with_metadata
from .test_h16_media_uploads import API, _together, _upload, world  # noqa: F401  (world: fixture)

ACTORS = 20


@pytest.fixture
def w(world, tmp_path, monkeypatch, auth_redis_url):  # noqa: F811
    from redis import Redis
    url, _owned = auth_redis_url
    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2, max_connections=64)
    monkeypatch.setattr(ent, "redis_client", client)
    monkeypatch.setattr(ent, "_redis", lambda: client)
    trade = tmp_path / "trade-images"
    trade.mkdir()
    monkeypatch.setattr(media_router, "TRADE_IMAGE_DIR", trade)
    monkeypatch.setenv("PRIVATE_DOCUMENT_DIR", str(tmp_path / "private_documents"))
    world["trade"] = trade
    world["client"] = TestClient(app)
    yield world
    client.close()


# ---- caps under simultaneous requests ------------------------------------------------------------------------------------

def test_twenty_simultaneous_saved_searches_at_one_below_the_cap_admit_exactly_one(w):
    from PE.weespas.routers.saved_searches import MAX_PER_USER
    with w["SM"]() as db:
        db.add_all([SavedSearch(user_id=w["uid"], name=f"preset {n}", filters="{}") for n in range(MAX_PER_USER - 1)])
        db.commit()

    def create(i):
        return w["client"].post(f"{API}/me/saved-searches", headers=w["headers"],
                                json={"name": f"parallel {i}", "filters": {"city": "Nairobi"}}).status_code
    codes = sorted(_together(ACTORS, create))
    with w["SM"]() as db:
        held = db.query(SavedSearch).filter_by(user_id=w["uid"]).count()
    assert held == MAX_PER_USER, f"{held} saved searches for a cap of {MAX_PER_USER}: {codes}"
    assert codes == [201] + [409] * (ACTORS - 1), codes


def test_twenty_simultaneous_trade_uploads_at_one_below_the_daily_allowance_admit_exactly_one(w, monkeypatch):
    monkeypatch.setattr(settings, "trade_media_daily_images", 5)
    png = plain_png()

    def upload(i, count=1):
        return w["client"].post(f"{API}/media/trade", headers=w["headers"],
                                files=[("images", (f"p{i}-{n}.png", png, "image/png")) for n in range(count)])
    assert upload(0, count=4).status_code == 201                 # 4 of today's 5
    over = upload(1, count=2)                                    # 2 more do not fit: all or nothing
    assert over.status_code == 429 and over.json()["detail"]["code"] == "daily_upload_limit"
    assert over.headers.get("retry-after") and len(list(w["trade"].iterdir())) == 4

    answers = _together(ACTORS, upload)
    codes = sorted(r.status_code for r in answers)
    assert codes == [201] + [429] * (ACTORS - 1), codes
    assert len(list(w["trade"].iterdir())) == 5, "more files than the day's allowance are stored"


def test_a_refused_trade_upload_gives_its_reservation_back(w, monkeypatch):
    monkeypatch.setattr(settings, "trade_media_daily_images", 3)
    post = lambda files: w["client"].post(f"{API}/media/trade", headers=w["headers"], files=files)  # noqa: E731
    refused = post([("images", ("ok.png", plain_png(), "image/png")),
                    ("images", ("not-an-image.png", b"<html>not a picture</html>", "image/png"))])
    assert refused.status_code == 400 and list(w["trade"].iterdir()) == []
    assert post([("images", (f"{n}.png", plain_png(), "image/png")) for n in range(3)]).status_code == 201


# ---- no location in a public picture ---------------------------------------------------------------------------------------

def _stored(directory):
    return [p.read_bytes() for p in sorted(directory.iterdir())]


def test_a_trade_image_is_stored_without_its_location_and_only_that_file_exists(w):
    source = jpeg_with_everything()
    assert "GPS IFD" in metadata_left(source) and len(metadata_left(source)) >= 6     # the fixture really has it all
    r = w["client"].post(f"{API}/media/trade", headers=w["headers"], files=[
        ("images", ("shopfront.jpg", source, "image/jpeg")),
        ("images", ("menu.png", png_with_metadata(), "image/png")),
        ("images", ("counter.webp", webp_with_metadata(), "image/webp"))])
    assert r.status_code == 201, r.text
    files = _stored(w["trade"])
    assert len(files) == 3, "something besides the cleaned pictures was written"
    for data in files:
        assert metadata_left(data) == [], f"a public trade image still carries {metadata_left(data)}"
    # served under /uploads: what the URL names IS the cleaned file
    for item in r.json()["images"]:
        name = item["url"].rsplit("/", 1)[-1]
        assert metadata_left((w["trade"] / name).read_bytes()) == [] and item["file_size"] == (w["trade"] / name).stat().st_size


def test_a_trade_upload_that_is_not_an_image_or_too_large_is_refused_and_nothing_is_stored(w, monkeypatch):
    post = lambda files: w["client"].post(f"{API}/media/trade", headers=w["headers"], files=files)  # noqa: E731
    assert post([("images", ("x.png", b"\x89PNG\r\n\x1a\n" + b"not really", "image/png"))]).status_code == 400
    assert post([("images", ("x.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/webp"))]).status_code == 400
    monkeypatch.setattr(media_router, "MAX_IMAGE_SIZE", 64)
    assert post([("images", ("big.png", plain_png((64, 64)), "image/png"))]).status_code == 413
    videos = w["trade"].parent / "trade-videos"
    videos.mkdir()
    monkeypatch.setattr(media_router, "TRADE_VIDEO_DIR", videos)
    assert post([("video", ("clip.mp4", b"<html>not a video</html>" * 4, "video/mp4"))]).status_code == 400
    assert list(w["trade"].iterdir()) == [] and list(videos.iterdir()) == []


def test_a_listing_image_and_an_avatar_are_stored_without_their_location(w):
    source = jpeg_with_everything()
    r = _upload(w["client"], w, [("front.jpg", source, "image/jpeg"), ("plan.png", png_with_metadata(), "image/png")])
    assert r.status_code == 201, r.text
    for data in _stored(w["images"]):
        assert metadata_left(data) == [], f"a public listing image still carries {metadata_left(data)}"
    assert len(list(w["images"].iterdir())) == 2

    r = w["client"].post(f"{API}/me/avatar", headers=w["headers"], files={"file": ("me.jpg", source, "image/jpeg")})
    assert r.status_code in (200, 201), r.text
    stored = _stored(w["avatars"])
    assert stored and all(metadata_left(data) == [] for data in stored)
