"""What an uploaded evidence file IS — decided from its bytes, never from what the client says.

    sniff(data)        the media type from the leading bytes (JPEG, PNG, PDF) or a UTF-8 text without NUL (CSV); None
    problem(data, mt)  why the bytes are NOT a well-formed file of that type (None: they are): a truncated or malformed
                       JPEG / PNG / PDF, a text that is not a delimited table. A polyglot is therefore either refused or
                       is — and is stored and served strictly as — the ONE type its leading bytes and structure say.
    examine(data)      (media type, problem) in one call
    sha256(data)       the hex digest of the bytes as received (05 §6.9: recorded at upload)
    jpeg_gps(data)     (lon, lat) from the EXIF GPS IFD of a JPEG, or None — a malformed, ambiguous or absent block is
                       None, never a guess. PNG positions (eXIf chunk) are not read: such a photo has no position
                       (``no_gps``).

EVERY function here is total: for ANY bytes it returns (never raises), in time linear in the length with a small
constant — no recursion, no unbounded loop (the segment / chunk / IFD counts are capped), no allocation beyond a
slice of the input (twin/tests/test_h16_m13_hostile_files.py fuzzes exactly this).
"""
from __future__ import annotations

import collections
import csv
import hashlib
import io
import re
import struct
import zlib
from typing import Optional

MAX_JPEG_SEGMENTS = 1024          # marker segments before the image data; a camera writes a few dozen
MAX_PNG_CHUNKS = 16384            # a 5 MiB PNG in 8 KiB IDAT chunks has ~640
MAX_IFD_ENTRIES = 512
MAX_CSV_FIELD = 131072            # the csv module's own field limit, stated

_PDF_HEAD = re.compile(rb"%PDF-[12]\.[0-9]")
_CSV_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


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


def examine(data: bytes) -> tuple[Optional[str], Optional[str]]:
    media = sniff(data)
    if media is None:
        return None, "the content is not a JPEG, a PNG, a PDF or a CSV text"
    return media, problem(data, media)


def problem(data: bytes, media_type: str) -> Optional[str]:
    try:
        return {"image/jpeg": _jpeg_problem, "image/png": _png_problem, "application/pdf": _pdf_problem,
                "text/csv": _csv_problem}[media_type](data)
    except Exception:                                      # a defect here must refuse the file, never crash a request
        return "the file could not be read"


# ---- JPEG ------------------------------------------------------------------------------------------------------------
def _jpeg_segments(data: bytes):
    """(problem, [(marker, start of payload, end of payload)], offset after the last segment walked). The walk covers
    the marker segments from SOI up to the start of scan (SOS) or the end of image (EOI) and stops there."""
    n = len(data)
    if not data.startswith(b"\xff\xd8"):
        return "it does not start with a JPEG start-of-image marker", [], 0
    segs, i = [], 2
    while True:
        if i + 2 > n:
            return "it is truncated: it ends before the end-of-image marker", segs, i
        if data[i] != 0xFF:
            return "it has bytes that are not a marker segment before the image data", segs, i
        marker = data[i + 1]
        if marker == 0xD9:                                  # EOI with no scan: a marker-only file
            if i + 2 != n:
                return "it has data after its end-of-image marker", segs, i
            return None, segs, i
        if marker in (0x00, 0x01, 0xFF) or 0xD0 <= marker <= 0xD8:
            return "it has a marker that cannot appear before the image data", segs, i
        if i + 4 > n:
            return "it is truncated inside a segment header", segs, i
        seglen = (data[i + 2] << 8) | data[i + 3]
        if seglen < 2 or i + 2 + seglen > n:
            return "a segment length is not valid or runs past the end of the file", segs, i
        if len(segs) >= MAX_JPEG_SEGMENTS:
            return f"it has more than {MAX_JPEG_SEGMENTS} segments before the image data", segs, i
        segs.append((marker, i + 4, i + 2 + seglen))
        i += 2 + seglen
        if marker == 0xDA:                                  # start of scan: entropy-coded data follows, then EOI
            if data.rfind(b"\xff\xd9", i) < 0:
                return "it is truncated: the image data has no end-of-image marker", segs, i
            return None, segs, i


def _jpeg_problem(data: bytes) -> Optional[str]:
    return _jpeg_segments(data)[0]


def jpeg_gps(data: bytes) -> Optional[tuple[float, float]]:
    """(lon, lat) only when the file is a well-formed JPEG carrying exactly ONE EXIF block whose GPS IFD states one
    unambiguous position. Anything else — no block, two blocks, a block that cannot be read — is None."""
    try:
        bad, segs, _ = _jpeg_segments(data)
        if bad is not None:
            return None
        exif = [(a, b) for marker, a, b in segs if marker == 0xE1 and data[a:a + 6] == b"Exif\x00\x00"]
        if len(exif) != 1:
            return None
        return _tiff_gps(data[exif[0][0] + 6:exif[0][1]])
    except Exception:                                      # total by contract; the walk below checks every bound itself
        return None


