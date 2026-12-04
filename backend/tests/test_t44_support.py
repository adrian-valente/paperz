"""Shared seeding helpers for the T44 tests (search engine + API, embedding coverage).

All helpers run inside the rolled-back ``db_session`` (or the API's ``db``) fixture. Vectors are
built as unit vectors / known combinations so cosine similarities are exact and ranking tests do
not depend on real embeddings; the query embedding comes from a controllable fake LLM client.
"""

import uuid
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    PaperStatus,
    PdfStatus,
    SourceName,
)
from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, EMBEDDING_DIM, EmbeddingResult, LlmUsage
from paperz.models.analysis import (
    Chunk,
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperType,
    Summary,
)
from paperz.models.annotations import Annotation
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAuthor
from paperz.models.users import User


#: A unit vector along axis ``i`` — cosine similarity with another unit vector is exact.
def unit(dim_i: int, dim: int = EMBEDDING_DIM) -> list[float]:
    vec = [0.0] * dim
    vec[dim_i] = 1.0
    return vec


def combine(*pairs: tuple[float, list[float]]) -> list[float]:
    """A linear combination of vectors (cosine similarities to the inputs are then known)."""
    out = [0.0] * EMBEDDING_DIM
    for weight, vec in pairs:
        for i, value in enumerate(vec):
            out[i] += weight * value
    return out


class StaticEmbedLlm(FakeLlmClient):
    """A fake LLM client whose ``embed`` returns a fixed vector for every text (the first call is
    the query embedding in search). ``unavailable`` still raises ``LlmUnavailable``; ``delay_s``
    sleeps before answering (to exercise the query-embedding timeout)."""

    def __init__(
        self,
        vector: list[float] | None = None,
        *,
        delay_s: float = 0.0,
        unavailable: int = 0,
    ) -> None:
        super().__init__()
        self.vector = vector if vector is not None else unit(0)
        self.delay_s = delay_s
        self.unavailable = unavailable

    async def embed(self, texts: Any, *, paper_id: UUID | None = None) -> EmbeddingResult:
        import asyncio

        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.unavailable > 0:
            self.unavailable -= 1
            from paperz.contracts.llm import LlmUnavailable

            raise LlmUnavailable(60.0)
        self.embedded.extend(texts)
        usage = LlmUsage(model=DEFAULT_EMBED_MODEL, input_tokens=1, output_tokens=0, cost_usd=0.0)
        return EmbeddingResult(vectors=[self.vector for _ in texts], usage=usage)


async def make_user(db: AsyncSession, name: str = "Ada Lovelace") -> User:
    user = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        password_hash="argon2id$placeholder",
        name=name,
    )
    db.add(user)
    await db.flush()
    return user


async def make_paper(
    db: AsyncSession,
    *,
    title: str,
    abstract: str | None = None,
    year: int | None = 2020,
    status: PaperStatus = PaperStatus.READY,
    pdf_status: PdfStatus = PdfStatus.FOUND,
    min_depth: int = 0,
    is_seed: bool = True,
    embedding: list[float] | None = None,
    embedding_model: str | None = DEFAULT_EMBED_MODEL,
    embedding_summary_version: int | None = None,
    doi: str | None = None,
) -> Paper:
    paper = Paper(
        id=uuid.uuid4(),
        title=title,
        abstract=abstract,
        year=year,
        status=status,
        pdf_status=pdf_status,
        min_depth=min_depth,
        is_seed=is_seed,
        doi=doi or f"10.5555/t44-{uuid.uuid4().hex[:8]}",
        embedding=embedding,
        embedding_model=embedding_model if embedding is not None else None,
        embedding_summary_version=embedding_summary_version,
    )
    db.add(paper)
    await db.flush()
    return paper


async def add_author(db: AsyncSession, paper: Paper, name: str, position: int = 0) -> None:
    author = Author(id=uuid.uuid4(), name=name)
    db.add(author)
    await db.flush()
    db.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=position))
    await db.flush()


async def make_chunk(
    db: AsyncSession,
    paper: Paper,
    *,
    text: str,
    ordinal: int = 0,
    page_from: int | None = 1,
    page_to: int | None = 1,
    embedding: list[float] | None = None,
    embedding_model: str | None = DEFAULT_EMBED_MODEL,
) -> Chunk:
    chunk = Chunk(
        id=uuid.uuid4(),
        paper_id=paper.id,
        ordinal=ordinal,
        text=text,
        page_from=page_from,
        page_to=page_to,
        embedding=embedding,
        embedding_model=embedding_model if embedding is not None else None,
    )
    db.add(chunk)
    await db.flush()
    return chunk


async def refresh_chunk_tsv(db: AsyncSession, paper_id: UUID) -> None:
    """Fill ``chunks.tsv`` the way T20's parse step does (one UPDATE with ``to_tsvector``)."""
    await db.execute(
        text(
            "UPDATE chunks SET tsv = to_tsvector('english'::regconfig, text) WHERE paper_id = :id"
        ),
        {"id": paper_id},
    )


