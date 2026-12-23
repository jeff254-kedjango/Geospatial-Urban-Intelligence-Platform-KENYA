"""The object store of evidence files (06 §4: originals retained in C2 / C3 / C5; encryption at rest is the volume's).

A directory (TWIN_EVIDENCE_ROOT, mode 0700) holding one file per object (mode 0600), named by its storage key (a UUID
the API derives — never a client name). What it guarantees:

  * WRITTEN ONCE, DURABLY, OR NOT AT ALL. An object is written to a temporary name, fsync'ed, linked to its final name
    (the link fails if the name exists: nothing is ever overwritten), and the directory is fsync'ed. A failure at any
    step — a full disk, a read-only or missing root, a short write — removes the temporary file and raises
    StoreUnavailable: there is never a half-written object under a final name.
  * IDEMPOTENT PER KEY. Storing the same bytes under the same key again is a no-op that says "already there"
    (created = False): the caller that did NOT create an object must never discard it.
  * READS ARE CHECKED. Every read recomputes the SHA-256 and refuses an object that does not match what the database
    recorded at upload, or that is missing (IntegrityError) — wrong bytes are never returned.
  * ONE SUBMISSION AT A TIME PER KEY. hold(name) is an advisory lock (flock on one of 256 stripe files under
    .locks/) shared by every API process that uses this directory on this host.

What the store does NOT know is which objects the database refers to: that is the reconciler
(PE.twin.inspection.reconcile; OPERATIONS.md)."""
from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import stat
import uuid
from pathlib import Path
from typing import Iterator, Optional

from . import files as F

TEMP_SUFFIX = ".part"
LOCK_DIR = ".locks"
MIN_FREE_BYTES = 16 * 1024 * 1024                        # two full submissions (contract.MAX_TOTAL_BYTES)


class IntegrityError(Exception):
    """The stored object does not match the SHA-256 recorded at upload (or is missing)."""


