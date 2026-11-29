"""Tests for the ``extract_artifacts`` analysis sub-step (planning T21b;
``paperz.pipeline.steps.analyze.extract_artifacts``).

All tests use ``FakeLlmClient`` (never a real provider) and the ``db_session`` fixture (a
transaction rolled back after each test). The T17 seed rows (active ``prompt_templates`` v1 from
migration 0008) are ensured per test with :func:`paperz.llm.defaults.ensure_defaults`.
"""

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ArtifactKind, LlmTask, SectionKind, SourceName
from paperz.contracts.fakes import FakeLlmClient, LlmResponder, RecordingPublisher
from paperz.contracts.llm import LlmMessage, LlmUnavailable
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperSection, PaperType, Summary
from paperz.models.papers import Artifact, Paper
from paperz.pipeline.steps.analyze.extract_artifacts import (
    ExtractArtifactsSubstep,
    _dedupe_key,
    _match_type,
    _reference_of,
    resolver_url,
)
from paperz.schemas.llm_outputs import ExtractArtifactsOutput, ExtractedArtifact, LlmArtifactKind


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


async def make_paper(session: AsyncSession, title: str = "Paper B", **kwargs: Any) -> Paper:
    paper = Paper(title=title, **kwargs)
    session.add(paper)
    await session.flush()
    return paper


async def make_section(
    session: AsyncSession, paper: Paper, kind: SectionKind, text: str, ordinal: int = 0
) -> PaperSection:
    section = PaperSection(
        paper_id=paper.id, ordinal=ordinal, kind=kind, heading=kind.value, text=text
    )
    session.add(section)
    await session.flush()
    return section


async def make_artifact(
    session: AsyncSession,
    paper: Paper,
    *,
    kind: ArtifactKind = ArtifactKind.CODE,
    url: str | None = None,
    label: str | None = None,
    source: SourceName = SourceName.REGEX_EXTRACTED,
) -> Artifact:
    artifact = Artifact(paper_id=paper.id, kind=kind, url=url, label=label, source=source)
    session.add(artifact)
    await session.flush()
    return artifact


def make_ctx(session: AsyncSession, paper_id: uuid.UUID, llm: FakeLlmClient) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=session,
        llm=llm,
        publish=RecordingPublisher(),
    )


def artifacts_responder(
    verdicts: Mapping[str, tuple[LlmArtifactKind, str | None]],
) -> LlmResponder:
    """A fixed answer (the same shape the E2E mock LLM would give): ``verdicts`` maps each echoed
    reference to (kind, label)."""

    def respond(messages: Sequence[LlmMessage], output_model: type[BaseModel]) -> BaseModel:
        return ExtractArtifactsOutput(
            artifacts=[
                ExtractedArtifact(
                    reference=reference,
                    kind=kind,
                    label=label,
                    rationale=f"because of the availability text ({reference})",
                )
                for reference, (kind, label) in verdicts.items()
            ]
        )

    return respond


async def all_artifacts(session: AsyncSession, paper_id: uuid.UUID) -> list[Artifact]:
    return list(
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.paper_id == paper_id)
                .order_by(Artifact.created_at, Artifact.id)
            )
        )
        .scalars()
        .all()
    )


def call_count(llm: FakeLlmClient, task: LlmTask) -> int:
    return sum(1 for call in llm.calls if call.task is task)


# --- unit tests for the helpers ---------------------------------------------------------------


def test_match_type_categories() -> None:
    assert _match_type("https://github.com/ours/repo") == "url"
    assert _match_type("https://gitlab.com/ours/repo") == "url"
    assert _match_type("https://huggingface.co/ours/model") == "url"
    assert _match_type("10.5281/zenodo.123456") == "dataset_doi"
    assert _match_type("https://doi.org/10.5281/zenodo.123456") == "dataset_doi"
    assert _match_type("10.6084/m9.figshare.123") == "dataset_doi"
    assert _match_type("GSE123456") == "accession"
    assert _match_type("PRJNA123") == "accession"


def test_dedupe_key_and_reference() -> None:
    assert _dedupe_key("https://github.com/a/b", "x") == "https://github.com/a/b"
    assert _dedupe_key(None, "GSE123") == "GSE123"  # unmappable: the raw string is the key
    # mappable references normalize to their resolver URL on both sides of the comparison
    assert _dedupe_key(None, "GSE123456") == _dedupe_key(
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE123456", "whatever"
    )
    artifact = Artifact(paper_id=uuid.uuid4(), kind=ArtifactKind.DATASET, url=None, label="GSE123")
    assert _reference_of(artifact) == "GSE123"


