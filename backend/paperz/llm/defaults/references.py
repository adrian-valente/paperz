"""Default prompt template for the R6 ``check_references`` task (design §6.4 step 3, §6.5, §12;
planning/2026-12-04-sprint-4.md "Follow-up round R4-R7", row References).

The task ships at version 3 (seeded active by migration ``0018_R6_reference_checks`` and by
:func:`paperz.llm.defaults.seed.ensure_defaults`; R6b: v2 compared the written reference with
the candidate field by field and read the new payload fields; R6c: v3 requires a
``different_work`` to state its positive-evidence ``basis`` and warns that the written entries
are only the nearest ones). It is called **only for the
ambiguous
items** of one paper - the deterministic layer (``paperz.references``) already decided the
clear cases - in one batched call per paper (chunked when very many).

**The variables are the contract with the sub-step** (``pipeline/steps/analyze/
check_references.py``): the template text stays editable in the admin UI, so the sub-step
must not guess variable names - it builds a typed :class:`CheckReferencesInput`, calls
``input.variables()`` and renders through :func:`render_check_references` (or
:func:`load_and_render_check_references`, which fetches the active row through a
``PromptRepo`` first). Rendering uses StrictUndefined: a variable the template uses but the
input does not provide is a loud error, never an empty string.

Template variables (all mappings are plain dicts built by ``variables()``):

- ``paper``: ``{title, year}`` of the citing paper.
- ``items``: the list of ambiguous items, each ``{item_id, reference, candidate}`` where
  ``reference`` is the reference **as written** in the citing paper and ``candidate`` the
  candidate link (or ``null`` for a pure artifact check). Each side is
  ``{title, authors, year, venue, url, ids, source}`` - ``authors`` a list of names,
  ``ids`` a mapping like ``{"doi": "10.48550/arxiv.1611.01989"}`` (empty when none),
  ``source`` the origin of the side (``"grobid"`` / ``"s2"`` / ``"crossref"`` / ...).
  R6b (version 2): ``reference`` additionally carries ``written_candidates`` (other written
  entries of the same paper the link may stand for, same shape), ``contexts`` (in-text
  citation sentences) and ``no_written_evidence`` (a link check with no plausible written
  entry behind it). R6c (version 3): ``reference`` also carries ``strong_written_match`` (its
  title is equivalent or near-equivalent to the candidate's - the only written entry that can
  contradict the candidate).

Prompt-writing conventions are the ones of :mod:`paperz.llm.defaults.templates`: the model is
briefed as a careful research librarian working only from the provided text; the reason must
quote or closely paraphrase evidence. Blog posts, documentation, press articles, software
repositories and datasets cited with a link are legitimate references - the check is about
*identity* (is the candidate the work the paper cited?), not about prestige.
"""

from dataclasses import dataclass, field
from typing import Any

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmMessage, PromptRepo, PromptTemplate
from paperz.llm.prompts import load_and_render, render_prompt

__all__ = [
    "CHECK_REFERENCES_TEMPLATE",
    "REFERENCE_TEMPLATES",
    "CheckReferencesInput",
    "CheckReferencesItem",
    "ReferenceView",
    "load_and_render_check_references",
    "render_check_references",
]


