"""Tests for the ``backfill_figures`` devtool (sprint 7, lane F1): for every parsed library
paper it re-reads the stored TEI from the blob store (**no GROBID, no network, no LLM**) and
replaces the paper's ``paper_figures`` rows with the parsed figures, via the same
:func:`paperz.pipeline.steps.parse.replace_figures` the parse step uses.

The data goes through the parse step first (the sprint's convention): a paper parsed with the
recorded BERT fixture, whose ``paper_figures`` rows are then deleted to simulate a pre-0027
database. Then: the dry run (rolled back, counts the actual changes), the apply, and the
idempotent rerun (changes nothing). A missing TEI blob is counted and skipped; the ``--paper``
filter scans one paper only. The CLI itself (``main`` with ``--db-url``) is tested on a throwaway
database: the dry run writes nothing, ``--apply`` writes and a second ``--apply`` changes
nothing, the target database is printed (host:port/dbname, never the password), an invalid
``--paper`` UUID is a clean error, and a non-library ``--paper`` is reported, not silently zero.
db tests; an in-memory blob store holds the TEI.
"""

import asyncio
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.fakes import FakeGrobidClient, InMemoryBlobStore
from paperz.contracts.parsing import ParsedFigure
from paperz.core.settings import Settings
from paperz.devtools.backfill_figures import format_report, main, run
from paperz.models.analysis import PaperText
from paperz.models.figures import PaperFigure
from paperz.models.papers import Paper
from paperz.parsing.tei import parse_tei
from tests.grobid_fixture_support import load_tei
from tests.test_reference_resolution import make_citing
from tests.test_steps_parse import BERT, make_ctx, make_step, pdf_bytes, seed_paper_with_pdf

pytestmark = pytest.mark.db

BACKEND_DIR = Path(__file__).resolve().parents[1]


async def _parsed_library_paper(
    db_session: AsyncSession, store: InMemoryBlobStore
) -> tuple[Paper, list[ParsedFigure]]:
    """A library paper that went through the parse step with the BERT fixture: stored TEI blob,
    ``paper_texts`` row and ``paper_figures`` rows. Returns ``(paper, parsed_figures)``."""
    tei = load_tei(BERT)
    pdf = pdf_bytes("backfill")
    paper, _artifact = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    paper.in_library = True
    await db_session.flush()
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})
    await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    parsed = parse_tei(tei)
    assert parsed.figures
    return paper, parsed.figures


async def _figure_tuples(db_session: AsyncSession, paper_id: uuid.UUID) -> list[tuple[object, ...]]:
    rows = (
        (
            await db_session.execute(
                select(PaperFigure)
                .where(PaperFigure.paper_id == paper_id)
                .order_by(PaperFigure.ordinal)
            )
        )
        .scalars()
        .all()
    )
    return [(r.ordinal, r.kind, r.label, r.caption, r.page, r.bbox) for r in rows]


def _expected(parsed_figures: list[ParsedFigure]) -> list[tuple[object, ...]]:
    return sorted(
        (
            f.ordinal,
            f.kind,
            f.label,
            f.caption,
            f.page,
            f.bbox.model_dump() if f.bbox is not None else None,
        )
        for f in parsed_figures
    )


async def test_backfill_dry_run_apply_and_idempotent_rerun(db_session: AsyncSession) -> None:
    store = InMemoryBlobStore()
    paper, parsed_figures = await _parsed_library_paper(db_session, store)
    paper_id = paper.id
    # simulate a pre-0027 database: the parse wrote figures, the migration's backfill must
    # re-create them from the stored TEI alone
    await db_session.execute(delete(PaperFigure).where(PaperFigure.paper_id == paper_id))
    await db_session.flush()
    assert await _figure_tuples(db_session, paper_id) == []

    # ---------------------------------------------------------------- dry run (rolled back)
    savepoint = await db_session.begin_nested()
    report = await run(db_session, store, apply=False)
    await savepoint.rollback()
    assert report.papers_scanned == 1 and report.papers_changed == 1
    assert report.missing_blobs == 0 and report.unparseable == 0
    (paper_report,) = report.papers
    assert paper_report.figures == len(parsed_figures)
    assert paper_report.written == len(parsed_figures)
    assert await _figure_tuples(db_session, paper_id) == [], "the dry run wrote nothing"
    text = format_report(report)
    assert "DRY RUN" in text and "rolled-back transaction" in text and "would change" in text

    # ---------------------------------------------------------------- apply
    report = await run(db_session, store, apply=True)
    assert report.papers_scanned == 1 and report.papers_changed == 1
    assert report.figures_written == len(parsed_figures)
    assert await _figure_tuples(db_session, paper_id) == _expected(parsed_figures)
    text = format_report(report)
    assert "APPLY" in text and "1 changed" in text

    # ---------------------------------------------------------------- idempotent rerun
    report = await run(db_session, store, apply=True)
    assert report.papers_scanned == 1
    assert report.papers_changed == 0, "a second run changes nothing"
    assert report.figures_written == 0
    (paper_report,) = report.papers
    assert paper_report.written == 0 and paper_report.changed is False
    assert await _figure_tuples(db_session, paper_id) == _expected(parsed_figures)


