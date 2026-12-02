"""Content-addressed blob storage. Local directory for dev, GCS in the cloud.

The database only stores sha256, size, content type and storage key (table
`blobs`); bytes live here. Switch with PARTROUTE_STORAGE_BACKEND=local|gcs.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from sqlalchemy.orm import Session

from .config import get_settings
from .models import Blob


class BlobStore(Protocol):
    def put(self, key: str, data: bytes, content_type: str, *, replace: bool = False) -> None: ...
    def get(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def touch(self, key: str) -> bool: ...
    def listing(self, prefix: str) -> Iterator[tuple[str, datetime]]: ...


class LocalBlobStore:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / key

    def put(self, key: str, data: bytes, content_type: str, *, replace: bool = False) -> None:
        path = self._path(key)
        if path.exists() and not replace:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def touch(self, key: str) -> bool:
        """Refresh the key's time (what :meth:`listing` reports); False when it does not exist."""
        try:
            os.utime(self._path(key))
        except FileNotFoundError:
            return False
        return True

    def listing(self, prefix: str) -> Iterator[tuple[str, datetime]]:
        """(key, written or touched at) of every key under ``prefix`` (a folder-like prefix ending with "/"), nested
        keys included, as GCS lists a prefix. A key's first two characters choose its shard folder, so every key under
        one prefix lives under one folder; unfinished writes (``.tmp``) are skipped."""
        folder = self._path(prefix)
        for path in sorted(folder.rglob("*")) if folder.is_dir() else ():
            if path.is_file() and path.suffix != ".tmp":
                yield prefix + path.relative_to(folder).as_posix(), datetime.fromtimestamp(path.stat().st_mtime, UTC)


class GcsBlobStore:
    """Google Cloud Storage backend (requires the `gcs` extra and ADC credentials)."""

    def __init__(self, bucket: str):
        from google.cloud import storage  # type: ignore[import-not-found]

        self.bucket = storage.Client().bucket(bucket)

    def put(self, key: str, data: bytes, content_type: str, *, replace: bool = False) -> None:
        blob = self.bucket.blob(key)
        if replace or not blob.exists():
            blob.upload_from_string(data, content_type=content_type)

    def get(self, key: str) -> bytes:
        """The bytes; FileNotFoundError when the object is gone (as the local store), any other error as raised."""
        from google.api_core.exceptions import NotFound  # type: ignore[import-not-found]

        try:
            return self.bucket.blob(key).download_as_bytes()
        except NotFound:
            raise FileNotFoundError(key) from None

    def exists(self, key: str) -> bool:
        return self.bucket.blob(key).exists()

    def delete(self, key: str) -> None:
        from google.api_core.exceptions import NotFound  # type: ignore[import-not-found]

        try:
            self.bucket.blob(key).delete()
        except NotFound:  # already gone (a concurrent prune): what delete wants
            pass

    def touch(self, key: str) -> bool:
        """Refresh the key's ``updated`` time (what :meth:`listing` reports); False when it does not exist."""
        from google.api_core.exceptions import NotFound  # type: ignore[import-not-found]

        blob = self.bucket.blob(key)
        blob.metadata = {"touched": datetime.now(UTC).isoformat()}
        try:
            blob.patch()
        except NotFound:
            return False
        return True

    def listing(self, prefix: str) -> Iterator[tuple[str, datetime]]:
        for blob in self.bucket.list_blobs(prefix=prefix):
            yield blob.name, blob.updated


@lru_cache
def blob_store() -> BlobStore:
    s = get_settings()
    if s.storage_backend == "gcs":
        if not s.gcs_bucket:
            raise RuntimeError("PARTROUTE_GCS_BUCKET is required when storage_backend=gcs")
        return GcsBlobStore(s.gcs_bucket)
    return LocalBlobStore(Path(s.storage_dir))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save_blob(db: Session, data: bytes, content_type: str) -> str:
    """Store bytes once and register them in `blobs`. Returns the sha256."""
    digest = sha256_hex(data)
    if db.get(Blob, digest) is None:
        blob_store().put(digest, data, content_type)
        db.add(Blob(sha256=digest, size=len(data), content_type=content_type, storage_key=digest))
        db.flush()
    return digest


def read_blob(db: Session, digest: str) -> tuple[bytes, Blob]:
    row = db.get(Blob, digest)
    if row is None:
        raise FileNotFoundError(digest)
    return blob_store().get(row.storage_key), row
