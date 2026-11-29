"""Review tests (T20): the known interaction bug between the parse step's list-shaped
``citations.contexts`` and the resolve step's ``_merge_contexts`` (T7's file).

T20's parse step canonicalizes ``citations.contexts`` to the sprint-2 **list** shape
(``[{"sentence", "section_kind", "page", "source"}, ...]`` — what ``paperz.models.papers.Citation``
and ``paperz.admin.outputs`` document as canonical). The resolve step's ``_merge_contexts`` still
does ``dict(edge.contexts or {})``, which raises ``ValueError`` on a non-empty list. A reprocess
that re-runs ``resolve`` on an already-parsed paper therefore crashes every attempt and the queue
item ends up ``failed``.

These tests are expected to FAIL against the current implementation (evidence for the finding);
once ``_merge_contexts`` tolerates the list shape they become regression tests.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakeSourceClient,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext, StepResult
from paperz.contracts.sources import (
    ExternalIds,
    SourceAuthor,
    SourcePaper,
    SourceRef,
)
from paperz.core.settings import Settings
from paperz.models.papers import Citation, Paper
from paperz.pipeline.steps.resolve import ResolveStep, _merge_contexts

pytestmark = pytest.mark.db

SEED_DOI = "10.5555/t20-review-seed"
CITED_DOI = "10.5555/t20-review-cited"


def make_ctx(session: AsyncSession, paper_id: uuid.UUID, *, depth: int = 0) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=depth,
        exploration_run_id=None,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


def test_merge_contexts_tolerates_list_shaped_contexts() -> None:
    """The exact shape the parse step writes (non-empty list of element dicts): the merge must
    not raise and must keep the existing grobid elements. Expected to FAIL until
    ``_merge_contexts`` handles the list shape."""
    edge = Citation(
        citing_id=uuid.uuid4(),
        cited_id=uuid.uuid4(),
        sources=["grobid"],
        contexts=[
            {
                "sentence": "We follow their approach.",
                "section_kind": "methods",
                "page": 3,
                "source": "grobid",
            }
        ],
    )
    ref = SourceRef(ids=ExternalIds(doi=CITED_DOI), contexts=["s2 context"], intents=["background"])
    _merge_contexts(edge, SourceName.S2, ref)  # must not raise
    sentences = (
        [e["sentence"] for e in edge.contexts if isinstance(e, dict)]
        if isinstance(edge.contexts, list)
        else []
    )
    assert "We follow their approach." in sentences


async def test_reprocess_resolve_after_parse_does_not_crash(
    db_session: AsyncSession, settings: Settings
) -> None:
    """End-to-end: a paper whose citation edge already carries parse-written (list) contexts is
    re-resolved (reprocess). The step must merge the S2 contexts without raising."""
    citing = Paper(doi=SEED_DOI, title="Seed paper", year=2024)
    cited = Paper(doi=CITED_DOI, title="Cited paper", year=2020)
    db_session.add_all([citing, cited])
    await db_session.flush()
    # what T20's parse step left on the edge: list-shaped contexts, source "grobid"
    db_session.add(
        Citation(
            citing_id=citing.id,
            cited_id=cited.id,
            sources=["grobid"],
            contexts=[
                {
                    "sentence": "We follow their approach.",
                    "section_kind": "methods",
                    "page": 3,
                    "source": "grobid",
                }
            ],
        )
    )
    await db_session.flush()

    s2_record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=SEED_DOI, s2_id=f"{3:040x}"),
        title="Seed paper",
        authors=[SourceAuthor(name="Seed Author")],
        year=2024,
        references=[
            SourceRef(
                ids=ExternalIds(doi=CITED_DOI),
                title="Cited paper",
                year=2020,
                contexts=["S2 says this is background."],
                intents=["background"],
            )
        ],
    )
    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [s2_record])}, settings=settings
    )
    result = await step.run(make_ctx(db_session, citing.id))
    assert result == StepResult.proceed()

    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 1  # merged, not duplicated
    sentences = (
        [e["sentence"] for e in edges[0].contexts if isinstance(e, dict)]
        if isinstance(edges[0].contexts, list)
        else []
    )
    assert "We follow their approach." in sentences