async def test_backfill_missing_blob_is_counted_and_skipped(db_session: AsyncSession) -> None:
    store = InMemoryBlobStore()
    paper, parsed_figures = await _parsed_library_paper(db_session, store)
    # a second parsed library paper whose TEI blob is gone (a different TEI, so a different
    # content key: deleting it does not touch the first paper's blob)
    other = await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")
    other_tei = load_tei("biorxiv_2020_notch_tlr_monocytes")
    blob = await store.put(other_tei.encode(), namespace="tei", ext="xml")
    db_session.add(PaperText(paper_id=other.id, tei_storage_key=blob.key))
    await store.delete(blob.key)
    await db_session.flush()

    report = await run(db_session, store, apply=True)
    assert report.papers_scanned == 2
    assert report.missing_blobs == 1
    assert report.papers_changed == 0  # the paper with the blob missing was skipped, not changed
    by_id = {p.paper_id: p for p in report.papers}
    assert by_id[other.id].missing_blob is True
    assert by_id[paper.id].missing_blob is False and by_id[paper.id].changed is False
    # the intact paper kept its parse-step figures
    assert await _figure_tuples(db_session, paper.id) == _expected(parsed_figures)
    assert "missing TEI blobs (skipped): 1" in format_report(report)


async def test_backfill_paper_filter_and_scope(db_session: AsyncSession) -> None:
    store = InMemoryBlobStore()
    paper, parsed_figures = await _parsed_library_paper(db_session, store)
    other = await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")
    blob = await store.put(load_tei(BERT).encode(), namespace="tei", ext="xml")
    db_session.add(PaperText(paper_id=other.id, tei_storage_key=blob.key))
    # a non-library paper with a stored TEI: never scanned
    reference = await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")
    reference.in_library = False
    ref_blob = await store.put(load_tei(BERT).encode(), namespace="tei", ext="xml")
    db_session.add(PaperText(paper_id=reference.id, tei_storage_key=ref_blob.key))
    # a library paper without a stored TEI: not scanned either
    await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")
    await db_session.flush()

    # --paper ID scans only that paper
    await db_session.execute(delete(PaperFigure).where(PaperFigure.paper_id == paper.id))
    await db_session.flush()
    report = await run(db_session, store, apply=True, paper_id=paper.id)
    assert report.papers_scanned == 1
    assert {p.paper_id for p in report.papers} == {paper.id}
    assert await _figure_tuples(db_session, paper.id) == _expected(parsed_figures)
    # the other library paper was not touched by the filtered run
    assert await _figure_tuples(db_session, other.id) == []

    report = await run(db_session, store, apply=True)
    assert report.papers_scanned == 2  # both library papers with a stored TEI
    assert {p.paper_id for p in report.papers} == {paper.id, other.id}
    assert await _figure_tuples(db_session, other.id) == _expected(parsed_figures)
    # the reference (not in the library) was not scanned
    assert await _figure_tuples(db_session, reference.id) == []


# --- the CLI (main) on a throwaway database -----------------------------------------------------
#
# Like the migration tests: a throwaway database is created, migrated with alembic (subprocess,
# PAPERZ_DATABASE_URL set), seeded through a direct connection, and the devtool's main() runs
# against it with --db-url (the blob store is monkeypatched to an in-memory one).


async def _admin(settings: Settings, sql: str) -> None:
    url = make_url(settings.database_url)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)
    engine = create_async_engine(admin_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text(sql))
    finally:
        await engine.dispose()


async def _alembic(settings: Settings, db_name: str, *args: str) -> None:
    tmp_url = (
        make_url(settings.database_url).set(database=db_name).render_as_string(hide_password=False)
    )
    env = {**os.environ, "PAPERZ_DATABASE_URL": tmp_url}
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        *args,
        cwd=BACKEND_DIR,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{out.decode()}"


