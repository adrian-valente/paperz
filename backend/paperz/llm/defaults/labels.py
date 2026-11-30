"""Default prompt templates for the labelling tasks (design §6.5c, §12; planning sprint 3 T31).

Two tasks ship at version 1 (seeded by migration ``0013_T31_label_review_prompts``):

- ``label_paper`` — assign a paper labels from one pool and propose new labels. Inputs (the
  typed :class:`LabelPaperInput`): the pool (name/description/guidance), ``max_labels``, the paper
  (title, year, effective type, tldr, contributions, abstract — title + abstract only, flagged
  ``abstract_basis``, for a paper without a PDF), and the pool's candidate labels
  (name/description/aliases). Output :class:`~paperz.schemas.llm_outputs_labels.LabelPaperOutput`:
  ``existing_labels[{name, confidence, rationale}]`` (names must be candidate names or aliases)
  and ``new_labels[{name, description, rationale}]``.
- ``label_dedup`` — decide whether a proposed new label is the same as an existing one (the
  0.80-0.92 cosine-similarity tie-break). Inputs (the typed :class:`LabelDedupInput`): two labels
  with name, description and up to three example paper titles each. Output
  :class:`~paperz.schemas.llm_outputs_labels.LabelDedupOutput`: ``{same, rationale}``.

**The variables are the contract with T32** (written in parallel): the template text stays
editable in the admin UI, so T32 must not guess variable names — it builds a typed input
(:class:`LabelPaperInput` / :class:`LabelDedupInput`), calls ``input.variables()`` and renders
through :func:`render_label_paper` / :func:`render_label_dedup` (or the ``load_and_render_*``
helpers that fetch the active row through a ``PromptRepo`` first). Rendering uses StrictUndefined:
a variable the template uses but the input does not provide is a loud error, never an empty
string.

Template variables (all mappings are plain dicts built by ``variables()``):

- ``label_paper``: ``pool_name``, ``pool_description``, ``pool_guidance`` (str, may be empty),
  ``max_labels`` (int), ``abstract_basis`` (bool), ``paper`` (``{title, abstract, year, type,
  tldr, contributions}`` — ``year``/``type`` may be null, ``tldr``/``contributions`` empty on the
  abstract basis), ``candidates`` (list of ``{name, description, aliases}``).
- ``label_dedup``: ``label_a``, ``label_b`` (each ``{name, description, example_titles}`` — at
  most three example titles).

Prompt-writing conventions are the ones of :mod:`paperz.llm.defaults.templates`: the model is
briefed as a careful annotator working only from the provided text; rationales must quote or
closely paraphrase evidence; "nothing applies" is an explicit empty list, never an invented value.
"""

from dataclasses import dataclass
from typing import Any

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmMessage, PromptRepo, PromptTemplate
from paperz.llm.prompts import load_and_render, render_prompt

__all__ = [
    "LABEL_DEDUP_TEMPLATE",
    "LABEL_PAPER_TEMPLATE",
    "LABEL_TEMPLATES",
    "DedupLabelView",
    "LabelCandidate",
    "LabelDedupInput",
    "LabelPaperInput",
    "LabelPoolView",
    "LabelledPaperView",
    "load_and_render_label_dedup",
    "load_and_render_label_paper",
    "render_label_dedup",
    "render_label_paper",
]

#: Maximum number of example paper titles sent per label in ``label_dedup`` (design §6.5c).
DEDUP_MAX_EXAMPLE_TITLES = 3

# --- label_paper -----------------------------------------------------------------------------

LABEL_PAPER_SYSTEM = """\
You are a research librarian organizing a personal research library into label pools. For each
paper you decide which labels of the pool below apply to it, and you may propose new labels.
Answer only with the JSON object requested by the schema.

Rules:
- Assign a label only when the paper is substantially about it (a main topic, method, system or
  resource of the paper), not when the paper merely mentions it.
- Prefer existing labels: if a candidate label (or one of its aliases) fits the paper, assign it
  rather than proposing a new label with a similar meaning.
- Propose a new label ONLY when no candidate fits. New-label names must be short, reusable, in
  Title Case, and must not mention a specific paper, author, dataset, or venue.
- Assign at most {{ max_labels }} labels in total (existing_labels + new_labels together).
- existing_labels names must be exactly one of the candidate names or aliases listed below.
- new_labels names must NOT duplicate any candidate name or alias.
- Zero labels is a valid answer when nothing in this pool applies to the paper.
- confidence: 0-1, how well the paper matches the label given only the evidence below.
- rationale: ONE sentence quoting or closely paraphrasing the decisive evidence (tldr,
  contributions, or abstract).

Pool:
### {{ pool_name }}
{{ pool_description }}
{% if pool_guidance %}
Pool guidance:
{{ pool_guidance }}
{% endif %}
Existing labels of this pool (the candidates):
{% for c in candidates %}
### {{ c.name }}
{{ c.description }}
{% if c.aliases %}Aliases: {{ c.aliases | join(", ") }}
{% endif %}
{% else %}
(no labels in this pool yet — every applicable label must be proposed as new)
{% endfor %}
"""

