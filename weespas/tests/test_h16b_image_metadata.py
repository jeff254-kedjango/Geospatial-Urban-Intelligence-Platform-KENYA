"""Hardening round 2026-12-22 (weespas-followup, item 8): `strip_image_metadata` — the picture, without where it was
taken. The upload doors that use it are proven on PostgreSQL in tests/postgres/test_h16b_caps_and_media.py; this
file proves the function: every metadata carrier is gone, the picture itself is untouched (a JPEG is rewritten
losslessly — the decoded pixels are identical), its orientation and colour profile survive. Synthetic images only.
"""
from __future__ import annotations

import io

import pytest
from PIL import Image, ImageCms

from PE.weespas.services import image_processing as ip

from tests.h16b_images import (
    exif_with_gps, jpeg_with_everything, metadata_left, plain_png, png_with_metadata, webp_with_metadata,
)


def _pixels(data: bytes) -> tuple:
    with Image.open(io.BytesIO(data)) as img:
        img.load()
        return img.mode, img.size, img.tobytes()


def test_the_fixtures_really_carry_what_the_tests_look_for():
    for data in (jpeg_with_everything(), png_with_metadata(), webp_with_metadata()):
        assert "GPS IFD" in metadata_left(data), metadata_left(data)
    assert len(metadata_left(jpeg_with_everything())) >= 7


@pytest.mark.parametrize("orientation", [1, 3, 6, 8])
def test_a_jpeg_loses_every_metadata_carrier_and_not_one_pixel(orientation):
    source = jpeg_with_everything(orientation=orientation)
    cleaned = ip.strip_image_metadata(source)
    assert metadata_left(cleaned) == []
    assert cleaned[:2] == b"\xff\xd8" and cleaned[-2:] == b"\xff\xd9", "the file does not end at its end-of-image marker"
    assert _pixels(cleaned) == _pixels(source), "the picture was re-encoded or damaged"
    with Image.open(io.BytesIO(cleaned)) as img:
        kept = img.getexif().get(0x0112)
    assert kept == (orientation if orientation != 1 else None), "the orientation the picture needs was lost"
    assert len(cleaned) < len(source)
    assert ip.strip_image_metadata(cleaned) == cleaned                      # already clean: unchanged


def test_a_progressive_jpeg_with_a_colour_profile_keeps_its_scans_and_its_profile():
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    out = io.BytesIO()
    img = Image.radial_gradient("L").resize((96, 96)).convert("RGB")
    img.save(out, format="JPEG", progressive=True, quality=85, icc_profile=profile, exif=exif_with_gps(6).tobytes())
    source = out.getvalue()
    cleaned = ip.strip_image_metadata(source)
    assert metadata_left(cleaned) == [] and _pixels(cleaned) == _pixels(source)
    with Image.open(io.BytesIO(cleaned)) as check:
        assert check.info.get("icc_profile") == profile and check.info.get("progressive")


@pytest.mark.parametrize("make, fmt", [(png_with_metadata, "PNG"), (webp_with_metadata, "WEBP")])
def test_png_and_webp_are_rewritten_from_their_pixels_without_metadata(make, fmt):
    source = make()
    cleaned = ip.strip_image_metadata(source)
    assert metadata_left(cleaned) == []
    with Image.open(io.BytesIO(cleaned)) as img:
        assert img.format == fmt and img.size == (40, 30)
        if fmt == "PNG":
            assert img.mode == "RGBA" and img.getpixel((5, 5)) == (30, 200, 30, 128)      # transparency kept


def test_a_picture_without_metadata_is_stored_as_it_is():
    source = plain_png()
    assert ip.strip_image_metadata(source) is source


@pytest.mark.parametrize("data", [b"", b"<html>not a picture</html>", b"\xff\xd8\xff\xe1\x00\x08Exif\x00\x00",
                                  b"GIF89a" + b"\x00" * 32], ids=["empty", "html", "truncated-jpeg", "gif"])
def test_what_is_not_an_accepted_image_is_refused(data):
    with pytest.raises(ip.ImageRefused):
        ip.strip_image_metadata(data)


def test_a_jpeg_whose_structure_cannot_be_followed_is_rewritten_from_its_pixels_or_refused():
    source = jpeg_with_everything()
    eoi = source.index(b"TRAILER-AFTER-EOI") - 2
    broken = source[:eoi] + source[eoi + 2:]                 # the end-of-image marker is missing; the trailer follows
    try:
        cleaned = ip.strip_image_metadata(broken)
    except ip.ImageRefused:
        return
    assert metadata_left(cleaned) == []
