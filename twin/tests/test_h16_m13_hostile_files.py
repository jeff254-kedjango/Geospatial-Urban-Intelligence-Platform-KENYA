"""M13-H10 / H11 / D3 — hostile, truncated, deceptive and malformed evidence files (twin/inspection/files.py; the upload
and download routes of twin/api/inspection.py).

The corpus is GENERATED here (nothing binary is committed): every file is a SYNTHETIC test fixture.

  * the parsers are TOTAL: for any bytes — the corpus, every truncation of a valid file, and 6 000 seeded random
    mutations of a valid EXIF block — sniff / examine / jpeg_gps return (never raise), within a per-file time bound and
    without allocating beyond the input;
  * a file whose GPS block cannot be read, or is ambiguous, has NO position (the database then records `no_gps`) —
    never a guessed one;
  * through the API (disposable PostgreSQL, real evidence store): every malformed or deceptive file is a controlled 4xx
    with a reason; one bad file among ten refuses the whole submission and leaves ZERO objects; an accepted file is
    served as an attachment of its STORED type with nosniff — for every category — and never as HTML.
"""
from __future__ import annotations

import base64
import datetime as dt
import random
import struct
import time
import zlib

import pytest

from PE.twin.inspection import contract as C
from PE.twin.inspection import files as F

from . import m12_support as S12
from . import m13_support as S
from .api_support import keys  # noqa: F401
from .m13_support import INSPECTOR, OWNER, REVIEWER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m13_api import CSV, PDF, api, assign, b64, building, centre, credential, err, submit  # noqa: F401

PER_FILE_S = 3.0                    # CPU seconds (the host is shared: wall time is not a property of the code) for ONE file of the largest accepted size (5 MiB)
SOI, EOI = b"\xff\xd8", b"\xff\xd9"


