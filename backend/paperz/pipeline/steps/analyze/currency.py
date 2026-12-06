"""The single implementation of the analysis-output currency rule (design §6.5; PP follow-up).

One rule, two readers: the ``analyze`` sub-steps' ``AnalysisSubstep.is_current`` (classify_type.py,
summarize.py, classify_citations.py, extract_artifacts.py, embed.py) **delegates here**, and the
API's per-output staleness markers (``PaperDetail.analysis_outputs``, via
:func:`paperz.admin.staleness.output_staleness`) read the same function — so what the paper page
marks out of date is exactly what a re-run of the ``analyze`` step redoes (the orchestrator skips
current sub-steps), and the two can never drift.

``analysis_output_staleness`` returns one :class:`OutputStaleness` per requested sub-step (all of
:data:`~paperz.contracts.analysis.ANALYSIS_ORDER` by default, including ``label``; pass
``substeps`` for a subset — that is how each sub-step's ``is_current`` asks for just its own
output). Each entry's ``current``
is the sub-step's currency test: the stored output row exists, is not flagged stale, and was
produced with the current model, the active prompt template + taxonomy versions (the composite
``prompt_version``) and the still-active version of its taxonomy row — for the input-driven
outputs (artifacts, embeddings) it is the input comparison instead (new candidates, a newer
summary behind the embedding). ``exists`` says whether the output was generated at all; an output
that does not exist is not "stale", it is missing. ``changed``/``reason`` explain which input
moved (prompt / taxonomy / model / inputs / missing).

Callers can override how the "current" model and composite prompt version are produced:
``models`` (default: the ``llm.models`` setting) and ``prompt_version_for`` (default: read from
the session's active ``prompt_templates`` row, with the shipped T17 default as fallback — the
same fallback the T21b sub-steps use). The T21a sub-steps pass their injected ``PromptRepo`` /
``SettingsReader`` through, so the worker and the API compute the identical version strings.

**Classification basis (U2):** a paper parked as ``needs_pdf`` is classified from its title +
abstract only; the basis rides in the composite ``prompt_version`` as a ``|basis=abstract`` part
(:func:`with_basis` / :func:`basis_of_prompt_version`), so no migration is needed.
:func:`expected_classification_basis` is the single rule for which basis a current
``classify_type`` row must have — the sub-step writes on it and the CLASSIFY_TYPE entry below
expects it — so an abstract-basis row is current for a ``needs_pdf`` paper, and out of date
(reason "classified from abstract") for a paper that is not parked (once its PDF is parsed, the
next ``analyze`` run re-classifies from the full text). Human rows are never touched.

**Embedding basis (T44, sprint 4):** the paper embedding also runs on the abstract basis while
the paper has no parsed text and no PDF; the basis rides on ``papers.embedding_model`` as a
``|basis=abstract`` suffix (:func:`embedding_model_with_basis` / :func:`split_embedding_model`),
and :func:`expected_embedding_basis` is the single rule the EMBED entry below expects — so an
abstract-basis embedding is current for a parked paper and out of date (reason "embedded from
abstract") once the paper is parsed, when the next ``analyze`` run re-embeds from the full text.

**Labelling currency (T32, R3 manual pools):** the LABEL entry is current when **every active
auto-labelled pool** (``auto_label = true``; a manual pool is ignored — the LLM never labels it,
so its labelling is always current) has a non-stale ``paper_pool_labelings`` row with the current
``label_paper`` model, the current composite ``prompt_version`` (the basis part included —
abstract only while the paper has no parsed text and no PDF, the same U2 predicate
:func:`expected_label_basis` implements), the pool's current ``version`` and the expected basis.
:func:`label_pool_staleness` is the per-pool
rule (with a reason per pool — ``"pool Topics v1 → v2"``, ``"labelled from abstract"``, ``"never
labelled"``); the ``label`` sub-step uses it both for ``is_current`` (via this function) and to
skip already-current pools inside a run, and the API's staleness markers read the same entry, so
the two can never disagree. With no active pools the LABEL output is vacuously current (and the
sub-step makes no LLM call at all).

**Summary currency keyed on the paper's own types (T37):** the ``summarize`` prompt renders only
the paper's effective primary type's ``summary_instructions`` / ``summary_schema`` plus its
secondary types' ``secondary_fields`` — never the rest of the taxonomy — so a summary goes stale
only when the summarize prompt template, the model, or the version of one of *its own* types
moves. The relevant entries of the stored composite ``prompt_version`` (its primary type plus the
effective classification's secondary types) are compared against the active versions
(:func:`summary_relevant_type_versions`); entries of the string that belong to other types are
ignored, so old rows whose string carries the whole taxonomy map compare correctly (no mass
staleness on deploy when an unrelated type is added or edited), and new rows may record only the
relevant entries. The classify_type rule is unchanged: its prompt renders the whole taxonomy, so
any taxonomy edit legitimately makes type classifications stale.

This module imports :mod:`paperz.pipeline.steps.analyze.common` (never the other way round), and
the artifact helpers that used to live in ``extract_artifacts`` moved here, so the import graph
stays acyclic: common ← currency ← sub-steps.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import ANALYSIS_ORDER, AnalysisSubstepName
from paperz.contracts.domain import (
    ClassificationSource,
    LlmTask,
    PaperStatus,
    SectionKind,
    SourceName,
)
from paperz.contracts.llm import PromptTemplate as ContractPromptTemplate
from paperz.contracts.parsing import ParsedSection
from paperz.labels.candidates import load_auto_label_pools
from paperz.llm.defaults import DEFAULT_TEMPLATES_BY_TASK
from paperz.llm.prompts import prompt_version
from paperz.models.analysis import (
    Chunk,
    CitationClassification,
    CitationType,
    PaperSection,
    PaperType,
    Summary,
)
from paperz.models.labels import LabelPool, PaperPoolLabeling
from paperz.models.llm import PromptTemplate
from paperz.models.papers import Artifact, Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.artifacts_regex import extract_artifact_hits
from paperz.pipeline.steps.analyze.common import (
    citation_type_versions,
    effective_classification,
    has_parsed_text,
    has_pdf,
    latest_summary,
    llm_classification,
    load_active_citation_types,
    load_active_paper_types,
    load_paper,
    paper_type_versions,
)
from paperz.schemas.analysis import ClassificationBasis

__all__ = [
    "AVAILABILITY_KINDS",
    "BASIS_PART_PREFIX",
    "PAPER_TYPES_ENTRY_PREFIX",
    "LabelPoolStaleness",
    "OutputChange",
    "OutputStaleness",
    "PromptVersionFor",
    "analysis_output_staleness",
    "basis_of_prompt_version",
    "embedding_model_with_basis",
    "expected_classification_basis",
    "expected_embedding_basis",
    "expected_label_basis",
    "label_pool_staleness",
    "prompt_version_entries",
    "prompt_version_template",
    "resolver_url",
    "session_active_template",
    "session_prompt_version",
    "split_embedding_model",
    "summary_relevant_type_versions",
    "with_basis",
]

#: How the current composite ``prompt_version`` of a task is produced: ``(task, taxonomy
#: versions) -> version string``. Defaults to the session-based loader below.
PromptVersionFor = Callable[[LlmTask, Mapping[str, int] | None], Awaitable[str]]


class OutputChange(StrEnum):
    """Which input of an analysis output changed since the output was written."""

    MISSING = "missing"
    """The output (or part of it) has not been generated yet."""
    PROMPT = "prompt"
    """The task's prompt-template version moved."""
    TAXONOMY = "taxonomy"
    """A taxonomy row version moved, or a taxonomy key was deactivated."""
    MODEL = "model"
    """The model configured for the task moved."""
    INPUTS = "inputs"
    """An input-driven output's inputs moved (new artifact candidates, a newer summary behind
    the embedding, a newer classification behind the summary)."""


