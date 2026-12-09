"""Search, annotation and PDF re-search contracts: search vocabulary, annotation geometry, events,
title-match sources, the ``pdf.research`` settings shape."""

import uuid

import pytest
from pydantic import ValidationError

from paperz.contracts.annotations import (
    MAX_NOTE_CHARS,
    MAX_QUOTE_CHARS,
    MAX_RECTS,
    AnnotationAction,
    AnnotationColor,
    NormalizedRect,
)
from paperz.contracts.domain import SettingKey, SourceName
from paperz.contracts.events import AnnotationChanged, Event, decode_event, encode_event
from paperz.contracts.fakes import FakeSourceClient, FakeTitleMatchSourceClient
from paperz.contracts.search import (
    MAX_PASSAGES_PER_PAPER,
    PAGE_SIZE_DEFAULT,
    PAGE_SIZE_MAX,
    QUERY_EMBEDDING_TIMEOUT_S,
    RRF_K,
    PassageKind,
    SearchMatch,
    SearchMode,
    SearchScope,
)
from paperz.contracts.sources import (
    ExternalIds,
    PdfResearchSchedule,
    SourcePaper,
    TitleMatchSource,
)
from paperz.sources.semantic_scholar import SemanticScholarClient


def test_search_vocabulary() -> None:
    assert [m.value for m in SearchMode] == ["hybrid", "fulltext", "semantic"]
    assert [s.value for s in SearchScope] == ["library", "all"]
    assert {k.value for k in PassageKind} == {"chunk", "annotation"}
    assert {m.value for m in SearchMatch} == {"fulltext", "semantic"}
    assert RRF_K == 60
    assert 0 < PAGE_SIZE_DEFAULT <= PAGE_SIZE_MAX
    assert MAX_PASSAGES_PER_PAPER == 3
    assert QUERY_EMBEDDING_TIMEOUT_S == 3.0


def test_normalized_rect_validation() -> None:
    rect = NormalizedRect(x0=0.1, y0=0.2, x1=0.9, y1=0.25)
    assert rect.x1 == 0.9
    for bad in (
        {"x0": 0.5, "y0": 0.2, "x1": 0.5, "y1": 0.3},  # zero width
        {"x0": 0.1, "y0": 0.3, "x1": 0.2, "y1": 0.2},  # inverted
        {"x0": -0.1, "y0": 0.2, "x1": 0.2, "y1": 0.3},  # off the page
        {"x0": 0.1, "y0": 0.2, "x1": 1.2, "y1": 0.3},
    ):
        with pytest.raises(ValidationError):
            NormalizedRect.model_validate(bad)


def test_annotation_vocabulary_and_limits() -> None:
    assert AnnotationColor.YELLOW.value == "yellow"
    assert len(AnnotationColor) == 5
    assert {a.value for a in AnnotationAction} == {"created", "updated", "deleted"}
    assert MAX_RECTS == 200 and MAX_QUOTE_CHARS == 5_000 and MAX_NOTE_CHARS == 10_000


def test_annotation_changed_round_trips() -> None:
    event: Event = AnnotationChanged(
        paper_id=uuid.uuid4(), annotation_id=uuid.uuid4(), action=AnnotationAction.UPDATED
    )
    assert decode_event(encode_event(event)) == event


def test_pdf_research_setting_defaults_off() -> None:
    assert SettingKey.PDF_RESEARCH.value == "pdf.research"
    schedule = PdfResearchSchedule()
    assert (schedule.enabled, schedule.interval_days) == (False, 30)
    with pytest.raises(ValidationError):
        PdfResearchSchedule(interval_days=0)


def test_title_match_protocol() -> None:
    assert issubclass(SemanticScholarClient, TitleMatchSource)
    assert isinstance(FakeTitleMatchSourceClient(SourceName.S2), TitleMatchSource)
    assert not isinstance(FakeSourceClient(SourceName.S2), TitleMatchSource)


async def test_fake_title_match_client() -> None:
    paper = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi="10.1/abc"),
        title="Attention Is All You Need",
    )
    client = FakeTitleMatchSourceClient(SourceName.S2, [paper])
    assert await client.search_match("attention is all you need.") == paper
    assert await client.search_match("Something else") is None
    client.add_match("BERT", None)
    assert await client.search_match("bert") is None
    assert client.queries == ["attention is all you need.", "Something else", "bert"]