# ---- generators ---------------------------------------------------------------------------------------------------------
def seg(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def rat(*pairs, e=">") -> bytes:
    return b"".join(struct.pack(e + "II", a, b) for a, b in pairs)


def tiff(*, order=b"MM", magic=42, ifd0_off=8, gps_ptr=26, gps_ptr_type=4, gps_ptr_count=1, ifd0_count=1, gps_count=None,
         lat_ref=b"N\x00\x00\x00", lon_ref=b"E\x00\x00\x00", ref_type=2, ref_count=2, lat_off=None, lon_off=None, rat_type=5, rat_count=3,
         lat=((1, 1), (17, 1), (30, 1)), lon=((36, 1), (49, 1), (0, 1)), extra_gps=(), tail=b"") -> bytes:
    """A TIFF block with IFD0 → one GPS pointer → a GPS IFD of 4 entries (+ extra_gps) → two RATIONAL×3 values."""
    e = "<" if order == b"II" else ">"
    entries = [(1, ref_type, ref_count, lat_ref), (2, rat_type, rat_count, None), (3, ref_type, ref_count, lon_ref), (4, rat_type, rat_count, None)]
    entries += list(extra_gps)
    n = len(entries)
    data_off = 26 + 2 + 12 * n + 4
    lat_off = data_off if lat_off is None else lat_off
    lon_off = data_off + 24 if lon_off is None else lon_off
    out = order + struct.pack(e + "HI", magic, ifd0_off)
    out += struct.pack(e + "H", ifd0_count) + struct.pack(e + "HHII", 0x8825, gps_ptr_type, gps_ptr_count, gps_ptr) + struct.pack(e + "I", 0)
    out += struct.pack(e + "H", n if gps_count is None else gps_count)
    for tag, typ, cnt, val in entries:
        if val is None:
            val = struct.pack(e + "I", lat_off if tag == 2 else lon_off)
        out += struct.pack(e + "HHI", tag, typ, cnt) + val
    out += struct.pack(e + "I", 0) + rat(*lat, e=e) + rat(*lon, e=e) + tail
    return out


def jpeg(*app1: bytes, comment: bytes = b"synthetic test fixture, not a photograph", scan: bool = False, tail: bytes = b"") -> bytes:
    body = SOI + b"".join(seg(0xE1, b"Exif\x00\x00" + t) for t in app1) + seg(0xFE, comment)
    if scan:
        body += seg(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\x34\x56"
    return body + EOI + tail


def png(*chunks, tail: bytes = b"") -> bytes:
    def chunk(kind: bytes, data: bytes, crc=None) -> bytes:
        return len(data).to_bytes(4, "big") + kind + data + (zlib.crc32(kind + data) if crc is None else crc).to_bytes(4, "big")
    chunks = chunks or ((b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)), (b"IDAT", zlib.compress(b"\x00\x00")), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunk(*c) for c in chunks) + tail


GOOD_GPS = jpeg(tiff())
GOOD_POSITION = (36 + 49 / 60, 1 + 17 / 60 + 30 / 3600)
ZIP = b"PK\x03\x04\x14\x00\x00\x00\x08\x00" + b"\x00" * 20 + b"synthetic.txt"
HTML = b"<!doctype html><html><body><script>alert(1)</script></body></html>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'

# name → (bytes, the media type examine() reports or None, True when it must be REFUSED as a file, gps expected or None)
CORPUS: dict[str, tuple[bytes, object, bool, object]] = {
    # -- well-formed controls
    "good jpeg with gps": (GOOD_GPS, "image/jpeg", False, GOOD_POSITION),
    "good jpeg little endian": (jpeg(tiff(order=b"II")), "image/jpeg", False, GOOD_POSITION),
    "good jpeg without exif": (jpeg(), "image/jpeg", False, None),
    "good jpeg with a scan": (jpeg(tiff(), scan=True), "image/jpeg", False, GOOD_POSITION),
    "good jpeg south west": (jpeg(tiff(lat_ref=b"S\x00\x00\x00", lon_ref=b"W\x00\x00\x00")), "image/jpeg", False, (-GOOD_POSITION[0], -GOOD_POSITION[1])),
    "good png": (png(), "image/png", False, None),
    "good pdf": (PDF, "application/pdf", False, None),
    "good csv": (CSV, "text/csv", False, None),
    "good csv semicolons and a BOM": ("\ufeffpoint;width\nA;0,3\n".encode(), "text/csv", False, None),
    # -- JPEG structure
    "jpeg bad segment length (0)": (SOI + b"\xff\xe1\x00\x00" + EOI, "image/jpeg", True, None),
    "jpeg bad segment length (1)": (SOI + b"\xff\xe1\x00\x01" + EOI, "image/jpeg", True, None),
    "jpeg segment length past the end": (SOI + b"\xff\xe1\xff\xff" + b"Exif\x00\x00" + tiff() + EOI, "image/jpeg", True, None),
    "jpeg garbage instead of a marker": (SOI + b"\xff\xe0\x00\x04ab" + b"NOTAMARKER" + EOI, "image/jpeg", True, None),
    "jpeg with no end of image": (jpeg(tiff())[:-2], "image/jpeg", True, None),
    "jpeg scan with no end of image": (jpeg(tiff(), scan=True)[:-2], "image/jpeg", True, None),
    "jpeg restart marker in the header": (SOI + b"\xff\xd0" + EOI, "image/jpeg", True, None),
    "jpeg 2000 tiny segments": (SOI + b"\xff\xe0\x00\x02" * 2000 + EOI, "image/jpeg", True, None),
    "jpeg soi only": (b"\xff\xd8\xff", "image/jpeg", True, None),
    # -- EXIF: readable file, unreadable or ambiguous position → NO position
    "exif bad tiff byte order": (jpeg(b"XX" + tiff()[2:]), "image/jpeg", False, None),
    "exif bad tiff magic": (jpeg(tiff(magic=43)), "image/jpeg", False, None),
    "exif truncated tiff header": (jpeg(b"MM\x00"), "image/jpeg", False, None),
    "exif ifd0 offset outside": (jpeg(tiff(ifd0_off=0xFFFFFFF0)), "image/jpeg", False, None),
    "exif ifd0 offset inside the header": (jpeg(tiff(ifd0_off=2)), "image/jpeg", False, None),
    "exif ifd count overflow": (jpeg(tiff(ifd0_count=0xFFFF)), "image/jpeg", False, None),
    "exif gps ifd count overflow": (jpeg(tiff(gps_count=0xFFFF)), "image/jpeg", False, None),
    "exif gps pointer outside": (jpeg(tiff(gps_ptr=0x7FFFFFFF)), "image/jpeg", False, None),
    "exif gps pointer self reference": (jpeg(tiff(gps_ptr=8)), "image/jpeg", False, None),
    "exif gps pointer into the header": (jpeg(tiff(gps_ptr=0)), "image/jpeg", False, None),
    "exif gps pointer wrong type": (jpeg(tiff(gps_ptr_type=2)), "image/jpeg", False, None),
    "exif gps pointer count 2": (jpeg(tiff(gps_ptr_count=2)), "image/jpeg", False, None),
    "exif zero denominator (degrees)": (jpeg(tiff(lat=((1, 0), (17, 1), (30, 1)))), "image/jpeg", False, None),
    "exif zero denominator (seconds)": (jpeg(tiff(lon=((36, 1), (49, 1), (0, 0)))), "image/jpeg", False, None),
    "exif all zero rationals": (jpeg(tiff(lat=((0, 0),) * 3, lon=((0, 0),) * 3)), "image/jpeg", False, None),
    "exif bad latitude ref": (jpeg(tiff(lat_ref=b"X\x00\x00\x00")), "image/jpeg", False, None),
    "exif bad longitude ref": (jpeg(tiff(lon_ref=b"N\x00\x00\x00")), "image/jpeg", False, None),
    "exif lowercase ref": (jpeg(tiff(lat_ref=b"n\x00\x00\x00")), "image/jpeg", False, None),
    "exif ref of two letters": (jpeg(tiff(lat_ref=b"NS\x00\x00")), "image/jpeg", False, None),
    "exif ref held as an offset": (jpeg(tiff(ref_count=9, lat_ref=b"N\x00\x00\x00")), "image/jpeg", False, None),
    "exif ref wrong type": (jpeg(tiff(ref_type=1)), "image/jpeg", False, None),
    "exif huge degrees": (jpeg(tiff(lat=((0xFFFFFFFF, 1), (0, 1), (0, 1)))), "image/jpeg", False, None),
    "exif latitude 91": (jpeg(tiff(lat=((91, 1), (0, 1), (0, 1)))), "image/jpeg", False, None),
    "exif longitude 181": (jpeg(tiff(lon=((181, 1), (0, 1), (0, 1)))), "image/jpeg", False, None),
    "exif minutes 3000": (jpeg(tiff(lat=((1, 1), (3000, 1), (0, 1)))), "image/jpeg", False, None),
    "exif seconds huge": (jpeg(tiff(lat=((1, 1), (0, 1), (0xFFFFFFFF, 1)))), "image/jpeg", False, None),
    "exif 90 degrees and a minute": (jpeg(tiff(lat=((90, 1), (1, 1), (0, 1)))), "image/jpeg", False, None),
    "exif rational offset outside": (jpeg(tiff(lat_off=0x00FFFFFF)), "image/jpeg", False, None),
    "exif rational offset at the last byte": (jpeg(tiff(lon_off=len(tiff()) - 1)), "image/jpeg", False, None),
    "exif rationals wrong type": (jpeg(tiff(rat_type=4)), "image/jpeg", False, None),
    "exif rationals wrong count": (jpeg(tiff(rat_count=2)), "image/jpeg", False, None),
    "exif duplicate contradictory latitude": (jpeg(tiff(extra_gps=((2, 5, 3, struct.pack(">I", 26 + 2 + 60 + 4 + 24)),))), "image/jpeg", False, None),
    "exif duplicate contradictory ref": (jpeg(tiff(extra_gps=((1, 2, 2, b"S\x00\x00\x00"),))), "image/jpeg", False, None),
    "exif two blocks that disagree": (jpeg(tiff(), tiff(lat=((40, 1), (0, 1), (0, 1)))), "image/jpeg", False, None),
    "exif two identical blocks": (jpeg(tiff(), tiff()), "image/jpeg", False, None),
    "exif 64 KiB of junk": (SOI + seg(0xE1, b"Exif\x00\x00" + bytes(random.Random(7).getrandbits(8) for _ in range(65527))) + EOI, "image/jpeg", False, None),
    "exif 200 junk APP1 segments": (SOI + seg(0xE1, b"Exif\x00\x00MM\x00\x2a\xff\xff\xff\xff") * 200 + EOI, "image/jpeg", False, None),
    # -- PNG / PDF / CSV
    "png truncated": (png()[:-5], "image/png", True, None),
    "png signature only": (b"\x89PNG\r\n\x1a\n", "image/png", True, None),
    "png bad checksum": (png((b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0), 0xDEADBEEF), (b"IEND", b"")), "image/png", True, None),
    "png chunk length past the end": (b"\x89PNG\r\n\x1a\n" + b"\x7f\xff\xff\xffIHDR" + b"\x00" * 30, "image/png", True, None),
    "png no header chunk": (png((b"IDAT", b"x"), (b"IEND", b"")), "image/png", True, None),
    "png with data after IEND": (png(tail=HTML), "image/png", True, None),
    "pdf truncated (no EOF marker)": (b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n", "application/pdf", True, None),
    "pdf bad header": (b"%PDF-x.y\n%%EOF\n", "application/pdf", True, None),
    "pdf header only": (b"%PDF-", "application/pdf", True, None),
    "csv unbalanced quote": (b'point,width\n"NE-1,0.3\n', "text/csv", True, None),
    "csv no separator": (b"just one line of words\n", "text/csv", True, None),
    "csv control characters": (b"point,width\nNE-1,\x1b[31m0.3\n", "text/csv", True, None),
    "csv whitespace only": (b"  \n\n", "text/csv", True, None),
    # -- polyglots and deceptions
    "jpeg then pdf (polyglot, after the image)": (jpeg(tiff()) + PDF, "image/jpeg", True, None),
    "jpeg with a pdf in a comment": (jpeg(tiff(), comment=PDF), "image/jpeg", False, GOOD_POSITION),
    "pdf with a jpeg header": (b"\xff\xd8\xff" + PDF, "image/jpeg", True, None),
    "html": (HTML, "text/csv", True, None),
    "svg": (SVG, "text/csv", True, None),
    "script": (b"#!/bin/sh\necho,synthetic\n", "text/csv", True, None),
    "html behind a csv line": (b"a,b\n" + HTML, "text/csv", False, None),            # a table of text: stored and served as text/csv
    "zip renamed": (ZIP, None, True, None),
    "nul bytes in text": (b"point,width\nNE-1,0.3\x00\n", None, True, None),
    "not utf-8": (b"point,width\n\xff\xfe\xfa\n", None, True, None),
    "empty": (b"", None, True, None),
}


def mutate(block: bytes, rng: random.Random) -> bytes:
    data = bytearray(block)
    for _ in range(rng.randint(1, 6)):
        kind = rng.randint(0, 5)
        if kind == 0 and data:
            data[rng.randrange(len(data))] = rng.getrandbits(8)
        elif kind == 1 and data:
            data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
        elif kind == 2 and len(data) > 4:
            at = rng.randrange(len(data) - 4)
            data[at:at + 4] = rng.choice((b"\xff\xff\xff\xff", b"\x00\x00\x00\x00", b"\x7f\xff\xff\xff", b"\x00\x00\x00\x08", b"\x00\x00\x00\x1a"))
        elif kind == 3 and data:
            del data[rng.randrange(len(data)):]
        elif kind == 4:
            at = rng.randrange(len(data) + 1)
            data[at:at] = bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 16)))
        elif kind == 5 and len(data) > 12:
            a, b = sorted(rng.sample(range(len(data)), 2))
            data[a:b] = data[a:b][::-1]
    return bytes(data)


