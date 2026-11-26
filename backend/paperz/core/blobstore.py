"""Blob store implementations (design §3, §6.3). Owned by T5.

The :class:`~paperz.contracts.blobstore.BlobStore` contract is content-addressed: every blob is
stored under :func:`~paperz.contracts.blobstore.content_key` (``pdf/ab/cd/<sha256>.pdf``), so the
same file is stored once no matter how many papers reference it, and ``put`` is idempotent.

:class:`LocalBlobStore` writes to a local directory (``settings.blob_dir``, a Docker volume in
the compose stack). Writes are atomic — temp file in the same directory, fsync, ``os.replace`` —
so a crash never leaves a half-written blob under its final key. :class:`S3BlobStore` is the
sprint-2 placeholder for the MinIO/S3 backend.
"""

import asyncio
import os
import re
import tempfile
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path

from paperz.contracts.blobstore import BlobNotFound, StoredBlob, content_key, sha256_hex
from paperz.core.settings import Settings

#: One path segment of a storage key: namespace, shard or extension. Deliberately excludes
#: ``/``, ``\\`` and ``..`` so a key can never escape the store root.
_SEGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _check_segment(segment: str, what: str) -> None:
    if not _SEGMENT_RE.fullmatch(segment) or segment in {".", ".."}:
        raise ValueError(f"invalid {what} for a blob key: {segment!r}")


def _check_key(key: str) -> None:
    """Reject any key that is not a plain relative path of safe segments (never raises
    ``ValueError``: for reads, an invalid key is just a missing blob)."""
    if (
        not key
        or key.startswith("/")
        or "\\" in key
        or any(
            not _SEGMENT_RE.fullmatch(segment) or segment in {".", ".."}
            for segment in key.split("/")
        )
    ):
        raise BlobNotFound(key)


class LocalBlobStore:
    """Stores blobs under ``root`` using the content-key layout. All blocking I/O runs in a
    worker thread so the event loop is never blocked."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        """Resolve ``key`` inside the root, rejecting anything that would escape it."""
        _check_key(key)
        path = (self.root / key).resolve()
        root = self.root.resolve()
        if not path.is_relative_to(root):
            raise BlobNotFound(key)
        return path

    def _write_atomic(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp_name)
            raise

    async def put(self, data: bytes, *, namespace: str, ext: str) -> StoredBlob:
        _check_segment(namespace, "namespace")
        _check_segment(ext, "extension")
        sha = sha256_hex(data)
        key = content_key(namespace, sha, ext)
        path = self._path(key)
        if not await asyncio.to_thread(path.exists):
            # Content-addressed: a concurrent writer can only write identical bytes, so an
            # unconditional atomic replace is safe.
            await asyncio.to_thread(self._write_atomic, path, data)
        return StoredBlob(key=key, sha256=sha, size=len(data))

    async def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            raise BlobNotFound(key) from None

    async def stream(self, key: str, chunk_size: int = 1 << 16) -> AsyncIterator[bytes]:
        path = self._path(key)
        try:
            f = await asyncio.to_thread(open, path, "rb")
        except FileNotFoundError:
            raise BlobNotFound(key) from None
        try:
            while True:
                chunk = await asyncio.to_thread(f.read, chunk_size)
                if not chunk:
                    return
                yield chunk
        finally:
            await asyncio.to_thread(f.close)

    async def exists(self, key: str) -> bool:
        try:
            path = self._path(key)
        except BlobNotFound:
            return False
        return await asyncio.to_thread(path.exists)

    async def delete(self, key: str) -> None:
        try:
            path = self._path(key)
        except BlobNotFound:
            return
        try:
            await asyncio.to_thread(path.unlink)
        except FileNotFoundError:
            return
        # Best-effort cleanup of the shard directories the key created.
        root = self.root.resolve()
        parent = path.parent
        while parent != root and parent.is_relative_to(root):
            try:
                await asyncio.to_thread(parent.rmdir)
            except OSError:
                return
            parent = parent.parent


class S3BlobStore:
    """Placeholder for the S3/MinIO backend (design §3; sprint 2). Same content-key layout."""

    def __init__(
        self, *, bucket: str, endpoint_url: str | None = None, region: str = "us-east-1"
    ) -> None:
        self.bucket = bucket
        self.endpoint_url = endpoint_url
        self.region = region

    async def put(self, data: bytes, *, namespace: str, ext: str) -> StoredBlob:
        raise NotImplementedError("S3 blob store lands in sprint 2; use LocalBlobStore")

    async def get(self, key: str) -> bytes:
        raise NotImplementedError("S3 blob store lands in sprint 2; use LocalBlobStore")

    async def stream(self, key: str, chunk_size: int = 1 << 16) -> AsyncIterator[bytes]:
        raise NotImplementedError("S3 blob store lands in sprint 2; use LocalBlobStore")
        yield b""  # pragma: no cover - makes this an async generator for the type checker

    async def exists(self, key: str) -> bool:
        raise NotImplementedError("S3 blob store lands in sprint 2; use LocalBlobStore")

    async def delete(self, key: str) -> None:
        raise NotImplementedError("S3 blob store lands in sprint 2; use LocalBlobStore")


def create_blob_store(settings: Settings) -> LocalBlobStore:
    """The blob store for this deployment: a local directory (``settings.blob_dir``, a named
    volume in the compose stack; design §3)."""
    return LocalBlobStore(settings.blob_dir)