def _tiff_gps(t: bytes) -> Optional[tuple[float, float]]:
    n = len(t)
    if n < 8:
        return None
    if t[:2] == b"II":
        order = "little"
    elif t[:2] == b"MM":
        order = "big"
    else:
        return None

    def u(off: int, size: int) -> Optional[int]:
        return int.from_bytes(t[off:off + size], order) if 0 <= off and off + size <= n else None

    if u(2, 2) != 42:
        return None

    def entries(off: Optional[int]) -> Optional[dict]:
        """tag → (type, count, the 4 value bytes); None when the IFD cannot be read or repeats a tag (ambiguous)."""
        count = u(off, 2) if off is not None and off >= 8 else None
        if count is None or count > MAX_IFD_ENTRIES or off + 2 + 12 * count > n:
            return None
        out: dict = {}
        for k in range(count):
            p = off + 2 + 12 * k
            tag = u(p, 2)
            if tag in out:
                return None
            out[tag] = (u(p + 2, 2), u(p + 4, 4), t[p + 8:p + 12])
        return out

    ifd0_off = u(4, 4)
    ifd0 = entries(ifd0_off)
    if ifd0 is None:
        return None
    ptr = ifd0.get(0x8825)
    if ptr is None or ptr[0] != 4 or ptr[1] != 1:           # the GPS IFD pointer is ONE LONG
        return None
    gps_off = int.from_bytes(ptr[2], order)
    if gps_off == ifd0_off:                                 # a pointer back to the IFD it lives in
        return None
    g = entries(gps_off)
    if g is None:
        return None

    def ref(tag: int, allowed: str) -> Optional[str]:
        v = g.get(tag)
        if not v or v[0] != 2 or not 1 <= v[1] <= 4:        # ASCII, held in the entry itself (a longer one is an offset)
            return None
        letter = chr(v[2][0])
        if letter not in allowed or any(b not in (0, 0x20) for b in v[2][1:v[1]]):
            return None
        return letter

    def dms(tag: int, limit: float) -> Optional[float]:
        v = g.get(tag)
        if not v or v[0] != 5 or v[1] != 3:                 # RATIONAL × 3
            return None
        off = int.from_bytes(v[2], order)
        if off < 8 or off + 24 > n:
            return None
        nums = [int.from_bytes(t[off + 4 * k:off + 4 * k + 4], order) for k in range(6)]
        if 0 in (nums[1], nums[3], nums[5]):
            return None
        d, m, s = nums[0] / nums[1], nums[2] / nums[3], nums[4] / nums[5]
        if not (d <= limit and m <= 60.0 and s <= 60.0):     # 60 itself: a writer that rounded 59.99995 up
            return None
        value = d + m / 60.0 + s / 3600.0
        return value if value <= limit else None

    lat, lon, lat_ref, lon_ref = dms(2, 90.0), dms(4, 180.0), ref(1, "NS"), ref(3, "EW")
    if lat is None or lon is None or lat_ref is None or lon_ref is None:
        return None
    return (-lon if lon_ref == "W" else lon), (-lat if lat_ref == "S" else lat)


# ---- PNG -------------------------------------------------------------------------------------------------------------
def _png_problem(data: bytes) -> Optional[str]:
    n, i, count = len(data), 8, 0
    while True:
        if i + 12 > n:
            return "it is truncated: it ends before its IEND chunk"
        length = int.from_bytes(data[i:i + 4], "big")
        kind = data[i + 4:i + 8]
        if length > n - i - 12:
            return "a chunk length runs past the end of the file"
        if not kind.isalpha():
            return "it has a chunk whose type is not valid"
        if count == 0 and (kind != b"IHDR" or length != 13):
            return "its first chunk is not an image header"
        if zlib.crc32(data[i + 4:i + 8 + length]) != int.from_bytes(data[i + 8 + length:i + 12 + length], "big"):
            return "a chunk does not match its checksum"
        count += 1
        if count > MAX_PNG_CHUNKS:
            return f"it has more than {MAX_PNG_CHUNKS} chunks"
        i += 12 + length
        if kind == b"IEND":
            return None if i == n else "it has data after its IEND chunk"


# ---- PDF -------------------------------------------------------------------------------------------------------------
def _pdf_problem(data: bytes) -> Optional[str]:
    if not _PDF_HEAD.match(data):
        return "its header is not %PDF-<version>"
    if b"%%EOF" not in data[-1024:]:
        return "it is truncated: it has no %%EOF marker at its end"
    return None


# ---- CSV -------------------------------------------------------------------------------------------------------------
def _csv_problem(data: bytes) -> Optional[str]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "it is not UTF-8 text"
    if _CSV_CONTROL.search(text):
        return "it contains control characters"
    head = text.lstrip()
    if not head:
        return "it is empty"
    if head[0] == "<" or head.startswith(("%PDF", "#!", "PK")):
        return "it is markup, a script or another format, not a table"
    end = head.find("\n")
    first = (head if end < 0 else head[:end]).split("\r", 1)[0]
    delimiter = next((d for d in (",", ";", "\t") if d in first), None)
    if delimiter is None:
        return "its first line has no column separator (comma, semicolon or tab)"
    try:                                                   # the whole table is read (in C; nothing is kept)
        collections.deque(csv.reader(io.StringIO(head, newline=""), delimiter=delimiter, strict=True), maxlen=0)
    except csv.Error:
        return "it is not a well-formed delimited table (quoting, or a field longer than %d characters)" % MAX_CSV_FIELD
    return None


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