def position_ok(pos) -> bool:
    return pos is None or (isinstance(pos, tuple) and len(pos) == 2 and all(isinstance(v, float) and v == v for v in pos)
                           and -180.0 <= pos[0] <= 180.0 and -90.0 <= pos[1] <= 90.0)


# ---- the parsers: total, exact, bounded -----------------------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(CORPUS))
def test_every_corpus_file_has_a_controlled_reading(name):
    data, media, refused, gps = CORPUS[name]
    start = time.thread_time()
    got_media, bad = F.examine(data)
    pos = F.jpeg_gps(data)
    assert time.thread_time() - start < PER_FILE_S
    assert got_media == media
    assert (got_media is None or bad is not None) is refused, (name, got_media, bad)
    if refused:
        assert pos is None                                          # a file that is not well-formed states no position
    if gps is None:
        assert pos is None or refused, (name, pos)
    else:
        assert pos is not None and abs(pos[0] - gps[0]) < 1e-9 and abs(pos[1] - gps[1]) < 1e-9, (name, pos)


def test_a_position_is_only_ever_read_from_a_well_formed_file_with_one_unambiguous_block():
    for name, (data, _media, refused, gps) in CORPUS.items():
        if refused or gps is None:
            assert F.jpeg_gps(data) is None, name


def test_every_truncation_of_a_valid_photo_is_refused_or_has_no_wrong_position():
    """Cut a valid JPEG at EVERY byte (every segment boundary is among them): never an exception; a cut file is refused
    as a file; no cut yields a position other than the true one."""
    for whole in (GOOD_GPS, jpeg(tiff(), scan=True), jpeg(tiff(order=b"II"))):
        true = F.jpeg_gps(whole)
        for cut in range(len(whole)):
            part = whole[:cut]
            media, bad = F.examine(part)
            assert media is None or bad is not None or part == whole, cut
            assert F.jpeg_gps(part) in (None, true), cut
            assert F.jpeg_gps(part) is None, cut                    # a truncated file is not well-formed: no position
    for whole, upto in ((png(), len(png())), (PDF, PDF.rfind(b"%%EOF") + 5)):         # a PDF is whole once its %%EOF is there
        for cut in range(upto):
            media, bad = F.examine(whole[:cut])
            assert media is None or bad is not None, (media, cut)
    for cut in range(len(CSV)):
        F.examine(CSV[:cut])                                        # any prefix of a table: a reading, never an exception


