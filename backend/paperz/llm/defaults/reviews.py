"""Default prompt templates for the review-page tasks (design §6.8, §12; planning sprint 3 T31).

Three tasks ship at version 1 (seeded by migration ``0013_T31_label_review_prompts``):

- ``review_update`` — incremental update: the current page Markdown (may contain human edits;
  empty on the first build), the label, the new papers (citation key, title, year, type, tldr +
  contributions, or the abstract for abstract-basis papers) and the typed citation edges among
  the label's papers. Output :class:`~paperz.schemas.llm_outputs_labels.ReviewUpdateOutput`:
  ``{content_md, change_summary}``.
- ``review_notes`` — full rebuild, map step: one cluster of the label's papers →
  :class:`~paperz.schemas.llm_outputs_labels.ReviewNotesOutput` ``{notes_md, themes[]}``.
- ``review_rebuild`` — full rebuild, reduce step: the label + the cluster notes (+ the current
  page, so human-written text survives) → ``{content_md, change_summary}``.

**Citation-key discipline** (design §6.8): the page cites papers as ``[@citation_key]`` and only
keys of papers in the library are allowed — unknown keys are stripped and logged by T34. The
typed inputs therefore carry ``citation_keys`` (every key the prompt may cite, including the
keys already present in the current page) and **validate at construction** that every paper and
edge key is in that set, so a rendered prompt can never contain a key outside the provided ones.
The prompts additionally instruct the model to never invent a key.

**The variables are the contract with T34** (written in parallel): the template text stays
editable in the admin UI, so T34 builds a typed input (:class:`ReviewUpdateInput` /
:class:`ReviewNotesInput` / :class:`ReviewRebuildInput`), calls ``input.variables()`` and renders
through the ``render_review_*`` / ``load_and_render_review_*`` helpers. Rendering uses
StrictUndefined.

Template variables (all mappings are plain dicts built by ``variables()``):

- ``review_update``: ``label_name``, ``label_description``, ``current_content_md`` (str, may be
  empty), ``new_papers`` (list of ``{citation_key, title, year, type, tldr, contributions,
  abstract, abstract_basis}``), ``edges`` (list of ``{citing_key, cited_key, types}``), and
  ``citation_keys`` (list of str — the allowed ``[@key]``s).
- ``review_notes``: ``label_name``, ``label_description``, ``papers`` (same shape as
  ``new_papers``), ``edges``, ``citation_keys``.
- ``review_rebuild``: ``label_name``, ``label_description``, ``cluster_notes`` (list of
  ``{heading, notes_md, themes}``), ``current_content_md``, ``citation_keys``.
"""

from dataclasses import dataclass
from typing import Any

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmMessage, PromptRepo, PromptTemplate
from paperz.llm.prompts import load_and_render, render_prompt

__all__ = [
    "REVIEW_NOTES_TEMPLATE",
    "REVIEW_REBUILD_TEMPLATE",
    "REVIEW_TEMPLATES",
    "REVIEW_UPDATE_TEMPLATE",
    "ClusterNotes",
    "ReviewEdgeView",
    "ReviewNotesInput",
    "ReviewPaperView",
    "ReviewRebuildInput",
    "ReviewUpdateInput",
    "load_and_render_review_notes",
    "load_and_render_review_rebuild",
    "load_and_render_review_update",
    "render_review_notes",
    "render_review_rebuild",
    "render_review_update",
]

#: The default page structure of design §6.8, restated in the review prompts.
REVIEW_DEFAULT_STRUCTURE = (
    "Overview → Main threads → Methods landscape → Datasets & resources → "
    "Key results & points of disagreement → Open questions → Timeline"
)

# --- review_update ---------------------------------------------------------------------------

REVIEW_UPDATE_SYSTEM = """\
You are a research librarian maintaining the LIVE literature review page of one label in a
personal research library. You update the page with the papers labelled since the last build.
Answer only with the JSON object requested by the schema.

Rules:
- content_md is the FULL updated page in Markdown: integrate the new papers into the EXISTING
  structure — do not restart from scratch.
- PRESERVE existing content — above all human-written text — unless it is contradicted by the new
  papers. Never delete a section, a sentence, or a citation just because no new paper touches it.
- When the current page is empty, write the page from scratch following the default structure.
- Cite papers ONLY with the citation keys listed below, using the page's citation syntax (an
  @ followed by the key in square brackets, as in the paper headings below). NEVER invent a
  citation key: every citation you write must use one of the allowed keys — the system strips
  and logs any other key. Keys already cited in the current page are allowed too.
- Use ONLY the paper information provided below (tldr, contributions, abstract). Never invent
  results, numbers, dataset names, or claims; attribute every claim to a cited paper.
- Points of disagreement must be grounded in the supports/contradicts edges given below.
- Default structure (use it for sections you add): Overview → Main threads → Methods landscape →
  Datasets & resources → Key results & points of disagreement → Open questions → Timeline.
- change_summary: 2-4 sentences saying what you added or changed (kept in the revision history).

Label:
### {{ label_name }}
{{ label_description }}

Allowed citation keys — the ONLY keys you may cite:
{% for k in citation_keys %}  - [@{{ k }}]
{% else %}  - (none)
{% endfor %}
"""

