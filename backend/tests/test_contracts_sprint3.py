"""Sprint-3 contracts (T28): label/review vocabulary, settings shapes, events, analysis order."""

import uuid

import pytest
from pydantic import ValidationError

from paperz.contracts.analysis import ANALYSIS_ORDER, AnalysisSubstepName
from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.events import (
    Event,
    LabelCreated,
    ReviewBuildChanged,
    ReviewPageUpdated,
    decode_event,
    encode_event,
)
from paperz.contracts.labels import (
    LabelCreatedBy,
    LabelDedupThresholds,
    ReviewAuthor,
    ReviewBuildState,
    ReviewSchedule,
)


def test_label_substep_runs_after_summary_and_before_citation_types() -> None:
    order = list(ANALYSIS_ORDER)
    label = order.index(AnalysisSubstepName.LABEL)
    assert order[label - 1] is AnalysisSubstepName.SUMMARIZE
    assert order[label + 1] is AnalysisSubstepName.CLASSIFY_CITATIONS
    assert set(ANALYSIS_ORDER) == set(AnalysisSubstepName)


def test_sprint3_llm_tasks_and_setting_keys() -> None:
    assert {
        LlmTask.LABEL_PAPER,
        LlmTask.LABEL_DEDUP,
        LlmTask.REVIEW_UPDATE,
        LlmTask.REVIEW_NOTES,
        LlmTask.REVIEW_REBUILD,
    } <= set(LlmTask)
    assert SettingKey.REVIEWS_SCHEDULE.value == "reviews.schedule"
    assert SettingKey.LABELS_DEDUP.value == "labels.dedup"
    assert SettingKey.LABELS_TOP_K.value == "labels.top_k"


def test_review_schedule_defaults_and_validation() -> None:
    schedule = ReviewSchedule()
    assert (schedule.enabled, schedule.hour, schedule.timezone) == (True, 3, "Europe/Paris")
    assert ReviewSchedule.model_validate({"hour": 23, "timezone": "UTC"}).hour == 23
    with pytest.raises(ValidationError):
        ReviewSchedule.model_validate({"hour": 24})
    with pytest.raises(ValidationError):
        ReviewSchedule.model_validate({"timezone": "Mars/Olympus_Mons"})


def test_dedup_thresholds_must_be_ordered() -> None:
    thresholds = LabelDedupThresholds()
    assert (thresholds.auto_merge, thresholds.ask_llm) == (0.92, 0.80)
    with pytest.raises(ValidationError):
        LabelDedupThresholds(auto_merge=0.8, ask_llm=0.9)


def test_sprint3_events_round_trip() -> None:
    label_id, pool_id = uuid.uuid4(), uuid.uuid4()
    events: list[Event] = [
        LabelCreated(
            label_id=label_id, pool_id=pool_id, name="RNNs", created_by=LabelCreatedBy.LLM
        ),
        ReviewPageUpdated(label_id=label_id, revision_id=uuid.uuid4(), author=ReviewAuthor.USER),
        ReviewBuildChanged(run_id=uuid.uuid4(), state=ReviewBuildState.RUNNING),
        ReviewBuildChanged(run_id=uuid.uuid4(), label_id=label_id, state=ReviewBuildState.DONE),
    ]
    for event in events:
        assert decode_event(encode_event(event)) == event