def test_fuzz_six_thousand_seeded_mutations_of_a_valid_exif_block_never_raise_and_never_invent_a_position():
    rng = random.Random(20261222)
    block = tiff()
    worst, positions = 0.0, 0
    for _ in range(6000):
        candidate = mutate(block, rng)
        for wrapped in (jpeg(candidate), SOI + seg(0xE1, b"Exif\x00\x00" + candidate)[:rng.randint(4, 200)] + EOI):
            start = time.thread_time()
            pos = F.jpeg_gps(wrapped)                               # must not raise
            F.examine(wrapped)                                      # must not raise
            worst = max(worst, time.thread_time() - start)
            assert position_ok(pos), (wrapped.hex(), pos)
            positions += pos is not None
        direct = F._tiff_gps(candidate)                             # the TIFF reader itself, on raw mutated bytes
        assert position_ok(direct)
    assert worst < 1.0, worst                                       # ~200 bytes: far below the per-file bound
    assert positions > 0                                            # the fuzz does reach the accepting path


def test_fuzz_random_bytes_and_random_mutations_of_every_format_never_raise():
    rng = random.Random(13)
    seeds = [GOOD_GPS, png(), PDF, CSV, jpeg(tiff(), scan=True)]
    for _ in range(3000):
        data = mutate(rng.choice(seeds), rng) if rng.random() < 0.8 else bytes(rng.getrandbits(8) for _ in range(rng.randint(0, 300)))
        media, bad = F.examine(data)
        assert media in (None, "image/jpeg", "image/png", "application/pdf", "text/csv") and (bad is None or isinstance(bad, str))
        assert position_ok(F.jpeg_gps(data))
        assert len(F.sha256(data)) == 64