REVIEW_UPDATE_USER = """\
Current page (may contain human edits; empty on the first build):
{{ current_content_md }}

New papers labelled since the last build:
{% for p in new_papers %}
### [@{{ p.citation_key }}] {{ p.title }}{% if p.year %} ({{ p.year }}){% endif %}
{%- if p.type %} — {{ p.type }}{% endif %}
{% if p.abstract_basis %}Labelled from the abstract only (no full text available yet).
{% endif %}
{% if p.tldr %}tldr: {{ p.tldr }}
{% endif %}
{% if p.contributions %}Contributions:
{% for c in p.contributions %}  - {{ c }}
{% endfor %}
{% endif %}
{% if p.abstract %}Abstract: {{ p.abstract }}
{% endif %}
{% else %}
(none)
{% endfor %}
Typed citation edges among this label's papers (citing -> cited):
{% for e in edges %}  - [@{{ e.citing_key }}] -> [@{{ e.cited_key }}]: {{ e.types | join(", ") }}
{% else %}  - (none)
{% endfor %}
"""

# --- review_notes ----------------------------------------------------------------------------

REVIEW_NOTES_SYSTEM = """\
You are a research librarian writing working notes on ONE cluster of papers that share a label,
for a later pass that composes the label's review page. Answer only with the JSON object
requested by the schema.

Rules:
- Use ONLY the paper information below (tldr, contributions, abstract). Never invent results,
  numbers, dataset names, or claims.
- notes_md: structured Markdown notes on the cluster — its main themes, the methods used, the
  datasets and resources, the key results, and any points of disagreement (grounded in the
  supports/contradicts edges below). Quote short evidence where it helps.
- Cite only with the allowed keys listed below, in the page's citation syntax. NEVER invent a
  citation key.
- themes: the main themes of the cluster, one short phrase each.
"""

REVIEW_NOTES_USER = """\
Label: {{ label_name }} — {{ label_description }}

Allowed citation keys — the ONLY keys you may cite:
{% for k in citation_keys %}  - [@{{ k }}]
{% else %}  - (none)
{% endfor %}
Papers in this cluster:
{% for p in papers %}
### [@{{ p.citation_key }}] {{ p.title }}{% if p.year %} ({{ p.year }}){% endif %}
{%- if p.type %} — {{ p.type }}{% endif %}
{% if p.abstract_basis %}Labelled from the abstract only (no full text available yet).
{% endif %}
{% if p.tldr %}tldr: {{ p.tldr }}
{% endif %}
{% if p.contributions %}Contributions:
{% for c in p.contributions %}  - {{ c }}
{% endfor %}
{% endif %}
{% if p.abstract %}Abstract: {{ p.abstract }}
{% endif %}
{% else %}
(none)
{% endfor %}
Typed citation edges within the cluster (citing -> cited):
{% for e in edges %}  - [@{{ e.citing_key }}] -> [@{{ e.cited_key }}]: {{ e.types | join(", ") }}
{% else %}  - (none)
{% endfor %}
"""

# --- review_rebuild --------------------------------------------------------------------------

REVIEW_REBUILD_SYSTEM = """\
You are a research librarian composing the FULL literature review page of one label from the
per-cluster notes of a full rebuild. Answer only with the JSON object requested by the schema.

Rules:
- content_md is the complete page in Markdown, following the default structure: Overview → Main
  threads → Methods landscape → Datasets & resources → Key results & points of disagreement →
  Open questions → Timeline. Add or drop a section only when the material genuinely calls for it.
- Compose from the cluster notes below; do not invent results, numbers, or claims.
- Cite only with the allowed keys listed below, in the page's citation syntax. NEVER invent a
  citation key: every citation you write must use one of the allowed keys — the system strips
  and logs any other key.
- Continuity: the current page may contain HUMAN-WRITTEN text — keep it (verbatim where
  possible) unless it is contradicted by the notes, and integrate it into the new structure.
- Points of disagreement must be grounded in the supports/contradicts edges noted in the
  clusters.
- change_summary: 2-4 sentences on what the rebuild changed (kept in the revision history).
"""

