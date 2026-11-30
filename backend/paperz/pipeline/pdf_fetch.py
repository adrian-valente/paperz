"""PDF acquisition: candidate download, validation and blob storage (design §6.3). Owned by T5.

:func:`find_and_fetch_pdf` asks a :class:`~paperz.contracts.sources.PdfCandidateProvider` for the
paper's OA PDF candidates (production: T3's ``SourcePdfCandidateProvider``, already in the §6.3
order), downloads each one until one validates, and stores the bytes in the blob store under their
sha256. A candidate is rejected when the download fails, the content type is HTML (Unpaywall
sometimes hands out a landing page instead of a file), the ``%PDF-`` magic is missing, or the
size is outside 10 KB .. 100 MB. On success a ``pdf`` :class:`~paperz.models.papers.Artifact` is
created (deduplicated by sha256, so re-running the step never piles up rows) and
``paper.pdf_status`` becomes ``found``; when every candidate fails it becomes ``not_found``.

The ``pdf_status`` transitions are **set on the ORM object but not flushed on the no-artifact
path** (U2): the ``pdf_search`` step runs its ``on_needs_pdf`` hook (an LLM call that can take
tens of seconds) after this function returns ``None``, and no ``papers`` row write may be pending
across that call — the step sets ``pdf_status = not_found`` together with ``status = needs_pdf``
and flushes once, after the hook. Only the success path flushes here.

If the provider raises :class:`~paperz.contracts.sources.SourceUnavailable` it propagates: the
pipeline defers the paper instead of parking it as ``needs_pdf`` during an outage.

:func:`attach_uploaded_pdf` is the upload path (T8b exposes it as ``POST /papers/{id}/pdf``): the
same validation and storage, with ``source = upload`` and ``pdf_status = uploaded``.

Neither function commits: they run inside the caller's transaction (the pipeline runner commits
per step; the API route commits per request).
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import ArtifactKind, PdfStatus, SourceName
from paperz.contracts.sources import ExternalIds, PdfCandidateProvider
from paperz.core.http import create_http_client
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper

PDF_NAMESPACE = "pdf"
PDF_EXT = "pdf"
PDF_MIME = "application/pdf"
PDF_MAGIC = b"%PDF-"

MIN_PDF_BYTES = 10 * 1024
"""Smaller "PDFs" are error pages or stubs, not papers."""

MAX_PDF_BYTES = 100 * 1024 * 1024
"""Streamed download cap (design §6.3): never buffer more than this for one candidate."""

ARXIV_MIN_INTERVAL_S = 3.0
"""arXiv asks for at most 1 request per 3 s (design §13.2)."""

DOWNLOAD_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
DOWNLOAD_CHUNK_BYTES = 1 << 16

#: Media types that mean "you got a web page, not a file".
HTML_MEDIA_TYPES = frozenset({"text/html", "application/xhtml+xml"})

Sleep = Callable[[float], Awaitable[None]]
Monotonic = Callable[[], float]


class InvalidPdfError(ValueError):
    """The bytes are not a usable PDF (HTML page, missing ``%PDF-`` magic, bad size)."""


class PaperNotFound(LookupError):
    """``attach_uploaded_pdf`` was called with an unknown paper id (the API maps this to 404)."""


def validate_pdf(data: bytes, content_type: str | None = None) -> None:
    """Raise :class:`InvalidPdfError` unless ``data`` is a plausible PDF.

    Checks, in order: the content type is not HTML, the ``%PDF-`` magic bytes are present, and
    the size is within ``[MIN_PDF_BYTES, MAX_PDF_BYTES]``.
    """
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    if media_type in HTML_MEDIA_TYPES:
        raise InvalidPdfError(f"content type {media_type!r} is an HTML page, not a PDF")
    if not data.startswith(PDF_MAGIC):
        raise InvalidPdfError("missing %PDF- magic bytes")
    if len(data) < MIN_PDF_BYTES:
        raise InvalidPdfError(f"only {len(data)} bytes, below the {MIN_PDF_BYTES} byte minimum")
    if len(data) > MAX_PDF_BYTES:
        raise InvalidPdfError(f"{len(data)} bytes, above the {MAX_PDF_BYTES} byte cap")


class ArxivGate:
    """Spaces out arXiv downloads to at most one request per ``min_interval_s`` (design §13.2).

    Process-wide by default (module singleton), so politeness holds across papers too. ``sleep``
    and ``monotonic`` are injectable for tests.
    """

    def __init__(
        self,
        min_interval_s: float = ARXIV_MIN_INTERVAL_S,
        *,
        sleep: Sleep = asyncio.sleep,
        monotonic: Monotonic = time.monotonic,
    ) -> None:
        self.min_interval_s = min_interval_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_at: float | None = None
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        """Block until another arXiv request is allowed, then record it."""
        async with self._lock:
            now = self._monotonic()
            if self._last_at is not None:
                delay = self.min_interval_s - (now - self._last_at)
                if delay > 0:
                    await self._sleep(delay)
            self._last_at = self._monotonic()


_DEFAULT_ARXIV_GATE = ArxivGate()


class _CandidateRejected(Exception):
    """Internal: this candidate did not yield a usable PDF; try the next one."""


async def _download(
    client: httpx.AsyncClient, url: str, *, max_bytes: int
) -> tuple[bytes, str | None]:
    """Download one candidate URL (redirects followed, size-capped while streaming) and
    validate the result. Raises :class:`_CandidateRejected` on any failure."""
    try:
        async with client.stream(
            "GET", url, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT
        ) as response:
            if response.status_code != httpx.codes.OK:
                raise _CandidateRejected(f"HTTP {response.status_code} for {url}")
            content_type = response.headers.get("content-type")
            buf = bytearray()
            async for chunk in response.aiter_bytes(DOWNLOAD_CHUNK_BYTES):
                buf += chunk
                if len(buf) > max_bytes:
                    raise _CandidateRejected(f"larger than {max_bytes} bytes: {url}")
            data = bytes(buf)
    except httpx.HTTPError as exc:
        raise _CandidateRejected(f"{type(exc).__name__} for {url}: {exc}") from exc
    try:
        validate_pdf(data, content_type)
    except InvalidPdfError as exc:
        raise _CandidateRejected(f"{url}: {exc}") from exc
    return data, content_type


async def _store_pdf(
    session: AsyncSession,
    store: BlobStore,
    paper: Paper,
    *,
    data: bytes,
    url: str | None,
    source: SourceName,
    label: str | None,
) -> Artifact:
    """Store the bytes and create the paper's ``pdf`` artifact, deduplicated by sha256: if the
    paper already has a pdf artifact for these exact bytes (step re-run, or two candidate URLs
    serving the same file), that row is returned and no new one is created."""
    blob = await store.put(data, namespace=PDF_NAMESPACE, ext=PDF_EXT)
    result = await session.execute(
        select(Artifact).where(
            Artifact.paper_id == paper.id,
            Artifact.kind == ArtifactKind.PDF,
            Artifact.sha256 == blob.sha256,
        )
    )
    existing = result.scalar_one_or_none()
    if existing is not None:
        return existing
    artifact = Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.PDF,
        url=url,
        storage_key=blob.key,
        sha256=blob.sha256,
        mime=PDF_MIME,
        source=source,
        label=label,
    )
    session.add(artifact)
    await session.flush()
    return artifact


async def find_and_fetch_pdf(
    session: AsyncSession,
    paper: Paper,
    *,
    provider: PdfCandidateProvider,
    store: BlobStore,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
    max_bytes: int = MAX_PDF_BYTES,
    arxiv_gate: ArxivGate | None = None,
) -> Artifact | None:
    """Try the paper's PDF candidates in order and store the first valid one.

    Returns the ``pdf`` artifact on success (``paper.pdf_status = found``, flushed here), or
    ``None`` when no candidate worked (``paper.pdf_status = not_found`` is **set but not
    flushed** — the caller, ``pdf_search``, commits it together with ``status = needs_pdf``
    after its ``on_needs_pdf`` hook, so no ``papers`` UPDATE is pending across the hook's LLM
    call). :class:`SourceUnavailable` from ``provider`` propagates so the pipeline can defer;
    ``paper.pdf_status`` stays ``searching`` in that case (also unflushed; the runner rolls the
    step back anyway).

    Downloads use an ``httpx`` client from :func:`paperz.core.http.create_http_client`
    (``http_client`` overrides it, e.g. in tests), follow redirects, and are streamed with a
    ``max_bytes`` cap. arXiv candidates go through the politeness gate (1 request / 3 s).
    """
    ids = ExternalIds(
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        s2_id=paper.s2_id,
        pmid=paper.pmid,
        pmcid=paper.pmcid,
    )
    # Set but not flushed: on the no-artifact path the caller flushes pdf_status together with
    # the park, after the on_needs_pdf hook (no papers row lock across the hook's LLM call).
    paper.pdf_status = PdfStatus.SEARCHING

    # SourceUnavailable propagates on purpose: the pipeline defers instead of parking.
    candidates = await provider.pdf_candidates(ids)

    async def run(client: httpx.AsyncClient) -> Artifact | None:
        gate = arxiv_gate if arxiv_gate is not None else _DEFAULT_ARXIV_GATE
        for candidate in candidates:
            if candidate.source == SourceName.ARXIV:
                await gate.wait()
            try:
                data, _content_type = await _download(client, candidate.url, max_bytes=max_bytes)
            except _CandidateRejected:
                continue
            artifact = await _store_pdf(
                session,
                store,
                paper,
                data=data,
                url=candidate.url,
                source=candidate.source,
                label=candidate.license,
            )
            paper.pdf_status = PdfStatus.FOUND
            await session.flush()
            return artifact
        # No artifact: set not_found but leave the flush to the caller (see docstring).
        paper.pdf_status = PdfStatus.NOT_FOUND
        return None

    if http_client is not None:
        return await run(http_client)
    async with create_http_client(settings) as client:
        return await run(client)


async def attach_uploaded_pdf(
    session: AsyncSession,
    paper_id: UUID,
    data: bytes,
    filename: str,
    *,
    store: BlobStore,
    content_type: str | None = None,
) -> Artifact:
    """Validate and store a user-uploaded PDF and attach it to the paper.

    Same validation/storage as :func:`find_and_fetch_pdf`, with ``source = upload``,
    ``label = filename`` and ``paper.pdf_status = uploaded``. ``content_type`` (the upload's
    declared media type, T8b passes it through) is checked by :func:`validate_pdf` so an HTML
    page served as ``text/html`` is rejected even if its bytes happen to start with ``%PDF-``.
    Raises :class:`PaperNotFound` for an unknown paper id and :class:`InvalidPdfError` for
    bytes that are not a usable PDF.
    """
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise PaperNotFound(f"paper {paper_id} not found")
    validate_pdf(data, content_type)
    artifact = await _store_pdf(
        session,
        store,
        paper,
        data=data,
        url=None,
        source=SourceName.UPLOAD,
        label=filename,
    )
    paper.pdf_status = PdfStatus.UPLOADED
    await session.flush()
    return artifact