WORST_CASES = r"""
import json, random, resource, sys, time, zlib
from PE.twin.inspection import contract as C, files as F
from PE.twin.tests.test_h16_m13_hostile_files import EOI, SOI, jpeg, png, seg, tiff
size = C.MAX_FILE_BYTES
tiny_chunk = (0).to_bytes(4, "big") + b"tEXt" + zlib.crc32(b"tEXt").to_bytes(4, "big")
names = ["jpeg of 4-byte segments", "jpeg with one exif block and a huge scan", "jpeg 1024 app1 then junk", "png of empty chunks", "png one huge chunk",
         "csv of short rows", "csv one long line", "csv of quotes", "pdf", "binary junk"]
def build(name):
    if name == "jpeg of 4-byte segments": return SOI + b"\xff\xe0\x00\x02" * ((size - 4) // 4) + EOI
    if name == "jpeg with one exif block and a huge scan": return jpeg(tiff(), scan=True)[:-2] + b"\x00" * (size - 400) + EOI
    if name == "jpeg 1024 app1 then junk": return SOI + seg(0xE1, b"Exif\x00\x00" + tiff()) * 1024 + b"\xff" * (size - 200000)
    if name == "png of empty chunks": return png()[:8 + 25] + tiny_chunk * ((size - 60) // 12) + png()[-12:]
    if name == "png one huge chunk": return png((b"IHDR", png()[16:29]), (b"IDAT", b"\x00" * (size - 100)), (b"IEND", b""))
    if name == "csv of short rows": return b"a,b\n" * (size // 4)
    if name == "csv one long line": return b"a," + b"x" * (size - 2)
    if name == "csv of quotes": return b'"a","b"\n' * (size // 8)
    if name == "pdf": return b"%PDF-1.7\n" + b"\x00" * (size - 20) + b"\n%%EOF\n"
    return bytes(random.Random(5).getrandbits(8) for _ in range(4096)) * (size // 4096)
out = {}
for name in names:
    data = build(name)
    assert len(data) <= size, name
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    start = time.thread_time()
    media, bad = F.examine(data)
    pos = F.jpeg_gps(data)
    out[name] = {"seconds": time.thread_time() - start, "grew_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before,
                 "media": media, "refused": bad is not None or media is None, "position": pos}
    del data
print(json.dumps(out))
"""


