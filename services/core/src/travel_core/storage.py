"""Document file storage behind a small interface.

Implemented on a local directory (a Docker volume here). The write protocol makes a file either
completely present under its final name or absent: write to a temporary name, fsync, atomic
rename, fsync the directory. Keys are content-addressed (the SHA-256 of the bytes), so writing the
same content twice is harmless and a reference can always be checked against the file.

All methods are synchronous and are called through a worker thread, never on the event loop.
An object store such as S3 could replace this class (a PUT is atomic per key); that is the
proposed deployment, not something implemented here.
"""

import hashlib
import os
import time
import uuid
from pathlib import Path


class DocumentStorage:
    def __init__(self, root: Path):
        self.root = root
        self._tmp = root / "tmp"

    def prepare(self) -> None:
        self._tmp.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key_for(sha256: str) -> str:
        return f"{sha256[:2]}/{sha256}.html"

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError("storage key escapes the storage root")
        return path

    def write_atomic(self, data: bytes) -> tuple[str, str, int]:
        """Store bytes durably. Returns (key, sha256, size)."""
        self.prepare()
        sha256 = hashlib.sha256(data).hexdigest()
        key = self.key_for(sha256)
        final = self._path(key)
        final.parent.mkdir(parents=True, exist_ok=True)
        temp = self._tmp / f"{uuid.uuid4().hex}.part"
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)  # atomic on the same filesystem
        directory = os.open(final.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return key, sha256, len(data)

    def read_verified(self, key: str, sha256: str, size: int) -> bytes | None:
        """Return the file's bytes only if it exists and matches its reference; otherwise None."""
        try:
            data = self._path(key).read_bytes()
        except (FileNotFoundError, IsADirectoryError, ValueError):
            return None
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
            return None
        return data

    def remove_stale_temp(self, older_than_s: float) -> int:
        """Delete leftovers of interrupted writes. They were never referenced by any row."""
        removed = 0
        if not self._tmp.exists():
            return 0
        cutoff = time.time() - older_than_s
        for path in self._tmp.glob("*.part"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except FileNotFoundError:
                continue
        return removed
