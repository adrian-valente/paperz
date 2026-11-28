"""Sprint-2 contracts (T13): error hierarchy, parsing models and the LLM/GROBID fakes that
T15-T21 code against before the real implementations land."""

import math

import pytest
from pydantic import BaseModel

from paperz.contracts.analysis import ANALYSIS_ORDER, AnalysisSubstepName
from paperz.contracts.domain import LlmTask, SectionKind, SourceName
from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.events import AnalysisProgress, decode_event, encode_event
from paperz.contracts.fakes import (
    FakeGrobidClient,
    FakeLlmClient,
    InMemoryLlmCacheRepo,
    InMemoryPromptRepo,
    RecordingUsageRecorder,
    fake_embedding,
)
from paperz.contracts.llm import (
    DEFAULT_LLM_MODEL,
    EMBEDDING_DIM,
    LlmError,
    LlmMessage,
    LlmUnavailable,
    LlmUsage,
    PromptTemplate,
)
from paperz.contracts.parsing import (
    CitationMention,
    GrobidRejected,
    GrobidUnavailable,
    ParsedDocument,
    ParsedReference,
    ParsedSection,
)
from paperz.contracts.sources import SourceError, SourceUnavailable


class TypeAnswer(BaseModel):
    primary_type: str
    confidence: float


MESSAGES: list[LlmMessage] = [{"role": "user", "content": "classify this paper"}]


def test_every_unavailable_error_is_a_service_unavailable() -> None:
    source = SourceUnavailable(SourceName.S2, retry_after_s=30.0)
    assert isinstance(source, ServiceUnavailable) and isinstance(source, SourceError)
    assert source.retry_after_s == 30.0 and source.source is SourceName.S2
    assert str(source) == "s2: unavailable, retry after 30s"
    assert GrobidUnavailable(5.0).retry_after_s == 5.0
    assert isinstance(LlmUnavailable(60.0), ServiceUnavailable)
    assert not issubclass(LlmError, ServiceUnavailable)
    assert not issubclass(GrobidRejected, ServiceUnavailable)


def test_parsed_document_round_trips() -> None:
    doc = ParsedDocument(
        title="BERT",
        sections=[
            ParsedSection(ordinal=0, kind=SectionKind.INTRO, heading="Introduction", text="x")
        ],
        references=[ParsedReference(key="b0", title="Attention", doi="10.1/x")],
        mentions=[CitationMention(reference_key="b0", sentence="As in [1].", section_ordinal=0)],
    )
    again = ParsedDocument.model_validate_json(doc.model_dump_json())
    assert again == doc
    assert again.mentions[0].section_kind is SectionKind.OTHER


async def test_fake_grobid_canned_unavailable_and_rejected() -> None:
    grobid = FakeGrobidClient(default_tei="<TEI/>")
    assert (await grobid.process_fulltext(b"%PDF-1")).tei == "<TEI/>"
    grobid.unavailable = 1
    with pytest.raises(GrobidUnavailable):
        await grobid.process_fulltext(b"%PDF-1")
    no_default = FakeGrobidClient()
    with pytest.raises(GrobidRejected):
        await no_default.process_fulltext(b"%PDF-2")


async def test_fake_llm_responders_validation_and_unavailable() -> None:
    llm = FakeLlmClient(
        {
            LlmTask.CLASSIFY_TYPE: TypeAnswer(primary_type="method", confidence=0.9),
            LlmTask.SUMMARIZE: lambda messages, model: TypeAnswer(
                primary_type=str(len(messages)), confidence=0.5
            ),
        }
    )
    result = await llm.complete_structured(
        task=LlmTask.CLASSIFY_TYPE, messages=MESSAGES, output_model=TypeAnswer, prompt_version="v1"
    )
    assert result.output.primary_type == "method"
    assert result.usage.model == DEFAULT_LLM_MODEL and result.usage.cost_usd is not None
    called = await llm.complete_structured(
        task=LlmTask.SUMMARIZE, messages=MESSAGES, output_model=TypeAnswer, prompt_version="v1"
    )
    assert called.output.primary_type == "1"
    assert [c.task for c in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.SUMMARIZE]
    with pytest.raises(LlmError):
        await llm.complete_structured(
            task=LlmTask.CLASSIFY_CITATIONS,
            messages=MESSAGES,
            output_model=TypeAnswer,
            prompt_version="v1",
        )
    llm.unavailable = 1
    with pytest.raises(LlmUnavailable):
        await llm.embed(["a"])


async def test_fake_embeddings_are_deterministic_unit_vectors() -> None:
    llm = FakeLlmClient()
    result = await llm.embed(["alpha", "beta", "alpha"])
    assert len(result.vectors) == 3
    assert all(len(v) == EMBEDDING_DIM for v in result.vectors)
    assert result.vectors[0] == result.vectors[2] != result.vectors[1]
    assert math.isclose(sum(x * x for x in fake_embedding("alpha")), 1.0, rel_tol=1e-9)


async def test_in_memory_repos() -> None:
    template = PromptTemplate(task=LlmTask.SUMMARIZE, version=3, system="s", user="u")
    prompts = InMemoryPromptRepo([template])
    assert await prompts.active(LlmTask.SUMMARIZE) == template
    with pytest.raises(LookupError):
        await prompts.active(LlmTask.CLASSIFY_TYPE)
    cache = InMemoryLlmCacheRepo()
    usage = LlmUsage(model="m", input_tokens=1, output_tokens=1, cost_usd=0.0)
    assert await cache.get("k") is None
    await cache.set("k", {"a": 1}, usage)
    assert await cache.get("k") == {"a": 1}
    recorder = RecordingUsageRecorder()
    await recorder.record(task=LlmTask.EMBED, usage=usage)
    assert recorder.records[0].task is LlmTask.EMBED


def test_analysis_order_and_progress_event() -> None:
    assert ANALYSIS_ORDER[0] is AnalysisSubstepName.CLASSIFY_TYPE
    assert ANALYSIS_ORDER[-1] is AnalysisSubstepName.EMBED
    assert set(ANALYSIS_ORDER) == set(AnalysisSubstepName)
    import uuid

    event = AnalysisProgress(item_id=uuid.uuid4(), paper_id=uuid.uuid4(), substep="summarize")
    assert decode_event(encode_event(event)) == event
