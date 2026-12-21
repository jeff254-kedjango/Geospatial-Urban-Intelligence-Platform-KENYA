"""The object store of evidence files (06 §4: originals retained in C2 / C3 / C5; encryption at rest is the volume's).

A directory (TWIN_EVIDENCE_ROOT) holding one file per object, named by its storage key (a UUID the API generates —
never a client name). Objects are written once (exclusive create, fsync, rename) with mode 0600 and never overwritten.
Every read recomputes the SHA-256 and refuses an object that does not match what the database recorded at upload."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

from . import files as F


class IntegrityError(Exception):
    """The stored object does not match the SHA-256 recorded at upload (or is missing)."""


class EvidenceStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        uuid.UUID(key)                                   # a storage key is a UUID: no path element can come from outside
        return self.root / key

    def put(self, data: bytes) -> str:
        key = str(uuid.uuid4())
        final = self._path(key)
        tmp = self.root / f".{key}.part"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.link(tmp, final)                              # fails if the key exists: never overwrite
        os.unlink(tmp)
        return key

    def discard(self, key: str) -> None:
        """Remove an object the database refused to record (it was never evidence)."""
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            pass

    def get(self, key: str, sha256: str) -> bytes:
        try:
            data = self._path(key).read_bytes()
        except FileNotFoundError:
            raise IntegrityError("the evidence object is missing from the store") from None
        if F.sha256(data) != sha256:
            raise IntegrityError("the evidence object does not match the SHA-256 recorded at upload")
        return data
