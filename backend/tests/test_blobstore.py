"""Tests for ``LocalBlobStore`` (T5, design §3/§6.3): content-key layout, atomic idempotent
puts, streaming, path-traversal safety, and the S3 placeholder. No database, no network."""

from pathlib import Path

import pytest

from paperz.contracts.blobstore import BlobNotFound, BlobStore, content_key, sha256_hex
from paperz.core.blobstore import LocalBlobStore, S3BlobStore, create_blob_store
from paperz.core.settings import Settings


@pytest.fixture
def store(tmp_path: Path) -> LocalBlobStore:
    return LocalBlobStore(tmp_path / "blobs")


def test_satisfies_blobstore_protocol(store: LocalBlobStore) -> None:
    typed: BlobStore = store
    assert typed is store


async def test_put_uses_content_key_layout(store: LocalBlobStore, tmp_path: Path) -> None:
    data = b"%PDF-1.4 " + b"x" * 100
    blob = await store.put(data, namespace="pdf", ext="pdf")
    sha = sha256_hex(data)
    assert blob.key == content_key("pdf", sha, "pdf") == f"pdf/{sha[:2]}/{sha[2:4]}/{sha}.pdf"
    assert blob.sha256 == sha
    assert blob.size == len(data)
    assert (tmp_path / "blobs" / blob.key).read_bytes() == data


async def test_put_is_idempotent_and_leaves_no_temp_files(
    store: LocalBlobStore, tmp_path: Path
) -> None:
    data = b"%PDF-1.7 same bytes" * 10
    first = await store.put(data, namespace="pdf", ext="pdf")
    path = tmp_path / "blobs" / first.key
    mtime_ns = path.stat().st_mtime_ns
    second = await store.put(data, namespace="pdf", ext="pdf")
    assert first == second
    # Same bytes -> same key, and the existing file is not rewritten.
    assert path.stat().st_mtime_ns == mtime_ns
    assert list((tmp_path / "blobs").rglob(".tmp-*")) == []
    # A different namespace/extension maps to a different key.
    other = await store.put(data, namespace="tei", ext="xml")
    assert other.key != first.key
    assert other.sha256 == first.sha256


async def test_get_exists_delete_roundtrip(store: LocalBlobStore) -> None:
    blob = await store.put(b"payload" * 100, namespace="pdf", ext="pdf")
    assert await store.exists(blob.key)
    assert await store.get(blob.key) == b"payload" * 100
    await store.delete(blob.key)
    assert not await store.exists(blob.key)
    with pytest.raises(BlobNotFound):
        await store.get(blob.key)
    # delete is idempotent
    await store.delete(blob.key)


async def test_stream_yields_chunks(store: LocalBlobStore) -> None:
    data = bytes(range(256)) * 40  # 10240 bytes
    blob = await store.put(data, namespace="pdf", ext="pdf")
    chunks = [chunk async for chunk in store.stream(blob.key, chunk_size=1000)]
    assert b"".join(chunks) == data
    assert all(len(chunk) == 1000 for chunk in chunks[:-1])
    assert 0 < len(chunks[-1]) <= 1000
    # Default chunk size (64 KiB) returns the whole small file in one chunk.
    assert [chunk async for chunk in store.stream(blob.key)] == [data]


async def test_missing_blob_raises_blob_not_found(store: LocalBlobStore) -> None:
    key = "pdf/00/00/" + "0" * 64 + ".pdf"
    with pytest.raises(BlobNotFound):
        await store.get(key)
    with pytest.raises(BlobNotFound):
        async for _ in store.stream(key):
            pass
    assert await store.exists(key) is False


async def test_keys_cannot_escape_the_root(store: LocalBlobStore, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("s3cret")
    for bad in ["../secret.txt", "/etc/passwd", "pdf/../../secret.txt", "a\\b", "", ".."]:
        with pytest.raises(BlobNotFound):
            await store.get(bad)
        assert await store.exists(bad) is False
        await store.delete(bad)  # must not raise or touch anything
    assert secret.read_text() == "s3cret"
    with pytest.raises(ValueError):
        await store.put(b"x", namespace="../..", ext="pdf")
    with pytest.raises(ValueError):
        await store.put(b"x", namespace="pdf", ext="../evil")


async def test_delete_removes_empty_shard_dirs(store: LocalBlobStore, tmp_path: Path) -> None:
    blob = await store.put(b"data" * 100, namespace="pdf", ext="pdf")
    await store.delete(blob.key)
    assert not (tmp_path / "blobs" / "pdf").exists()  # shard dirs are cleaned up
    assert (tmp_path / "blobs").exists()  # the root itself stays


async def test_s3_stub_raises_not_implemented() -> None:
    s3 = S3BlobStore(bucket="paperz", endpoint_url="http://minio:9000")
    with pytest.raises(NotImplementedError):
        await s3.put(b"x", namespace="pdf", ext="pdf")
    with pytest.raises(NotImplementedError):
        await s3.get("pdf/00/00/x.pdf")
    with pytest.raises(NotImplementedError):
        await s3.exists("pdf/00/00/x.pdf")
    with pytest.raises(NotImplementedError):
        await s3.delete("pdf/00/00/x.pdf")
    with pytest.raises(NotImplementedError):
        async for _ in s3.stream("pdf/00/00/x.pdf"):
            pass


def test_create_blob_store_uses_settings_blob_dir(tmp_path: Path) -> None:
    settings = Settings(env="test", blob_dir=tmp_path / "myblobs")
    store = create_blob_store(settings)
    assert isinstance(store, LocalBlobStore)
    assert store.root == tmp_path / "myblobs"
