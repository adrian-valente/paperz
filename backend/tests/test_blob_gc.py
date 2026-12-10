"""Tests for the blob-store garbage collector (:mod:`paperz.core.blob_gc`), its report and the
worker's daily ``blob-gc`` maintenance job.

The blob store lives in ``tmp_path`` and the clock is frozen: the collector takes ``now`` as a
parameter and the tests set the file mtimes explicitly with ``os.utime`` — never a sleep.
"""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.blobstore import StoredBlob
from paperz.contracts.domain import ArtifactKind, PdfStatus, SourceName
from paperz.core.blob_gc import (
    collect_blob_garbage,
    format_bytes,
    format_report,
    referenced_blob_keys,
)
from paperz.core.blobstore import LocalBlobStore
from paperz.core.settings import Settings
from paperz.models.analysis import PaperText
from paperz.models.papers import Artifact, Paper
from paperz.queue.registry import MAINTENANCE_QUEUE
from paperz.worker import BLOB_GC_CRON, BLOB_GC_TASK, register_maintenance_tasks

pytestmark = pytest.mark.db

#: Frozen clock of every test in this module.
NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
OLD = NOW - timedelta(hours=48)  # older than the default 24 h minimum age
YOUNG = NOW - timedelta(hours=1)  # younger than the minimum age


async def _put(
    store: LocalBlobStore, data: bytes, *, namespace: str, ext: str, mtime: datetime
) -> StoredBlob:
    """Store ``data`` and set the file's mtime to ``mtime`` (the frozen clock)."""
    blob = await store.put(data, namespace=namespace, ext=ext)
    path = store.root / blob.key
    os.utime(path, (mtime.timestamp(), mtime.timestamp()))
    return blob


async def _seed_paper(session: AsyncSession, doi: str = "10.5555/gc-1") -> Paper:
    paper = Paper(
        doi=doi, s2_id=f"{0x7:040x}", title="GC me", year=2026, pdf_status=PdfStatus.FOUND
    )
    session.add(paper)
    await session.flush()
    return paper


def _pdf_artifact(paper: Paper, blob: StoredBlob) -> Artifact:
    return Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.PDF,
        url=f"https://pdf.example/{paper.doi}.pdf",
        storage_key=blob.key,
        sha256=blob.sha256,
        mime="application/pdf",
        source=SourceName.S2,
    )