def test_resolver_url_maps_references_to_usable_links() -> None:
    # URLs pass through unchanged
    assert resolver_url("https://github.com/a/b") == "https://github.com/a/b"
    assert resolver_url("http://example.com/x") == "http://example.com/x"
    # dataset DOIs -> doi.org resolver
    assert resolver_url("10.5281/zenodo.123456") == "https://doi.org/10.5281/zenodo.123456"
    assert (
        resolver_url("https://doi.org/10.6084/m9.figshare.99")
        == "https://doi.org/10.6084/m9.figshare.99"
    )
    # accessions -> their resolver URLs (same builders as T20's regex pass)
    assert (
        resolver_url("GSE123456") == "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE123456"
    )
    assert resolver_url("PRJNA123") == "https://www.ncbi.nlm.nih.gov/bioproject/PRJNA123"
    assert resolver_url("SRR123456") == "https://www.ncbi.nlm.nih.gov/sra/SRR123456"
    # anything unrecognized is not a link
    assert resolver_url("available upon request") is None


# --- sub-step tests ---------------------------------------------------------------------------


@pytest.mark.db
async def test_no_inputs_is_current_and_makes_no_call(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    llm = FakeLlmClient(responders={LlmTask.EXTRACT_ARTIFACTS: artifacts_responder({})})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ExtractArtifactsSubstep()
    assert await substep.is_current(ctx) is True
    await substep.run(ctx)
    assert llm.calls == []


@pytest.mark.db
async def test_verdicts_replace_candidates_and_add_section_urls(db_session: AsyncSession) -> None:
    """The cited tool's repo is judged irrelevant and removed; the paper's own dataset/code links
    stay (as llm_extracted verdict rows); a URL found only in the availability section is added."""
    paper = await make_paper(db_session, title="Paper B")
    await make_section(
        db_session,
        paper,
        SectionKind.DATA_AVAILABILITY,
        "Data are deposited at https://github.com/ours/project-page and in GEO under GSE99999. "
        "We used the tool of https://github.com/tool/tool.",
    )
    own_code = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/ours/code",
        label="https://github.com/ours/code",
    )
    tool_repo = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/tool/tool",
        label="https://github.com/tool/tool",
    )
    await make_artifact(db_session, paper, kind=ArtifactKind.DATASET, url=None, label="GSE99999")
    zenodo = await make_artifact(
        db_session, paper, kind=ArtifactKind.DATASET, url=None, label="10.5281/zenodo.42"
    )
    human = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.SUPPLEMENTARY,
        url="https://example.com/human-supplement",
        label="human supp",
        source=SourceName.HUMAN,
    )

    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {
                    "https://github.com/ours/code": (LlmArtifactKind.CODE, "Our code repository"),
                    "https://github.com/tool/tool": (LlmArtifactKind.IRRELEVANT, None),
                    "GSE99999": (LlmArtifactKind.DATASET, "GEO dataset GSE99999"),
                    "10.5281/zenodo.42": (LlmArtifactKind.DATASET, "Zenodo archive"),
                    "https://github.com/ours/project-page": (LlmArtifactKind.CODE, "Project page"),
                }
            )
        }
    )
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ExtractArtifactsSubstep()
    assert await substep.is_current(ctx) is False
    await substep.run(ctx)

    assert call_count(llm, LlmTask.EXTRACT_ARTIFACTS) == 1
    call = llm.calls[0]
    user = call.messages[-1]["content"]
    assert "Data are deposited" in user  # availability section text
    assert "https://github.com/tool/tool (url)" in user  # regex hit with its match type
    assert "GSE99999 (accession)" in user
    assert "10.5281/zenodo.42 (dataset_doi)" in user
    assert call.paper_id == paper.id

    rows = await all_artifacts(db_session, paper.id)
    by_key = {_dedupe_key(r.url, r.label): r for r in rows}
    # the cited tool's repository is gone
    assert "https://github.com/tool/tool" not in by_key
    assert not any(r.id == tool_repo.id for r in rows)
    # own code: same row, flipped to the llm verdict
    own = by_key["https://github.com/ours/code"]
    assert own.id == own_code.id
    assert own.source is SourceName.LLM_EXTRACTED
    assert own.kind is ArtifactKind.CODE
    assert own.label == "Our code repository"
    # accession + DOI: the verdict row's url is the resolver link, the raw identifier stays
    # in the label, and the dedupe key normalizes to the link
    geo = by_key[_dedupe_key(None, "GSE99999")]
    assert geo.source is SourceName.LLM_EXTRACTED
    assert geo.kind is ArtifactKind.DATASET
    assert geo.url == "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE99999"
    assert geo.label is not None and "GSE99999" in geo.label  # raw id kept in the label
    assert geo.label == "GEO dataset GSE99999"
    doi = by_key[_dedupe_key(None, "10.5281/zenodo.42")]  # raw key normalizes
    assert doi.kind is ArtifactKind.DATASET
    assert doi.id == zenodo.id
    assert doi.url == "https://doi.org/10.5281/zenodo.42"
    assert doi.label == "Zenodo archive (10.5281/zenodo.42)"
    # URL found only in the availability section: new llm_extracted row
    new = by_key["https://github.com/ours/project-page"]
    assert new.source is SourceName.LLM_EXTRACTED
    assert new.kind is ArtifactKind.CODE
    assert new.label == "Project page"
    # the human artifact is untouched
    assert by_key["https://example.com/human-supplement"].id == human.id
    assert by_key["https://example.com/human-supplement"].source is SourceName.HUMAN
    assert len(rows) == 5  # no duplicates
    assert await substep.is_current(ctx) is True