def _db_url(settings: Settings, db_name: str) -> str:
    return (
        make_url(settings.database_url).set(database=db_name).render_as_string(hide_password=False)
    )


async def _seed_throwaway(db_url: str, store: InMemoryBlobStore) -> str:
    """One library paper with a stored TEI (the BERT fixture's blob key) and one non-library
    paper; returns the library paper's id."""
    paper_id = str(uuid.uuid4())
    other_id = str(uuid.uuid4())
    blob = await store.put(load_tei(BERT).encode(), namespace="tei", ext="xml")
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO papers (id, title, in_library, status, pdf_status) VALUES "
                    f"('{paper_id}', 'cli library paper', true, 'ready', 'found'), "
                    f"('{other_id}', 'cli reference', false, 'ready', 'found')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO paper_texts (paper_id, tei_storage_key) VALUES "
                    f"('{paper_id}', '{blob.key}')"
                )
            )
    finally:
        await engine.dispose()
    return paper_id


async def _figure_tuples_on(db_url: str, paper_id: str) -> list[tuple[object, ...]]:
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT ordinal, kind, label, caption, page, bbox FROM paper_figures "
                        f"WHERE paper_id = '{paper_id}' ORDER BY ordinal"
                    )
                )
            ).all()
            return [tuple(row) for row in rows]
    finally:
        await engine.dispose()