@pytest.fixture
async def db_sm(db_session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    assert db_session.bind is not None
    return async_sessionmaker(
        bind=db_session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False
    )


# --- collector ---------------------------------------------------------------------------


async def test_referenced_tei_and_pdf_blobs_are_never_deleted(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    store = LocalBlobStore(tmp_path)
    paper = await _seed_paper(db_session)
    pdf = await _put(store, b"%PDF-1.4 referenced", namespace="pdf", ext="pdf", mtime=OLD)
    tei = await _put(store, b"<tei>referenced</tei>", namespace="tei", ext="xml", mtime=OLD)
    db_session.add(_pdf_artifact(paper, pdf))
    db_session.add(
        PaperText(paper_id=paper.id, tei_storage_key=tei.key, parsed_at=NOW, grobid_version="0.9.1")
    )
    await db_session.flush()

    report = await collect_blob_garbage(db_session, store, now=NOW, apply=True)

    assert await store.exists(pdf.key)
    assert await store.exists(tei.key)
    assert report.deleted_files == 0
    pdf_ns = report.namespace("pdf")
    tei_ns = report.namespace("tei")
    assert pdf_ns is not None and pdf_ns.referenced_files == 1
    assert tei_ns is not None and tei_ns.old_unreferenced_files == 0
    assert await referenced_blob_keys(db_session) == {pdf.key, tei.key}


async def test_old_unreferenced_blobs_are_deleted_only_with_apply(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    store = LocalBlobStore(tmp_path)
    old = await _put(store, b"orphan tei", namespace="tei", ext="xml", mtime=OLD)
    young = await _put(store, b"recent pdf", namespace="pdf", ext="pdf", mtime=YOUNG)

    # Dry run: nothing is deleted, the numbers are reported.
    dry = await collect_blob_garbage(db_session, store, now=NOW, apply=False)
    assert await store.exists(old.key)
    assert await store.exists(young.key)
    assert dry.deleted_files == 0
    tei_ns = dry.namespace("tei")
    assert tei_ns is not None and tei_ns.old_unreferenced_files == 1
    assert tei_ns.old_unreferenced_bytes == len(b"orphan tei")
    text = format_report(dry)
    assert "DRY RUN" in text
    assert "would delete 1 blob(s)" in text
    assert format_bytes(len(b"orphan tei")) in text

    # Apply: exactly the old unreferenced blob goes, the empty fan-out dirs with it.
    report = await collect_blob_garbage(db_session, store, now=NOW, apply=True)
    assert not await store.exists(old.key)
    assert await store.exists(young.key)
    assert not (tmp_path / "tei").exists()  # the namespace directory was pruned
    assert report.deleted_files == 1
    assert report.deleted_bytes == len(b"orphan tei")
    assert "deleted 1 unreferenced blob(s)" in format_report(report)


async def test_young_unreferenced_blobs_are_kept_even_with_apply(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    store = LocalBlobStore(tmp_path)
    young = await _put(store, b"recent orphan", namespace="tei", ext="xml", mtime=YOUNG)

    report = await collect_blob_garbage(db_session, store, now=NOW, apply=True)

    assert await store.exists(young.key)
    assert report.deleted_files == 0
    ns = report.namespace("tei")
    assert ns is not None and ns.unreferenced_files == 1 and ns.old_unreferenced_files == 0


async def test_dry_run_reports_the_right_numbers_and_deletes_nothing(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    store = LocalBlobStore(tmp_path)
    paper = await _seed_paper(db_session)
    tei = await _put(store, b"<tei>A</tei>", namespace="tei", ext="xml", mtime=OLD)
    db_session.add(
        PaperText(paper_id=paper.id, tei_storage_key=tei.key, parsed_at=NOW, grobid_version="0.9.1")
    )
    orphan_old = await _put(store, b"orphan-old", namespace="tei", ext="xml", mtime=OLD)
    orphan_young = await _put(store, b"orphan-young", namespace="tei", ext="xml", mtime=YOUNG)
    pdf_old = await _put(store, b"%PDF orphan", namespace="pdf", ext="pdf", mtime=OLD)
    await db_session.flush()

    report = await collect_blob_garbage(db_session, store, now=NOW, apply=False)

    tei_ns = report.namespace("tei")
    assert tei_ns is not None
    assert tei_ns.total_files == 3
    assert tei_ns.referenced_files == 1
    assert tei_ns.unreferenced_files == 2
    assert tei_ns.old_unreferenced_files == 1
    pdf_ns = report.namespace("pdf")
    assert pdf_ns is not None
    assert pdf_ns.total_files == 1
    assert pdf_ns.old_unreferenced_files == 1
    assert report.total_files == 4
    assert report.old_unreferenced_files == 2
    assert report.old_unreferenced_bytes == len(b"orphan-old") + len(b"%PDF orphan")
    assert report.deleted_files == 0
    for blob in (tei, orphan_old, orphan_young, pdf_old):
        assert await store.exists(blob.key)
    assert await referenced_blob_keys(db_session) == {tei.key}


async def test_reparse_scenario_leaves_only_the_current_tei_blob(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """Two TEI blobs for one paper, ``paper_texts`` pointing to the second (the re-parse): only
    the second survives the GC."""
    store = LocalBlobStore(tmp_path)
    paper = await _seed_paper(db_session)
    first = await _put(store, b"<tei>parse 1</tei>", namespace="tei", ext="xml", mtime=OLD)
    second = await _put(store, b"<tei>parse 2</tei>", namespace="tei", ext="xml", mtime=YOUNG)
    db_session.add(
        PaperText(
            paper_id=paper.id, tei_storage_key=second.key, parsed_at=NOW, grobid_version="0.9.1"
        )
    )
    await db_session.flush()

    report = await collect_blob_garbage(db_session, store, now=NOW, apply=True)

    assert not await store.exists(first.key)
    assert await store.exists(second.key)
    assert report.deleted_files == 1
    tei_ns = report.namespace("tei")
    assert tei_ns is not None and tei_ns.referenced_files == 1


async def test_other_namespaces_and_stray_files_are_not_touched(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    store = LocalBlobStore(tmp_path)
    # An old unreferenced blob in an unmanaged namespace.
    other = await _put(store, b"backup bytes", namespace="backup", ext="bin", mtime=OLD)
    # A stray file directly in the blob root (outside every namespace).
    stray = tmp_path / "stray.txt"
    stray.write_text("not a blob")
    os.utime(stray, (OLD.timestamp(), OLD.timestamp()))
    # A stray file inside a managed namespace that is not content-key shaped.
    (tmp_path / "tei").mkdir(parents=True)
    note = tmp_path / "tei" / "README"
    note.write_text("manual note")
    os.utime(note, (OLD.timestamp(), OLD.timestamp()))

    report = await collect_blob_garbage(db_session, store, now=NOW, apply=True)

    assert await store.exists(other.key)
    assert stray.exists()
    assert note.exists()
    assert report.deleted_files == 0
    backup_ns = report.namespace("backup")
    assert backup_ns is not None and backup_ns.managed is False
    assert backup_ns.old_unreferenced_files == 1  # reported, but never deleted
    root_ns = report.namespace("(root)")
    assert root_ns is not None and root_ns.total_files == 1 and root_ns.managed is False
    tei_ns = report.namespace("tei")
    assert tei_ns is not None and tei_ns.total_files == 1 and tei_ns.old_unreferenced_files == 0


async def test_a_reused_blob_is_protected_by_the_age_guard(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """Storing bytes that already exist (e.g. re-uploading an orphaned PDF) refreshes the file's
    mtime, so the collector does not delete a blob a not-yet-committed row is about to use."""
    store = LocalBlobStore(tmp_path)
    orphan = await _put(store, b"%PDF-1.4 uploaded twice", namespace="pdf", ext="pdf", mtime=OLD)

    reused = await store.put(b"%PDF-1.4 uploaded twice", namespace="pdf", ext="pdf")
    report = await collect_blob_garbage(db_session, store, now=datetime.now(UTC), apply=True)

    assert reused.key == orphan.key
    assert await store.exists(reused.key)
    assert report.deleted_files == 0


async def test_min_age_is_configurable(db_session: AsyncSession, tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path)
    blob = await _put(
        store, b"2h old orphan", namespace="tei", ext="xml", mtime=NOW - timedelta(hours=2)
    )

    kept = await collect_blob_garbage(
        db_session, store, now=NOW, min_age=timedelta(hours=24), apply=True
    )
    assert await store.exists(blob.key)
    assert kept.deleted_files == 0

    gone = await collect_blob_garbage(
        db_session, store, now=NOW, min_age=timedelta(hours=1), apply=True
    )
    assert not await store.exists(blob.key)
    assert gone.deleted_files == 1


# --- worker maintenance job ----------------------------------------------------------------


async def test_worker_registers_the_daily_blob_gc_job(
    db_sm: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, db_sm, settings=Settings(env="test", blob_dir=tmp_path))
    # The task exists on the maintenance queue ...
    task = app.tasks[BLOB_GC_TASK]
    assert task.queue == MAINTENANCE_QUEUE
    # ... and is scheduled periodically, daily at 03:00 UTC (no collision with
    # evict-expired-cache at 04:00 or pdf_research at 05:00).
    periodic = app.periodic_registry.periodic_tasks[(BLOB_GC_TASK, "")]
    assert periodic.cron == BLOB_GC_CRON == "0 3 * * *"
    assert periodic.task is task


async def test_blob_gc_job_deletes_only_old_unreferenced_blobs(
    db_session: AsyncSession, db_sm: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    settings = Settings(env="test", blob_dir=tmp_path)
    store = LocalBlobStore(tmp_path)
    paper = await _seed_paper(db_session)
    current = await _put(store, b"<tei>current</tei>", namespace="tei", ext="xml", mtime=OLD)
    orphan = await _put(store, b"<tei>stale</tei>", namespace="tei", ext="xml", mtime=OLD)
    young = await _put(store, b"<tei>in flight</tei>", namespace="tei", ext="xml", mtime=NOW)
    db_session.add(
        PaperText(
            paper_id=paper.id, tei_storage_key=current.key, parsed_at=NOW, grobid_version="0.9.1"
        )
    )
    await db_session.flush()

    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, db_sm, settings=settings)
    deleted = await app.tasks[BLOB_GC_TASK](timestamp=int(NOW.timestamp()))

    assert deleted == 1
    assert await store.exists(current.key)  # referenced
    assert not await store.exists(orphan.key)  # old + unreferenced
    assert await store.exists(young.key)  # young: a not-yet-committed parse is never touched
