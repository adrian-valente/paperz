"""Review: ``extract_artifacts`` write semantics (focus 7: dedupe, resolver URLs, never touching
human/upload rows) — trying to produce duplicate or divergent artifact rows.
"""

import uuid
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ArtifactKind, LlmTask, SectionKind, SourceName
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Artifact
from paperz.pipeline.steps.analyze.extract_artifacts import ExtractArtifactsSubstep
from paperz.schemas.llm_outputs import (
    ExtractArtifactsOutput,
    ExtractedArtifact,
    LlmArtifactKind,
)
from tests.test_steps_analyze_artifacts import make_artifact, make_paper, make_section

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


def ctx_of(session: AsyncSession, paper_id: uuid.UUID, llm: FakeLlmClient) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=session,
        llm=llm,
        publish=RecordingPublisher(),
    )


async def artifacts_of(session: AsyncSession, paper_id: uuid.UUID) -> list[Artifact]:
    return list(
        (await session.execute(select(Artifact).where(Artifact.paper_id == paper_id)))
        .scalars()
        .all()
    )


def verdict_responder(verdicts: list[tuple[str, LlmArtifactKind, str | None]]) -> Any:
    def respond(messages: Any, output_model: type[BaseModel]) -> BaseModel:
        return ExtractArtifactsOutput(
            artifacts=[
                ExtractedArtifact(reference=ref, kind=kind, label=label, rationale="r")
                for ref, kind, label in verdicts
            ]
        )

    return respond


@pytest.mark.db
async def test_duplicate_verdict_references_must_not_duplicate_rows(
    db_session: AsyncSession,
) -> None:
    """The LLM answer echoes the same new reference twice (the output model allows it): the
    (paper_id, url) dedupe invariant must still hold — one row."""
    paper = await make_paper(db_session)
    await make_section(db_session, paper, SectionKind.DATA_AVAILABILITY, "Data at GSE111111.")
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: verdict_responder(
                [
                    ("GSE111111", LlmArtifactKind.DATASET, "ds"),
                    ("GSE111111", LlmArtifactKind.DATASET, "ds"),
                ]
            )
        }
    )
    substep = ExtractArtifactsSubstep()
    await substep.run(ctx_of(db_session, paper.id, llm))
    rows = await artifacts_of(db_session, paper.id)
    assert len(rows) == 1, f"duplicate verdict references produced {len(rows)} artifact rows"
    assert await substep.is_current(ctx_of(db_session, paper.id, llm)) is True


@pytest.mark.db
async def test_repo_url_variant_must_dedupe_against_regex_candidate(
    db_session: AsyncSession,
) -> None:
    """T20's regex pass normalizes repo URLs (strips ``.git``/``www``); a verdict echoing the
    ``.git`` form of the same repo must map to the same (paper_id, url) key, not insert a twin."""
    paper = await make_paper(db_session)
    candidate = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/ours/repo",
        label="github.com/ours/repo (methods)",
        source=SourceName.REGEX_EXTRACTED,
    )
    await make_section(
        db_session, paper, SectionKind.CODE_AVAILABILITY, "Code at github.com/ours/repo."
    )
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: verdict_responder(
                [("https://github.com/ours/repo.git", LlmArtifactKind.CODE, "our repo")]
            )
        }
    )
    substep = ExtractArtifactsSubstep()
    ctx = ctx_of(db_session, paper.id, llm)
    await substep.run(ctx)
    rows = await artifacts_of(db_session, paper.id)
    assert len(rows) == 1, (
        f"a .git-variant verdict created a second artifact row for the same repo: "
        f"{[r.url for r in rows]}"
    )
    assert rows[0].id == candidate.id  # the candidate was updated in place
    assert await substep.is_current(ctx) is True, "the sub-step must be current after applying"


@pytest.mark.db
async def test_human_and_upload_artifacts_never_touched_and_block_duplicates(
    db_session: AsyncSession,
) -> None:
    """Regression (focus 7): human/upload rows are not updated or deleted, and a verdict with
    their key does not insert a duplicate."""
    paper = await make_paper(db_session)
    human = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.DATASET,
        url="https://github.com/human/picked",
        label="human pick",
        source=SourceName.HUMAN,
    )
    upload = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.SUPPLEMENTARY,
        url="https://example.com/sup.pdf",
        label="uploaded pdf",
        source=SourceName.UPLOAD,
    )
    candidate = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/ours/repo",
        label="github.com/ours/repo (methods)",
    )
    await make_section(
        db_session, paper, SectionKind.CODE_AVAILABILITY, "Code at github.com/ours/repo."
    )
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: verdict_responder(
                [
                    ("https://github.com/ours/repo", LlmArtifactKind.CODE, "our repo"),
                    ("https://github.com/human/picked", LlmArtifactKind.IRRELEVANT, None),
                    ("https://example.com/sup.pdf", LlmArtifactKind.IRRELEVANT, None),
                ]
            )
        }
    )
    substep = ExtractArtifactsSubstep()
    await substep.run(ctx_of(db_session, paper.id, llm))
    rows = await artifacts_of(db_session, paper.id)
    by_id = {r.id: r for r in rows}
    assert by_id[human.id].source is SourceName.HUMAN and by_id[human.id].label == "human pick"
    assert by_id[upload.id].source is SourceName.UPLOAD and by_id[upload.id].label == "uploaded pdf"
    assert by_id[candidate.id].source is SourceName.LLM_EXTRACTED
    assert len(rows) == 3  # no duplicate of the human/upload rows


@pytest.mark.db
async def test_all_irrelevant_with_sections_present_never_becomes_current(
    db_session: AsyncSession,
) -> None:
    """Documents the known follow-up: availability sections exist but the answer is entirely
    irrelevant -> no llm_extracted row -> is_current stays False, so every reprocess re-runs the
    sub-step (one cached LLM call in production). Asserts the behavior so a fix is visible."""
    paper = await make_paper(db_session)
    await make_section(
        db_session, paper, SectionKind.DATA_AVAILABILITY, "Code at https://github.com/someone/else."
    )
    await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/someone/else",
        label="github.com/someone/else (references)",
    )
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: verdict_responder(
                [("https://github.com/someone/else", LlmArtifactKind.IRRELEVANT, None)]
            )
        }
    )
    substep = ExtractArtifactsSubstep()
    ctx = ctx_of(db_session, paper.id, llm)
    await substep.run(ctx)
    rows = await artifacts_of(db_session, paper.id)
    assert rows == []  # the cited tool's repo was deleted
    assert await substep.is_current(ctx) is False, (
        "sections remain but no llm_extracted row exists: is_current is False forever "
        "(documented follow-up; each reprocess makes one cached LLM call)"
    )