REVIEW_REBUILD_USER = """\
Label: {{ label_name }} — {{ label_description }}

Allowed citation keys — the ONLY keys you may cite:
{% for k in citation_keys %}  - [@{{ k }}]
{% else %}  - (none)
{% endfor %}
Cluster notes:
{% for c in cluster_notes %}
## {{ c.heading }}
Themes: {{ c.themes | join("; ") }}

{{ c.notes_md }}

{% else %}
(no cluster notes)
{% endfor %}
Current page (human edits to preserve; may be empty):
{{ current_content_md }}
"""

# --- the shipped rows ------------------------------------------------------------------------

REVIEW_UPDATE_TEMPLATE = PromptTemplate(
    task=LlmTask.REVIEW_UPDATE,
    version=1,
    system=REVIEW_UPDATE_SYSTEM,
    user=REVIEW_UPDATE_USER,
)
"""The version-1 ``review_update`` template (seeded active by migration ``0013``)."""

REVIEW_NOTES_TEMPLATE = PromptTemplate(
    task=LlmTask.REVIEW_NOTES,
    version=1,
    system=REVIEW_NOTES_SYSTEM,
    user=REVIEW_NOTES_USER,
)
"""The version-1 ``review_notes`` template (seeded active by migration ``0013``)."""

REVIEW_REBUILD_TEMPLATE = PromptTemplate(
    task=LlmTask.REVIEW_REBUILD,
    version=1,
    system=REVIEW_REBUILD_SYSTEM,
    user=REVIEW_REBUILD_USER,
)
"""The version-1 ``review_rebuild`` template (seeded active by migration ``0013``)."""

REVIEW_TEMPLATES: tuple[PromptTemplate, ...] = (
    REVIEW_UPDATE_TEMPLATE,
    REVIEW_NOTES_TEMPLATE,
    REVIEW_REBUILD_TEMPLATE,
)
"""The review-task templates at version 1 — the rows migration ``0013`` seeds."""


# --- typed render inputs (the contract with T34) ----------------------------------------------


@dataclass(frozen=True)
class ReviewPaperView:
    """One paper of a label as sent to the review prompts. ``abstract`` is the fallback for
    abstract-basis papers (no tldr/contributions yet); ``abstract_basis`` flags that case."""

    citation_key: str
    title: str
    year: int | None = None
    type: str | None = None
    """Effective primary paper type key (e.g. ``method``); None when not classified."""
    tldr: str = ""
    contributions: tuple[str, ...] = ()
    abstract: str = ""
    abstract_basis: bool = False


@dataclass(frozen=True)
class ReviewEdgeView:
    """One typed citation edge among the label's papers (citing -> cited, with citation-type
    keys such as ``supports`` / ``contradicts``)."""

    citing_key: str
    cited_key: str
    types: tuple[str, ...] = ()


def _paper_vars(paper: ReviewPaperView) -> dict[str, Any]:
    return {
        "citation_key": paper.citation_key,
        "title": paper.title,
        "year": paper.year,
        "type": paper.type,
        "tldr": paper.tldr,
        "contributions": list(paper.contributions),
        "abstract": paper.abstract,
        "abstract_basis": paper.abstract_basis,
    }


def _edge_vars(edge: ReviewEdgeView) -> dict[str, Any]:
    return {
        "citing_key": edge.citing_key,
        "cited_key": edge.cited_key,
        "types": list(edge.types),
    }


def _check_keys(
    citation_keys: tuple[str, ...],
    papers: tuple[ReviewPaperView, ...],
    edges: tuple[ReviewEdgeView, ...],
) -> None:
    """Every paper key and edge endpoint must be one of the allowed ``citation_keys`` — this is
    what guarantees a rendered prompt cites only the provided keys."""
    allowed = set(citation_keys)
    for paper in papers:
        if paper.citation_key not in allowed:
            raise ValueError(
                f"paper citation key {paper.citation_key!r} is not in citation_keys "
                f"{sorted(allowed)!r}"
            )
    for edge in edges:
        for key in (edge.citing_key, edge.cited_key):
            if key not in allowed:
                raise ValueError(f"edge key {key!r} is not in citation_keys {sorted(allowed)!r}")


@dataclass(frozen=True)
class ReviewUpdateInput:
    """Typed input of one ``review_update`` call (incremental build of a label's page).

    ``citation_keys`` is the complete set of keys the prompt may cite: the label's papers' keys,
    which includes the new papers' keys and the keys already cited in ``current_content_md``.
    """

    label_name: str
    label_description: str
    current_content_md: str
    """The current page (may contain human edits); empty on the first build."""
    new_papers: tuple[ReviewPaperView, ...]
    edges: tuple[ReviewEdgeView, ...] = ()
    citation_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_keys(self.citation_keys, self.new_papers, self.edges)

    def variables(self) -> dict[str, Any]:
        """The Jinja2 variables for the ``review_update`` template (see the module docstring)."""
        return {
            "label_name": self.label_name,
            "label_description": self.label_description,
            "current_content_md": self.current_content_md,
            "new_papers": [_paper_vars(p) for p in self.new_papers],
            "edges": [_edge_vars(e) for e in self.edges],
            "citation_keys": list(self.citation_keys),
        }


