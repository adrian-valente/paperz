"""Blob store implementation (design §3, §6.3).

The :class:`~paperz.contracts.blobstore.BlobStore` contract is content-addressed: every blob is
stored under :func:`~paperz.contracts.blobstore.content_key` (``pdf/ab/cd/<sha256>.pdf``), so the
same file is stored once no matter how many papers reference it, and ``put`` is idempotent.

:class:`LocalBlobStore` writes to a local directory (``settings.blob_dir``, a Docker volume in
the compose stack). Writes are atomic — temp file in the same directory, fsync, ``os.replace`` —
so a crash never leaves a half-written blob under its final key. :meth:`LocalBlobStore.iter_blobs`
streams the stored files back out (used by the garbage collector, :mod:`paperz.core.blob_gc`).
"""

import asyncio
import os
import re
import stat
import tempfile
from collections.abc import AsyncIterator, Iterator
from contextlib import suppress
from dataclasses import dataclass
from itertools import islice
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


def is_valid_key(key: str) -> bool:
    """Whether ``key`` is a plain relative path of safe segments (it can never escape the root)."""
    try:
        _check_key(key)
    except BlobNotFound:
        return False
    return True


@dataclass(frozen=True)
class BlobEntry:
    """One file in the store: its key (relative to the root), size in bytes and modification
    time (unix seconds). See :meth:`LocalBlobStore.iter_blobs`."""

    key: str
    size: int
    mtime: float


def _walk_blobs(root: Path) -> Iterator[BlobEntry]:
    """Sync generator over every regular file under ``root`` (streaming: nothing is buffered)."""
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(dirpath) / name
            try:
                info = path.stat()
            except OSError:
                continue  # vanished between the listing and the stat
            if stat.S_ISREG(info.st_mode):
                yield BlobEntry(
                    key=path.relative_to(root).as_posix(),
                    size=info.st_size,
                    mtime=info.st_mtime,
                )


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
        await asyncio.to_thread(self._write_or_touch, path, data)
        return StoredBlob(key=key, sha256=sha, size=len(data))

    def _write_or_touch(self, path: Path, data: bytes) -> None:
        """Write the blob, or refresh the mtime of an existing one. A re-used blob counts as freshly
        written, so the garbage collector's age guard (:mod:`paperz.core.blob_gc`) protects it
        until the transaction that references it again has committed."""
        if path.exists():
            with suppress(FileNotFoundError):
                os.utime(path)
                return
        # Content-addressed: a concurrent writer can only write identical bytes, so an
        # unconditional atomic replace is safe.
        self._write_atomic(path, data)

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

    async def iter_blobs(self, *, batch: int = 512) -> AsyncIterator[BlobEntry]:
        """Stream every stored file as a :class:`BlobEntry` (key relative to the root, size,
        mtime), batched through worker threads: listing tens of thousands of files neither
        blocks the event loop nor buffers the whole listing in memory."""

        def take(it: Iterator[BlobEntry], n: int) -> list[BlobEntry]:
            return list(islice(it, n))

        it = _walk_blobs(self.root)
        while True:
            entries = await asyncio.to_thread(take, it, batch)
            if not entries:
                return
            for entry in entries:
                yield entry


def create_blob_store(settings: Settings) -> LocalBlobStore:
    """The blob store for this deployment: a local directory (``settings.blob_dir``, a named
    volume in the compose stack; design §3)."""
    return LocalBlobStore(settings.blob_dir)