LABEL_PAPER_USER = """\
{% if abstract_basis %}
Label this paper from its TITLE and ABSTRACT only (no full text is available yet; the labelling
will be redone from the full text once the paper's PDF is parsed).
{% else %}
Label this paper from its summary (tldr, contributions) and its abstract.
{% endif %}

Title: {{ paper.title }}
{% if paper.year %}Year: {{ paper.year }}
{% endif %}
{% if paper.type %}Paper type: {{ paper.type }}
{% endif %}
{% if not abstract_basis %}
tldr: {{ paper.tldr }}
Contributions:
{% for c in paper.contributions %}  - {{ c }}
{% else %}  - (none recorded)
{% endfor %}
{% endif %}
Abstract:
{{ paper.abstract }}
"""

# --- label_dedup -----------------------------------------------------------------------------

LABEL_DEDUP_SYSTEM = """\
You are a research librarian maintaining a label pool of a personal research library. You decide
whether two labels denote the SAME concept. Answer only with the JSON object requested by the
schema.

Rules:
- same = true when a paper that fits one label would also fit the other: synonyms, abbreviations,
  or different phrasings of the same topic.
- same = false when the labels cover different topics, or a granularity the pool keeps apart
  (a broad label and a narrow sub-topic are different labels unless one description explicitly
  includes the other).
- Judge ONLY from the name, description, and example paper titles given below — not from outside
  knowledge about the field.
- rationale: one or two sentences naming the decisive evidence (description wording, example
  titles).
"""

LABEL_DEDUP_USER = """\
Label A:
### {{ label_a.name }}
{{ label_a.description }}
{% if label_a.example_titles %}
Example papers carrying label A:
{% for t in label_a.example_titles %}  - {{ t }}
{% endfor %}
{% endif %}
Label B:
### {{ label_b.name }}
{{ label_b.description }}
{% if label_b.example_titles %}
Example papers carrying label B:
{% for t in label_b.example_titles %}  - {{ t }}
{% endfor %}
{% endif %}
Do label A and label B denote the same concept?
"""

# --- the shipped rows ------------------------------------------------------------------------

LABEL_PAPER_TEMPLATE = PromptTemplate(
    task=LlmTask.LABEL_PAPER,
    version=1,
    system=LABEL_PAPER_SYSTEM,
    user=LABEL_PAPER_USER,
)
"""The version-1 ``label_paper`` template (seeded active by migration ``0013``)."""

LABEL_DEDUP_TEMPLATE = PromptTemplate(
    task=LlmTask.LABEL_DEDUP,
    version=1,
    system=LABEL_DEDUP_SYSTEM,
    user=LABEL_DEDUP_USER,
)
"""The version-1 ``label_dedup`` template (seeded active by migration ``0013``)."""

LABEL_TEMPLATES: tuple[PromptTemplate, ...] = (LABEL_PAPER_TEMPLATE, LABEL_DEDUP_TEMPLATE)
"""The labelling-task templates at version 1 — the rows migration ``0013`` seeds."""


# --- typed render inputs (the contract with T32) ----------------------------------------------


@dataclass(frozen=True)
class LabelPoolView:
    """The pool being labelled: name, description and the user's guidance (may be empty)."""

    name: str
    description: str
    guidance: str = ""


@dataclass(frozen=True)
class LabelCandidate:
    """One candidate label of the pool sent to the LLM: name, description, aliases."""

    name: str
    description: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class LabelledPaperView:
    """The paper being labelled. On the abstract basis (no PDF) only ``title`` and ``abstract``
    carry signal; ``tldr``/``contributions`` are empty and ``abstract_basis`` is set."""

    title: str
    abstract: str
    year: int | None = None
    type: str | None = None
    """Effective primary paper type key (e.g. ``method``); None when not classified."""
    tldr: str = ""
    contributions: tuple[str, ...] = ()


