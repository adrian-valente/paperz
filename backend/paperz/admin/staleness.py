"""Stale marking for analysis outputs (design §3 "human overrides", §12).

**Rule (binding):** an analysis output is *stale* when the version of the taxonomy row or prompt
template it was produced with is no longer the active one. Concretely, after any taxonomy or
prompt edit/activation we recompute the ``stale`` flag of every affected output row:

- ``paper_classifications`` with ``source = 'llm'`` (task ``classify_type``): stale when
  ``paper_type_version`` differs from the **active** version of the ``paper_types`` key of the
  row's ``primary_type_id``, or when the stored ``prompt_version`` does not reference the active
  ``classify_type`` template version;
- ``summaries`` (task ``summarize``): same paper-type rule against the summary's
  ``primary_type_id``, plus the active ``summarize`` template version;
- ``citation_classifications`` with ``source = 'llm'`` (task ``classify_citations``): stale when
  ``citation_type_version`` differs from the active version of the ``citation_types`` key of the
  row's ``citation_type_id``, or on a ``classify_citations`` template version mismatch.

Human rows (``source = 'human'``) are **never** marked stale: a human choice is deliberate, not
an outdated LLM output. Artifacts carry no version columns, so prompt edits do not mark them;
a reprocess re-runs the extraction anyway.

``prompt_version`` on output rows is the composite version string the ``LlmClient`` contract
passes around (template + taxonomy versions, e.g. ``"v3;paper_types=method@2"``); the template
version is parsed out of it with :func:`parse_prompt_version` (first integer in the string).
Rows whose string carries no integer are treated as not prompt-stale (nothing to compare).

The recompute is a full, idempotent pass (:func:`remark_stale`), so activating an older version
again clears the flag. It runs in the caller's transaction, after the version switch, and is
cheap (admin operations, low frequency).
"""

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ClassificationSource, LlmTask
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperType,
    Summary,
)
from paperz.models.labels import PaperPoolLabeling
from paperz.models.llm import PromptTemplate
from paperz.models.papers import Citation, Paper

if TYPE_CHECKING:
    from paperz.pipeline.steps.analyze.currency import OutputStaleness

#: First integer in a (possibly composite) prompt-version string, e.g. ``"v3;..."`` -> 3.
_PROMPT_VERSION_RE = re.compile(r"\d+")


def parse_prompt_version(value: str | None) -> int | None:
    """The template version encoded in an output row's composite ``prompt_version`` string.

    Returns ``None`` when the string carries no integer (then the row cannot be prompt-stale).
    """
    if not value:
        return None
    match = _PROMPT_VERSION_RE.search(value)
    return int(match.group()) if match else None


async def _active_type_versions(
    session: AsyncSession, model: type[PaperType] | type[CitationType], keys: Iterable[str]
) -> dict[str, int]:
    """``{key: active version}`` for the taxonomy ``model`` over ``keys`` (one query)."""
    key_list = list(keys)
    if not key_list:
        return {}
    rows = (
        await session.execute(
            select(model.key, model.version).where(model.active.is_(True), model.key.in_(key_list))
        )
    ).all()
    return {key: int(version) for key, version in rows}


async def _active_prompt_version(session: AsyncSession, task: LlmTask) -> int | None:
    row = (
        await session.execute(
            select(PromptTemplate.version).where(
                PromptTemplate.task == task, PromptTemplate.active.is_(True)
            )
        )
    ).scalar_one_or_none()
    return None if row is None else int(row)


