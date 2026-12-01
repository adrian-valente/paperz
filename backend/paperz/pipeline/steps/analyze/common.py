"""Shared helpers for the ``analyze`` sub-steps (design §6.5; T21a writes classify_type /
summarize / embed, T21b reuses these for classify_citations / extract_artifacts).

Everything here runs inside the step's transaction (``ctx.session``) except the prompt loading,
which goes through the injected :class:`~paperz.contracts.llm.PromptRepo` (in production
:class:`~paperz.llm.pg_repos.PgPromptRepo`, which opens its own short transactions, so the step
never holds prompt rows open across LLM calls).

Versioning (binding, see ``paperz.admin.staleness``): every LLM output row stores the model
(``llm_usage``'s model for the call), the composite ``prompt_version`` (template version plus one
``<taxonomy>:<key>@v<n>`` entry per active taxonomy row that was rendered into the prompt, built
by :func:`paperz.llm.prompts.prompt_version`), the taxonomy row version of the chosen primary row,
and ``stale``. A sub-step is *current* when its row matches all of those against the live tables —
that is what makes a crash mid-analyze or a reprocess resume cheaply.
"""

import json
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    LlmTask,
    PdfStatus,
    SectionKind,
)
from paperz.contracts.llm import LlmMessage, PromptRepo
from paperz.llm.prompts import load_and_render, prompt_version
from paperz.llm.settings import SettingsReader
from paperz.models.analysis import (
    CitationType,
    PaperClassification,
    PaperSection,
    PaperText,
    PaperType,
    Summary,
)
from paperz.models.papers import Artifact, Paper

__all__ = [
    "ABSTRACT_MAX_CHARS",
    "approx_tokens",
    "citation_type_versions",
    "current_model",
    "current_prompt_version",
    "dumps_schema",
    "effective_classification",
    "full_text_of_sections",
    "has_parsed_text",
    "has_pdf",
    "latest_summary",
    "llm_classification",
    "load_active_citation_types",
    "load_active_paper_types",
    "load_paper",
    "load_sections",
    "merged_summary_schema",
    "paper_abstract",
    "paper_embedding_text",
    "paper_type_versions",
    "render_task_prompt",
    "secondary_field_vars",
    "section_of_kind",
    "section_text",
    "truncate",
]

#: Characters per token for the approximate token counts (same estimate as
#: ``contracts.fakes.FakeLlmClient`` uses for usage).
APPROX_CHARS_PER_TOKEN = 4

#: Fallback for the abstract when ``papers.abstract`` is NULL.
ABSTRACT_MAX_CHARS = 4000


