"""Tests for T5 PDF acquisition (design §6.3): candidate fallthrough, download validation
(HTML pages, magic bytes, size), redirects, the 100 MB streamed cap, sha256 dedup, arXiv
politeness, ``SourceUnavailable`` propagation, and the upload path.

External HTTP is mocked with respx; database tests use the ``db_session`` fixture.
"""

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import content_key, sha256_hex
from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus, SourceName
from paperz.contracts.fakes import FakePdfCandidateProvider
from paperz.contracts.sources import ExternalIds, PdfCandidate, SourceUnavailable
from paperz.core.blobstore import LocalBlobStore
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.pipeline import pdf_fetch
from paperz.pipeline.pdf_fetch import (
    ArxivGate,
    InvalidPdfError,
    PaperNotFound,
    attach_uploaded_pdf,
    find_and_fetch_pdf,
    validate_pdf,
)

# 25 KB of plausible PDF bytes: above the 10 KB minimum.
PDF_BYTES = b"%PDF-1.4\n" + b"% fake but valid-looking pdf body for tests\n" * 1024
HTML_BYTES = b"<html><body>Please enable JavaScript to view the PDF</body></html>"

DOI = "10.1234/test.2026.01"


def make_paper(**kwargs: Any) -> Paper:
    fields: dict[str, Any] = {
        "title": "A test paper",
        "doi": DOI,
        "status": PaperStatus.PDF_SEARCH,
        "pdf_status": PdfStatus.UNKNOWN,
    }
    fields.update(kwargs)
    return Paper(**fields)


async def add_paper(db_session: AsyncSession, **kwargs: Any) -> Paper:
    paper = make_paper(**kwargs)
    db_session.add(paper)
    await db_session.flush()
    return paper


async def artifacts_of(db_session: AsyncSession, paper: Paper) -> list[Artifact]:
    result = await db_session.execute(
        select(Artifact).where(Artifact.paper_id == paper.id).order_by(Artifact.created_at)
    )
    return list(result.scalars().all())


def candidates(*items: tuple[str, SourceName]) -> list[PdfCandidate]:
    return [PdfCandidate(url=url, source=source) for url, source in items]


@pytest.fixture
def store(tmp_path: Path) -> LocalBlobStore:
    return LocalBlobStore(tmp_path / "blobs")


# ---------------------------------------------------------------------------
# validate_pdf (pure)
# ---------------------------------------------------------------------------


def test_validate_pdf_accepts_a_plausible_pdf() -> None:
    validate_pdf(PDF_BYTES, "application/pdf")
    validate_pdf(PDF_BYTES, "application/pdf; charset=binary")
    validate_pdf(PDF_BYTES, None)  # missing content type is fine, magic bytes decide


def test_validate_pdf_rejects_html_content_type() -> None:
    with pytest.raises(InvalidPdfError, match="HTML"):
        validate_pdf(PDF_BYTES, "text/html; charset=utf-8")
    with pytest.raises(InvalidPdfError, match="HTML"):
        validate_pdf(PDF_BYTES, "application/xhtml+xml")


def test_validate_pdf_rejects_missing_magic() -> None:
    with pytest.raises(InvalidPdfError, match="magic"):
        validate_pdf(b"<html>not a pdf</html>" + b"x" * 20_000, "application/pdf")