async def remark_stale(session: AsyncSession) -> None:
    """Recompute the ``stale`` flag of every LLM analysis output (the rule in the module
    docstring). Idempotent; call after any taxonomy/prompt version change, in the same
    transaction."""
    # --- paper classifications (classify_type) -------------------------------------
    class_rows = (
        await session.execute(
            select(PaperClassification, PaperType.key).join(
                PaperType, PaperType.id == PaperClassification.primary_type_id
            )
        )
    ).all()
    active_paper_types = await _active_type_versions(
        session, PaperType, {key for _, key in class_rows}
    )
    classify_prompt_version = await _active_prompt_version(session, LlmTask.CLASSIFY_TYPE)
    for class_row, type_key in class_rows:
        if class_row.source is not ClassificationSource.LLM:
            continue
        stale = class_row.paper_type_version != active_paper_types.get(type_key)
        if not stale and classify_prompt_version is not None:
            stale = parse_prompt_version(class_row.prompt_version) != classify_prompt_version
        if class_row.stale != stale:
            await session.execute(
                update(PaperClassification)
                .where(PaperClassification.id == class_row.id)
                .values(stale=stale)
            )

    # --- summaries (summarize) --------------------------------------------------------
    summary_rows = (
        await session.execute(
            select(Summary, PaperType.key).join(PaperType, PaperType.id == Summary.primary_type_id)
        )
    ).all()
    active_summary_types = await _active_type_versions(
        session, PaperType, {key for _, key in summary_rows}
    )
    summarize_prompt_version = await _active_prompt_version(session, LlmTask.SUMMARIZE)
    for row, type_key in summary_rows:
        stale = row.paper_type_version != active_summary_types.get(type_key)
        if not stale and summarize_prompt_version is not None:
            stale = parse_prompt_version(row.prompt_version) != summarize_prompt_version
        if row.stale != stale:
            await session.execute(update(Summary).where(Summary.id == row.id).values(stale=stale))

    # --- citation classifications (classify_citations) --------------------------------
    cit_rows = (
        await session.execute(
            select(CitationClassification, CitationType.key).join(
                CitationType, CitationType.id == CitationClassification.citation_type_id
            )
        )
    ).all()
    active_citation_types = await _active_type_versions(
        session, CitationType, {key for _, key in cit_rows}
    )
    citations_prompt_version = await _active_prompt_version(session, LlmTask.CLASSIFY_CITATIONS)
    for cit_row, type_key in cit_rows:
        if cit_row.source is not ClassificationSource.LLM:
            continue
        stale = cit_row.citation_type_version != active_citation_types.get(type_key)
        if not stale and citations_prompt_version is not None:
            stale = parse_prompt_version(cit_row.prompt_version) != citations_prompt_version
        if cit_row.stale != stale:
            await session.execute(
                update(CitationClassification)
                .where(CitationClassification.id == cit_row.id)
                .values(stale=stale)
            )


async def stale_paper_ids(session: AsyncSession) -> set[UUID]:
    """**Library** papers that have at least one stale analysis output (any table) — the
    ``stale`` reprocess filter's core predicate. Citation classifications hang off
    ``citations``, so the paper is the edge's ``citing_id``. A labelling marked stale (its
    pool's description or guidance changed) counts too. Stale rows on references stay in the
    database but never count (admin staleness is library-only, sprint 6 library model)."""
    library_ids = select(Paper.id).where(Paper.in_library.is_(True))
    ids: set[UUID] = set()
    for stmt in (
        select(PaperClassification.paper_id).where(
            PaperClassification.stale.is_(True),
            PaperClassification.paper_id.in_(library_ids),
        ),
        select(Summary.paper_id).where(Summary.stale.is_(True), Summary.paper_id.in_(library_ids)),
        select(Citation.citing_id)
        .join(CitationClassification, CitationClassification.citation_id == Citation.id)
        .where(
            CitationClassification.stale.is_(True),
            Citation.citing_id.in_(library_ids),
        ),
        select(PaperPoolLabeling.paper_id).where(
            PaperPoolLabeling.stale.is_(True),
            PaperPoolLabeling.paper_id.in_(library_ids),
        ),
    ):
        ids.update((await session.execute(stmt)).scalars().all())
    return ids


async def output_staleness(session: AsyncSession, paper_id: UUID) -> list["OutputStaleness"]:
    """The per-output staleness of one paper's ``analyze`` outputs (one entry per sub-step, in
    ``ANALYSIS_ORDER``), computed by the shared rule
    :func:`paperz.pipeline.steps.analyze.currency.analysis_output_staleness` — the single
    implementation of the currency rule, which every analyze sub-step's ``is_current`` also
    delegates to, so the API's per-output markers and a reprocess can never disagree.

    The import is lazy because the analyze package pulls in litellm, which the API process does
    not import at startup (the same lazy-import pattern as :mod:`paperz.admin.models`' LiteLLM
    check); the type is only needed for the annotation."""
    from paperz.pipeline.steps.analyze.currency import analysis_output_staleness

    return await analysis_output_staleness(session, paper_id)