@dataclass(frozen=True)
class OutputStaleness:
    """The read-side state of one ``analyze`` output of a paper.

    ``current`` is the matching sub-step's ``is_current`` result; ``exists`` says whether the
    output was generated at all — a missing output is not "stale", it is missing.
    ``changed``/``reason`` explain which input moved.
    """

    substep: AnalysisSubstepName
    exists: bool
    current: bool
    changed: tuple[OutputChange, ...]
    reason: str | None


# --------------------------------------------------------------------------- prompt versions
# ---------------------------------------------------------------------------


async def session_active_template(session: AsyncSession, task: LlmTask) -> ContractPromptTemplate:
    """The active ``prompt_templates`` row for ``task`` as a contract template, read from
    ``session``; the shipped T17 default when the table has no active row — the same fallback
    the T21b sub-steps' session-based template loaders use (migration 0008 always seeds an active
    row, so the fallback only matters on a wiped table)."""
    row = (
        await session.execute(
            select(PromptTemplate).where(
                PromptTemplate.task == task, PromptTemplate.active.is_(True)
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        return ContractPromptTemplate(
            task=row.task, version=row.version, system=row.system, user=row.user
        )
    return DEFAULT_TEMPLATES_BY_TASK[task]


async def session_prompt_version(
    session: AsyncSession,
    task: LlmTask,
    taxonomy_versions: Mapping[str, int] | None = None,
) -> str:
    """The composite ``prompt_version`` the active template plus ``taxonomy_versions`` produce
    right now, read from ``session``."""
    template = await session_active_template(session, task)
    return prompt_version(task, template, taxonomy_versions)


#: First integer in a (possibly composite) prompt-version string — the same rule as
#: :func:`paperz.admin.staleness.parse_prompt_version`.
_PROMPT_VERSION_RE = re.compile(r"\d+")


def prompt_version_template(value: str | None) -> int | None:
    """The template version encoded in the leading ``<task>@v<n>`` part of a composite
    ``prompt_version`` string; ``None`` when the string carries no integer."""
    if not value:
        return None
    match = _PROMPT_VERSION_RE.search(value)
    return int(match.group()) if match else None


def prompt_version_entries(value: str | None) -> dict[str, int]:
    """The taxonomy entries of a composite ``prompt_version`` string — the inverse of
    :func:`paperz.llm.prompts.prompt_version` for the ``|``-joined parts after the leading
    ``<task>@v<n>``: ``{"paper_types:method": 2, ...}``."""
    entries: dict[str, int] = {}
    if not value:
        return entries
    for part in value.split("|")[1:]:
        name, sep, version = part.rpartition("@v")
        if sep and name and version.isdigit():
            entries[name] = int(version)
    return entries


#: Prefix of the ``paper_types`` entries of a composite ``prompt_version``
#: (:func:`paperz.pipeline.steps.analyze.common.paper_type_versions` builds them as
#: ``f"paper_types:{key}"``).
PAPER_TYPES_ENTRY_PREFIX = "paper_types:"


def summary_relevant_type_versions(
    stored_prompt_version: str | None,
    *,
    primary_key: str,
    primary_type_version: int | None,
    secondary_type_versions: Mapping[str, int],
) -> dict[str, int]:
    """The paper-type versions a stored ``summaries`` row was built with, keyed by entry name
    (``paper_types:<key>``) — **only the entries the summary depends on** (T37): its own primary
    type plus the secondary types of the effective classification.

    Each version is read from the stored composite ``prompt_version`` when the string carries
    the entry — new rows record exactly these entries, old rows record the whole taxonomy map
    (whose extra entries are simply not looked up here) — and falls back to the row's own
    recorded version otherwise: ``primary_type_version`` for the primary type,
    ``secondary_type_versions`` (the referenced rows' versions) for the secondaries. That way
    both the old whole-map format and the new relevant-only format compare correctly against
    the active versions, and a degenerate string like ``"v1"`` still compares through the row's
    ``paper_type_version`` column."""
    entries = prompt_version_entries(stored_prompt_version)
    out: dict[str, int] = {}
    for key, version in secondary_type_versions.items():
        name = f"{PAPER_TYPES_ENTRY_PREFIX}{key}"
        out[name] = entries.get(name, version)
    primary_name = f"{PAPER_TYPES_ENTRY_PREFIX}{primary_key}"
    if primary_name in entries:
        out[primary_name] = entries[primary_name]
    elif primary_type_version is not None:
        out[primary_name] = primary_type_version
    return out


# --------------------------------------------------------------------- classification basis (U2)
# ---------------------------------------------------------------------

#: The ``basis=...`` part appended to a composite ``prompt_version`` when the classification was
#: made from the title + abstract only (a paper parked as ``needs_pdf``, no PDF). Full-text
#: classifications carry no basis part, so rows written before this round stay comparable.
BASIS_PART_PREFIX = "basis="


def with_basis(version: str, basis: ClassificationBasis) -> str:
    """The composite ``prompt_version`` for a classification made on ``basis``: ``version``
    unchanged for :attr:`ClassificationBasis.FULL_TEXT`, ``version + "|basis=abstract"`` for
    :attr:`ClassificationBasis.ABSTRACT`. The basis is part of the string the ``LlmClient``
    stores and caches on, so abstract- and full-text calls never share a cache entry."""
    if basis is ClassificationBasis.FULL_TEXT:
        return version
    return f"{version}|{BASIS_PART_PREFIX}{basis.value}"


def basis_of_prompt_version(value: str | None) -> ClassificationBasis | None:
    """The basis encoded in a stored composite ``prompt_version``: ``None`` when the string is
    empty or carries an unrecognized ``basis=`` label, :attr:`ClassificationBasis.ABSTRACT` when
    it has the ``|basis=abstract`` part, :attr:`ClassificationBasis.FULL_TEXT` otherwise (no
    basis part — every full-text row, including the ones written before this round)."""
    if not value:
        return None
    for part in value.split("|")[1:]:
        if part.startswith(BASIS_PART_PREFIX):
            raw = part[len(BASIS_PART_PREFIX) :]
            try:
                return ClassificationBasis(raw)
            except ValueError:
                return None
    return ClassificationBasis.FULL_TEXT


async def expected_classification_basis(session: AsyncSession, paper: Paper) -> ClassificationBasis:
    """The basis a *current* ``classify_type`` row of ``paper`` must have been made on (U2):
    :attr:`ClassificationBasis.ABSTRACT` when the paper is parked as ``needs_pdf`` (classified
    from title + abstract — ``pdf_search`` runs the hook before parking, and a reprocess of
    ``analyze`` re-runs it), :attr:`ClassificationBasis.FULL_TEXT` otherwise. This is the single
    rule both sides use — the sub-step writes on this basis and the currency rule below expects
    it — so the two can never disagree. (``session`` is kept for symmetry with the other loaders;
    the rule reads the paper's status only.)"""
    if paper.status == PaperStatus.NEEDS_PDF:
        return ClassificationBasis.ABSTRACT
    return ClassificationBasis.FULL_TEXT


async def expected_label_basis(session: AsyncSession, paper: Paper) -> ClassificationBasis:
    """The basis a *current* labelling of ``paper`` must have been made on (T32): the same "no
    parsed text and no PDF" predicate as the ``analyze`` step's abstract-only branch (U2, see
    :func:`paperz.pipeline.steps.analyze.common.has_parsed_text` /
    :func:`~paperz.pipeline.steps.analyze.common.has_pdf`) — :attr:`ClassificationBasis.ABSTRACT`
    while the paper has neither, :attr:`ClassificationBasis.FULL_TEXT` otherwise. Keyed on the
    paper's real text/PDF state (not on ``status``), so it agrees with the sub-step both in
    direct calls and through the runner, where the in-step status has already been committed.
    An abstract-basis labelling is therefore redone from the full text once a PDF is uploaded
    and parsed."""
    return await _expected_text_basis(session, paper)


async def expected_embedding_basis(session: AsyncSession, paper: Paper) -> ClassificationBasis:
    """The basis a *current* paper embedding of ``paper`` must have been computed on (T44,
    objective 5): the same "no parsed text and no PDF" predicate as :func:`expected_label_basis`
    — :attr:`ClassificationBasis.ABSTRACT` while the paper has neither (the ``embed`` sub-step
    then embeds title + abstract only, like the U2/T32 abstract-basis classification and
    labelling), :attr:`ClassificationBasis.FULL_TEXT` otherwise, so an abstract-basis embedding
    is redone from the full text once the paper is parsed."""
    return await _expected_text_basis(session, paper)


async def _expected_text_basis(session: AsyncSession, paper: Paper) -> ClassificationBasis:
    """The shared "abstract vs full text" predicate: abstract only while the paper has no parsed
    text and no PDF (keyed on the real text/PDF state, not on ``status``)."""
    if not await has_parsed_text(session, paper.id) and not await has_pdf(session, paper):
        return ClassificationBasis.ABSTRACT
    return ClassificationBasis.FULL_TEXT


def embedding_model_with_basis(model: str, basis: ClassificationBasis) -> str:
    """``papers.embedding_model`` for an embedding computed on ``basis``: the plain model for
    :attr:`ClassificationBasis.FULL_TEXT`, ``"<model>|basis=abstract"`` for
    :attr:`ClassificationBasis.ABSTRACT` — the same ``|basis=...`` convention the composite
    ``prompt_version`` uses (:func:`with_basis`), on the one free-text field of the papers
    embedding row, so no migration is needed. Chunk embeddings are always full-text (chunks only
    exist for parsed papers) and keep the plain model."""
    return with_basis(model, basis)


def split_embedding_model(value: str | None) -> tuple[str | None, ClassificationBasis]:
    """The inverse of :func:`embedding_model_with_basis`: ``(model, basis)`` of a stored
    ``papers.embedding_model``. ``None`` model when ``value`` is empty; the basis defaults to
    :attr:`ClassificationBasis.FULL_TEXT` (every row written before this round carries the plain
    model)."""
    if not value:
        return None, ClassificationBasis.FULL_TEXT
    model, separator, rest = value.partition("|")
    if separator and rest.startswith(BASIS_PART_PREFIX):
        try:
            return model, ClassificationBasis(rest[len(BASIS_PART_PREFIX) :])
        except ValueError:
            return model, ClassificationBasis.FULL_TEXT
    return value, ClassificationBasis.FULL_TEXT


@dataclass(frozen=True)
class LabelPoolStaleness:
    """The read-side state of one active pool's labelling of a paper (T32).

    ``current`` is "this pool's ``paper_pool_labelings`` row exists, is not stale, and was
    produced with the current ``label_paper`` model, the current composite ``prompt_version``
    (basis part included), the pool's current ``version`` and the expected basis". ``reason``
    names what moved (``"pool Topics v1 → v2"``, ``"labelled from abstract"``,
    ``"never labelled"``, ...)."""

    pool: LabelPool
    exists: bool
    current: bool
    changed: tuple[OutputChange, ...]
    reason: str | None


async def label_pool_staleness(
    session: AsyncSession,
    paper: Paper,
    *,
    model: str,
    base_prompt_version: str,
    pools: Sequence[LabelPool] | None = None,
) -> list[LabelPoolStaleness]:
    """Per-pool labelling staleness of ``paper`` (T32) — the rule behind the LABEL entry of
    :func:`analysis_output_staleness` and behind the ``label`` sub-step's per-pool skip, so the
    two always agree. ``base_prompt_version`` is the current composite ``prompt_version`` of
    ``label_paper`` *without* the basis part; the expected version gets the basis from
    :func:`expected_label_basis`. New labels created in a pool do not appear here — they do not
    change the pool's ``version``, so other papers' labellings stay current.

    R3: ``pools`` defaults to the **auto-labelled** pools only — a manual pool
    (``auto_label = false``) is never listed here, so its labelling is always current (it gets no
    ``paper_pool_labelings`` row from the LLM at all)."""
    expected = with_basis(base_prompt_version, await expected_label_basis(session, paper))
    if pools is None:
        pools = await load_auto_label_pools(session)
    rows = list(
        (
            await session.execute(
                select(PaperPoolLabeling).where(PaperPoolLabeling.paper_id == paper.id)
            )
        )
        .scalars()
        .all()
    )
    # Pending labellings staged in this transaction (the step loop runs under no_autoflush) count
    # too, so a re-run inside the same transaction sees them without an INSERT being emitted.
    for obj in session.new:
        if isinstance(obj, PaperPoolLabeling) and obj.paper_id == paper.id:
            rows.append(obj)
    by_pool = {row.pool_id: row for row in rows}
    out: list[LabelPoolStaleness] = []
    for pool in pools:
        prefix = f"pool {pool.name}"
        row = by_pool.get(pool.id)
        if row is None:
            out.append(
                LabelPoolStaleness(
                    pool,
                    exists=False,
                    current=False,
                    changed=(OutputChange.MISSING,),
                    reason=f"{prefix}: never labelled",
                )
            )
            continue
        changed: list[OutputChange] = []
        reasons: list[str] = []
        if row.stale:
            changed.append(OutputChange.TAXONOMY)
            reasons.append(f"{prefix}: marked stale")
        if row.model != model:
            changed.append(OutputChange.MODEL)
            reasons.append(f"{prefix}: model {row.model} → {model}")
        if row.prompt_version != expected:
            stored_template = prompt_version_template(row.prompt_version)
            expected_template = prompt_version_template(expected)
            row_basis = basis_of_prompt_version(row.prompt_version)
            if stored_template != expected_template:
                changed.append(OutputChange.PROMPT)
                reasons.append(f"{prefix}: prompt v{stored_template} → v{expected_template}")
            elif row_basis is not None and row_basis != basis_of_prompt_version(expected):
                changed.append(OutputChange.INPUTS)
                reasons.append(
                    f"{prefix}: labelled from abstract"
                    if row_basis is ClassificationBasis.ABSTRACT
                    else f"{prefix}: labelled from full text, but the paper has no text and no PDF"
                )
            else:
                changed.append(OutputChange.PROMPT)
                reasons.append(f"{prefix}: prompt version {row.prompt_version} → {expected}")
        if row.pool_version != pool.version:
            changed.append(OutputChange.TAXONOMY)
            reasons.append(f"pool {pool.name} v{row.pool_version} → v{pool.version}")
        current = (
            not row.stale
            and row.model == model
            and row.prompt_version == expected
            and row.pool_version == pool.version
        )
        out.append(
            LabelPoolStaleness(
                pool,
                exists=True,
                current=current,
                changed=tuple(dict.fromkeys(changed)),
                reason="; ".join(reasons) if reasons else None,
            )
        )
    return out


def _version_changes(
    *,
    stale_flag: bool,
    stored_prompt_version: str | None,
    expected_prompt_version: str,
    stored_type_version: int | None,
    type_row: PaperType | CitationType | None,
    stored_model: str | None,
    current_model: str,
) -> tuple[tuple[OutputChange, ...], str | None]:
    """Decompose why a stored versioned LLM output row is no longer current: prompt-template
    version, taxonomy version (the composite's taxonomy entries and/or the row's type-row version,
    including deactivation) and model — the same comparisons the currency rule makes. Returns
    the changed inputs and a human-readable reason (``None`` when nothing moved)."""
    changed: list[OutputChange] = []
    reasons: list[str] = []
    stored_template = prompt_version_template(stored_prompt_version)
    expected_template = prompt_version_template(expected_prompt_version)
    if stored_template != expected_template:
        changed.append(OutputChange.PROMPT)
        reasons.append(f"prompt v{stored_template} → v{expected_template}")
    stored_entries = prompt_version_entries(stored_prompt_version)
    expected_entries = prompt_version_entries(expected_prompt_version)
    taxonomy_reason: str | None = None
    for name in sorted(set(stored_entries) | set(expected_entries)):
        if stored_entries.get(name) != expected_entries.get(name):
            taxonomy_reason = f"{name} v{stored_entries.get(name)} → v{expected_entries.get(name)}"
            break
    if type_row is not None:
        if stored_type_version is not None and stored_type_version != type_row.version:
            taxonomy_reason = (
                taxonomy_reason or f"{type_row.key} v{stored_type_version} → v{type_row.version}"
            )
        if not type_row.active and taxonomy_reason is None:
            taxonomy_reason = f"{type_row.key} deactivated"
    if taxonomy_reason is not None:
        changed.append(OutputChange.TAXONOMY)
        reasons.append(taxonomy_reason)
    if stored_model != current_model:
        changed.append(OutputChange.MODEL)
        reasons.append(f"model {stored_model} → {current_model}")
    if stale_flag and not changed:
        # remark_stale flagged the row on a taxonomy/prompt edit; when the versions agree the
        # flag itself is the only signal left.
        changed.append(OutputChange.TAXONOMY)
        reasons.append("marked stale")
    return tuple(changed), ("; ".join(reasons) if reasons else None)


def _summary_version_changes(
    *,
    stale_flag: bool,
    stored_prompt_version: str | None,
    expected_prompt_version: str,
    stored_types: Mapping[str, int],
    active_type_versions: Mapping[str, int],
    stored_model: str | None,
    current_model: str,
) -> tuple[tuple[OutputChange, ...], str | None]:
    """Decompose why a stored ``summaries`` row is no longer current (T37): the summarize
    prompt-template version, the versions of the paper's **own** types — the relevant entries
    of the composite ``prompt_version``, ``stored_types``, against their active versions — and
    the model. Unrelated taxonomy entries in the stored string are not looked at, so adding or
    editing another type does not make the summary stale. Returns the changed inputs and a
    human-readable reason naming the type that moved (``None`` when nothing moved)."""
    changed: list[OutputChange] = []
    reasons: list[str] = []
    stored_template = prompt_version_template(stored_prompt_version)
    expected_template = prompt_version_template(expected_prompt_version)
    if stored_template != expected_template:
        changed.append(OutputChange.PROMPT)
        reasons.append(f"prompt v{stored_template} → v{expected_template}")
    for name in sorted(stored_types):
        stored_version = stored_types[name]
        active_version = active_type_versions.get(name)
        if stored_version == active_version:
            continue
        changed.append(OutputChange.TAXONOMY)
        key = name.removeprefix(PAPER_TYPES_ENTRY_PREFIX)
        if active_version is None:
            reasons.append(f"paper type {key} deactivated (was v{stored_version})")
        else:
            reasons.append(f"paper type {key} v{stored_version} → v{active_version}")
    if stored_model != current_model:
        changed.append(OutputChange.MODEL)
        reasons.append(f"model {stored_model} → {current_model}")
    if stale_flag and not changed:
        # remark_stale flagged the row on a taxonomy/prompt edit; when the versions agree the
        # flag itself is the only signal left.
        changed.append(OutputChange.TAXONOMY)
        reasons.append("marked stale")
    return tuple(changed), ("; ".join(reasons) if reasons else None)


# --------------------------------------------------------------------------- artifact inputs
# (moved here from extract_artifacts.py so this module needs no import from the sub-steps)
# ---------------------------------------------------------------------------

#: Section kinds treated as availability sections (design §6.4).
AVAILABILITY_KINDS = (SectionKind.DATA_AVAILABILITY, SectionKind.CODE_AVAILABILITY)


def resolver_url(reference: str) -> str | None:
    """Map a raw reference string to a usable, normalized link, reusing T20's regex-pass URL
    builders (:func:`paperz.pipeline.artifacts_regex.extract_artifact_hits` over the single
    reference as a one-line section).

    When the whole reference is one regex hit (a bare DOI, an accession, a repository URL with
    its scheme), the hit's normalized URL is returned: dataset DOIs become ``https://doi.org/...``,
    accessions become their resolver URLs (GEO/SRA/ENA/ArrayExpress/ProteomeXchange/PDB), and
    repository URLs are normalized the same way T20's pass normalizes them (``.git``/``www.``
    stripped), so a verdict echoing ``https://github.com/o/r.git`` maps to the same link as a
    candidate stored as ``https://github.com/o/r``. Any other ``http(s)`` URL passes through
    unchanged; anything unrecognized returns ``None`` (the caller then keeps the raw string)."""
    reference = reference.strip()
    if reference.lower().startswith("doi:"):
        reference = reference[4:].strip()
    if not reference:
        return None
    hits = extract_artifact_hits([ParsedSection(ordinal=0, kind=SectionKind.OTHER, text=reference)])
    for hit in hits:
        if hit.match.lower() == reference.lower():
            return hit.url  # the reference IS the hit: return its normalized resolver/repo URL
    if reference.startswith(("http://", "https://")):
        return reference
    return None


def _dedupe_key(url: str | None, label: str | None) -> str:
    """The ``(paper_id, url)`` dedupe key of an artifact, falling back to the label/reference so
    accessions and DOIs (no URL) do not collide on ``None``. Non-URL keys (raw accessions/DOIs)
    are normalized through :func:`resolver_url` when possible, so a candidate keyed by its raw
    identifier and the verdict row keyed by its resolver URL are the same key."""
    raw = (url or label or "").strip()
    if raw and not raw.startswith(("http://", "https://")):
        resolved = resolver_url(raw)
        if resolved is not None:
            return resolved
    return raw


async def _availability_sections(session: AsyncSession, paper_id: UUID) -> list[PaperSection]:
    return list(
        (
            await session.execute(
                select(PaperSection)
                .where(PaperSection.paper_id == paper_id, PaperSection.kind.in_(AVAILABILITY_KINDS))
                .order_by(PaperSection.ordinal)
            )
        )
        .scalars()
        .all()
    )


async def _availability_inputs(session: AsyncSession, paper_id: UUID) -> list[dict[str, str]]:
    """The availability texts the LLM judges candidates against: the paper's availability
    sections, plus the ``*_availability`` fields of its latest summary (when the paper states
    "code and models are available at ..." outside an availability section, e.g. in the
    introduction, only the summary carries that statement)."""
    inputs = [
        {
            "heading": section.heading or section.kind.value,
            "kind": section.kind.value,
            "text": section.text,
        }
        for section in await _availability_sections(session, paper_id)
    ]
    summary = await latest_summary(session, paper_id, include_pending=True)
    if summary is not None:
        for field, value in sorted((summary.content or {}).items()):
            if not field.endswith("_availability"):
                continue
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if value is None or not text.strip():
                continue
            inputs.append(
                {
                    "heading": f"Summary: {field.replace('_', ' ')}",
                    "kind": field,
                    "text": text,
                }
            )
    return inputs


async def _regex_candidates(session: AsyncSession, paper_id: UUID) -> list[Artifact]:
    """T20's regex-pass hits for this paper (``source = regex_extracted``), stable order."""
    return list(
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.paper_id == paper_id, Artifact.source == SourceName.REGEX_EXTRACTED)
                .order_by(Artifact.created_at, Artifact.id)
            )
        )
        .scalars()
        .all()
    )