CHECK_REFERENCES_SYSTEM = """\
You are a research librarian checking the reference list of one paper. For each item you are
given the reference AS WRITTEN in the paper and (when there is one) a CANDIDATE - a link that
Semantic Scholar or a title search attached to it. Decide whether the candidate is the same
work the paper cited. Answer only with the JSON object requested by the schema.

Compare the reference as written with the candidate on ALL of the given fields:
- title wording (not just the topic: "A bitter lesson." and "The bitter lesson" are the same
  title; "The technology trap" by different authors in different years is not);
- authors (surnames must be consistent with the same work);
- year (a preprint and its published version differ by a year or two and are still the same
  work; a 1999 medical editorial linked from a 2026 paper on AI agents is not);
- venue, URL and identifiers (DOI / arXiv / S2 id): a shared identifier means the same record,
  but a record can carry another work's identifier - when the titles/authors then clearly name
  different works, the link is wrong.

Same work includes same-work-different-EDITION: a book's 1st vs 2nd edition, a preprint vs its
published version, a truncated or prefixed title, an arXiv id read as a year - all same_work.

Use the citing paper's title and year (given below) for plausibility only: a proceedings volume
or an encyclopedia entry standing in for a paper, a title that is really a venue or an
organization name, or a record from an unrelated field and era than the citing paper.

IMPORTANT - the written entries shown for an item are only the NEAREST entries of the paper's
reference list; the parser often misses or mangles entries, so they may be UNRELATED to the
link, and the link's own entry may be absent altogether. The ABSENCE of a matching written entry
is NOT evidence against the candidate - Semantic Scholar read the same reference list. A
specific, plausible work (a paper, book, report or software with a real title, authors and year -
e.g. an LSTM paper, a DALL-E paper, a "Multigrid Tutorial" book cited by a vision paper) stays
linked: verdict same_work.

A different_work verdict requires POSITIVE evidence that the link is wrong, stated as basis:
- basis = contradicting_written_entry: a written entry of this reference list whose title is
  equivalent or near-equivalent to the candidate's (the item marks it STRONG WRITTEN MATCH) but
  whose year/authors/venue/identifiers show another work ("The bitter lesson", Sutton 2019, vs
  "A bitter lesson.", Whitman 1999, a medical editorial).
- basis = implausible_candidate: the candidate on its own is not plausible as a reference of
  this paper - a venue, a volume, an appendix/section, a person or organization record, a
  placeholder ("[Et al].", "Paper", "Not applicable", "Volume 30", "Appendix 5.2"), or a work
  from a clearly unrelated field AND era with nothing written that matches.
- basis = none for same_work / not_a_reference, or whenever you have no such evidence. A
  different_work without an allowed basis does NOT remove the link - the verdict is only
  recorded and the link stays.

In-text citation contexts ("cited in text as") show how the paper uses the reference - use them.

Rules:
- verdict = same_work when the candidate is the work the reference cites (same title, or the
  same authors and clearly the same work - a preprint and its published version, a book edition,
  a truncated or prefixed title, an arXiv id read as a year, all count as the same work) - also
  when no written entry matches but the candidate is a specific, plausible work for this paper.
- verdict = different_work when the candidate is a different work AND you can state one of the
  two bases above (a short or generic title like "Google", "Cursor" or "Anomaly" that Semantic
  Scholar resolved to an unrelated paper or encyclopedia entry; a proceedings volume standing in
  for a paper; an organization/venue/volume record; a placeholder; a same-topic but different
  publication). The reference then stays unlinked, as written.
- verdict = not_a_reference when the written reference is not a reference at all: a table row,
  a caption, appendix prompt text, an author-contribution list, or a sentence fragment.
- Blog posts, documentation, press articles, software repositories and datasets cited with a
  link ARE legitimate references (kind software / web / report / dataset as fits) - judge
  identity, not prestige. A product page or a GitHub repository cited with its URL is a real
  reference to that software or web page.
- kind says what the reference is: paper, book, report, software, web, dataset or other.
- Judge ONLY from the fields given below - not from outside knowledge about venues or tools.
- confidence: 0-1, how certain the identity decision is from the given fields alone.
- reason: ONE sentence naming the decisive evidence (title wording, author names, year, venue,
  identifiers, the in-text context, or what the text actually is) and the basis.

Citing paper:
### {{ paper.title }}
{% if paper.year %}Year: {{ paper.year }}
{% endif %}
"""

CHECK_REFERENCES_USER = """\
Check each item below. Echo its item_id unchanged.
{% for item in items %}

Item {{ item.item_id }}:
Reference as written:
{% if item.reference.title %}  title: {{ item.reference.title }}
{% endif %}
{% if item.reference.authors %}  authors: {{ item.reference.authors | join(", ") }}
{% endif %}
{% if item.reference.year is not none %}  year: {{ item.reference.year }}
{% endif %}
{% if item.reference.venue %}  venue: {{ item.reference.venue }}
{% endif %}
{% if item.reference.url %}  url: {{ item.reference.url }}
{% endif %}
{% if item.reference.ids %}  identifiers:
    {{ item.reference.ids | dictsort | map("join", ": ") | join(", ") }}
{% endif %}
  source: {{ item.reference.source or "grobid" }}
{% if item.reference.strong_written_match %}  STRONG WRITTEN MATCH: this written entry's title
  is (near-)equivalent to the candidate's title - compare the other fields (year, authors,
  venue, identifiers) for a contradiction (basis contradicting_written_entry).
{% endif %}
{% if item.reference.no_written_evidence %}  NO WRITTEN EVIDENCE: no entry of this paper's
  reference list plausibly sits behind this link - judge the candidate on its own against the
  citing paper above (absence of a written entry is NOT evidence against the link).
{% endif %}
{% if item.reference.contexts %}  cited in text as:
{% for context in item.reference.contexts %}    - {{ context }}
{% endfor %}{% endif %}
{% if item.reference.written_candidates %}  other written entries that could be this
  reference (only the NEAREST entries of the reference list - they may be unrelated to this
  link):
{% for alt in item.reference.written_candidates %}    - {% if alt.title %}title: {{
        alt.title }}; {% endif %}{% if alt.authors %}authors: {{
        alt.authors | join(", ") }}; {% endif %}{% if alt.year is not none %}year: {{
        alt.year }}; {% endif %}{% if alt.venue %}venue: {{
        alt.venue }}; {% endif %}{% if alt.url %}url: {{
        alt.url }}; {% endif %}source: {{ alt.source or "grobid" }}
{% endfor %}{% endif %}
{% if item.candidate %}
Candidate ({{ item.candidate.source or "link" }}):
{% if item.candidate.title %}  title: {{ item.candidate.title }}
{% endif %}
{% if item.candidate.authors %}  authors: {{ item.candidate.authors | join(", ") }}
{% endif %}
{% if item.candidate.year is not none %}  year: {{ item.candidate.year }}
{% endif %}
{% if item.candidate.venue %}  venue: {{ item.candidate.venue }}
{% endif %}
{% if item.candidate.url %}  url: {{ item.candidate.url }}
{% endif %}
{% if item.candidate.ids %}  identifiers:
    {{ item.candidate.ids | dictsort | map("join", ": ") | join(", ") }}
{% endif %}
{% else %}
(no candidate: decide whether the written reference is a reference at all)
{% endif %}
{% endfor %}
"""

