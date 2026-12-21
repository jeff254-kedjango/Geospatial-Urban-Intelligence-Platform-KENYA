"""What an uploaded evidence file IS — decided from its bytes, never from what the client says.

    sniff(data)        the media type from the leading bytes (JPEG, PNG, PDF) or a UTF-8 text without NUL (CSV); None
    sha256(data)       the hex digest of the bytes as received (05 §6.9: recorded at upload)
    jpeg_gps(data)     (lon, lat) from the EXIF GPS IFD of a JPEG, or None — a malformed or absent block is None, never
                       a guess. PNG positions (eXIf chunk) are not read: such a photo has no position (``no_gps``).
"""
from __future__ import annotations

import hashlib
import struct
from typing import Optional


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sniff(data: bytes) -> Optional[str]:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data and b"\x00" not in data:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return "text/csv"
    return None


def jpeg_gps(data: bytes) -> Optional[tuple[float, float]]:
    if not data.startswith(b"\xff\xd8"):
        return None
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker in (0xD9, 0xDA):              # end of image / start of scan: no EXIF before the image data
            return None
        seglen = int.from_bytes(data[i + 2:i + 4], "big")
        if seglen < 2 or i + 2 + seglen > n:
            return None
        if marker == 0xE1 and data[i + 4:i + 10] == b"Exif\x00\x00":
            try:
                return _tiff_gps(data[i + 10:i + 2 + seglen])
            except (struct.error, ValueError, ZeroDivisionError, IndexError):
                return None
        i += 2 + seglen
    return None


def _tiff_gps(t: bytes) -> Optional[tuple[float, float]]:
    if t[:2] == b"II":
        e = "<"
    elif t[:2] == b"MM":
        e = ">"
    else:
        return None
    if struct.unpack(e + "H", t[2:4])[0] != 42:
        return None
    ifd0 = struct.unpack(e + "I", t[4:8])[0]

    def entries(off: int) -> dict:
        count = struct.unpack(e + "H", t[off:off + 2])[0]
        if count > 512:
            raise ValueError("implausible IFD")
        out = {}
        for k in range(count):
            p = off + 2 + 12 * k
            tag, typ, cnt = struct.unpack(e + "HHI", t[p:p + 8])
            out[tag] = (typ, cnt, t[p + 8:p + 12])
        return out

    gps_ptr = entries(ifd0).get(0x8825)
    if gps_ptr is None:
        return None
    g = entries(struct.unpack(e + "I", gps_ptr[2])[0])

    def ref(tag: int) -> Optional[str]:
        v = g.get(tag)
        return v[2][:1].decode("ascii", "replace") if v and v[0] == 2 else None

    def dms(tag: int) -> Optional[float]:
        v = g.get(tag)
        if not v or v[0] != 5 or v[1] != 3:      # RATIONAL × 3
            return None
        off = struct.unpack(e + "I", v[2])[0]
        nums = struct.unpack(e + "6I", t[off:off + 24])
        d, m, s = (nums[0] / nums[1], nums[2] / nums[3], nums[4] / nums[5])
        return d + m / 60.0 + s / 3600.0

    lat, lon, lat_ref, lon_ref = dms(2), dms(4), ref(1), ref(3)
    if lat is None or lon is None or lat_ref not in ("N", "S") or lon_ref not in ("E", "W"):
        return None
    lat, lon = (-lat if lat_ref == "S" else lat), (-lon if lon_ref == "W" else lon)
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lon, lat


def jpeg_with_gps(lon: Optional[float], lat: Optional[float], *, body: bytes = b"synthetic") -> bytes:
    """A small SYNTHETIC JPEG-framed file carrying an EXIF GPS block (tests and the development pathway's fixtures only:
    it is not a photograph). lon / lat None: no EXIF at all."""
    soi, eoi = b"\xff\xd8", b"\xff\xd9"
    comment = b"\xff\xfe" + (len(body) + 2).to_bytes(2, "big") + body
    if lon is None or lat is None:
        return soi + comment + eoi

    def rat3(v: float) -> bytes:
        v = abs(v)
        d = int(v)
        m = int((v - d) * 60)
        s = round(((v - d) * 60 - m) * 60 * 10000)
        return struct.pack(">6I", d, 1, m, 1, s, 10000)
    # TIFF (big endian): header 8, IFD0 at 8 with 1 entry (GPS pointer) = 2 + 12 + 4 = 18 → GPS IFD at 26 with 4 entries
    # = 2 + 48 + 4 = 54 → rationals at 80 (lat) and 104 (lon)
    tiff = b"MM" + struct.pack(">HI", 42, 8)
    tiff += struct.pack(">H", 1) + struct.pack(">HHII", 0x8825, 4, 1, 26) + struct.pack(">I", 0)
    gps = struct.pack(">H", 4)
    gps += struct.pack(">HHI", 1, 2, 2) + (b"N" if lat >= 0 else b"S") + b"\x00\x00\x00"
    gps += struct.pack(">HHII", 2, 5, 3, 80)
    gps += struct.pack(">HHI", 3, 2, 2) + (b"E" if lon >= 0 else b"W") + b"\x00\x00\x00"
    gps += struct.pack(">HHII", 4, 5, 3, 104)
    gps += struct.pack(">I", 0)
    tiff += gps + rat3(lat) + rat3(lon)
    app1 = b"Exif\x00\x00" + tiff
    return soi + b"\xff\xe1" + (len(app1) + 2).to_bytes(2, "big") + app1 + comment + eoi