def test_validate_pdf_rejects_bad_sizes(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(InvalidPdfError, match="below"):
        validate_pdf(b"%PDF-1.4 tiny", "application/pdf")
    monkeypatch.setattr(pdf_fetch, "MAX_PDF_BYTES", 1024)
    with pytest.raises(InvalidPdfError, match="above"):
        validate_pdf(PDF_BYTES, "application/pdf")


# ---------------------------------------------------------------------------
# ArxivGate (pure)
# ---------------------------------------------------------------------------


async def test_arxiv_gate_spaces_requests_by_3s() -> None:
    now = [1000.0]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    gate = ArxivGate(sleep=fake_sleep, monotonic=lambda: now[0])
    await gate.wait()  # first request goes immediately
    assert sleeps == []
    await gate.wait()
    assert sleeps == [pytest.approx(3.0)]
    now[0] += 1.0  # 1 s elapsed manually -> only 2 s left to wait
    await gate.wait()
    assert sleeps == [pytest.approx(3.0), pytest.approx(2.0)]


# ---------------------------------------------------------------------------
# find_and_fetch_pdf
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_falls_through_rejected_candidates_and_stores_the_winner(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    landing = "https://unpaywall.example/doi/10.1234/test"  # landing page, not a file
    gone = "https://s2.example/paper.pdf"
    good = "https://publisher.example/articles/test.pdf"
    provider = FakePdfCandidateProvider(
        {
            f"doi:{DOI}": candidates(
                (landing, SourceName.UNPAYWALL),
                (gone, SourceName.S2),
                (good, SourceName.CROSSREF),
            )
        }
    )
    with respx.mock(assert_all_called=False) as router:
        # Unpaywall hands out an HTML landing page: must be rejected, next candidate tried.
        router.get(landing).mock(
            return_value=httpx.Response(
                200, content=HTML_BYTES, headers={"content-type": "text/html; charset=utf-8"}
            )
        )
        router.get(gone).mock(return_value=httpx.Response(404))
        router.get(good).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        artifact = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings
        )
    assert artifact is not None
    assert artifact.kind == ArtifactKind.PDF
    assert artifact.source == SourceName.CROSSREF
    assert artifact.url == good
    assert artifact.sha256 == sha256_hex(PDF_BYTES)
    assert artifact.storage_key == content_key("pdf", artifact.sha256, "pdf")
    assert artifact.mime == "application/pdf"
    assert paper.pdf_status == PdfStatus.FOUND
    assert await store.get(artifact.storage_key) == PDF_BYTES
    assert len(await artifacts_of(db_session, paper)) == 1


@pytest.mark.db
async def test_rejects_pdf_content_type_with_html_body(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    """A server that labels an HTML error page as application/pdf must still be rejected."""
    paper = await add_paper(db_session)
    bad = "https://bad.example/p.pdf"
    good = "https://good.example/p.pdf"
    provider = FakePdfCandidateProvider(
        {f"doi:{DOI}": candidates((bad, SourceName.S2), (good, SourceName.UNPAYWALL))}
    )
    with respx.mock(assert_all_called=False) as router:
        router.get(bad).mock(
            return_value=httpx.Response(
                200,
                content=HTML_BYTES + b"x" * 20_000,
                headers={"content-type": "application/pdf"},
            )
        )
        router.get(good).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        artifact = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings
        )
    assert artifact is not None
    assert artifact.url == good
    assert paper.pdf_status == PdfStatus.FOUND


@pytest.mark.db
async def test_rejects_too_small_and_too_large_downloads(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    tiny = "https://x.example/tiny.pdf"
    huge = "https://x.example/huge.pdf"
    provider = FakePdfCandidateProvider(
        {f"doi:{DOI}": candidates((tiny, SourceName.S2), (huge, SourceName.S2))}
    )
    with respx.mock(assert_all_called=False) as router:
        router.get(tiny).mock(
            return_value=httpx.Response(
                200, content=b"%PDF-1.4 too small", headers={"content-type": "application/pdf"}
            )
        )
        router.get(huge).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        # The streamed cap rejects the second candidate before it is fully buffered.
        artifact = await find_and_fetch_pdf(
            db_session,
            paper,
            provider=provider,
            store=store,
            settings=settings,
            max_bytes=12 * 1024,
        )
    assert artifact is None
    assert paper.pdf_status == PdfStatus.NOT_FOUND
    assert await artifacts_of(db_session, paper) == []


@pytest.mark.db
async def test_follows_redirects_and_keeps_the_original_candidate_url(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    start = "https://unpaywall.example/download?doi=" + DOI
    final = "https://cdn.example/files/paper.pdf"
    provider = FakePdfCandidateProvider({f"doi:{DOI}": candidates((start, SourceName.UNPAYWALL))})
    with respx.mock(assert_all_called=False) as router:
        router.get(start).mock(return_value=httpx.Response(302, headers={"location": final}))
        router.get(final).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        artifact = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings
        )
    assert artifact is not None
    assert artifact.url == start  # provenance keeps the candidate URL, not the redirect target
    assert paper.pdf_status == PdfStatus.FOUND


@pytest.mark.db
async def test_no_valid_candidate_sets_not_found(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    provider = FakePdfCandidateProvider(
        {f"doi:{DOI}": candidates(("https://a.example/x.pdf", SourceName.S2))}
    )
    with respx.mock(assert_all_called=False) as router:
        router.get("https://a.example/x.pdf").mock(return_value=httpx.Response(404))
        artifact = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings
        )
    assert artifact is None
    assert paper.pdf_status == PdfStatus.NOT_FOUND
    assert await artifacts_of(db_session, paper) == []


@pytest.mark.db
async def test_no_candidates_at_all_sets_not_found(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    provider = FakePdfCandidateProvider({})  # no ids match -> no candidates
    artifact = await find_and_fetch_pdf(
        db_session, paper, provider=provider, store=store, settings=settings
    )
    assert artifact is None
    assert paper.pdf_status == PdfStatus.NOT_FOUND


@pytest.mark.db
async def test_source_unavailable_propagates_and_leaves_searching(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    class UnavailableProvider:
        async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
            raise SourceUnavailable(SourceName.S2, retry_after_s=60.0)

    paper = await add_paper(db_session)
    with pytest.raises(SourceUnavailable):
        await find_and_fetch_pdf(
            db_session, paper, provider=UnavailableProvider(), store=store, settings=settings
        )
    assert paper.pdf_status == PdfStatus.SEARCHING  # not parked as not_found during an outage
    assert await artifacts_of(db_session, paper) == []


@pytest.mark.db
async def test_dedup_by_sha256_one_artifact_for_repeated_runs(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    url = "https://arxiv.example/pdf/1706.03762.pdf"
    provider = FakePdfCandidateProvider({f"doi:{DOI}": candidates((url, SourceName.S2))})
    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        first = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings
        )
        assert first is not None
        # Same file twice (step re-run): one artifact row, one blob, same artifact id.
        second = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings
        )
    assert second is not None
    assert second.id == first.id
    rows = await artifacts_of(db_session, paper)
    assert len(rows) == 1
    assert paper.pdf_status == PdfStatus.FOUND


@pytest.mark.db
async def test_arxiv_candidates_are_spaced_one_per_3s(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore
) -> None:
    now = [1000.0]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    gate = ArxivGate(sleep=fake_sleep, monotonic=lambda: now[0])
    first_url = "https://arxiv.org/pdf/1706.03762"
    second_url = "https://arxiv.org/pdf/2101.00001"
    paper = await add_paper(db_session, arxiv_id="1706.03762")
    provider = FakePdfCandidateProvider(
        {
            "arxiv:1706.03762": candidates(
                (first_url, SourceName.ARXIV), (second_url, SourceName.ARXIV)
            )
        }
    )
    with respx.mock(assert_all_called=False) as router:
        router.get(first_url).mock(return_value=httpx.Response(404))
        router.get(second_url).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        artifact = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings, arxiv_gate=gate
        )
    assert artifact is not None
    assert artifact.url == second_url
    assert artifact.source == SourceName.ARXIV
    # The first arXiv request went out immediately; the second waited the full 3 s interval.
    assert sleeps == [pytest.approx(3.0)]


@pytest.mark.db
async def test_uses_the_shared_http_client_factory(
    db_session: AsyncSession, settings: Settings, store: LocalBlobStore, tmp_path: Path
) -> None:
    """Without an injected client, downloads go through create_http_client(settings) — the
    place where the E2E mock service hooks in."""
    paper = await add_paper(db_session)
    url = "https://publisher.example/p.pdf"
    provider = FakePdfCandidateProvider({f"doi:{DOI}": candidates((url, SourceName.S2))})
    seen_user_agents: list[str] = []

    def inspect(request: httpx.Request) -> httpx.Response:
        seen_user_agents.append(request.headers.get("user-agent", ""))
        return httpx.Response(200, content=PDF_BYTES, headers={"content-type": "application/pdf"})

    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(side_effect=inspect)
        artifact = await find_and_fetch_pdf(
            db_session, paper, provider=provider, store=store, settings=settings
        )
    assert artifact is not None
    assert seen_user_agents and seen_user_agents[0].startswith("paperz/")


# ---------------------------------------------------------------------------
# attach_uploaded_pdf
# ---------------------------------------------------------------------------


@pytest.mark.db
async def test_attach_uploaded_pdf_stores_and_marks_uploaded(
    db_session: AsyncSession, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session, pdf_status=PdfStatus.NOT_FOUND)
    artifact = await attach_uploaded_pdf(
        db_session, paper.id, PDF_BYTES, "my-upload.pdf", store=store
    )
    assert artifact.kind == ArtifactKind.PDF
    assert artifact.source == SourceName.UPLOAD
    assert artifact.label == "my-upload.pdf"
    assert artifact.url is None
    assert artifact.sha256 == sha256_hex(PDF_BYTES)
    assert artifact.storage_key == content_key("pdf", artifact.sha256, "pdf")
    assert paper.pdf_status == PdfStatus.UPLOADED
    assert await store.get(artifact.storage_key) == PDF_BYTES


@pytest.mark.db
async def test_attach_uploaded_pdf_rejects_non_pdf_bytes(
    db_session: AsyncSession, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    with pytest.raises(InvalidPdfError):
        await attach_uploaded_pdf(db_session, paper.id, HTML_BYTES * 2000, "page.html", store=store)
    with pytest.raises(InvalidPdfError):
        await attach_uploaded_pdf(db_session, paper.id, b"%PDF-1.4 tiny", "tiny.pdf", store=store)
    assert await artifacts_of(db_session, paper) == []
    assert paper.pdf_status == PdfStatus.UNKNOWN  # untouched by the failed upload


@pytest.mark.db
async def test_attach_uploaded_pdf_unknown_paper(
    db_session: AsyncSession, store: LocalBlobStore
) -> None:
    with pytest.raises(PaperNotFound):
        await attach_uploaded_pdf(db_session, uuid.uuid4(), PDF_BYTES, "x.pdf", store=store)


@pytest.mark.db
async def test_attach_uploaded_pdf_dedups_by_sha256(
    db_session: AsyncSession, store: LocalBlobStore
) -> None:
    paper = await add_paper(db_session)
    first = await attach_uploaded_pdf(db_session, paper.id, PDF_BYTES, "a.pdf", store=store)
    second = await attach_uploaded_pdf(db_session, paper.id, PDF_BYTES, "b.pdf", store=store)
    assert second.id == first.id
    assert len(await artifacts_of(db_session, paper)) == 1
