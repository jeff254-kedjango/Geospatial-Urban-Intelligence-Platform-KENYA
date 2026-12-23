import subprocess
from pathlib import Path
from PE.weespas.core.celery_app import celery_app

from PIL import Image

from PE.weespas.core.database import SessionLocal
from PE.weespas.models.property import Agent, PropertyImage, PropertyVideo
from PE.weespas.models.user import User


# ---- what may be decoded ------------------------------------------------------------------------------------------
# An upload is somebody else's bytes. Two bounds apply BEFORE any pixel is decoded, at the upload door and again in
# the worker (which may be handed a file written by an older release):
#   * the container must be one of the formats the upload routes accept. `Image.open` otherwise tries EVERY decoder
#     Pillow has for whatever the bytes are — a file named .png can be an EPS, and that decoder runs Ghostscript;
#   * the pixel count is bounded. A 10 MB PNG can declare 80 megapixels: ~240 MB once converted to RGB, per image,
#     times 20 images per batch, times the worker's concurrency. 40 MP (the shop floor's bound for the same reason,
#     shopfloor/attachments.py) covers every phone camera in use.
ALLOWED_IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "AVIF")
MAX_IMAGE_PIXELS = 40_000_000


class ImageRefused(ValueError):
    """The bytes are not an image of an accepted format, or declare more pixels than MAX_IMAGE_PIXELS."""


def _decoders() -> list[str]:
    Image.init()
    return [name for name in ALLOWED_IMAGE_FORMATS if name in Image.OPEN]


def open_image(source):
    """`Image.open` restricted to the accepted formats and the pixel bound (header only: nothing is decoded yet).
    `source`: a path or a binary file object. Raises ImageRefused."""
    try:
        img = Image.open(source, formats=_decoders())
    except Exception as exc:                               # noqa: BLE001 — whatever Pillow cannot identify
        raise ImageRefused("not an image of an accepted format") from exc
    width, height = img.size
    if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
        img.close()
        raise ImageRefused(f"image dimensions {width}x{height} exceed the {MAX_IMAGE_PIXELS // 1_000_000} MP bound")
    return img


def check_image_bytes(data: bytes) -> None:
    """The upload door's check: an accepted container, within the pixel bound. Raises ImageRefused."""
    import io
    open_image(io.BytesIO(data)).close()


# ---- No location in a public picture -------------------------------------------------------------------------------
# A photo from a phone carries where it was taken (EXIF GPS), when, and on which device; XMP and IPTC blocks carry
# more. A listing or shop picture is PUBLIC under /uploads: the file as it was uploaded told anyone where the seller
# stood. `strip_image_metadata` is applied at every public upload door BEFORE anything is stored, so the original
# with its metadata never exists on disk and no public URL can serve it.
#   JPEG  rewritten segment by segment, losslessly (no decode, no re-encode): APP0 (JFIF), ICC profiles and the Adobe
#         colour marker are kept; every other APPn segment (Exif, XMP, IPTC / Photoshop, MPF) and every comment is
#         dropped; the file ends at its end-of-image marker (trailers — an appended motion-photo video, a second
#         picture — are dropped). The ORIENTATION, which the picture needs to be shown upright, is written back as a
#         minimal Exif block holding that one tag.
#   PNG / WebP / AVIF  returned unchanged when they carry no metadata; otherwise re-encoded from the pixels (upright)
#         with nothing but the colour profile.
# The result is re-read and REFUSED (ImageRefused) if it still carries a GPS block or anything but the orientation.
_JPEG_KEEP_APP = {0xE0}                                   # JFIF / JFXX
_EXIF_ORIENTATION, _EXIF_GPS_IFD = 0x0112, 0x8825