#: The ``check_references`` template, shipped at **version 3** (R6c: v3 requires a
#: ``different_work`` to state its positive-evidence ``basis`` and warns that the written
#: entries are only the nearest entries of the reference list, which may be unrelated;
#: R6b: v2 compared the reference as written with the candidate field by field and read the
#: written candidates, in-text contexts and the no-written-evidence marker; seeded active by
#: migration ``0018``, which was never deployed at v1/v2 so no upgrade row is needed).
CHECK_REFERENCES_TEMPLATE = PromptTemplate(
    task=LlmTask.CHECK_REFERENCES,
    version=3,
    system=CHECK_REFERENCES_SYSTEM,
    user=CHECK_REFERENCES_USER,
)

REFERENCE_TEMPLATES: tuple[PromptTemplate, ...] = (CHECK_REFERENCES_TEMPLATE,)
"""The R6 ``check_references`` task template at version 3 - the row migration ``0018`` seeds."""


# --- typed render inputs (the contract with the sub-step) -------------------------------


@dataclass(frozen=True)
class ReferenceView:
    """One side of a check item: the reference as written, or the candidate.

    R6b additions (all optional, rendered by the version-2 template): ``written_candidates``
    are the other written entries of the citing paper that the link may stand for,
    ``contexts`` the in-text citation sentences, and ``no_written_evidence`` marks a link check
    with no plausible written entry at all. R6c (version 3): ``strong_written_match`` marks a
    written entry whose title is equivalent or near-equivalent to the candidate's - the only
    written entry that can contradict the candidate (``basis=contradicting_written_entry``)."""

    title: str | None = None
    authors: tuple[str, ...] = ()
    year: int | None = None
    venue: str | None = None
    url: str | None = None
    ids: dict[str, str] = field(default_factory=dict)
    source: str | None = None
    written_candidates: tuple["ReferenceView", ...] = ()
    contexts: tuple[str, ...] = ()
    no_written_evidence: bool = False
    strong_written_match: bool = False

    def variables(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "authors": list(self.authors),
            "year": self.year,
            "venue": self.venue,
            "url": self.url,
            "ids": dict(self.ids),
            "source": self.source,
            "written_candidates": [candidate.variables() for candidate in self.written_candidates],
            "contexts": list(self.contexts),
            "no_written_evidence": self.no_written_evidence,
            "strong_written_match": self.strong_written_match,
        }


@dataclass(frozen=True)
class CheckReferencesItem:
    """One ambiguous item: the reference as written and (optionally) the candidate."""

    item_id: str
    reference: ReferenceView
    candidate: ReferenceView | None = None

    def variables(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "reference": self.reference.variables(),
            "candidate": self.candidate.variables() if self.candidate is not None else None,
        }


@dataclass(frozen=True)
class CheckReferencesInput:
    """Typed input of one ``check_references`` call (one paper's pending items)."""

    paper_title: str
    paper_year: int | None
    items: tuple[CheckReferencesItem, ...]

    def __post_init__(self) -> None:
        if not self.items:
            raise ValueError("check_references input needs at least one item")
        if not self.paper_title.strip():
            raise ValueError("paper title must not be empty")

    def variables(self) -> dict[str, Any]:
        """The Jinja2 variables for the ``check_references`` template (see the module docstring)."""
        return {
            "paper": {"title": self.paper_title, "year": self.paper_year},
            "items": [item.variables() for item in self.items],
        }


# --- render helpers -------------------------------------------------------------------------


def render_check_references(
    template: PromptTemplate, inp: CheckReferencesInput
) -> list[LlmMessage]:
    """Render a ``check_references`` template with a typed input (StrictUndefined)."""
    return render_prompt(template, **inp.variables())


async def load_and_render_check_references(
    prompts: PromptRepo,
    inp: CheckReferencesInput,
    *,
    taxonomy_versions: dict[str, int] | None = None,
) -> tuple[list[LlmMessage], str]:
    """Load the active ``check_references`` row through ``prompts`` and render it with ``inp``;
    returns the messages and the ``prompt_version`` to pass to ``complete_structured``."""
    return await load_and_render(
        prompts, LlmTask.CHECK_REFERENCES, taxonomy_versions=taxonomy_versions, **inp.variables()
    )