def test_backfill_cli_dry_run_apply_and_idempotent_rerun(
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``main(["--db-url", url])``: the dry run leaves the table unchanged, ``--apply`` writes
    the parsed figures (committing per paper), a second ``--apply`` changes nothing; the target
    database is printed as host:port/dbname and never as a URL (no credentials)."""

    async def setup() -> tuple[str, str, InMemoryBlobStore, str]:
        db_name = f"paperz_f1_cli_{uuid.uuid4().hex[:12]}"
        await _admin(settings, f'CREATE DATABASE "{db_name}"')
        await _alembic(settings, db_name, "upgrade", "head")
        url = _db_url(settings, db_name)
        store = InMemoryBlobStore()
        paper_id = await _seed_throwaway(url, store)
        return db_name, url, store, paper_id

    db_name, url, store, paper_id = asyncio.run(setup())
    monkeypatch.setattr(
        "paperz.devtools.backfill_figures.create_blob_store", lambda _settings: store
    )
    expected = sorted(
        (
            f.ordinal,
            f.kind,
            f.label,
            f.caption,
            f.page,
            f.bbox.model_dump() if f.bbox is not None else None,
        )
        for f in parse_tei(load_tei(BERT)).figures
    )
    try:
        # ---------------------------------------------------------------- dry run
        assert main(["--db-url", url]) == 0
        out = capsys.readouterr().out
        parsed_url = make_url(url)
        assert f"{parsed_url.host}:{parsed_url.port}/{parsed_url.database}" in out, (
            "the target database is printed as host:port/dbname"
        )
        assert "://" not in out and "@" not in out, "no URL, no credentials in the output"
        assert "DRY RUN" in out and "1 would change" in out
        assert asyncio.run(_figure_tuples_on(url, paper_id)) == [], "the dry run wrote nothing"

        # ---------------------------------------------------------------- apply
        assert main(["--apply", "--db-url", url]) == 0
        out = capsys.readouterr().out
        assert "APPLY" in out and "1 changed" in out
        assert asyncio.run(_figure_tuples_on(url, paper_id)) == expected

        # ---------------------------------------------------------------- idempotent rerun
        assert main(["--apply", "--db-url", url]) == 0
        out = capsys.readouterr().out
        assert "0 changed" in out
        assert asyncio.run(_figure_tuples_on(url, paper_id)) == expected

        # ---------------------------------------------------------------- --paper handling
        # an invalid UUID is a clean error
        assert main(["--paper", "not-a-uuid", "--db-url", url]) == 2
        captured = capsys.readouterr()
        assert "not a valid UUID" in captured.err
        # a non-library paper is reported, not silently zero
        non_library_id = str(uuid.uuid4())

        async def add_reference() -> None:
            engine = create_async_engine(url, poolclass=NullPool)
            try:
                async with engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO papers (id, title, in_library, status, pdf_status) "
                            f"VALUES ('{non_library_id}', 'cli ref 2', false, "
                            "'ready', 'found')"
                        )
                    )
            finally:
                await engine.dispose()

        asyncio.run(add_reference())
        assert main(["--paper", non_library_id, "--db-url", url]) == 0
        out = capsys.readouterr().out
        assert "not in the library" in out and "0 parsed library paper(s) scanned" in out
        # the library paper alone, through --paper
        assert main(["--apply", "--paper", paper_id, "--db-url", url]) == 0
        out = capsys.readouterr().out
        assert "1 parsed library paper(s) scanned" in out and "0 changed" in out
    finally:
        asyncio.run(_admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)'))


async def _seed_three_papers(db_url: str, store: InMemoryBlobStore) -> list[str]:
    """Three library papers with stored TEI blobs (distinct content, so distinct keys), in a
    known created_at order; returns their ids, oldest first."""
    ids = [str(uuid.uuid4()) for _ in range(3)]
    keys = []
    for i in range(3):
        tei = load_tei(BERT).replace("BERT", f"BERT {i}")  # distinct bytes -> distinct blob key
        blob = await store.put(tei.encode(), namespace="tei", ext="xml")
        keys.append(blob.key)
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            for i, (pid, key) in enumerate(zip(ids, keys, strict=True)):
                await conn.execute(
                    text(
                        "INSERT INTO papers (id, title, in_library, status, pdf_status, "
                        f"created_at) VALUES ('{pid}', 'paper {i}', true, 'ready', 'found', "
                        f"now() - interval '{3 - i} seconds')"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO paper_texts (paper_id, tei_storage_key) VALUES "
                        f"('{pid}', '{key}')"
                    )
                )
    finally:
        await engine.dispose()
    return ids


class _FlakyBlobStore(InMemoryBlobStore):
    """A blob store whose ``get`` raises on the ``fail_on``-th call (1-based)."""

    def __init__(self, fail_on: int) -> None:
        super().__init__()
        self._fail_on = fail_on
        self.calls = 0

    async def get(self, key: str) -> bytes:
        self.calls += 1
        if self.calls == self._fail_on:
            raise RuntimeError("blob store exploded")
        return await super().get(key)


async def _figure_count_on(db_url: str, paper_id: str) -> int:
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return int(
                (
                    await conn.execute(
                        text(f"SELECT count(*) FROM paper_figures WHERE paper_id = '{paper_id}'")
                    )
                ).scalar_one()
            )
    finally:
        await engine.dispose()


def test_backfill_cli_apply_continues_past_a_failing_paper(
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure mid-run does not abort it: the failing paper is rolled back and reported (id,
    error class, message), the other papers are committed under ``--apply``, the report prints,
    and the exit code is 1."""

    async def setup() -> tuple[str, str, InMemoryBlobStore, list[str]]:
        db_name = f"paperz_f1_err_{uuid.uuid4().hex[:12]}"
        await _admin(settings, f'CREATE DATABASE "{db_name}"')
        await _alembic(settings, db_name, "upgrade", "head")
        url = _db_url(settings, db_name)
        flaky = _FlakyBlobStore(fail_on=2)  # fails on the SECOND paper's blob read
        ids = await _seed_three_papers(url, flaky)
        return db_name, url, flaky, ids

    db_name, url, flaky, ids = asyncio.run(setup())
    monkeypatch.setattr(
        "paperz.devtools.backfill_figures.create_blob_store", lambda _settings: flaky
    )
    try:
        assert main(["--apply", "--db-url", url]) == 1, "exit code 1 when a paper failed"
        out = capsys.readouterr().out
        assert "APPLY" in out
        assert "3 parsed library paper(s) scanned" in out
        assert "2 changed" in out
        assert "failed papers (rolled back, run continued): 1" in out
        assert f"FAILED paper {ids[1]}: RuntimeError: blob store exploded" in out
        # the first and third papers were committed; the failing one has no rows
        assert asyncio.run(_figure_count_on(url, ids[0])) > 0
        assert asyncio.run(_figure_count_on(url, ids[1])) == 0
        assert asyncio.run(_figure_count_on(url, ids[2])) > 0
        # a rerun with a healthy store (same blobs) backfills the failed paper, changes only it
        healthy = InMemoryBlobStore()
        healthy.blobs = dict(flaky.blobs)
        monkeypatch.setattr(
            "paperz.devtools.backfill_figures.create_blob_store", lambda _settings: healthy
        )
        assert main(["--apply", "--db-url", url]) == 0
        out = capsys.readouterr().out
        assert "1 changed" in out and "failed papers" in out and ": 0" in out
        assert asyncio.run(_figure_count_on(url, ids[1])) > 0
    finally:
        asyncio.run(_admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)'))