def approx_tokens(text: str) -> int:
    """Approximate token count (4 characters per token), at least 1."""
    return max(1, len(text) // APPROX_CHARS_PER_TOKEN)


def truncate(text: str | None, limit: int) -> str:
    """``text`` cut to ``limit`` characters with a visible marker when truncated."""
    if text is None:
        return ""
    if len(text) <= limit:
        return text
    return f"{text[:limit]} …[truncated]"


async def load_paper(session: AsyncSession, paper_id: UUID) -> Paper:
    """The paper, via a plain ``SELECT`` (no row lock: the runner locks ``papers`` only for its
    short transition transactions, and these helpers must not hold locks across LLM calls)."""
    paper = (await session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one_or_none()
    if paper is None:
        raise LookupError(f"paper {paper_id} not found")
    return paper


async def has_parsed_text(session: AsyncSession, paper_id: UUID) -> bool:
    """Whether the paper has a ``paper_texts`` row (T20's parse step wrote one)."""
    return (
        await session.execute(select(PaperText.paper_id).where(PaperText.paper_id == paper_id))
    ).first() is not None


async def has_pdf(session: AsyncSession, paper: Paper) -> bool:
    """Whether the paper has a PDF: ``pdf_status`` ``found``/``uploaded`` or a ``pdf`` artifact
    row. Runner-independent (reads the paper's PDF state, not its in-step ``status``), so it can
    key the U2 abstract-basis branch both in direct calls and through the real runner, where
    ``_begin_step`` has already overwritten ``status`` with the in-step value."""
    if paper.pdf_status in (PdfStatus.FOUND, PdfStatus.UPLOADED):
        return True
    count = (
        await session.execute(
            select(func.count())
            .select_from(Artifact)
            .where(Artifact.paper_id == paper.id, Artifact.kind == ArtifactKind.PDF)
        )
    ).scalar_one()
    return count > 0


async def load_sections(session: AsyncSession, paper_id: UUID) -> list[PaperSection]:
    """The paper's sections in document order."""
    rows = (
        await session.execute(
            select(PaperSection)
            .where(PaperSection.paper_id == paper_id)
            .order_by(PaperSection.ordinal, PaperSection.id)
        )
    ).scalars()
    return list(rows.all())


async def load_active_paper_types(session: AsyncSession) -> list[PaperType]:
    """The active ``paper_types`` rows (the taxonomy rendered into the classify/summarize
    prompts), ordered by key for a deterministic prompt version."""
    rows = (
        await session.execute(
            select(PaperType).where(PaperType.active.is_(True)).order_by(PaperType.key)
        )
    ).scalars()
    return list(rows.all())


async def load_active_citation_types(session: AsyncSession) -> list[CitationType]:
    """The active ``citation_types`` rows (T21b renders them into ``classify_citations``)."""
    rows = (
        await session.execute(
            select(CitationType).where(CitationType.active.is_(True)).order_by(CitationType.key)
        )
    ).scalars()
    return list(rows.all())


def paper_type_versions(types: Sequence[PaperType]) -> dict[str, int]:
    """``{"paper_types:<key>": version}`` for the ``taxonomy_versions`` argument of
    :func:`paperz.llm.prompts.prompt_version` — one entry per active row, so any taxonomy edit
    (version bump or new key) changes the composite prompt version."""
    return {f"paper_types:{t.key}": int(t.version) for t in types}


def citation_type_versions(types: Sequence[CitationType]) -> dict[str, int]:
    """``{"citation_types:<key>": version}``, same idea for the citation taxonomy (T21b)."""
    return {f"citation_types:{t.key}": int(t.version) for t in types}


async def current_prompt_version(
    prompts: PromptRepo,
    task: LlmTask,
    taxonomy_versions: Mapping[str, int] | None = None,
) -> str:
    """The composite ``prompt_version`` string the active template + taxonomy produce right now
    (without rendering the messages)."""
    template = await prompts.active(task)
    return prompt_version(task, template, taxonomy_versions)


async def render_task_prompt(
    prompts: PromptRepo,
    task: LlmTask,
    *,
    taxonomy_versions: Mapping[str, int] | None = None,
    **variables: Any,
) -> tuple[list[LlmMessage], str]:
    """Load the active template for ``task``, render it with ``variables`` and return the messages
    plus the ``prompt_version`` string to pass to ``LlmClient.complete_structured``."""
    return await load_and_render(prompts, task, taxonomy_versions=taxonomy_versions, **variables)


async def current_model(settings_reader: SettingsReader, task: LlmTask) -> str:
    """The LiteLLM model id currently configured for ``task`` (``llm.models`` setting, else the
    sprint-2 default)."""
    return (await settings_reader.load()).model_for(task)


async def llm_classification(
    session: AsyncSession, paper_id: UUID, *, include_pending: bool = False
) -> PaperClassification | None:
    """The paper's ``source = 'llm'`` classification row (the human row is never touched here).

    With ``include_pending``, a not-yet-flushed pending row staged in this transaction (the
    ``analyze`` step runs its sub-step loop under ``no_autoflush`` so no row lock is held across
    LLM calls — see :mod:`paperz.pipeline.steps.analyze`) also counts, so a sub-step sees what an
    earlier sub-step of the same run staged without emitting its INSERT."""
    row = (
        await session.execute(
            select(PaperClassification).where(
                PaperClassification.paper_id == paper_id,
                PaperClassification.source == ClassificationSource.LLM,
            )
        )
    ).scalar_one_or_none()
    if include_pending:
        for obj in session.new:
            if (
                isinstance(obj, PaperClassification)
                and obj.paper_id == paper_id
                and obj.source == ClassificationSource.LLM
            ):
                row = obj  # pending (newer) row wins
    return row


async def effective_classification(
    session: AsyncSession, paper_id: UUID, *, include_pending: bool = False
) -> PaperClassification | None:
    """The paper's **effective** classification: the human row when present, else the LLM row
    (design §3: a human override wins, the LLM suggestion stays stored next to it). With
    ``include_pending``, pending rows staged in this transaction also count (see
    :func:`llm_classification`)."""
    human = (
        await session.execute(
            select(PaperClassification).where(
                PaperClassification.paper_id == paper_id,
                PaperClassification.source == ClassificationSource.HUMAN,
            )
        )
    ).scalar_one_or_none()
    llm = await llm_classification(session, paper_id, include_pending=include_pending)
    if include_pending:
        for obj in session.new:
            if not (isinstance(obj, PaperClassification) and obj.paper_id == paper_id):
                continue
            if obj.source == ClassificationSource.HUMAN:
                human = obj
            else:
                llm = obj
    if human is not None:
        return human
    return llm


async def latest_summary(
    session: AsyncSession, paper_id: UUID, *, include_pending: bool = False
) -> Summary | None:
    """The paper's newest summary (highest ``version``). With ``include_pending``, a pending
    summary staged in this transaction also counts (see :func:`llm_classification`)."""
    row = (
        await session.execute(
            select(Summary)
            .where(Summary.paper_id == paper_id)
            .order_by(Summary.version.desc(), Summary.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if include_pending:
        for obj in session.new:
            if (
                isinstance(obj, Summary)
                and obj.paper_id == paper_id
                and (row is None or (obj.version or 0) > row.version)
            ):
                row = obj
    return row


def section_text(section: PaperSection) -> str:
    """One section as ``heading\\ntext`` (heading falls back to the kind)."""
    return f"{section.heading or section.kind.value}\n{section.text}"


def section_of_kind(sections: Sequence[PaperSection], kind: SectionKind) -> PaperSection | None:
    """The first section of ``kind`` (intro / conclusion / abstract), if any."""
    return next((s for s in sections if s.kind == kind), None)


def full_text_of_sections(sections: Sequence[PaperSection]) -> str:
    """The paper's full text as the sections joined with blank lines, each headed by its
    ``## <heading>`` (what the ``summarize`` full-text path sends)."""
    return "\n\n".join(f"## {s.heading or s.kind.value}\n{s.text}" for s in sections)


def paper_abstract(paper: Paper, sections: Sequence[PaperSection]) -> str:
    """The abstract for prompts: ``papers.abstract`` when the sources filled it, else the parsed
    abstract section, truncated."""
    if paper.abstract:
        return truncate(paper.abstract, ABSTRACT_MAX_CHARS)
    abstract_section = section_of_kind(sections, SectionKind.ABSTRACT)
    return truncate(
        abstract_section.text if abstract_section is not None else "", ABSTRACT_MAX_CHARS
    )


def merged_summary_schema(primary: PaperType, secondaries: Sequence[PaperType]) -> dict[str, Any]:
    """The effective ``summary_schema`` for a paper: the primary type's schema plus each secondary
    type's ``secondary_fields`` (design §6.5b). Mirrors
    :func:`paperz.llm.defaults.merged_summary_schema` but on the DB rows (the defaults module's
    function takes the shipped dataclasses): fields already in the primary schema win, and a
    secondary field keeps its own description prefixed with the type it comes from."""
    primary_schema = primary.summary_schema or {}
    properties: dict[str, Any] = dict(primary_schema.get("properties") or {})
    for secondary in secondaries:
        secondary_schema = secondary.summary_schema or {}
        secondary_properties = secondary_schema.get("properties") or {}
        for field_name in secondary.secondary_fields or []:
            if field_name in properties or field_name not in secondary_properties:
                continue
            prop = secondary_properties[field_name]
            properties[field_name] = {
                **prop,
                "description": (
                    f"{prop.get('description', '')} [secondary type: {secondary.key}]"
                ).strip(),
            }
    return {
        "type": "object",
        "title": str(primary_schema.get("title", "Summary")),
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


def secondary_field_vars(secondaries: Sequence[PaperType]) -> list[dict[str, str]]:
    """The ``secondary_fields`` template variable of ``summarize``: one
    ``{name, description, from_type}`` per secondary field, in classification order."""
    out: list[dict[str, str]] = []
    for secondary in secondaries:
        properties = (secondary.summary_schema or {}).get("properties") or {}
        for field_name in secondary.secondary_fields or []:
            prop = properties.get(field_name) or {}
            description = prop.get("description")
            out.append(
                {
                    "name": field_name,
                    "description": description if isinstance(description, str) else "",
                    "from_type": secondary.key,
                }
            )
    return out


def paper_embedding_text(
    paper: Paper, tldr: str | None, sections: Sequence[PaperSection] = ()
) -> str:
    """The text the paper embedding is computed from (design §6.5e): title + abstract + tldr.
    The abstract falls back to the parsed abstract section when ``papers.abstract`` is NULL
    (the same rule as :func:`paper_abstract`), so parsed-only papers still get a full embedding."""
    parts = [part for part in (paper.title, paper_abstract(paper, sections), tldr) if part]
    return "\n\n".join(parts)


def dumps_schema(schema: Mapping[str, Any]) -> str:
    """``summary_schema_json`` template variable: the merged schema as readable JSON."""
    return json.dumps(dict(schema), indent=2, ensure_ascii=False)
