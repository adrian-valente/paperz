"""Content-addressed file storage (design §3, §6.3), implemented by
``paperz.core.blobstore.LocalBlobStore``."""

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class StoredBlob:
    key: str
    sha256: str
    size: int


def content_key(namespace: str, sha256: str, ext: str) -> str:
    """Storage key for content: ``pdf/ab/cd/<sha256>.pdf``. All stores use this layout."""
    return f"{namespace}/{sha256[:2]}/{sha256[2:4]}/{sha256}.{ext}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class BlobNotFound(KeyError):
    pass


class BlobStore(Protocol):
    async def put(self, data: bytes, *, namespace: str, ext: str) -> StoredBlob:
        """Store ``data`` under its content key. Idempotent: same bytes -> same key, no copy."""
        ...

    async def get(self, key: str) -> bytes:
        """Raises ``BlobNotFound``."""
        ...

    def stream(self, key: str, chunk_size: int = 1 << 16) -> AsyncIterator[bytes]:
        """Chunks for download responses. Raises ``BlobNotFound`` on first iteration."""
        ...

    async def exists(self, key: str) -> bool: ...

    async def delete(self, key: str) -> None: ...