async def _llm_artifacts(session: AsyncSession, paper_id: UUID) -> list[Artifact]:
    return list(
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.paper_id == paper_id, Artifact.source == SourceName.LLM_EXTRACTED)
                .order_by(Artifact.created_at, Artifact.id)
            )
        )
        .scalars()
        .all()
    )


# --------------------------------------------------------------------------- the rule
# ---------------------------------------------------------------------------


async def analysis_output_staleness(
    session: AsyncSession,
    paper_id: UUID,
    *,
    substeps: Sequence[AnalysisSubstepName] | None = None,
    models: Mapping[LlmTask, str] | None = None,
    prompt_version_for: PromptVersionFor | None = None,
    include_pending: bool = False,
) -> list[OutputStaleness]:
    """Per-output staleness of a paper's ``analyze`` outputs, in
    :data:`~paperz.contracts.analysis.ANALYSIS_ORDER` order — one entry per sub-step in
    ``substeps`` (all of them **except** ``label`` by default; the label entry is produced when
    ``substeps`` explicitly asks for it, which the ``label`` sub-step's ``is_current`` does —
    the API's ``analysis_outputs`` list keeps its sprint-2 shape of one entry per output, T33
    adds the labels entry there).

    This is the shared currency rule: each sub-step's ``is_current`` delegates here (passing its
    own sub-step, model and prompt-version source), and the API's per-output stale markers read
    the same function, so the two can never disagree.

    - ``models``: the current model per task; default the ``llm.models`` setting. When
      ``substeps`` is given, only the requested tasks' models are needed.
    - ``prompt_version_for``: how the current composite ``prompt_version`` of a task is
      produced; default :func:`session_prompt_version` (the session's active template row, with
      the shipped default as fallback).
    - ``include_pending``: also count not-yet-flushed rows staged in this transaction (the
      ``analyze`` step's sub-step loop runs under ``no_autoflush`` so that no ``papers`` row lock
      is held across LLM calls — its sub-steps pass ``include_pending=True`` so a re-run inside
      the same transaction still sees what an earlier sub-step staged).
    """
    wanted = set(substeps) if substeps is not None else set(ANALYSIS_ORDER)
    if models is None:
        from paperz.admin.models import get_llm_models

        models = await get_llm_models(session)

    async def _pv(task: LlmTask, taxonomy_versions: Mapping[str, int] | None) -> str:
        if prompt_version_for is not None:
            return await prompt_version_for(task, taxonomy_versions)
        return await session_prompt_version(session, task, taxonomy_versions)

    paper = await load_paper(session, paper_id)
    paper_types = await load_active_paper_types(session)
    pt_versions = paper_type_versions(paper_types)
    citation_types = await load_active_citation_types(session)
    ct_versions = citation_type_versions(citation_types)
    active_ct_by_key = {t.key: t for t in citation_types}
    ct_by_id = {t.id: t for t in (await session.execute(select(CitationType))).scalars().all()}
    summary: Summary | None = None
    if AnalysisSubstepName.SUMMARIZE in wanted or AnalysisSubstepName.EMBED in wanted:
        summary = await latest_summary(session, paper_id, include_pending=include_pending)

    out: list[OutputStaleness] = []

    # --- classify_type -------------------------------------------------------------
    if AnalysisSubstepName.CLASSIFY_TYPE in wanted:
        expected_full = await _pv(LlmTask.CLASSIFY_TYPE, pt_versions)
        # U2: the expected basis follows the paper's status — a parked (needs_pdf) paper is
        # classified from title + abstract, so its abstract-basis row is current; any other
        # paper expects the full-text composite, so an abstract-basis row is out of date
        # (re-classified from the full text on the next analyze run, e.g. after a PDF upload).
        expected_basis = await expected_classification_basis(session, paper)
        expected = with_basis(expected_full, expected_basis)
        row = await llm_classification(session, paper_id, include_pending=include_pending)
        if row is None:
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.CLASSIFY_TYPE,
                    exists=False,
                    current=False,
                    changed=(OutputChange.MISSING,),
                    reason="not classified yet",
                )
            )
        else:
            primary = await session.get(PaperType, row.primary_type_id)
            current = (
                not row.stale
                and row.model == models[LlmTask.CLASSIFY_TYPE]
                and row.prompt_version == expected
                and primary is not None
                and primary.active
                and row.paper_type_version == primary.version
            )
            changed, reason = _version_changes(
                stale_flag=row.stale,
                stored_prompt_version=row.prompt_version,
                expected_prompt_version=expected,
                stored_type_version=row.paper_type_version,
                type_row=primary,
                stored_model=row.model,
                current_model=models[LlmTask.CLASSIFY_TYPE],
            )
            row_basis = basis_of_prompt_version(row.prompt_version)
            if row_basis is not None and row_basis != expected_basis:
                # The stored row was made on the other basis (same template/taxonomy/model):
                # an abstract-only classification on a paper that now has parsed text, or a
                # full-text one on a paper with no text. The version strings differ only in
                # the basis part, which _version_changes cannot see, so report it here.
                basis_reason = (
                    "classified from abstract"
                    if row_basis is ClassificationBasis.ABSTRACT
                    else "classified from full text, but the paper is parked as needs_pdf"
                )
                if OutputChange.INPUTS not in changed:
                    changed = (*changed, OutputChange.INPUTS)
                reason = "; ".join(part for part in (reason, basis_reason) if part)
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.CLASSIFY_TYPE,
                    exists=True,
                    current=current,
                    changed=changed,
                    reason=reason,
                )
            )

    # --- summarize -----------------------------------------------------------------
    # T37: the summarize prompt renders only the paper's own primary type's instructions and
    # schema plus its secondary types' secondary_fields, so the summary's currency keys on the
    # relevant entries of its composite prompt_version (its primary type + the effective
    # classification's secondary types), never on the whole taxonomy map: adding or editing an
    # unrelated type leaves the summary current. Old rows carry the whole map in their string;
    # only the relevant entries are compared (summary_relevant_type_versions).
    if AnalysisSubstepName.SUMMARIZE in wanted:
        if summary is None:
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.SUMMARIZE,
                    exists=False,
                    current=False,
                    changed=(OutputChange.MISSING,),
                    reason="no summary yet",
                )
            )
        else:
            effective = await effective_classification(
                session, paper_id, include_pending=include_pending
            )
            primary = await session.get(PaperType, summary.primary_type_id)
            secondary_type_versions: dict[str, int] = {}
            if effective is not None and effective.secondary_type_ids:
                secondary_rows = (
                    (
                        await session.execute(
                            select(PaperType).where(PaperType.id.in_(effective.secondary_type_ids))
                        )
                    )
                    .scalars()
                    .all()
                )
                secondary_type_versions = {row.key: int(row.version) for row in secondary_rows}
            stored_types = (
                summary_relevant_type_versions(
                    summary.prompt_version,
                    primary_key=primary.key,
                    primary_type_version=summary.paper_type_version,
                    secondary_type_versions=secondary_type_versions,
                )
                if primary is not None
                else {}
            )
            # The expected relevant entries: the active version of each of the paper's own types
            # (a type with no active row is absent here, which the comparison reports as
            # deactivated).
            expected_types = {
                name: version for name, version in pt_versions.items() if name in stored_types
            }
            expected = await _pv(LlmTask.SUMMARIZE, expected_types)
            classification_moved = (
                effective is None
                or summary.primary_type_id != effective.primary_type_id
                or (
                    effective.updated_at is not None
                    and summary.created_at is not None
                    and summary.created_at < effective.updated_at
                )
            )
            current = (
                not summary.stale
                and summary.model == models[LlmTask.SUMMARIZE]
                and prompt_version_template(summary.prompt_version)
                == prompt_version_template(expected)
                and stored_types == expected_types
                and not classification_moved
                and primary is not None
                and primary.active
                and summary.paper_type_version == primary.version
            )
            changed, reason = _summary_version_changes(
                stale_flag=summary.stale,
                stored_prompt_version=summary.prompt_version,
                expected_prompt_version=expected,
                stored_types=stored_types,
                active_type_versions=pt_versions,
                stored_model=summary.model,
                current_model=models[LlmTask.SUMMARIZE],
            )
            if classification_moved:
                if OutputChange.INPUTS not in changed:
                    changed = (*changed, OutputChange.INPUTS)
                moved_reason = "the classification changed since this summary was written"
                if (
                    effective is not None
                    and primary is not None
                    and summary.primary_type_id != effective.primary_type_id
                ):
                    effective_primary = await session.get(PaperType, effective.primary_type_id)
                    effective_key = (
                        effective_primary.key if effective_primary is not None else "unknown"
                    )
                    moved_reason = f"paper type {primary.key} → {effective_key}: {moved_reason}"
                reason = "; ".join(part for part in (reason, moved_reason) if part)
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.SUMMARIZE,
                    exists=True,
                    current=current,
                    changed=changed,
                    reason=reason or None,
                )
            )

    # --- label (T32, sprint 3; R3 manual pools) ----------------------------------------
    # Current when every active **auto-labelled** pool has a non-stale labelling with the current
    # label_paper model, the current composite prompt version (basis part included — abstract
    # only while the paper has no text and no PDF, the U2 predicate), the pool's version and the
    # expected basis. Manual pools (auto_label = false, R3) are not listed at all: the LLM never
    # labels them, so their labelling is always current and they never make this entry stale. No
    # auto-labelled pools: vacuously current (the sub-step then makes no call at all), and the
    # prompt version is not even computed. New labels created in a pool do not make other
    # papers' labellings stale (the pool's version does not move).
    if AnalysisSubstepName.LABEL in wanted:
        label_pools = await load_auto_label_pools(session)
        if not label_pools:
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.LABEL,
                    exists=False,
                    current=True,
                    changed=(),
                    reason=None,
                )
            )
        else:
            label_base = await _pv(LlmTask.LABEL_PAPER, None)
            per_pool = await label_pool_staleness(
                session,
                paper,
                model=models[LlmTask.LABEL_PAPER],
                base_prompt_version=label_base,
                pools=label_pools,
            )
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.LABEL,
                    exists=any(state.exists for state in per_pool),
                    current=all(state.current for state in per_pool),
                    changed=tuple(
                        dict.fromkeys(change for state in per_pool for change in state.changed)
                    ),
                    reason="; ".join(state.reason for state in per_pool if state.reason) or None,
                )
            )

    # --- check_references (R6) ----------------------------------------------------------
    # Current when the paper has no pending reference_checks row (papers without a parse
    # produce no checks, so they are vacuously current); a decided row is history, not
    # currency.
    if AnalysisSubstepName.CHECK_REFERENCES in wanted:
        check_rows = list(
            (
                await session.execute(
                    select(ReferenceCheck).where(ReferenceCheck.citing_id == paper_id)
                )
            )
            .scalars()
            .all()
        )
        pending = [r for r in check_rows if r.state == "pending"]
        if not check_rows:
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.CHECK_REFERENCES,
                    exists=False,
                    current=True,
                    changed=(),
                    reason=None,
                )
            )
        elif not pending:
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.CHECK_REFERENCES,
                    exists=True,
                    current=True,
                    changed=(),
                    reason=None,
                )
            )
        else:
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.CHECK_REFERENCES,
                    exists=True,
                    current=False,
                    changed=(OutputChange.MISSING,),
                    reason=f"{len(pending)} pending reference check(s) to decide",
                )
            )

    # --- classify_citations ---------------------------------------------------------
    if AnalysisSubstepName.CLASSIFY_CITATIONS in wanted:
        expected = await _pv(LlmTask.CLASSIFY_CITATIONS, ct_versions)
        edges = (
            (
                await session.execute(
                    select(Citation)
                    .where(Citation.citing_id == paper_id)
                    .order_by(Citation.created_at, Citation.id)
                )
            )
            .scalars()
            .all()
        )
        edge_ids = [edge.id for edge in edges]
        cit_rows = (
            (
                (
                    await session.execute(
                        select(CitationClassification).where(
                            CitationClassification.citation_id.in_(edge_ids),
                            CitationClassification.source == ClassificationSource.LLM,
                        )
                    )
                )
                .scalars()
                .all()
            )
            if edge_ids
            else []
        )
        by_edge: dict[UUID, list[CitationClassification]] = {}
        for cit_row in cit_rows:
            by_edge.setdefault(cit_row.citation_id, []).append(cit_row)
        if not edges:
            # Vacuously current, like the sub-step.
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.CLASSIFY_CITATIONS,
                    exists=bool(cit_rows),
                    current=True,
                    changed=(),
                    reason=None,
                )
            )
        else:
            current = True
            cit_changes: list[OutputChange] = []
            cit_reasons: list[str] = []
            missing_edges = 0
            for edge in edges:
                edge_rows = by_edge.get(edge.id, [])
                if not edge_rows:
                    current = False
                    missing_edges += 1
                    continue
                for cit_row in edge_rows:
                    type_row = ct_by_id.get(cit_row.citation_type_id)
                    if type_row is None:
                        current = False
                        continue
                    active = active_ct_by_key.get(type_row.key)
                    row_ok = (
                        not cit_row.stale and cit_row.model == models[LlmTask.CLASSIFY_CITATIONS]
                    )
                    if active is not None:
                        row_ok = (
                            row_ok
                            and cit_row.citation_type_version == active.version
                            and cit_row.prompt_version == expected
                        )
                    else:
                        row_ok = row_ok and cit_row.citation_type_version == type_row.version
                    if not row_ok:
                        current = False
                        row_changed, row_reason = _version_changes(
                            stale_flag=cit_row.stale,
                            stored_prompt_version=cit_row.prompt_version,
                            expected_prompt_version=expected,
                            stored_type_version=cit_row.citation_type_version,
                            type_row=active if active is not None else type_row,
                            stored_model=cit_row.model,
                            current_model=models[LlmTask.CLASSIFY_CITATIONS],
                        )
                        for change in row_changed:
                            if change not in cit_changes:
                                cit_changes.append(change)
                        if row_reason and row_reason not in cit_reasons:
                            cit_reasons.append(row_reason)
            if missing_edges:
                current = False
                if OutputChange.MISSING not in cit_changes:
                    cit_changes.insert(0, OutputChange.MISSING)
                cit_reasons.insert(
                    0, f"{missing_edges} of {len(edges)} references not classified yet"
                )
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.CLASSIFY_CITATIONS,
                    exists=bool(cit_rows),
                    current=current,
                    changed=tuple(cit_changes),
                    reason="; ".join(cit_reasons) if cit_reasons else None,
                )
            )

    # --- extract_artifacts (input-driven) -------------------------------------------
    if AnalysisSubstepName.EXTRACT_ARTIFACTS in wanted:
        availability_inputs = await _availability_inputs(session, paper_id)
        candidates = await _regex_candidates(session, paper_id)
        llm_artifact_rows = await _llm_artifacts(session, paper_id)
        if not availability_inputs and not candidates:
            # Nothing to extract: vacuously current, like the sub-step.
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.EXTRACT_ARTIFACTS,
                    exists=bool(llm_artifact_rows),
                    current=True,
                    changed=(),
                    reason=None,
                )
            )
        else:
            llm_keys = {_dedupe_key(r.url, r.label) for r in llm_artifact_rows}
            uncovered = [c for c in candidates if _dedupe_key(c.url, c.label) not in llm_keys]
            exists = bool(llm_artifact_rows)
            current = exists and not uncovered
            if not exists:
                changed, reason = (OutputChange.MISSING,), "not extracted yet"
            elif uncovered:
                changed, reason = (
                    (OutputChange.INPUTS,),
                    f"{len(uncovered)} artifact candidate(s) added since the last extraction",
                )
            else:
                changed, reason = (), None
            out.append(
                OutputStaleness(
                    AnalysisSubstepName.EXTRACT_ARTIFACTS,
                    exists=exists,
                    current=current,
                    changed=changed,
                    reason=reason,
                )
            )

    # --- embed -----------------------------------------------------------------------
    # T44 (objective 5): the paper embedding also runs on the abstract basis while the paper has
    # no parsed text and no PDF; the basis rides on ``embedding_model`` as a ``|basis=abstract``
    # suffix (split_embedding_model), so an abstract-basis embedding is out of date (reason
    # "embedded from abstract") once the paper is parsed and the next analyze run re-embeds from
    # the full text.
    if AnalysisSubstepName.EMBED in wanted:
        embed_model = models[LlmTask.EMBED]
        expected_summary_version = summary.version if summary is not None else None
        expected_basis = await expected_embedding_basis(session, paper)
        stale_chunks = (
            await session.execute(
                select(func.count())
                .select_from(Chunk)
                .where(
                    Chunk.paper_id == paper_id,
                    or_(Chunk.embedding.is_(None), Chunk.embedding_model != embed_model),
                )
            )
        ).scalar_one()
        stored_model, stored_basis = split_embedding_model(paper.embedding_model)
        exists = paper.embedding is not None
        current = (
            exists
            and stored_model == embed_model
            and stored_basis == expected_basis
            and paper.embedding_summary_version == expected_summary_version
            and stale_chunks == 0
        )
        if not exists:
            embed_changed: tuple[OutputChange, ...] = (OutputChange.MISSING,)
            embed_reason: str | None = "not embedded yet"
        else:
            embed_changes: list[OutputChange] = []
            embed_reasons: list[str] = []
            if stored_model != embed_model:
                embed_changes.append(OutputChange.MODEL)
                embed_reasons.append(f"model {stored_model} → {embed_model}")
            if stored_basis != expected_basis:
                embed_changes.append(OutputChange.INPUTS)
                embed_reasons.append(
                    "embedded from abstract"
                    if stored_basis is ClassificationBasis.ABSTRACT
                    else "embedded from full text, but the paper has no text and no PDF"
                )
            if paper.embedding_summary_version != expected_summary_version:
                embed_changes.append(OutputChange.INPUTS)
                embed_reasons.append(
                    f"embedding computed from summary v{paper.embedding_summary_version}, "
                    f"latest summary is v{expected_summary_version}"
                )
            if stale_chunks:
                embed_changes.append(
                    OutputChange.MODEL
                    if OutputChange.MODEL in embed_changes
                    else OutputChange.INPUTS
                )
                embed_reasons.append(f"{stale_chunks} chunk(s) not embedded with the current model")
            embed_changed = tuple(embed_changes)
            embed_reason = "; ".join(embed_reasons) if embed_reasons else None
        out.append(
            OutputStaleness(
                AnalysisSubstepName.EMBED,
                exists=exists,
                current=current,
                changed=embed_changed,
                reason=embed_reason,
            )
        )

    out.sort(key=lambda state: ANALYSIS_ORDER.index(state.substep))
    return out