def _orientation_segment(orientation: int) -> bytes:
    import struct
    tiff = (b"MM\x00\x2a\x00\x00\x00\x08" + b"\x00\x01" + b"\x01\x12\x00\x03\x00\x00\x00\x01"
            + struct.pack(">H", orientation) + b"\x00\x00" + b"\x00\x00\x00\x00")
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def _strip_jpeg(data: bytes, orientation: int | None) -> bytes:
    """The JPEG without its metadata segments (see above). Raises ValueError when the structure cannot be followed."""
    import struct
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    out = bytearray(b"\xff\xd8")
    pos, n, placed = 2, len(data), False

    def place_orientation():
        nonlocal placed
        if not placed:
            placed = True
            if orientation and 2 <= orientation <= 8:
                out.extend(_orientation_segment(orientation))

    while pos < n:
        if data[pos] != 0xFF:
            raise ValueError("lost the marker sequence")
        while pos < n and data[pos] == 0xFF:              # fill bytes before a marker
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD9:                                # end of image: nothing after it is kept
            place_orientation()
            out.extend(b"\xff\xd9")
            return bytes(out)
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:      # stand-alone markers
            out.extend(bytes((0xFF, marker)))
            continue
        if pos + 2 > n:
            raise ValueError("truncated segment")
        length = struct.unpack(">H", data[pos:pos + 2])[0]
        if length < 2 or pos + length > n:
            raise ValueError("bad segment length")
        body = data[pos + 2:pos + length]
        segment = bytes((0xFF, marker)) + data[pos:pos + length]
        pos += length
        if 0xE0 <= marker <= 0xEF:
            keep = (marker in _JPEG_KEEP_APP or (marker == 0xE2 and body.startswith(b"ICC_PROFILE\x00"))
                    or (marker == 0xEE and body.startswith(b"Adobe")))
            if keep:
                out.extend(segment)
            continue
        if marker == 0xFE:                                # comment
            continue
        place_orientation()                               # after the APPn block, before the first table / frame
        out.extend(segment)
        if marker == 0xDA:                                # start of scan: entropy-coded data up to the next marker
            start = pos
            while pos < n:
                at = data.find(b"\xff", pos)
                if at < 0 or at + 1 >= n:
                    raise ValueError("scan data without an end")
                nxt = data[at + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7 or nxt == 0xFF:
                    pos = at + (1 if nxt == 0xFF else 2)
                    continue
                pos = at
                break
            else:
                raise ValueError("scan data without an end")
            out.extend(data[start:pos])
    raise ValueError("no end-of-image marker")


def _has_metadata(img) -> bool:
    info = getattr(img, "info", {}) or {}
    if any(info.get(k) for k in ("exif", "xmp", "XML:com.adobe.xmp", "comment", "photoshop", "Comment")):
        return True
    if getattr(img, "text", None):                        # PNG tEXt / zTXt / iTXt (XMP lives here)
        return True
    try:
        return len(img.getexif()) > 0
    except Exception:                                      # noqa: BLE001
        return True


def _reencode_without_metadata(data: bytes) -> bytes:
    import io
    from PIL import ImageOps
    with open_image(io.BytesIO(data)) as img:
        fmt = "JPEG" if img.format == "MPO" else img.format
        icc = (img.info or {}).get("icc_profile")
        img.load()
        upright = ImageOps.exif_transpose(img) or img
        if upright.mode == "P":                            # a palette (and its transparency) rides in `info`
            upright = upright.convert("RGBA")
        clean = Image.new(upright.mode, upright.size)
        clean.paste(upright)                               # pixels only: `info` (where metadata rides) is not copied
        options: dict = {"icc_profile": icc} if icc else {}
        if fmt == "JPEG":
            options.update(quality=92, optimize=True)
            if clean.mode not in ("RGB", "L", "CMYK"):
                clean = clean.convert("RGB")
        elif fmt in ("WEBP", "AVIF"):
            options.update(quality=90)
        out = io.BytesIO()
        clean.save(out, format=fmt, **options)
        return out.getvalue()


def strip_image_metadata(data: bytes) -> bytes:
    """The same picture without EXIF (GPS, device, time), XMP, IPTC, comments or trailers; orientation preserved.
    Raises ImageRefused when the bytes are not an accepted image or cannot be made free of metadata."""
    import io
    with open_image(io.BytesIO(data)) as img:
        fmt = img.format
        try:
            orientation = img.getexif().get(_EXIF_ORIENTATION)
        except Exception:                                  # noqa: BLE001 — an unreadable Exif block is dropped anyway
            orientation = None
        tagged = _has_metadata(img)
    cleaned: bytes | None = None
    if fmt in ("JPEG", "MPO") or data[:2] == b"\xff\xd8":
        try:
            cleaned = _strip_jpeg(data, orientation if isinstance(orientation, int) else None)
        except ValueError:
            cleaned = None                                 # an unusual structure: fall back to the pixels
    elif not tagged:
        cleaned = data
    if cleaned is None:
        try:
            cleaned = _reencode_without_metadata(data)
        except ImageRefused:
            raise
        except Exception as exc:                           # noqa: BLE001 — no encoder for the format, a broken file
            raise ImageRefused("the image's metadata could not be removed") from exc
    # the proof, on what will be stored
    with open_image(io.BytesIO(cleaned)) as check:
        try:
            exif = check.getexif()
            leftover = [tag for tag in exif if tag != _EXIF_ORIENTATION]
            gps = exif.get_ifd(_EXIF_GPS_IFD)
        except Exception as exc:                           # noqa: BLE001
            raise ImageRefused("the image's metadata could not be verified as removed") from exc
        info = check.info or {}
        if leftover or gps or info.get("xmp") or info.get("XML:com.adobe.xmp") or info.get("photoshop") \
                or getattr(check, "text", None):
            raise ImageRefused("the image still carries metadata after cleaning")
    return cleaned


def _optimize_one(file_path: str, *, max_edge: int | None = None) -> Path | None:
    """Convert a single image to WebP. Returns the output path, or None on failure.

    ``max_edge`` bounds the LONGEST side, preserving aspect ratio; ``None`` (the default) keeps
    the source dimensions. It defaults to None because property images are viewed full-screen in
    a lightbox and must stay large — only callers that know their display ceiling pass a value.

    ``thumbnail()`` (not ``resize()``) is deliberate: it is a no-op when the image is already
    within bounds, so a small upload is never UPscaled into a blurry, larger file. It also
    preserves aspect ratio without us computing the second edge.
    """
    path = Path(file_path)
    if not path.exists():
        return None
    output_path = path.with_suffix(".webp")
    with open_image(path) as img:                          # accepted formats only, pixel-bounded (ImageRefused)
        img = img.convert("RGB")
        if max_edge is not None:
            # LANCZOS is the right filter for large downscale ratios (a 4160px source to 256px is
            # ~16x); the cheaper default would alias badly on facial detail at avatar sizes.
            img.thumbnail((max_edge, max_edge), Image.LANCZOS)
        img.save(output_path, "WEBP", quality=80)
    return output_path


@celery_app.task(name="process_property_image")
def process_property_image(file_path: str, image_id: int):
    try:
        output_path = _optimize_one(file_path)
        if output_path is None:
            return "File not found"

        db = SessionLocal()
        try:
            image_record = db.query(PropertyImage).filter(PropertyImage.id == image_id).first()
            if image_record:
                image_record.thumbnail_url = f"/uploads/images/{output_path.name}"
                db.commit()
                return f"Success: Image {image_id} optimized to WebP"
        finally:
            db.close()

    except Exception as e:
        return f"Image processing failed: {str(e)}"


@celery_app.task(name="process_property_images_batch")
def process_property_images_batch(items: list[dict]):
    """
    Process a batch of images in a single task with one DB session.
    `items` is a list of {"file_path": str, "image_id": int}.
    """
    if not items:
        return "No items"

    results: dict[int, str] = {}
    db = SessionLocal()
    try:
        ids = [it["image_id"] for it in items]
        records = {
            r.id: r
            for r in db.query(PropertyImage).filter(PropertyImage.id.in_(ids)).all()
        }

        for it in items:
            image_id = it["image_id"]
            file_path = it["file_path"]
            try:
                output_path = _optimize_one(file_path)
                if output_path is None:
                    results[image_id] = "missing"
                    continue
                record = records.get(image_id)
                if record:
                    record.thumbnail_url = f"/uploads/images/{output_path.name}"
                    results[image_id] = "ok"
                else:
                    results[image_id] = "no_record"
            except Exception as e:
                results[image_id] = f"error: {e}"

        db.commit()
    finally:
        db.close()

    return results


@celery_app.task(name="process_property_video")
def process_property_video(file_path: str, video_id: int): # Added video_id here
    path = Path(file_path)
    if not path.exists():
        return "File not found"

    # Define the thumbnail path (e.g., video_name.jpg)
    thumbnail_path = path.with_suffix(".jpg")

    try:
        # Run FFmpeg to extract the frame
        # Bounded: a crafted or damaged container must not hold a media worker for ever (one frame of a 100 MB
        # video takes well under a second; 120 s is two orders of magnitude of margin).
        subprocess.run([
            'ffmpeg', '-y', '-ss', '00:00:01', '-i', str(path),
            '-vframes', '1', '-q:v', '2', str(thumbnail_path)
        ], check=True, capture_output=True, timeout=120) # Added capture_output for cleaner logs
        
        # Update the Database
        db = SessionLocal()
        try:
            # Finding the record to link the new thumbnail
            video = db.query(PropertyVideo).filter(PropertyVideo.id == video_id).first()
            if video:
                # We store the relative URL so the frontend can find it
                video.thumbnail_url = f"/uploads/videos/{thumbnail_path.name}"
                db.commit()
                return f"Success: Thumbnail created for video {video_id}"
        finally:
            db.close()
            
    except subprocess.CalledProcessError as e:
        return f"FFmpeg failed: {e.stderr.decode()}"
    except subprocess.TimeoutExpired:
        thumbnail_path.unlink(missing_ok=True)
        return "FFmpeg timed out"


# ─────────────────────────────────────────────────────────────────────
# Avatar transcode (Phase 2 of Profile_Architecture.md)
# ─────────────────────────────────────────────────────────────────────
# Why a dedicated task instead of reusing process_property_image:
# - The DB write target differs: users.avatar (and the denormalized
#   agents.agent_profile_picture) instead of property_images.thumbnail_url.
# - Avatars live under /uploads/avatars/, not /uploads/images/. Reusing
#   the property task would either misroute the URL or require sentinel
#   IDs threaded through it. A 20-line dedicated task is clearer.
#
# Routed to the existing `media` queue so we don't add a new worker
# topology. Single DB session, single commit — no extra round-trips.
#
# Longest edge of a stored avatar. The largest avatar rendered anywhere in the frontend is 110px
# (audited across every avatar rule in weespas-frontend/src), so 256 covers it at 2x for retina
# with headroom, and no display surface can be upscaling from this.
#
# This bound exists because it was missing: avatars were stored at whatever the camera produced —
# real data showed up to 4160x6240 and a 787 KB mean — then served into a 40px circle on the
# seller console's Viewing Card. Ten live viewers pulled several MB to paint ten thumbnails.
AVATAR_MAX_EDGE = 256


@celery_app.task(name="process_avatar_image", queue="media")
def process_avatar_image(file_path: str, user_id: str):
    """Transcode an uploaded avatar to WebP and update the user row.

    Also syncs the denormalized `agents.agent_profile_picture` column when
    the user is linked to an Agent profile.

    IMPORTANT: we deliberately do NOT delete the original-extension source
    file here. Reason: the upload endpoint returns immediately with the
    original URL (e.g. `<hash>.png`). Any client that has already cached
    that URL — the uploader's own React Query `['auth','me']` snapshot,
    public-agent feeds, and the user's browser image cache keyed by URL —
    will keep requesting `<hash>.png` until it next revalidates. Deleting
    the source here races the client and produces a 404 window where the
    avatar appears blank until the user hard-refreshes.

    Storage cost of keeping the source: bounded to two files per user
    (source + webp) immediately after each upload. The next upload sweeps
    BOTH via the `{user_id}-*` glob in routers/me.py:upload_avatar, so
    long-term steady-state is two files per user-with-an-avatar — a few
    hundred KB each — utterly negligible against the win of never
    serving a broken image.

    The WebP variant is also DOWNSCALED to AVATAR_MAX_EDGE. Doing it here rather than in the
    endpoint keeps POST /me/avatar sub-50ms — this worker already decodes the image to transcode
    it, so bounding the size costs nothing extra. The full-resolution source stays on disk for
    the cache-coherence reason above, and is swept by the next upload's `{user_id}-*` glob.
    """
    try:
        output_path = _optimize_one(file_path, max_edge=AVATAR_MAX_EDGE)
    except ImageRefused as exc:
        return f"refused: {exc}"
    if output_path is None:
        return "missing"

    webp_url = f"/uploads/avatars/{output_path.name}"
    source = Path(file_path)

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if user is None:
            # User deleted between upload and transcode — clean up BOTH
            # the orphaned WebP and the source so we don't leak storage.
            output_path.unlink(missing_ok=True)
            if source.exists() and source.resolve() != output_path.resolve():
                source.unlink(missing_ok=True)
            return "no_user"

        # compared by file name: the row may carry the same upload as an absolute media-origin URL
        if (user.avatar or "").rsplit("/", 1)[-1] != source.name:
            # The user uploaded ANOTHER avatar (or cleared it) while this one was being transcoded: this task is
            # for a picture that is no longer theirs. Writing its URL would bring the old picture back — and point
            # the row at a file the newer upload's sweep deletes.
            output_path.unlink(missing_ok=True)
            return "superseded"
        user.avatar = webp_url
        if user.agent_id:
            # Bulk UPDATE — avoids loading the Agent row just to mutate
            # one column. PK-indexed, sub-ms.
            db.query(Agent).filter(Agent.id == user.agent_id).update(
                {"agent_profile_picture": webp_url}, synchronize_session=False
            )
        db.commit()
        return "ok"
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return f"error: {exc}"
    finally:
        db.close()