async def make_artifact(
    db: AsyncSession, paper: Paper, *, kind: ArtifactKind = ArtifactKind.PDF
) -> Artifact:
    artifact = Artifact(
        id=uuid.uuid4(),
        paper_id=paper.id,
        kind=kind,
        storage_key=f"pdfs/{uuid.uuid4().hex}.pdf",
        mime="application/pdf",
        source=SourceName.UPLOAD,
    )
    db.add(artifact)
    await db.flush()
    return artifact


async def make_annotation(
    db: AsyncSession,
    paper: Paper,
    artifact: Artifact,
    user: User,
    *,
    page: int = 1,
    quote: str = "quoted passage",
    note_md: str | None = None,
    color: AnnotationColor = AnnotationColor.YELLOW,
) -> Annotation:
    annotation = Annotation(
        id=uuid.uuid4(),
        paper_id=paper.id,
        artifact_id=artifact.id,
        user_id=user.id,
        page=page,
        rects=[{"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}],
        quote=quote,
        note_md=note_md,
        color=color,
    )
    db.add(annotation)
    await db.flush()
    return annotation


async def make_citation(db: AsyncSession, citing: Paper, cited: Paper) -> Citation:
    citation = Citation(id=uuid.uuid4(), citing_id=citing.id, cited_id=cited.id)
    db.add(citation)
    await db.flush()
    return citation


async def make_paper_type(db: AsyncSession, key: str) -> PaperType:
    """The active ``paper_types`` row for ``key`` — the migration-seeded default when it exists
    (0008 seeds method/review/...), created otherwise."""
    from sqlalchemy import select

    row = (
        await db.execute(select(PaperType).where(PaperType.key == key, PaperType.active.is_(True)))
    ).scalar_one_or_none()
    if row is not None:
        return row
    row = PaperType(id=uuid.uuid4(), key=key, name=key.title(), active=True, version=1)
    db.add(row)
    await db.flush()
    return row


async def classify_paper(
    db: AsyncSession, paper: Paper, type_row: PaperType, *, source: ClassificationSource
) -> PaperClassification:
    row = PaperClassification(
        id=uuid.uuid4(),
        paper_id=paper.id,
        primary_type_id=type_row.id,
        secondary_type_ids=[],
        confidence=1.0 if source is ClassificationSource.HUMAN else 0.9,
        source=source,
        paper_type_version=type_row.version,
    )
    db.add(row)
    await db.flush()
    return row


async def make_citation_type(db: AsyncSession, key: str) -> CitationType:
    """The active ``citation_types`` row for ``key`` (0008 seeds them), created if missing."""
    from sqlalchemy import select

    row = (
        await db.execute(
            select(CitationType).where(CitationType.key == key, CitationType.active.is_(True))
        )
    ).scalar_one_or_none()
    if row is not None:
        return row
    row = CitationType(id=uuid.uuid4(), key=key, name=key.replace("_", " "), active=True, version=1)
    db.add(row)
    await db.flush()
    return row


async def classify_citation(
    db: AsyncSession,
    citation: Citation,
    type_row: CitationType,
    *,
    source: ClassificationSource,
) -> CitationClassification:
    row = CitationClassification(
        id=uuid.uuid4(),
        citation_id=citation.id,
        citation_type_id=type_row.id,
        confidence=0.9,
        source=source,
        citation_type_version=type_row.version,
    )
    db.add(row)
    await db.flush()
    return row


async def make_label(db: AsyncSession, pool: LabelPool, name: str) -> Label:
    label = Label(id=uuid.uuid4(), pool_id=pool.id, name=name, created_by=LabelCreatedBy.USER)
    db.add(label)
    await db.flush()
    return label


async def make_pool(db: AsyncSession, name: str = "Topics") -> LabelPool:
    pool = LabelPool(id=uuid.uuid4(), name=name, auto_label=True, version=1)
    db.add(pool)
    await db.flush()
    return pool


async def assign_label(
    db: AsyncSession, paper: Paper, label: Label, *, rejected: bool = False
) -> PaperLabel:
    row = PaperLabel(
        id=uuid.uuid4(),
        paper_id=paper.id,
        label_id=label.id,
        source=PaperLabelSource.LLM,
        rejected=rejected,
    )
    db.add(row)
    await db.flush()
    return row


async def make_summary(
    db: AsyncSession, paper: Paper, type_row: PaperType, *, version: int = 1, tldr: str = "A tldr."
) -> Summary:
    summary = Summary(
        id=uuid.uuid4(),
        paper_id=paper.id,
        version=version,
        primary_type_id=type_row.id,
        content={"contributions": ["contribution one"]},
        tldr=tldr,
    )
    db.add(summary)
    await db.flush()
    return summary