@dataclass(frozen=True)
class LabelPaperInput:
    """Typed input of one ``label_paper`` call. ``variables()`` is the variables dict for the
    template (the contract); the render helpers below take this input directly."""

    pool: LabelPoolView
    paper: LabelledPaperView
    candidates: tuple[LabelCandidate, ...]
    max_labels: int
    abstract_basis: bool = False
    """True when the paper has no full text (title + abstract only)."""

    def __post_init__(self) -> None:
        if self.max_labels < 1:
            raise ValueError("max_labels must be at least 1")
        if not self.pool.name.strip():
            raise ValueError("pool name must not be empty")
        for candidate in self.candidates:
            if not candidate.name.strip():
                raise ValueError("candidate label name must not be empty")

    def variables(self) -> dict[str, Any]:
        """The Jinja2 variables for the ``label_paper`` template (see the module docstring)."""
        return {
            "pool_name": self.pool.name,
            "pool_description": self.pool.description,
            "pool_guidance": self.pool.guidance,
            "max_labels": self.max_labels,
            "abstract_basis": self.abstract_basis,
            "paper": {
                "title": self.paper.title,
                "abstract": self.paper.abstract,
                "year": self.paper.year,
                "type": self.paper.type,
                "tldr": self.paper.tldr,
                "contributions": list(self.paper.contributions),
            },
            "candidates": [
                {"name": c.name, "description": c.description, "aliases": list(c.aliases)}
                for c in self.candidates
            ],
        }


@dataclass(frozen=True)
class DedupLabelView:
    """One side of a ``label_dedup`` comparison: name, description, example paper titles."""

    name: str
    description: str
    example_titles: tuple[str, ...] = ()


@dataclass(frozen=True)
class LabelDedupInput:
    """Typed input of one ``label_dedup`` call (a proposed new label vs an existing one)."""

    label_a: DedupLabelView
    label_b: DedupLabelView

    def __post_init__(self) -> None:
        if not self.label_a.name.strip() or not self.label_b.name.strip():
            raise ValueError("label names must not be empty")

    def variables(self) -> dict[str, Any]:
        """The Jinja2 variables for the ``label_dedup`` template: ``label_a`` / ``label_b``,
        each ``{name, description, example_titles}`` with at most
        :data:`DEDUP_MAX_EXAMPLE_TITLES` example titles."""

        def side(label: DedupLabelView) -> dict[str, Any]:
            return {
                "name": label.name,
                "description": label.description,
                "example_titles": list(label.example_titles[:DEDUP_MAX_EXAMPLE_TITLES]),
            }

        return {"label_a": side(self.label_a), "label_b": side(self.label_b)}


# --- render helpers ---------------------------------------------------------------------------


def render_label_paper(template: PromptTemplate, inp: LabelPaperInput) -> list[LlmMessage]:
    """Render a ``label_paper`` template with a typed input (StrictUndefined)."""
    return render_prompt(template, **inp.variables())


def render_label_dedup(template: PromptTemplate, inp: LabelDedupInput) -> list[LlmMessage]:
    """Render a ``label_dedup`` template with a typed input (StrictUndefined)."""
    return render_prompt(template, **inp.variables())


async def load_and_render_label_paper(
    prompts: PromptRepo,
    inp: LabelPaperInput,
    *,
    taxonomy_versions: dict[str, int] | None = None,
) -> tuple[list[LlmMessage], str]:
    """Load the active ``label_paper`` row through ``prompts`` and render it with ``inp``;
    returns the messages and the ``prompt_version`` to pass to ``complete_structured``."""
    return await load_and_render(
        prompts, LlmTask.LABEL_PAPER, taxonomy_versions=taxonomy_versions, **inp.variables()
    )


async def load_and_render_label_dedup(
    prompts: PromptRepo,
    inp: LabelDedupInput,
    *,
    taxonomy_versions: dict[str, int] | None = None,
) -> tuple[list[LlmMessage], str]:
    """Load the active ``label_dedup`` row through ``prompts`` and render it with ``inp``."""
    return await load_and_render(
        prompts, LlmTask.LABEL_DEDUP, taxonomy_versions=taxonomy_versions, **inp.variables()
    )