class StoreUnavailable(Exception):
    """The store cannot take or give an object now (root missing / not ours / read-only / full / an I/O error).
    Nothing was half-written. `reason` is a short machine-readable word for logs and audit events."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def _reason(exc: OSError) -> str:
    return {errno.ENOSPC: "storage_full", errno.EDQUOT: "storage_full", errno.EFBIG: "storage_full",
            errno.EROFS: "read_only", errno.EACCES: "not_writable", errno.EPERM: "not_writable",
            errno.ENOENT: "root_missing", errno.ENOTDIR: "root_missing"}.get(exc.errno, "io_error")


class EvidenceStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    # ---- names -------------------------------------------------------------------------------------------------------
    def _path(self, key: str) -> Path:
        key = str(uuid.UUID(key))                        # a storage key is a UUID: no path element can come from outside
        return self.root / key

    @staticmethod
    def is_key(name: str) -> bool:
        try:
            return str(uuid.UUID(name)) == name
        except ValueError:
            return False

    # ---- the directory -----------------------------------------------------------------------------------------------
    def problems(self) -> list[str]:
        """What is wrong with the root as a place for C2 / C3 / C5 originals (empty: nothing)."""
        try:
            st = os.lstat(self.root)
        except OSError as exc:
            return [f"the evidence root is not reachable ({_reason(exc)})"]
        if not stat.S_ISDIR(st.st_mode):
            return ["the evidence root is not a directory (a symbolic link is not accepted)"]
        out = []
        if st.st_uid != os.geteuid():
            out.append("the evidence root is not owned by the account the API runs as")
        if stat.S_IMODE(st.st_mode) & 0o077:
            out.append(f"the evidence root is accessible to other accounts (mode {stat.S_IMODE(st.st_mode):04o}; it must be 0700)")
        return out

    def secure(self) -> bool:
        """Set the root to 0700 when it is ours and is not. True: it is 0700 now."""
        try:
            st = os.lstat(self.root)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
                return False
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.chmod(self.root, 0o700)
            return True
        except OSError:
            return False

    def ready(self, min_free_bytes: int = MIN_FREE_BYTES) -> tuple[bool, str]:
        """(can an upload be stored now, why not). Touches no object."""
        found = self.problems()
        if found:
            return False, found[0]
        try:
            vfs = os.statvfs(self.root)
        except OSError as exc:
            return False, _reason(exc)
        if vfs.f_flag & os.ST_RDONLY:
            return False, "read_only"
        if not os.access(self.root, os.W_OK | os.X_OK):
            return False, "not_writable"
        if vfs.f_bavail * vfs.f_frsize < min_free_bytes:
            return False, "storage_full"
        return True, "ok"

    def _sync_dir(self) -> None:
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    # ---- objects -----------------------------------------------------------------------------------------------------
    def store(self, data: bytes, key: str) -> bool:
        """Make `key` hold exactly `data`, durably. True: this call created the object; False: it was already there
        with the same bytes. StoreUnavailable: it is not there because of this call, and nothing is left behind."""
        final = self._path(key)
        tmp = self.root / f".{final.name}.{uuid.uuid4().hex}{TEMP_SUFFIX}"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as exc:
            raise StoreUnavailable(_reason(exc), "the object could not be created") from None
        linked = False
        try:
            try:
                view = memoryview(data)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError(errno.ENOSPC, "short write")
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.link(tmp, final)                      # fails if the key exists: never overwrite
                linked = True
            except FileExistsError:
                if F.sha256(final.read_bytes()) != F.sha256(data):
                    raise StoreUnavailable("key_conflict", "an object with this key holds other bytes") from None
            os.unlink(tmp)
            tmp = None
            self._sync_dir()
            return linked
        except StoreUnavailable:
            self._undo(tmp, final if linked else None)
            raise
        except OSError as exc:
            self._undo(tmp, final if linked else None)
            raise StoreUnavailable(_reason(exc), "the object could not be written") from None
        except BaseException:
            self._undo(tmp, final if linked else None)
            raise

    @staticmethod
    def _undo(*paths: Optional[Path]) -> None:
        for path in paths:
            if path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(path)

    def put(self, data: bytes) -> str:
        """Store `data` under a new random key and return it."""
        key = str(uuid.uuid4())
        self.store(data, key)
        return key

    def discard(self, key: str) -> None:
        """Remove an object the database did not record (it was never evidence). Only its creator calls this, and only
        when it is CERTAIN no committed row refers to it (twin/api/inspection.py)."""
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            pass

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def get(self, key: str, sha256: str) -> bytes:
        try:
            data = self._path(key).read_bytes()
        except FileNotFoundError:
            raise IntegrityError("the evidence object is missing from the store") from None
        except OSError as exc:
            raise StoreUnavailable(_reason(exc), "the object could not be read") from None
        if F.sha256(data) != sha256:
            raise IntegrityError("the evidence object does not match the SHA-256 recorded at upload")
        return data

    # ---- one submission at a time ------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def hold(self, name: str) -> Iterator[None]:
        """Exclude every other holder of the same name among the API processes sharing this directory on this host
        (flock; released when the process dies). Names share 256 stripes: unrelated submissions seldom wait."""
        stripe = F.sha256(name.encode("utf-8"))[:2]
        try:
            try:
                os.mkdir(self.root / LOCK_DIR, 0o700)    # never makedirs: a missing root is not to be created here
            except FileExistsError:
                pass
            fd = os.open(self.root / LOCK_DIR / stripe, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise StoreUnavailable(_reason(exc), "the submission lock could not be taken") from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)                                 # closing releases the lock

    # ---- what the reconciler walks -----------------------------------------------------------------------------------
    def entries(self) -> Iterator[tuple[str, str, os.stat_result]]:
        """(kind, name, lstat) for every entry of the root: kind = object | temp | foreign. The lock directory is not
        an entry."""
        with os.scandir(self.root) as it:
            for e in it:
                if e.name == LOCK_DIR:
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(st.st_mode) and self.is_key(e.name):
                    yield "object", e.name, st
                elif stat.S_ISREG(st.st_mode) and e.name.startswith(".") and e.name.endswith(TEMP_SUFFIX):
                    yield "temp", e.name, st
                else:
                    yield "foreign", e.name, st