@pytest.mark.db
async def test_human_artifact_blocks_duplicate_and_is_never_touched(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(db_session)
    human = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.DATASET,
        url="https://github.com/ours/data",
        label="human label",
        source=SourceName.UPLOAD,
    )
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {"https://github.com/ours/data": (LlmArtifactKind.DATASET, "llm label")}
            )
        }
    )
    ctx = make_ctx(db_session, paper.id, llm)
    await ExtractArtifactsSubstep().run(ctx)
    rows = await all_artifacts(db_session, paper.id)
    assert len(rows) == 1  # no duplicate inserted
    assert rows[0].id == human.id
    assert rows[0].source is SourceName.UPLOAD
    assert rows[0].label == "human label"


@pytest.mark.db
async def test_rerun_is_idempotent_and_dedupes(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    await make_section(
        db_session, paper, SectionKind.CODE_AVAILABILITY, "Code at https://github.com/ours/code."
    )
    candidate = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/ours/code",
        label="https://github.com/ours/code",
    )
    verdicts = {"https://github.com/ours/code": (LlmArtifactKind.CODE, "Our code")}
    llm = FakeLlmClient(responders={LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(verdicts)})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ExtractArtifactsSubstep()
    await substep.run(ctx)
    assert call_count(llm, LlmTask.EXTRACT_ARTIFACTS) == 1
    assert await substep.is_current(ctx) is True
    rows_after_first = await all_artifacts(db_session, paper.id)
    assert len(rows_after_first) == 1

    await substep.run(ctx)  # a reprocess that reaches run() again must not duplicate
    assert call_count(llm, LlmTask.EXTRACT_ARTIFACTS) == 2
    rows = await all_artifacts(db_session, paper.id)
    assert len(rows) == 1
    assert rows[0].id == candidate.id  # updated in place
    assert rows[0].source is SourceName.LLM_EXTRACTED
    assert rows[0].label == "Our code"


@pytest.mark.db
async def test_new_candidates_after_reparse_make_it_not_current(db_session: AsyncSession) -> None:
    """A re-parse re-creates regex candidates; the sub-step is no longer current until they are
    judged."""
    paper = await make_paper(db_session)
    await make_section(db_session, paper, SectionKind.DATA_AVAILABILITY, "Data at GSE1111.")
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {"GSE1111": (LlmArtifactKind.DATASET, "GEO")}
            )
        }
    )
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ExtractArtifactsSubstep()
    await substep.run(ctx)
    assert await substep.is_current(ctx) is True

    # re-parse: a fresh regex candidate appears (the old one was consumed by the verdict);
    # its raw-identifier key normalizes to the same resolver URL as the verdict row
    await make_artifact(db_session, paper, kind=ArtifactKind.DATASET, url=None, label="GSE2222")
    assert await substep.is_current(ctx) is False


@pytest.mark.db
async def test_candidates_only_no_sections_still_calls(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/a/b",
        label="https://github.com/a/b",
    )
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {"https://github.com/a/b": (LlmArtifactKind.IRRELEVANT, None)}
            )
        }
    )
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ExtractArtifactsSubstep()
    assert await substep.is_current(ctx) is False  # candidates exist, none judged yet
    await substep.run(ctx)
    assert call_count(llm, LlmTask.EXTRACT_ARTIFACTS) == 1
    assert "(no availability sections found)" in llm.calls[0].messages[-1]["content"]
    rows = await all_artifacts(db_session, paper.id)
    assert rows == []  # the only candidate was irrelevant and deleted
    # nothing left to do -> current again
    assert await substep.is_current(ctx) is True