def test_the_largest_accepted_file_is_read_in_bounded_time_and_memory():
    """Worst cases at the 5 MiB limit, in a fresh process (its peak resident memory is the measure): a JPEG of minimal
    segments, a JPEG with a huge scan, a PNG of minimal chunks and one of a single huge chunk, CSVs of short rows / one
    long line / quotes, a PDF, binary junk. Each: under the per-file time bound; the process's peak memory grows by
    less than 8x the file (the decoded text and the reader's buffer of a CSV; everything else is a slice)."""
    import json
    import subprocess
    import sys
    from pathlib import Path
    proc = subprocess.run([sys.executable, "-c", WORST_CASES], cwd=Path(__file__).resolve().parents[3], capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert len(got) == 10
    for name, m in got.items():
        assert m["seconds"] < PER_FILE_S, (name, m)
        assert m["grew_kib"] * 1024 < 8 * C.MAX_FILE_BYTES, (name, m)
        assert m["position"] is None or name == "jpeg with one exif block and a huge scan", (name, m)
    assert got["jpeg with one exif block and a huge scan"]["position"] is not None and not got["jpeg with one exif block and a huge scan"]["refused"]
    assert got["jpeg of 4-byte segments"]["refused"] and got["png of empty chunks"]["refused"] and got["csv one long line"]["refused"]
    assert not got["csv of short rows"]["refused"] and not got["pdf"]["refused"] and not got["png one huge chunk"]["refused"]


# ---- through the API --------------------------------------------------------------------------------------------------------
def category_for(media) -> str:
    return {"image/jpeg": "site_photo", "image/png": "site_photo", "application/pdf": "inspection_report"}.get(media, "measurement_record")


def stored(api) -> list[str]:
    return sorted(p.name for p in api.root.iterdir() if p.name != ".locks")


@pytest.fixture
def scene(api, building):
    cred = credential(api)
    assert assign(api, building, cred).status_code == 201
    return building, cred


def test_every_refused_corpus_file_is_a_controlled_4xx_with_a_reason_and_leaves_nothing(api, scene):
    w, cred = scene
    before = stored(api)
    for name, (data, media, refused, _gps) in sorted(CORPUS.items()):
        if not refused:
            continue
        r = submit(api, w, cred, [{"category": category_for(media), "content_base64": b64(data)}])
        assert 400 <= r.status_code < 500, (name, r.status_code, r.text)
        e = r.json()["error"]
        assert e["code"] in ("invalid_input", "file_too_large") and len(e["message"]) > 10, (name, e)
        assert stored(api) == before, name
    assert api.ops.scalar("SELECT count(*) FROM inspection_record") == 0


def test_a_file_whose_position_cannot_be_read_is_no_gps_and_a_good_one_is_checked_by_the_database(api, scene):
    w, cred = scene
    c = centre(api, w)
    unreadable = [n for n, (_d, media, refused, gps) in sorted(CORPUS.items()) if media == "image/jpeg" and not refused and gps is None]
    assert len(unreadable) >= 30
    for i in range(0, len(unreadable), C.MAX_FILES):
        names = unreadable[i:i + C.MAX_FILES]
        r = submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(CORPUS[n][0])} for n in names])
        assert r.status_code == 201, (names, r.text)
        assert {f["location_check"] for f in r.json()["inspection"]["files"]} == {"no_gps"}, names
    assert api.ops.scalar("SELECT count(*) FROM evidence_file WHERE category = 'site_photo' AND (gps IS NOT NULL OR gps_source <> 'none')") == 0
    near = F.jpeg_with_gps(*S.east_of(c, 30))
    r = submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(near)}])
    assert r.status_code == 201 and r.json()["inspection"]["files"][0]["location_check"] == "within_tolerance"


