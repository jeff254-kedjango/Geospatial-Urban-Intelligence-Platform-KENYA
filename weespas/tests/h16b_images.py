"""Synthetic images WITH metadata, for the upload-door tests of the 2026-12-22 follow-up round (item 8).
Every picture is generated here (a flat colour); the GPS position is a made-up test value."""
from __future__ import annotations

import io
import struct

from PIL import Image

GPS_MARK = b"SYNTHETIC-GPS-TEST-FIXTURE"
XMP = (b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
       b"<rdf:RDF><rdf:Description exif:GPSLatitude=\"1,17.5S\" SYNTHETIC-XMP-TEST-FIXTURE=\"1\"/></rdf:RDF>"
       b"</x:xmpmeta><?xpacket end=\"w\"?>")


def exif_with_gps(orientation: int = 6) -> Image.Exif:
    exif = Image.Exif()
    exif[0x0112] = orientation                       # Orientation
    exif[0x010F] = "SYNTHETIC-CAMERA-MAKE"           # Make
    exif[0x0132] = "2026:12:22 09:00:00"             # DateTime
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2] = "S", (1.0, 17.0, 30.0)          # GPSLatitudeRef / GPSLatitude  (a test value)
    gps[3], gps[4] = "E", (36.0, 49.0, 0.0)          # GPSLongitudeRef / GPSLongitude
    gps[0x1B] = GPS_MARK                             # GPSProcessingMethod: a marker the tests search for
    return exif


def jpeg_with_everything(size=(64, 48), orientation: int = 6) -> bytes:
    """A JPEG with EXIF (GPS, make, time, orientation), an XMP block, an IPTC / Photoshop block, a comment, and a
    trailer after the end-of-image marker (what a phone's "motion photo" appends)."""
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, format="JPEG", exif=exif_with_gps(orientation).tobytes(),
                                               comment=b"SYNTHETIC-COMMENT-TEST-FIXTURE")
    data = out.getvalue()
    assert data[:2] == b"\xff\xd8"

    def segment(marker: int, payload: bytes) -> bytes:
        return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload
    extra = (segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + XMP)
             + segment(0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x1dSYNTHETIC-IPTC-TEST-FIXTURE"))
    return data[:2] + extra + data[2:] + b"TRAILER-AFTER-EOI-SYNTHETIC-TEST-FIXTURE" * 4


def png_with_metadata(size=(40, 30)) -> bytes:
    from PIL import PngImagePlugin
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "SYNTHETIC-COMMENT-TEST-FIXTURE")
    info.add_itxt("XML:com.adobe.xmp", XMP.decode())
    out = io.BytesIO()
    Image.new("RGBA", size, (30, 200, 30, 128)).save(out, format="PNG", pnginfo=info, exif=exif_with_gps(1).tobytes())
    return out.getvalue()


def webp_with_metadata(size=(40, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (30, 30, 200)).save(out, format="WEBP", exif=exif_with_gps(1).tobytes(), xmp=XMP)
    return out.getvalue()


def plain_png(size=(16, 16)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (1, 2, 3)).save(out, format="PNG")
    return out.getvalue()


MARKERS = (GPS_MARK, b"SYNTHETIC-CAMERA-MAKE", b"SYNTHETIC-XMP-TEST-FIXTURE", b"SYNTHETIC-IPTC-TEST-FIXTURE",
           b"SYNTHETIC-COMMENT-TEST-FIXTURE", b"TRAILER-AFTER-EOI", b"2026:12:22 09:00:00", b"xmpmeta")


def metadata_left(data: bytes) -> list[str]:
    """What of the fixtures' metadata is still in `data` (empty = clean). Raw-byte search AND the decoder's view."""
    found = [m.decode() for m in MARKERS if m in data]
    with Image.open(io.BytesIO(data)) as img:
        exif = img.getexif()
        if exif.get_ifd(0x8825):
            found.append("GPS IFD")
        found.extend(f"exif tag 0x{tag:04x}" for tag in exif if tag != 0x0112)
        if (img.info or {}).get("xmp") or (img.info or {}).get("XML:com.adobe.xmp"):
            found.append("xmp")
    return found