@dataclass(frozen=True)
class ReviewNotesInput:
    """Typed input of one ``review_notes`` call: one cluster of the label's papers."""

    label_name: str
    label_description: str
    papers: tuple[ReviewPaperView, ...]
    edges: tuple[ReviewEdgeView, ...] = ()
    citation_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_keys(self.citation_keys, self.papers, self.edges)

    def variables(self) -> dict[str, Any]:
        """The Jinja2 variables for the ``review_notes`` template (see the module docstring)."""
        return {
            "label_name": self.label_name,
            "label_description": self.label_description,
            "papers": [_paper_vars(p) for p in self.papers],
            "edges": [_edge_vars(e) for e in self.edges],
            "citation_keys": list(self.citation_keys),
        }


@dataclass(frozen=True)
class ClusterNotes:
    """The notes of one cluster, as produced by ``review_notes`` and composed by
    ``review_rebuild``. ``heading`` is set by the caller (e.g. from the cluster's first theme)."""

    heading: str
    notes_md: str
    themes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReviewRebuildInput:
    """Typed input of one ``review_rebuild`` call: the label, the cluster notes, and the current
    page (so human-written text survives the rebuild)."""

    label_name: str
    label_description: str
    cluster_notes: tuple[ClusterNotes, ...]
    current_content_md: str = ""
    citation_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for cluster in self.cluster_notes:
            if not cluster.heading.strip():
                raise ValueError("cluster heading must not be empty")
        if self.cluster_notes and not self.citation_keys:
            # the notes cite the label's papers, so a rebuild with notes must allow their keys
            raise ValueError("citation_keys must not be empty when cluster notes are given")

    def variables(self) -> dict[str, Any]:
        """The Jinja2 variables for the ``review_rebuild`` template (see the module docstring)."""
        return {
            "label_name": self.label_name,
            "label_description": self.label_description,
            "cluster_notes": [
                {
                    "heading": c.heading,
                    "notes_md": c.notes_md,
                    "themes": list(c.themes),
                }
                for c in self.cluster_notes
            ],
            "current_content_md": self.current_content_md,
            "citation_keys": list(self.citation_keys),
        }


# --- render helpers ---------------------------------------------------------------------------


def render_review_update(template: PromptTemplate, inp: ReviewUpdateInput) -> list[LlmMessage]:
    """Render a ``review_update`` template with a typed input (StrictUndefined)."""
    return render_prompt(template, **inp.variables())


def render_review_notes(template: PromptTemplate, inp: ReviewNotesInput) -> list[LlmMessage]:
    """Render a ``review_notes`` template with a typed input (StrictUndefined)."""
    return render_prompt(template, **inp.variables())


def render_review_rebuild(template: PromptTemplate, inp: ReviewRebuildInput) -> list[LlmMessage]:
    """Render a ``review_rebuild`` template with a typed input (StrictUndefined)."""
    return render_prompt(template, **inp.variables())


async def load_and_render_review_update(
    prompts: PromptRepo,
    inp: ReviewUpdateInput,
    *,
    taxonomy_versions: dict[str, int] | None = None,
) -> tuple[list[LlmMessage], str]:
    """Load the active ``review_update`` row through ``prompts`` and render it with ``inp``;
    returns the messages and the ``prompt_version`` to pass to ``complete_structured``."""
    return await load_and_render(
        prompts, LlmTask.REVIEW_UPDATE, taxonomy_versions=taxonomy_versions, **inp.variables()
    )


async def load_and_render_review_notes(
    prompts: PromptRepo,
    inp: ReviewNotesInput,
    *,
    taxonomy_versions: dict[str, int] | None = None,
) -> tuple[list[LlmMessage], str]:
    """Load the active ``review_notes`` row through ``prompts`` and render it with ``inp``."""
    return await load_and_render(
        prompts, LlmTask.REVIEW_NOTES, taxonomy_versions=taxonomy_versions, **inp.variables()
    )


async def load_and_render_review_rebuild(
    prompts: PromptRepo,
    inp: ReviewRebuildInput,
    *,
    taxonomy_versions: dict[str, int] | None = None,
) -> tuple[list[LlmMessage], str]:
    """Load the active ``review_rebuild`` row through ``prompts`` and render it with ``inp``."""
    return await load_and_render(
        prompts, LlmTask.REVIEW_REBUILD, taxonomy_versions=taxonomy_versions, **inp.variables()
    )