def test_the_declared_type_must_agree_and_the_size_limit_is_exact(api, scene):
    w, cred = scene
    before = stored(api)
    photo = jpeg(tiff())
    for declared in ("image/png", "text/html", "application/pdf", "image/svg+xml", ""):
        assert err(submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(photo), "media_type": declared}])) == (422, "invalid_input")
    for cat, data in (("site_photo", HTML), ("site_photo", SVG), ("site_photo", ZIP), ("inspection_report", HTML), ("inspection_report", photo),
                      ("measurement_record", photo), ("measurement_record", ZIP), ("site_photo", CSV)):
        assert err(submit(api, w, cred, [{"category": cat, "content_base64": b64(data)}])) == (422, "invalid_input"), cat
    exact = b"%PDF-1.7\n" + b"x" * (C.MAX_FILE_BYTES - 16) + b"\n%%EOF\n"
    assert len(exact) == C.MAX_FILE_BYTES
    assert err(submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(exact[:9] + b"x" + exact[9:])}])) == (413, "file_too_large")
    assert stored(api) == before
    r = submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(exact)}])
    assert r.status_code == 201, r.text
    assert len(stored(api)) == len(before) + 1


def test_one_bad_file_in_the_middle_of_ten_refuses_the_whole_submission_and_leaves_zero_objects(api, scene):
    w, cred = scene
    before = stored(api)
    good = [{"category": "site_photo", "content_base64": b64(jpeg(tiff(), comment=b"synthetic %d" % i))} for i in range(9)]
    for name in ("jpeg with no end of image", "html", "zip renamed", "png truncated", "exif 64 KiB of junk"):
        data, media, refused, _ = CORPUS[name]
        files = good[:5] + [{"category": category_for(media), "content_base64": b64(data)}] + good[5:]
        assert len(files) == 10
        r = submit(api, w, cred, files)
        if refused:
            assert err(r) == (422, "invalid_input"), name
            assert stored(api) == before, name
            assert api.ops.scalar("SELECT count(*) FROM inspection_record") == 0
        else:                                                      # readable, position unreadable: accepted as no_gps
            assert r.status_code == 201, (name, r.text)
            before = stored(api)


