"""Opt-in LLM eval harness (design §6.5, §12).

Runs the shipped prompts against the **real** provider (needs ``PAPERZ_MISTRAL_API_KEY`` in the
environment/.env) on a few papers and writes a Markdown report to
``<out>/<date>-<label>.md`` (default out: the private, non-exported ``eval`` directory at the
repo root) with every output, its rationale, and the tokens/cost — for a
human to judge prompt quality before the backfill. Never run in CI or tests: tests call
:func:`run_eval` with ``paperz.contracts.fakes.FakeLlmClient``.

Run by hand from ``backend/`` (``make llm-eval`` runs it inside the dev stack's worker):

    uv run python -m paperz.devtools.llm_eval --paper <uuid> [--paper <uuid> ...] [--label smoke]
    uv run python -m paperz.devtools.llm_eval --library 5 --label library-sample
    uv run python -m paperz.devtools.llm_eval --fixture path/to/paper.md [--label fixture]

Paper sources:
- ``--paper UUID`` (repeatable) and ``--library N`` read papers from the database at ``--db-url``
  (default: the settings URL): title, abstract, parsed ``paper_sections``, and outgoing
  ``citations`` with their ``contexts``. Active ``prompt_templates`` rows are loaded through
  :class:`~paperz.llm.pg_repos.PgPromptRepo` and the active taxonomy rows from ``paper_types`` /
  ``citation_types``, so admin edits are what gets evaluated; the shipped defaults are the
  fallback for anything without an active DB row.
- ``--fixture FILE.md`` (repeatable) parses a local Markdown file instead: the first ``# `` heading
  is the title, each further heading starts a section; no database needed.

Per paper the harness runs, through the real :class:`~paperz.contracts.llm.LlmClient`: every chat
task — ``classify_type``, then ``summarize`` (full text when it fits ``--max-full-text-chars``,
otherwise ``summarize_section_notes`` + ``summarize`` over the notes), a ``classify_citations``
batch over a sample of ``--max-edges`` outgoing edges, and ``extract_artifacts`` over the
availability sections plus a small regex pass over the full text (a stand-in for the pipeline's
:mod:`paperz.pipeline.artifacts_regex`). Messages are rendered with
``paperz.llm.prompts.render_prompt`` and the ``prompt_version`` strings come from
``paperz.llm.prompts.prompt_version``, so the report records exactly what the pipeline would
cache on.

Unless ``--skip-labels-reviews`` is passed, the report also has a **labels and
reviews** section: the first up-to-5 papers are labelled with the ``label_paper`` task against a
fixed fake vocabulary (guidance, three candidate labels), the first proposed new label is checked
against a candidate with ``label_dedup``, and a review page is built from them
with ``review_update`` (empty current page) plus a one-cluster ``review_notes`` →
``review_rebuild`` full rebuild. The prompts, typed inputs and output models are the shipped ones
from ``paperz.llm.defaults.labels`` / ``.reviews``, so the report shows exactly what the
labelling and review steps would send. Tests call :func:`run_eval` with ``FakeLlmClient``.

The real client is built by :func:`build_real_client` via
``paperz.llm.client.create_llm_client(settings)``.
"""

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import LlmTask, PaperStatus, SectionKind
from paperz.contracts.llm import LlmClient, LlmResult, LlmUsage, PromptTemplate
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.llm.client import LiteLlmClient, create_llm_client
from paperz.llm.defaults import (
    ALL_DEFAULT_TEMPLATES_BY_TASK,
    DEFAULT_CITATION_TYPES,
    DEFAULT_PAPER_TYPES,
    CitationTypeDefault,
    ClusterNotes,
    DedupLabelView,
    LabelCandidate,
    LabelDedupInput,
    LabelledPaperView,
    LabelPaperInput,
    PaperTypeDefault,
    ReviewEdgeView,
    ReviewNotesInput,
    ReviewPaperView,
    ReviewRebuildInput,
    ReviewUpdateInput,
    merged_summary_schema,
    render_label_dedup,
    render_label_paper,
    render_review_notes,
    render_review_rebuild,
    render_review_update,
)
from paperz.llm.pg_repos import PgPromptRepo
from paperz.llm.prompts import prompt_version, render_prompt
from paperz.models.analysis import (
    CitationType as CitationTypeRow,
)
from paperz.models.analysis import (
    PaperSection,
)
from paperz.models.analysis import (
    PaperType as PaperTypeRow,
)
from paperz.models.papers import Citation, Paper
from paperz.schemas.llm_outputs import (
    ClassifyCitationsOutput,
    ClassifyTypeOutput,
    ExtractArtifactsOutput,
    SummarizeSectionNotesOutput,
    summarize_output_model,
)
from paperz.schemas.llm_outputs_labels import (
    LabelDedupOutput,
    LabelPaperOutput,
    ReviewNotesOutput,
    ReviewRebuildOutput,
    ReviewUpdateOutput,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT_DIR = REPO_ROOT / "planning" / "eval"

#: Edges per ``classify_citations`` call (design §6.5d: ~20 edges per call).
EDGES_PER_CALL = 20

#: The chat tasks whose active templates are loaded (every task with a shipped template;
#: ``embed`` returns vectors and has none).
CHAT_TASKS: tuple[LlmTask, ...] = tuple(ALL_DEFAULT_TEMPLATES_BY_TASK)

#: Papers labelled / reviewed in the labels-and-reviews eval section.
LABELS_REVIEWS_MAX_PAPERS = 5

#: The fixed fake labelling guidance used by the labels-and-reviews eval section.
EVAL_LABEL_GUIDANCE = (
    "Short, reusable names in Title Case (1-3 words) for a paper's main topics, methods, systems "
    "or resources. Prefer an existing label over proposing a new one; never name a specific "
    "paper, author, dataset or venue. Prefer broad, reusable topic labels over paper-specific "
    "ones; do not create a label for a single paper; at most 5 labels per paper."
)

#: The fixed fake label the review pages of the labels-and-reviews eval section are built for.
EVAL_LABEL_NAME = "Topics"
EVAL_LABEL_DESCRIPTION = (
    "The main research topics of the library, independent of method, venue, or year."
)

EVAL_VOCABULARY_CANDIDATES: tuple[LabelCandidate, ...] = (
    LabelCandidate(
        name="Graph Neural Networks",
        description=(
            "Papers about graph neural networks: architectures, training, theory, benchmarks."
        ),
        aliases=("GNNs",),
    ),
    LabelCandidate(
        name="Evaluation of Large Language Models",
        description="Benchmarks, metrics, and protocols for evaluating large language models.",
        aliases=("LLM evaluation",),
    ),
    LabelCandidate(
        name="Protein Structure Prediction",
        description="Methods that predict 3D protein structure from amino-acid sequence.",
    ),
)

EVAL_MAX_LABELS = 5


def _slug(title: str) -> str:
    """A deterministic stand-in citation key for eval papers that have none (fixture papers)."""
    slug = re.sub(r"[^a-z0-9]+", "", title.lower())[:24]
    return slug or "paper"


# --- eval inputs -----------------------------------------------------------------------------


@dataclass
class EvalSection:
    ordinal: int
    heading: str | None
    kind: str
    text: str


@dataclass
class EvalEdge:
    edge_id: str
    reference: str
    cited_title: str | None = None
    cited_abstract: str | None = None
    s2_intent: str | None = None
    contexts: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class EvalPaper:
    title: str
    abstract: str = ""
    sections: list[EvalSection] = field(default_factory=list)
    edges: list[EvalEdge] = field(default_factory=list)
    paper_id: UUID | None = None
    citation_key: str | None = None
    """The paper's ``citation_key`` (DB papers) or a slug of the title (fixtures); used by the
    labels-and-reviews section for the ``[@key]`` citations."""

    @property
    def full_text(self) -> str:
        parts = [f"# {self.title}", f"## Abstract\n{self.abstract}" if self.abstract else ""]
        parts += [f"## {s.heading or s.kind}\n{s.text}" for s in self.sections]
        return "\n\n".join(p for p in parts if p)

    @property
    def availability_sections(self) -> list[EvalSection]:
        return [
            s
            for s in self.sections
            if s.kind in (SectionKind.DATA_AVAILABILITY.value, SectionKind.CODE_AVAILABILITY.value)
        ]


@dataclass(frozen=True)
class EvalTaxonomy:
    """The taxonomy the prompts are rendered with (active DB rows when available, defaults
    otherwise)."""

    paper_types: tuple[PaperTypeDefault, ...]
    citation_types: tuple[CitationTypeDefault, ...]

    @property
    def paper_types_by_key(self) -> dict[str, PaperTypeDefault]:
        return {t.key: t for t in self.paper_types}

    @property
    def versions(self) -> dict[str, int]:
        """Taxonomy versions for ``prompt_version``: the max active version of each taxonomy."""
        return {
            "paper_types": max((t.version for t in self.paper_types), default=1),
            "citation_types": max((t.version for t in self.citation_types), default=1),
        }


DEFAULT_TAXONOMY = EvalTaxonomy(
    paper_types=DEFAULT_PAPER_TYPES, citation_types=DEFAULT_CITATION_TYPES
)


@dataclass
class EvalPaperResult:
    """What :func:`_eval_paper` produced for one paper — the input of the labels-and-reviews
    section."""

    paper: EvalPaper
    primary_type: str
    tldr: str
    contributions: list[str]
    #: ``(edge, types)`` pairs from the ``classify_citations`` batches, used to build the typed
    #: edges among the eval papers for the review section.
    classified_edges: list[tuple[EvalEdge, list[str]]] = field(default_factory=list)


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


def parse_fixture_markdown(path: Path) -> EvalPaper:
    """Parse a Markdown file into an :class:`EvalPaper`: the first ``# `` heading is the title,
    each further heading starts a section; other text joins the current section."""
    title = path.stem
    sections: list[EvalSection] = []
    current: list[str] = []
    current_heading = "front matter"
    seen_h1 = False

    def flush() -> None:
        text = "\n".join(current).strip()
        if text:
            sections.append(
                EvalSection(
                    ordinal=len(sections),
                    heading=current_heading,
                    kind=_guess_kind(current_heading),
                    text=text,
                )
            )

    for line in path.read_text(encoding="utf-8").splitlines():
        match = _HEADING_RE.match(line)
        if match:
            level = len(match.group(1))
            if level == 1 and not seen_h1:
                title = match.group(2).strip()
                seen_h1 = True
                continue
            flush()
            current = []
            current_heading = match.group(2).strip()
        else:
            current.append(line)
    flush()
    abstract = next((s.text for s in sections if (s.heading or "").lower() == "abstract"), "")
    return EvalPaper(title=title, abstract=abstract, sections=sections, citation_key=_slug(title))


def _guess_kind(heading: str) -> str:
    h = heading.lower()
    if "abstract" in h:
        return SectionKind.ABSTRACT.value
    if "intro" in h:
        return SectionKind.INTRO.value
    if "method" in h or "material" in h:
        return SectionKind.METHODS.value
    if "result" in h:
        return SectionKind.RESULTS.value
    if "discussion" in h or "conclusion" in h:
        return SectionKind.DISCUSSION.value
    if "data avail" in h:
        return SectionKind.DATA_AVAILABILITY.value
    if "code avail" in h or "software avail" in h:
        return SectionKind.CODE_AVAILABILITY.value
    return SectionKind.OTHER.value


_URL_RE = re.compile(
    r"https?://(?:github\.com|gitlab\.com|huggingface\.co)/[^\s)\]\"'>]+",
    re.IGNORECASE,
)
_DATASET_DOI_RE = re.compile(r"10\.\d{4,9}/(?:zenodo\.|figshare\.|dryad\.|osf\.)\S+", re.IGNORECASE)
_ACCESSION_RE = re.compile(
    r"\b(?:GSE\d+|GSM\d+|SRR\d+|PRJNA\d+|PRJEB\d+|PRJDA\d+|PXD\d+|E-MTAB-\d+|IPX\d+)\b"
)


def find_regex_hits(text: str) -> list[dict[str, str]]:
    """A small stand-in for the pipeline's regex artifact pass: GitHub/GitLab/HuggingFace URLs,
    dataset DOIs (Zenodo/Figshare/Dryad/OSF) and common database accessions, deduplicated in
    order."""
    hits: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(reference: str, match_type: str) -> None:
        reference = reference.strip(".,;")
        if reference and reference not in seen:
            seen.add(reference)
            hits.append({"reference": reference, "match_type": match_type})

    for match in _URL_RE.finditer(text):
        add(match.group(0), "url")
    for match in _DATASET_DOI_RE.finditer(text):
        add(match.group(0), "dataset_doi")
    for match in _ACCESSION_RE.finditer(text):
        add(match.group(0), "accession")
    return hits


# --- database loading ------------------------------------------------------------------------


def _paper_type_from_row(row: PaperTypeRow) -> PaperTypeDefault:
    return PaperTypeDefault(
        key=row.key,
        name=row.name,
        description=row.description or "",
        summary_schema=dict(row.summary_schema or {}),
        summary_instructions=row.summary_instructions or "",
        secondary_fields=tuple(row.secondary_fields),
        version=row.version,
    )


def _citation_type_from_row(row: CitationTypeRow) -> CitationTypeDefault:
    return CitationTypeDefault(
        key=row.key,
        name=row.name,
        description=row.description or "",
        prompt_hint=row.prompt_hint or "",
        version=row.version,
    )


async def load_taxonomy(session: AsyncSession) -> EvalTaxonomy:
    """The active ``paper_types`` / ``citation_types`` rows; the shipped defaults when the tables
    are empty."""
    paper_rows = (
        (
            await session.execute(
                select(PaperTypeRow).where(PaperTypeRow.active).order_by(PaperTypeRow.key)
            )
        )
        .scalars()
        .all()
    )
    citation_rows = (
        (
            await session.execute(
                select(CitationTypeRow).where(CitationTypeRow.active).order_by(CitationTypeRow.key)
            )
        )
        .scalars()
        .all()
    )
    if not paper_rows or not citation_rows:
        return DEFAULT_TAXONOMY
    return EvalTaxonomy(
        paper_types=tuple(_paper_type_from_row(row) for row in paper_rows),
        citation_types=tuple(_citation_type_from_row(row) for row in citation_rows),
    )


async def load_templates(prompts: PgPromptRepo) -> dict[LlmTask, PromptTemplate]:
    """The active ``prompt_templates`` row per chat task through ``PgPromptRepo``, merged
    over the shipped defaults (a task with no active DB row keeps the default template)."""
    templates: dict[LlmTask, PromptTemplate] = dict(ALL_DEFAULT_TEMPLATES_BY_TASK)
    for task in CHAT_TASKS:
        try:
            templates[task] = await prompts.active(task)
        except LookupError:
            continue
    return templates


def _edge_contexts(contexts: Any) -> list[dict[str, Any]]:
    """``citations.contexts`` is a list of ``{sentence, section_kind, page, source}`` (the column
    default is the empty object ``{}``); normalize to the prompt's variable shape."""
    if not isinstance(contexts, list):
        return []
    return [
        {
            "sentence": str(c.get("sentence", "")),
            "section_kind": str(c.get("section_kind", SectionKind.OTHER.value)),
            "page": c.get("page"),
        }
        for c in contexts
        if isinstance(c, dict)
    ]


async def load_db_papers(
    session: AsyncSession,
    paper_ids: Sequence[UUID],
    library_n: int,
) -> list[EvalPaper]:
    """Load papers (title, abstract, parsed sections, outgoing citations with contexts) by id, or
    a sample of ``library_n`` ready papers."""
    if paper_ids:
        rows = (
            (await session.execute(select(Paper).where(Paper.id.in_(list(paper_ids)))))
            .scalars()
            .all()
        )
    else:
        rows = (
            (
                await session.execute(
                    select(Paper)
                    .where(Paper.status == PaperStatus.READY)
                    .order_by(Paper.created_at.desc())
                    .limit(library_n)
                )
            )
            .scalars()
            .all()
        )
    papers: list[EvalPaper] = []
    for paper in rows:
        sections = (
            (
                await session.execute(
                    select(PaperSection)
                    .where(PaperSection.paper_id == paper.id)
                    .order_by(PaperSection.ordinal)
                )
            )
            .scalars()
            .all()
        )
        citation_rows = (
            await session.execute(
                select(Citation, Paper)
                .join(Paper, Paper.id == Citation.cited_id, isouter=True)
                .where(Citation.citing_id == paper.id)
                .order_by(Citation.created_at)
            )
        ).all()
        edges = [
            EvalEdge(
                edge_id=str(citation.id),
                reference=citation.raw_reference or (cited.title or "") or str(citation.id),
                cited_title=cited.title if cited is not None else None,
                cited_abstract=cited.abstract if cited is not None else None,
                contexts=_edge_contexts(citation.contexts),
            )
            for citation, cited in citation_rows
        ]
        papers.append(
            EvalPaper(
                title=paper.title or "(untitled)",
                abstract=paper.abstract or "",
                sections=[
                    EvalSection(
                        ordinal=s.ordinal,
                        heading=s.heading,
                        kind=str(s.kind.value),
                        text=s.text,
                    )
                    for s in sections
                ],
                edges=edges,
                paper_id=paper.id,
                citation_key=paper.citation_key or _slug(paper.title or "untitled"),
            )
        )
    return papers


# --- running the eval ------------------------------------------------------------------------


def sample_edges(edges: Sequence[EvalEdge], max_edges: int) -> list[EvalEdge]:
    """An evenly spaced sample of at most ``max_edges`` edges (deterministic)."""
    if len(edges) <= max_edges:
        return list(edges)
    step = len(edges) / max_edges
    return [edges[int(i * step)] for i in range(max_edges)]


async def _eval_paper(
    llm: LlmClient,
    paper: EvalPaper,
    *,
    templates: Mapping[LlmTask, PromptTemplate],
    taxonomy: EvalTaxonomy,
    max_edges: int,
    max_full_text_chars: int,
    max_notes_per_section: int,
) -> tuple[list[str], list[LlmUsage], EvalPaperResult]:
    lines: list[str] = []
    usages: list[LlmUsage] = []
    classified_edges: list[tuple[EvalEdge, list[str]]] = []
    taxonomy_versions = taxonomy.versions
    paper_types = [
        {"key": t.key, "name": t.name, "description": t.description} for t in taxonomy.paper_types
    ]
    citation_types = [
        {"key": t.key, "name": t.name, "description": t.description, "prompt_hint": t.prompt_hint}
        for t in taxonomy.citation_types
    ]

    # (a) classify_type
    classify_template = templates[LlmTask.CLASSIFY_TYPE]
    messages = render_prompt(
        classify_template,
        paper_types=paper_types,
        title=paper.title,
        abstract=paper.abstract,
        intro=next(
            (s.text for s in paper.sections if s.kind == SectionKind.INTRO.value),
            paper.sections[0].text if paper.sections else "",
        )[:8000],
        conclusion=next(
            (
                s.text
                for s in reversed(paper.sections)
                if s.kind in (SectionKind.DISCUSSION.value, SectionKind.CONCLUSION.value)
            ),
            "",
        )[:8000],
        headings=[s.heading or s.kind for s in paper.sections],
    )
    result: LlmResult[ClassifyTypeOutput] = await llm.complete_structured(
        task=LlmTask.CLASSIFY_TYPE,
        messages=messages,
        output_model=ClassifyTypeOutput,
        prompt_version=prompt_version(LlmTask.CLASSIFY_TYPE, classify_template, taxonomy_versions),
        paper_id=paper.paper_id,
    )
    usages.append(result.usage)
    classification = result.output
    lines += [
        f"### classify_type — primary `{classification.primary_type}` "
        f"(confidence {classification.confidence:.2f})",
        "",
        f"secondary: {classification.secondary_types or '[]'}",
        "",
        f"> {classification.rationale}",
        "",
    ]

    # (b) summarize, with the effective (merged) type schema
    by_key = taxonomy.paper_types_by_key
    primary = by_key.get(classification.primary_type, taxonomy.paper_types[0])
    if classification.primary_type not in by_key:
        lines += [
            f"WARNING: model returned unknown primary type `{classification.primary_type}`; "
            f"falling back to `{primary.key}` for the summary schema.",
            "",
        ]
    secondaries = [by_key[k] for k in classification.secondary_types if k in by_key]
    schema = merged_summary_schema(primary, secondaries)
    summary_model = summarize_output_model(schema)
    full_text = paper.full_text
    section_notes_vars: list[dict[str, Any]] = []
    if len(full_text) > max_full_text_chars and paper.sections:
        notes_template = templates[LlmTask.SUMMARIZE_SECTION_NOTES]
        notes_messages = render_prompt(
            notes_template,
            title=paper.title,
            abstract=paper.abstract,
            max_notes_per_section=max_notes_per_section,
            sections=[
                {
                    "ordinal": s.ordinal,
                    "heading": s.heading or s.kind,
                    "kind": s.kind,
                    "text": s.text[: max_full_text_chars // max(1, len(paper.sections))],
                }
                for s in paper.sections
            ],
        )
        notes_result: LlmResult[SummarizeSectionNotesOutput] = await llm.complete_structured(
            task=LlmTask.SUMMARIZE_SECTION_NOTES,
            messages=notes_messages,
            output_model=SummarizeSectionNotesOutput,
            prompt_version=prompt_version(
                LlmTask.SUMMARIZE_SECTION_NOTES, notes_template, taxonomy_versions
            ),
            paper_id=paper.paper_id,
        )
        usages.append(notes_result.usage)
        section_notes_vars = [
            {"heading": s.heading, "notes": s.notes} for s in notes_result.output.sections
        ]
        lines += [
            f"(map-reduce: {len(notes_result.output.sections)} section-note batches, "
            f"{notes_result.usage.input_tokens}+{notes_result.usage.output_tokens} tokens)",
            "",
        ]
    summarize_template = templates[LlmTask.SUMMARIZE]
    secondary_fields = [
        {
            "name": name,
            "description": str(schema["properties"][name].get("description", "")),
            "from_type": t.key,
        }
        for t in secondaries
        for name in t.secondary_fields
        if name in schema["properties"]
    ]
    summarize_messages = render_prompt(
        summarize_template,
        title=paper.title,
        abstract=paper.abstract,
        primary_type={
            "key": primary.key,
            "name": primary.name,
            "description": primary.description,
        },
        summary_instructions=primary.summary_instructions,
        summary_schema_json=json.dumps(schema, indent=2, ensure_ascii=False),
        secondary_fields=secondary_fields,
        full_text=full_text if len(full_text) <= max_full_text_chars else "",
        section_notes=section_notes_vars,
    )
    summary_result = await llm.complete_structured(
        task=LlmTask.SUMMARIZE,
        messages=summarize_messages,
        output_model=summary_model,
        prompt_version=prompt_version(LlmTask.SUMMARIZE, summarize_template, taxonomy_versions),
        paper_id=paper.paper_id,
    )
    usages.append(summary_result.usage)
    summary = cast(Any, summary_result.output)  # dynamic model: tldr/contributions/fields
    lines += ["### summarize", "", f"**tldr:** {summary.tldr}", ""]
    lines += ["contributions:"] + [f"- {c}" for c in summary.contributions] + [""]
    lines += ["| field | value |", "|---|---|"]
    for name, value in summary.fields.model_dump().items():
        rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if rendered is None:
            rendered = "null"
        lines.append(f"| `{name}` | {rendered.replace('|', '\\|').replace(chr(10), ' ')} |")
    lines += [""]

    # (c) classify_citations on a sample of edges, in batches of EDGES_PER_CALL
    sample = sample_edges(paper.edges, max_edges)
    if sample:
        citations_template = templates[LlmTask.CLASSIFY_CITATIONS]
        edges_vars = [
            {
                "edge_id": e.edge_id,
                "reference": e.reference,
                "cited_title": e.cited_title,
                "cited_abstract": (e.cited_abstract or "")[:2000],
                "s2_intent": e.s2_intent,
                "contexts": e.contexts,
            }
            for e in sample
        ]
        lines += [f"### classify_citations ({len(sample)} sampled edges)", ""]
        for start in range(0, len(edges_vars), EDGES_PER_CALL):
            batch = edges_vars[start : start + EDGES_PER_CALL]
            batch_edges = sample[start : start + EDGES_PER_CALL]
            messages = render_prompt(
                citations_template,
                paper_b={
                    "title": paper.title,
                    "abstract": paper.abstract,
                    "type": primary.key,
                },
                citation_types=citation_types,
                edges=batch,
            )
            batch_result: LlmResult[ClassifyCitationsOutput] = await llm.complete_structured(
                task=LlmTask.CLASSIFY_CITATIONS,
                messages=messages,
                output_model=ClassifyCitationsOutput,
                prompt_version=prompt_version(
                    LlmTask.CLASSIFY_CITATIONS, citations_template, taxonomy_versions
                ),
                paper_id=paper.paper_id,
            )
            usages.append(batch_result.usage)
            by_edge_id = {e.edge_id: e for e in batch_edges}
            for edge in batch_result.output.edges:
                lines.append(
                    f"- `{edge.edge_id[:8]}` → {edge.types} (conf {edge.confidence:.2f}): "
                    f"{edge.rationale}"
                )
                source = by_edge_id.get(edge.edge_id)
                if source is not None:
                    classified_edges.append((source, list(edge.types)))
        lines += [""]

    # (d) extract_artifacts over availability sections + regex hits
    artifacts_template = templates[LlmTask.EXTRACT_ARTIFACTS]
    regex_hits = find_regex_hits(full_text)
    artifacts_messages = render_prompt(
        artifacts_template,
        title=paper.title,
        availability_sections=[
            {"heading": s.heading or s.kind, "kind": s.kind, "text": s.text}
            for s in paper.availability_sections
        ],
        regex_hits=regex_hits,
    )
    artifacts_result: LlmResult[ExtractArtifactsOutput] = await llm.complete_structured(
        task=LlmTask.EXTRACT_ARTIFACTS,
        messages=artifacts_messages,
        output_model=ExtractArtifactsOutput,
        prompt_version=prompt_version(
            LlmTask.EXTRACT_ARTIFACTS, artifacts_template, taxonomy_versions
        ),
        paper_id=paper.paper_id,
    )
    usages.append(artifacts_result.usage)
    lines += ["### extract_artifacts", ""]
    for artifact in artifacts_result.output.artifacts:
        lines.append(
            f"- {artifact.kind.value}: `{artifact.reference}` "
            f"(label: {artifact.label or '-'}): {artifact.rationale}"
        )
    lines += [""]
    paper_result = EvalPaperResult(
        paper=paper,
        primary_type=classification.primary_type,
        tldr=summary.tldr,
        contributions=list(summary.contributions),
        classified_edges=classified_edges,
    )
    return lines, usages, paper_result


# --- labels and reviews eval section -----------------------------------------------------------


def _review_paper_view(result: EvalPaperResult) -> ReviewPaperView:
    paper = result.paper
    return ReviewPaperView(
        citation_key=paper.citation_key or _slug(paper.title),
        title=paper.title,
        type=result.primary_type,
        tldr=result.tldr,
        contributions=tuple(result.contributions),
        abstract=paper.abstract,
    )


async def run_labels_reviews(
    llm: LlmClient,
    results: Sequence[EvalPaperResult],
    *,
    templates: Mapping[LlmTask, PromptTemplate],
    max_papers: int = LABELS_REVIEWS_MAX_PAPERS,
) -> tuple[list[str], list[LlmUsage]]:
    """The opt-in labelling + review section of the eval: label up to ``max_papers`` of the
    eval papers against a fixed fake vocabulary (``label_paper`` per paper), run one
    ``label_dedup`` check on the first proposed new label, then build a review page from them
    (``review_update`` on an empty current page, plus a one-cluster ``review_notes`` →
    ``review_rebuild`` full rebuild). Pure orchestration over ``llm`` — safe with
    ``FakeLlmClient`` in tests."""
    papers = list(results)[:max_papers]
    lines: list[str] = [
        "## Labels and reviews",
        "",
        f"fake vocabulary guidance: {EVAL_LABEL_GUIDANCE}",
        f"candidates: {', '.join(f'`{c.name}`' for c in EVAL_VOCABULARY_CANDIDATES)}",
        "",
    ]
    usages: list[LlmUsage] = []

    # (a) label_paper per paper
    labelled: list[tuple[EvalPaperResult, LabelPaperOutput]] = []
    for paper_result in papers:
        label_inp = LabelPaperInput(
            guidance=EVAL_LABEL_GUIDANCE,
            paper=LabelledPaperView(
                title=paper_result.paper.title,
                abstract=paper_result.paper.abstract,
                type=paper_result.primary_type,
                tldr=paper_result.tldr,
                contributions=tuple(paper_result.contributions),
            ),
            candidates=EVAL_VOCABULARY_CANDIDATES,
            max_labels=EVAL_MAX_LABELS,
        )
        label_template = templates[LlmTask.LABEL_PAPER]
        label_messages = render_label_paper(label_template, label_inp)
        label_call = await llm.complete_structured(
            task=LlmTask.LABEL_PAPER,
            messages=label_messages,
            output_model=LabelPaperOutput,
            prompt_version=prompt_version(LlmTask.LABEL_PAPER, label_template),
            paper_id=paper_result.paper.paper_id,
        )
        usages.append(label_call.usage)
        labelled.append((paper_result, label_call.output))
        key = paper_result.paper.citation_key or _slug(paper_result.paper.title)
        lines += [f"### label_paper — `{key}`: {paper_result.paper.title}", ""]
        for a in label_call.output.existing_labels:
            lines.append(f"- existing `{a.name}` (confidence {a.confidence:.2f}): {a.rationale}")
        for n in label_call.output.new_labels:
            lines.append(f"- NEW `{n.name}` — {n.description} ({n.rationale})")
        if not label_call.output.existing_labels and not label_call.output.new_labels:
            lines.append("- (no labels)")
        lines += [""]

    # (b) label_dedup: the first proposed new label vs the first candidate
    proposed = next(
        ((r, n) for r, out in labelled for n in out.new_labels),
        None,
    )
    if proposed is not None:
        dedup_result, new = proposed
        candidate = EVAL_VOCABULARY_CANDIDATES[0]
        dedup_inp = LabelDedupInput(
            label_a=DedupLabelView(
                name=new.name,
                description=new.description,
                example_titles=(dedup_result.paper.title,),
            ),
            label_b=DedupLabelView(
                name=candidate.name,
                description=candidate.description,
                example_titles=(),
            ),
        )
        dedup_template = templates[LlmTask.LABEL_DEDUP]
        dedup_messages = render_label_dedup(dedup_template, dedup_inp)
        dedup_call = await llm.complete_structured(
            task=LlmTask.LABEL_DEDUP,
            messages=dedup_messages,
            output_model=LabelDedupOutput,
            prompt_version=prompt_version(LlmTask.LABEL_DEDUP, dedup_template),
        )
        usages.append(dedup_call.usage)
        lines += [
            f"### label_dedup — `{new.name}` vs `{candidate.name}`",
            "",
            f"same: **{dedup_call.output.same}** — {dedup_call.output.rationale}",
            "",
        ]

    # (c) a review page from the labelled papers: incremental update on an empty page
    review_papers = [_review_paper_view(r) for r in papers]
    keys = [p.citation_key for p in review_papers]
    title_to_key = {r.paper.title: (r.paper.citation_key or _slug(r.paper.title)) for r in papers}
    edges: list[ReviewEdgeView] = []
    for result in papers:
        citing_key = result.paper.citation_key or _slug(result.paper.title)
        for edge, types in result.classified_edges:
            cited_key = title_to_key.get(edge.cited_title or "")
            if cited_key is not None and cited_key != citing_key:
                edges.append(
                    ReviewEdgeView(citing_key=citing_key, cited_key=cited_key, types=tuple(types))
                )
    update_inp = ReviewUpdateInput(
        label_name=EVAL_LABEL_NAME,
        label_description=EVAL_LABEL_DESCRIPTION,
        current_content_md="",
        new_papers=tuple(review_papers),
        edges=tuple(edges),
        citation_keys=tuple(keys),
    )
    update_template = templates[LlmTask.REVIEW_UPDATE]
    update_messages = render_review_update(update_template, update_inp)
    update_call: LlmResult[ReviewUpdateOutput] = await llm.complete_structured(
        task=LlmTask.REVIEW_UPDATE,
        messages=update_messages,
        output_model=ReviewUpdateOutput,
        prompt_version=prompt_version(LlmTask.REVIEW_UPDATE, update_template),
    )
    usages.append(update_call.usage)
    lines += [
        "### review_update (first build: empty current page)",
        "",
        f"change_summary: {update_call.output.change_summary}",
        "",
        "content_md:",
        "",
        update_call.output.content_md,
        "",
    ]

    # (d) a one-cluster full rebuild: review_notes -> review_rebuild
    notes_inp = ReviewNotesInput(
        label_name=EVAL_LABEL_NAME,
        label_description=EVAL_LABEL_DESCRIPTION,
        papers=tuple(review_papers),
        edges=tuple(edges),
        citation_keys=tuple(keys),
    )
    notes_template = templates[LlmTask.REVIEW_NOTES]
    notes_messages = render_review_notes(notes_template, notes_inp)
    notes_call: LlmResult[ReviewNotesOutput] = await llm.complete_structured(
        task=LlmTask.REVIEW_NOTES,
        messages=notes_messages,
        output_model=ReviewNotesOutput,
        prompt_version=prompt_version(LlmTask.REVIEW_NOTES, notes_template),
    )
    usages.append(notes_call.usage)
    lines += [
        "### review_notes (one cluster)",
        "",
        f"themes: {', '.join(f'`{t}`' for t in notes_call.output.themes)}",
        "",
        notes_call.output.notes_md,
        "",
    ]
    rebuild_inp = ReviewRebuildInput(
        label_name=EVAL_LABEL_NAME,
        label_description=EVAL_LABEL_DESCRIPTION,
        cluster_notes=(
            ClusterNotes(
                heading="All papers",
                notes_md=notes_call.output.notes_md,
                themes=tuple(notes_call.output.themes),
            ),
        ),
        current_content_md=update_call.output.content_md,
        citation_keys=tuple(keys),
    )
    rebuild_template = templates[LlmTask.REVIEW_REBUILD]
    rebuild_messages = render_review_rebuild(rebuild_template, rebuild_inp)
    rebuild_call: LlmResult[ReviewRebuildOutput] = await llm.complete_structured(
        task=LlmTask.REVIEW_REBUILD,
        messages=rebuild_messages,
        output_model=ReviewRebuildOutput,
        prompt_version=prompt_version(LlmTask.REVIEW_REBUILD, rebuild_template),
    )
    usages.append(rebuild_call.usage)
    lines += [
        "### review_rebuild (composed from the cluster notes)",
        "",
        f"change_summary: {rebuild_call.output.change_summary}",
        "",
        "content_md:",
        "",
        rebuild_call.output.content_md,
        "",
    ]
    return lines, usages


async def run_eval(
    llm: LlmClient,
    papers: Sequence[EvalPaper],
    *,
    templates: Mapping[LlmTask, PromptTemplate],
    taxonomy: EvalTaxonomy,
    label: str,
    out_dir: Path,
    max_edges: int = 10,
    max_full_text_chars: int = 400_000,
    max_notes_per_section: int = 8,
    labels_reviews: bool = False,
) -> Path:
    """Run the eval over ``papers`` with ``llm`` and write the Markdown report to
    ``out_dir/<date>-<label>.md``. Returns the report path. Pure orchestration: safe to call with
    ``FakeLlmClient`` in tests (no network, no real provider).

    With ``labels_reviews=True`` the report also gets the labels-and-reviews section
    (:func:`run_labels_reviews`) over the first papers; the CLI enables it unless
    ``--skip-labels-reviews`` is passed."""
    today = datetime.now(UTC).date().isoformat()
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    report_path = out_dir / f"{today}-{label}.md"

    all_usages: list[LlmUsage] = []
    lines = [
        f"# LLM eval — {today} — `{label}`",
        "",
        f"papers: {len(papers)} · prompts: "
        + ", ".join(f"{t.task.value} v{t.version}" for t in templates.values()),
        "",
    ]
    results: list[EvalPaperResult] = []
    for paper in papers:
        header = paper.title + (f" ({paper.paper_id})" if paper.paper_id else "")
        lines += [f"## {header}", ""]
        paper_lines, usages, result = await _eval_paper(
            llm,
            paper,
            templates=templates,
            taxonomy=taxonomy,
            max_edges=max_edges,
            max_full_text_chars=max_full_text_chars,
            max_notes_per_section=max_notes_per_section,
        )
        lines += paper_lines
        all_usages.extend(usages)
        results.append(result)

    if labels_reviews and results:
        section_lines, section_usages = await run_labels_reviews(llm, results, templates=templates)
        lines += section_lines
        all_usages.extend(section_usages)

    input_tokens = sum(u.input_tokens for u in all_usages)
    output_tokens = sum(u.output_tokens for u in all_usages)
    cost = sum(u.cost_usd or 0.0 for u in all_usages)
    lines += [
        "## Totals",
        "",
        f"- calls: {len(all_usages)}",
        f"- input tokens: {input_tokens:,} · output tokens: {output_tokens:,}",
        f"- cost: ${cost:.4f}",
        "",
    ]
    await asyncio.to_thread(report_path.write_text, "\n".join(lines), encoding="utf-8")
    return report_path


# --- CLI -------------------------------------------------------------------------------------


def build_real_client(settings: Settings | None = None) -> LiteLlmClient:
    """The fully wired real client (``paperz.llm.client.create_llm_client``): Postgres cache /
    usage / prompt repos, settings reader, log redaction. Dispose with ``await client.aclose()``."""
    return create_llm_client(settings)


async def _collect_db_inputs(
    db_url: str | None, paper_ids: list[UUID], library_n: int
) -> tuple[list[EvalPaper], dict[LlmTask, PromptTemplate], EvalTaxonomy]:
    """Load papers, active prompt templates (via ``PgPromptRepo``) and the active taxonomy
    rows from the database; the shipped defaults fill any gap."""
    settings = Settings(database_url=db_url) if db_url else get_settings()
    engine = create_engine(settings)
    sessionmaker: async_sessionmaker[AsyncSession] = create_sessionmaker(engine)
    try:
        templates = await load_templates(PgPromptRepo(sessionmaker))
        async with sessionmaker() as session:
            taxonomy = await load_taxonomy(session)
            papers = await load_db_papers(session, paper_ids, library_n)
    finally:
        await engine.dispose()
    return papers, templates, taxonomy


async def _amain(args: argparse.Namespace) -> Path:
    papers: list[EvalPaper] = [parse_fixture_markdown(p) for p in args.fixture]
    templates: Mapping[LlmTask, PromptTemplate] = dict(ALL_DEFAULT_TEMPLATES_BY_TASK)
    taxonomy = DEFAULT_TAXONOMY
    paper_ids = [UUID(s) for s in args.paper]
    if paper_ids or args.library:
        db_papers, templates, taxonomy = await _collect_db_inputs(
            args.db_url, paper_ids, args.library
        )
        papers += db_papers
    if not papers:
        raise SystemExit("no papers: pass --paper/--library and/or --fixture")

    client = build_real_client(Settings(database_url=args.db_url) if args.db_url else None)
    try:
        return await run_eval(
            client,
            papers,
            templates=templates,
            taxonomy=taxonomy,
            label=args.label,
            out_dir=args.out,
            max_edges=args.max_edges,
            max_full_text_chars=args.max_full_text_chars,
            labels_reviews=not args.skip_labels_reviews,
        )
    finally:
        await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--paper",
        action="append",
        default=[],
        metavar="UUID",
        help="paper id from the database (repeatable)",
    )
    parser.add_argument(
        "--library",
        type=int,
        default=0,
        metavar="N",
        help="also eval a sample of N ready papers from the database",
    )
    parser.add_argument(
        "--fixture",
        action="append",
        type=Path,
        default=[],
        help="local Markdown file to eval instead (repeatable)",
    )
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    parser.add_argument("--label", default="run", help="report label (default: run)")
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="report directory (default: the private eval dir at the repo root, DEFAULT_OUT_DIR)",
    )
    parser.add_argument(
        "--max-edges",
        type=int,
        default=10,
        help="sampled citation edges per paper (default: 10)",
    )
    parser.add_argument(
        "--max-full-text-chars",
        type=int,
        default=400_000,
        help="full text above this many chars triggers map-reduce (default: 400k)",
    )
    parser.add_argument(
        "--skip-labels-reviews",
        action="store_true",
        help="skip the sprint-3 labels-and-reviews section (label_paper/label_dedup/review_*)",
    )
    args = parser.parse_args(argv)
    report = asyncio.run(_amain(args))
    print(f"wrote {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