@pytest.mark.db
async def test_sections_only_urls_from_sections_are_stored(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    await make_section(
        db_session,
        paper,
        SectionKind.DATA_AVAILABILITY,
        "Raw data in GEO: GSE123456. Code: https://github.com/ours/repo.",
    )
    llm = FakeLlmClient(
        responders={
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {
                    "GSE123456": (LlmArtifactKind.DATASET, "GEO dataset"),
                    "https://github.com/ours/repo": (LlmArtifactKind.CODE, "Our repo"),
                }
            )
        }
    )
    ctx = make_ctx(db_session, paper.id, llm)
    await ExtractArtifactsSubstep().run(ctx)
    assert call_count(llm, LlmTask.EXTRACT_ARTIFACTS) == 1
    rows = await all_artifacts(db_session, paper.id)
    assert len(rows) == 2
    by_key = {_dedupe_key(r.url, r.label): r for r in rows}
    geo = by_key[_dedupe_key(None, "GSE123456")]
    assert geo.kind is ArtifactKind.DATASET
    assert geo.source is SourceName.LLM_EXTRACTED
    assert geo.url == "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE123456"
    assert geo.label is not None and "GSE123456" in geo.label
    repo = by_key["https://github.com/ours/repo"]
    assert repo.kind is ArtifactKind.CODE
    assert repo.url == "https://github.com/ours/repo"


@pytest.mark.db
async def test_llm_unavailable_propagates_and_changes_nothing(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    candidate = await make_artifact(
        db_session,
        paper,
        kind=ArtifactKind.CODE,
        url="https://github.com/a/b",
        label="https://github.com/a/b",
    )
    llm = FakeLlmClient(responders={LlmTask.EXTRACT_ARTIFACTS: artifacts_responder({})})
    llm.unavailable = 1
    ctx = make_ctx(db_session, paper.id, llm)
    with pytest.raises(LlmUnavailable):
        await ExtractArtifactsSubstep().run(ctx)
    rows = await all_artifacts(db_session, paper.id)
    assert len(rows) == 1 and rows[0].id == candidate.id
    assert rows[0].source is SourceName.REGEX_EXTRACTED


async def test_summary_availability_fields_reach_the_llm(db_session: AsyncSession) -> None:
    # BERT states "The code and pre-trained models are available at <repo>" in its introduction,
    # not in an availability section: the summary's code_availability field carries it to the
    # LLM, which can then keep the paper's own repo and reject a cited tool's.
    paper = await make_paper(db_session, title="BERT")
    method = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "method", PaperType.active.is_(True))
        )
    ).scalar_one()
    db_session.add(
        Summary(
            paper_id=paper.id,
            version=1,
            primary_type_id=method.id,
            content={
                "problem": "unidirectional pre-training",
                "code_availability": "https://github.com/google-research/bert",
                "contributions": [],
            },
        )
    )
    own = "https://github.com/google-research/bert"
    tool = "https://github.com/tensorflow/tensor2tensor"
    await make_artifact(db_session, paper, url=own, label=f"{own} (intro)")
    await make_artifact(db_session, paper, url=tool, label=f"{tool} (methods)")
    llm = FakeLlmClient(
        {
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {
                    own: (LlmArtifactKind.CODE, "BERT code and models"),
                    tool: (LlmArtifactKind.IRRELEVANT, None),
                }
            )
        }
    )
    substep = ExtractArtifactsSubstep()
    ctx = make_ctx(db_session, paper.id, llm)
    assert not await substep.is_current(ctx)
    await substep.run(ctx)

    prompt = "\n".join(message["content"] for message in llm.calls[0].messages)
    assert "Summary: code availability" in prompt
    assert own in prompt
    rows = await all_artifacts(db_session, paper.id)
    assert [(row.url, row.source, row.kind) for row in rows] == [
        (own, SourceName.LLM_EXTRACTED, ArtifactKind.CODE)
    ]
    assert await substep.is_current(ctx)


async def test_null_summary_availability_is_not_an_input(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    method = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "method", PaperType.active.is_(True))
        )
    ).scalar_one()
    db_session.add(
        Summary(
            paper_id=paper.id,
            version=1,
            primary_type_id=method.id,
            content={"code_availability": None, "problem": "x"},
        )
    )
    llm = FakeLlmClient()
    substep = ExtractArtifactsSubstep()
    ctx = make_ctx(db_session, paper.id, llm)
    assert await substep.is_current(ctx)  # nothing to extract
    await substep.run(ctx)
    assert llm.calls == []