def test_every_category_is_served_as_an_attachment_of_its_stored_type_never_inline_never_as_html(api, scene):
    w, cred = scene
    polyglot_photo = jpeg(tiff(), comment=HTML)                     # a JPEG whose comment is an HTML page
    table_of_html = b"a,b\n" + HTML
    r = submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(polyglot_photo)},
                              {"category": "site_photo", "content_base64": b64(png())},
                              {"category": "inspection_report", "content_base64": b64(PDF)},
                              {"category": "measurement_record", "content_base64": b64(table_of_html)},
                              {"category": "measurement_record", "content_base64": b64(PDF)}])
    assert r.status_code == 201, r.text
    rows = api.ops.rows("SELECT file_uid::text, category, media_type FROM evidence_file ORDER BY category, media_type")
    seen = set()
    S12.attest(S12.owner_engine(api.ops.db), w, OWNER)              # the owner's link in force (the M12 owner path)
    for file_uid, category, media in rows:
        who = INSPECTOR if category == "credential_document" else OWNER
        d = api.client.get(f"/v1/evidence/{file_uid}", headers=api.h(who))
        assert d.status_code == 200, (category, d.text)
        h = d.headers
        assert h["content-type"].split(";")[0] == media and "html" not in h["content-type"] and "svg" not in h["content-type"]
        assert h["content-disposition"].startswith("attachment;") and file_uid in h["content-disposition"]
        assert h["x-content-type-options"] == "nosniff" and h["cache-control"] == "no-store"
        assert h["content-security-policy"] == "default-src 'none'; sandbox"
        assert F.sha256(d.content) == h["x-evidence-sha256"]
        seen.add((category, media))
    assert seen == {("credential_document", "application/pdf"), ("site_photo", "image/jpeg"), ("site_photo", "image/png"),
                    ("inspection_report", "application/pdf"), ("measurement_record", "text/csv"), ("measurement_record", "application/pdf")}
    # a credential document in each accepted type, and a hostile one refused
    for data, ok in ((jpeg(), True), (png(), True), (HTML, False), (ZIP, False), (CSV, False), (png()[:-3], False)):
        r = api.client.post("/v1/professional/credentials", headers=api.h(REVIEWER), json={
            "profession": "architect", "body": "Board of Registration (TEST FIXTURE)", "registration_number": "TEST/H16",
            "expires_on": str(S.TODAY + dt.timedelta(days=400)), "document": {"content_base64": b64(data)}})
        assert (r.status_code == 201) is ok and (ok or err(r) == (422, "invalid_input")), r.text


def test_base64_and_shape_errors_are_controlled(api, scene):
    w, cred = scene
    before = stored(api)
    for files in ([{"category": "site_photo", "content_base64": "@@not base64@@"}], [{"category": "site_photo"}], ["a string"], [None],
                  [{"category": "virus", "content_base64": b64(PDF)}], [{"category": "site_photo", "content_base64": ""}],
                  [{"category": "site_photo", "content_base64": 7}], [{"category": ["site_photo"], "content_base64": b64(PDF)}],
                  [{"category": "site_photo", "content_base64": base64.b64encode(b"").decode()}]):
        r = submit(api, w, cred, files)
        assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_input", (files, r.text)
    assert err(submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}] * 11)) == (422, "invalid_input")
    assert stored(api) == before
