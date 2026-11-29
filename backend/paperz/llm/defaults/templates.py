"""Default prompt templates (design §6.5, §12; T17).

One active ``prompt_templates`` row per chat task ships at version 1 (seeded by migration
``0008_T17_seed_defaults``; ``embed`` has no template — it returns vectors). Higher versions
(see :data:`DEFAULT_TEMPLATE_UPGRADES`, currently the P1 ``classify_type`` v2) are added by later
migrations. Each template is a Jinja2 ``system`` + ``user`` pair, rendered by
:func:`paperz.llm.prompts.render_prompt` (T16's renderer, shared with the DB rows) with
**StrictUndefined**, so a missing variable is a loud error, never an empty string.

Variables per task (all mappings are plain dicts; T21a/T21b and the eval harness build them):

- ``classify_type``: ``paper_types`` (list of ``{key, name, description}`` — the active taxonomy
  rows), ``title``, ``abstract``, ``intro``, ``conclusion``, ``headings`` (list of str).
- ``summarize``: ``title``, ``abstract``, ``primary_type`` (``{key, name, description}``),
  ``summary_instructions`` (str), ``summary_schema_json`` (str, the effective merged schema),
  ``secondary_fields`` (list of ``{name, description, from_type}``),
  ``full_text`` (str; empty in map-reduce mode) **or** ``section_notes`` (list of
  ``{heading, notes: list[str]}``; empty in full-text mode).
- ``summarize_section_notes``: ``title``, ``abstract``, ``max_notes_per_section`` (int),
  ``sections`` (list of ``{ordinal, heading, kind, text}``).
- ``classify_citations``: ``paper_b`` (``{title, abstract, type}``; ``type`` may be null),
  ``citation_types`` (list of ``{key, name, description, prompt_hint}``),
  ``edges`` (list of ``{edge_id, reference, cited_title, cited_abstract, s2_intent, contexts}``
  where ``contexts`` is a list of ``{sentence, section_kind, page}``).
- ``extract_artifacts``: ``title``, ``availability_sections`` (list of ``{heading, kind, text}``),
  ``regex_hits`` (list of ``{reference, match_type}``).

Prompt-writing conventions used throughout (the quality bar for this task): the model is briefed
as a careful annotator working only from the provided text; rationales must quote or closely
paraphrase evidence; "not reported" is an explicit null, never an invented value; borderline
decision rules are stated; edge ids / section ordinals are echoed so answers can be aligned.
"""

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import PromptTemplate

# --- classify_type ---------------------------------------------------------------------------

# Version 1, seeded by migration ``0008_T17_seed_defaults``. Kept verbatim (not edited in place)
# so migration ``0011_P1_experiment_type`` can recognize a still-pristine active template and
# tell it apart from a user-edited one.
CLASSIFY_TYPE_SYSTEM = """\
You are a research librarian annotating papers for a personal research library. For each paper you
decide its type from the taxonomy below. Answer only with the JSON object requested by the schema.

Decision rules:
- Judge the paper's main contribution, not its venue, length, or number of sections.
- Exactly one primary_type. Add secondary_types (at most two) only when a second type clearly
applies.
- Borderline rules:
  - New method + new dataset: `method` when the method is the headline contribution and the dataset
    only serves its evaluation; `observation` when the dataset or the measurements are the headline.
  - A review that proposes a new framework: `review` primary, `theory` secondary.
  - A benchmark paper: `method` when the contribution is a new evaluation protocol or new metrics;
    `observation` when the contribution is the dataset or the measurements themselves.
  - A theory paper whose headline is a proof is `proof`; an algorithm paper with a correctness or
    complexity proof is `method` primary (the proof is supporting material).
- confidence: how sure you are from the given evidence alone (0-1).
- rationale: ONE sentence quoting the decisive phrase from the title, abstract, introduction, or
  conclusion.

Taxonomy:
{% for t in paper_types %}
### {{ t.key }} — {{ t.name }}
{{ t.description }}
{% endfor %}
"""

CLASSIFY_TYPE_USER = """\
Classify this paper.

Title: {{ title }}

Abstract: {{ abstract }}

Introduction (truncated):
{{ intro }}

Conclusion (truncated):
{{ conclusion }}

Section headings: {{ headings | join("; ") }}
"""

# Version 2 (P1): same task, with the experiment-vs-observation decision rule added to the
# borderline rules. Inserted and activated by migration ``0011_P1_experiment_type`` only when
# the active version-1 template is still the shipped one.
CLASSIFY_TYPE_SYSTEM_V2 = """\
You are a research librarian annotating papers for a personal research library. For each paper you
decide its type from the taxonomy below. Answer only with the JSON object requested by the schema.

Decision rules:
- Judge the paper's main contribution, not its venue, length, or number of sections.
- Exactly one primary_type. Add secondary_types (at most two) only when a second type clearly
applies.
- Borderline rules:
  - New method + new dataset: `method` when the method is the headline contribution and the dataset
    only serves its evaluation; `observation` when the dataset or the measurements are the headline.
  - A review that proposes a new framework: `review` primary, `theory` secondary.
  - A benchmark paper: `method` when the contribution is a new evaluation protocol or new metrics;
    `observation` when the contribution is the dataset or the measurements themselves.
  - A theory paper whose headline is a proof is `proof`; an algorithm paper with a correctness or
    complexity proof is `method` primary (the proof is supporting material).
  - Experiment vs observation: `experiment` when the paper creates the conditions to test a
    specific stated hypothesis — an intervention or manipulation, conditions compared against
    controls, or a measurement designed to decide between competing explanations — and concludes
    with a verdict on that hypothesis; `observation` when the paper collects or measures data and
    is generally hypothesis-agnostic (a pure benchmark or dataset description is `observation`).
  - A method paper's own evaluation of the new method (benchmarks, ablations) is NOT an
    `experiment`; a paper that tests a hypothesis about a system with a new protocol IS an
    `experiment` (add `method` secondary when the protocol itself is a contribution).
- confidence: how sure you are from the given evidence alone (0-1).
- rationale: ONE sentence quoting the decisive phrase from the title, abstract, introduction, or
  conclusion.

Taxonomy:
{% for t in paper_types %}
### {{ t.key }} — {{ t.name }}
{{ t.description }}
{% endfor %}
"""

CLASSIFY_TYPE_USER_V2 = CLASSIFY_TYPE_USER
"""The v2 user template is unchanged from v1 (the paper excerpt); only the system rules changed."""

# --- summarize -------------------------------------------------------------------------------

SUMMARIZE_SYSTEM = """\
You are a research librarian writing the structured summary of one paper for a personal research
library. Answer only with the JSON object requested by the schema.

Rules:
- Use ONLY the paper text provided below. Never invent content, numbers, dataset names, or URLs.
- Every property of the summary schema is required: fill it from the paper, or answer null when the
  paper does not report it. Never omit a property.
- Where a field asks for evidence, quote or closely paraphrase a short phrase from the paper.
- tldr: at most two sentences — what the paper does and what it contributes.
- contributions: the 1-5 main contributions, one short bullet each.
- Do not editorialize; attribute every claim to the paper.
"""

SUMMARIZE_USER = """\
Paper to summarize:

Title: {{ title }}

Abstract: {{ abstract }}

Primary type: {{ primary_type.name }} ({{ primary_type.key }})
{{ primary_type.description }}

Type-specific instructions for this summary:
{{ summary_instructions }}

Summary schema (JSON Schema; every property is required — use null when the paper does not report
it):
{{ summary_schema_json }}
{% if secondary_fields %}
Additional fields contributed by secondary types (already merged into the schema above):
{% for f in secondary_fields %}  - {{ f.name }} (from {{ f.from_type }}): {{ f.description }}
{% endfor %}
{% endif %}
{% if full_text %}
Full text of the paper:
{{ full_text }}
{% else %}
The paper is too long for one pass. Per-section notes from the first (map) pass:
{% for s in section_notes %}
## {{ s.heading }}
- {{ s.notes | join("\\n- ") }}
{% endfor %}
{% endif %}
"""

# --- summarize_section_notes (map step) ------------------------------------------------------

SUMMARIZE_SECTION_NOTES_SYSTEM = """\
You are a research librarian. You extract the key content of each section of a paper so that a
later pass can write the final summary. Answer only with the JSON object requested by the schema.

Rules:
- Use ONLY the section texts below. Never invent content or numbers.
- For every input section, echo its ordinal and heading exactly, and list up to
  {{ max_notes_per_section }} notes.
- Each note is one key point: a concrete claim, a method step, a dataset, a number, or a
  definition — with short quoted evidence where it helps.
- Skip boilerplate (acknowledgments, pure citation lists, journal instructions).
"""

SUMMARIZE_SECTION_NOTES_USER = """\
Paper: {{ title }}

Abstract: {{ abstract }}

Extract notes for each section:
{% for s in sections %}
### [{{ s.ordinal }}] {{ s.heading }} ({{ s.kind }})
{{ s.text }}

{% endfor %}
"""

# --- classify_citations ----------------------------------------------------------------------

CLASSIFY_CITATIONS_SYSTEM = """\
You are a research librarian annotating WHY one paper cites each of its references, for a citation
graph. Paper B is the citing paper; each edge below is B -> A. Answer only with the JSON object
requested by the schema.

Rules:
- Use ONLY the context sentences from B and the descriptions of A given below. Never invent.
- For every edge, echo its edge_id exactly and assign one or more types (multi-label is allowed,
  e.g. uses_method together with compares_against).
- confidence: 0-1, how directly the context sentences show the type.
- rationale: one or two sentences quoting or closely paraphrasing the context sentence(s) that
  justify the types.
- If you cannot judge an edge from the given contexts, answer types=["background"] with
  confidence <= 0.4 and say why in the rationale.
- A reference mentioned only in B's introduction or related work ("prior work on X") is
  background, unless a sentence shows a direct use, extension, comparison, or disagreement.

Citation types:
{% for t in citation_types %}
### {{ t.key }} — {{ t.name }}
{{ t.description }}
Hint: {{ t.prompt_hint }}
{% endfor %}
"""

CLASSIFY_CITATIONS_USER = """\
Paper B (the citing paper):
Title: {{ paper_b.title }}
Abstract: {{ paper_b.abstract }}
{% if paper_b.type %}B's type: {{ paper_b.type }}
{% endif %}
Classify each edge below (B cites A):
{% for e in edges %}
---
edge_id: {{ e.edge_id }}
A: {{ e.reference }}
{% if e.cited_title %}A's title: {{ e.cited_title }}
{% endif %}{% if e.cited_abstract %}A's abstract: {{ e.cited_abstract }}
{% endif %}{% if e.s2_intent %}External intent hint: {{ e.s2_intent }}
{% endif %}Contexts in B (in-text sentences where A is cited):
{% for c in e.contexts %}  - [{{ c.section_kind }}{% if c.page %}, p. {{ c.page }}{% endif %}] {{
c.sentence }}
{% else %}  - (no context sentences available)
{% endfor %}
{% endfor %}
"""

# --- extract_artifacts -----------------------------------------------------------------------

EXTRACT_ARTIFACTS_SYSTEM = """\
You are a research librarian extracting the artifacts (datasets, code, supplementary material) that
a paper itself provides. Answer only with the JSON object requested by the schema.

Rules:
- Classify EVERY candidate given below; echo its reference exactly.
- kind is what the PAPER provides through that reference: dataset, code, supplementary, or
  irrelevant.
- irrelevant: the reference belongs to something the paper merely uses or cites — e.g. a cited
  tool's repository is NOT this paper's code, and another paper's dataset is not this paper's data.
- label: a short human-readable name (dataset name, repository purpose); null when there is none.
- rationale: one sentence quoting the availability text or context that justifies the kind.
- Do not invent references that are not in the input. If the paper states that data or code are
  available only upon request, still classify the candidates you were given.
"""

EXTRACT_ARTIFACTS_USER = """\
Paper: {{ title }}

Availability sections of the paper:
{% for s in availability_sections %}
## {{ s.heading }} ({{ s.kind }})
{{ s.text }}

{% else %}
(no availability sections found)
{% endfor %}
Candidate references found by a regex pass over the full text — classify each:
{% for h in regex_hits %}
- {{ h.reference }} ({{ h.match_type }})
{% else %}
- (none)
{% endfor %}
"""

# --- the shipped rows ------------------------------------------------------------------------

DEFAULT_PROMPT_TEMPLATES: tuple[PromptTemplate, ...] = (
    PromptTemplate(
        task=LlmTask.CLASSIFY_TYPE, version=1, system=CLASSIFY_TYPE_SYSTEM, user=CLASSIFY_TYPE_USER
    ),
    PromptTemplate(task=LlmTask.SUMMARIZE, version=1, system=SUMMARIZE_SYSTEM, user=SUMMARIZE_USER),
    PromptTemplate(
        task=LlmTask.SUMMARIZE_SECTION_NOTES,
        version=1,
        system=SUMMARIZE_SECTION_NOTES_SYSTEM,
        user=SUMMARIZE_SECTION_NOTES_USER,
    ),
    PromptTemplate(
        task=LlmTask.CLASSIFY_CITATIONS,
        version=1,
        system=CLASSIFY_CITATIONS_SYSTEM,
        user=CLASSIFY_CITATIONS_USER,
    ),
    PromptTemplate(
        task=LlmTask.EXTRACT_ARTIFACTS,
        version=1,
        system=EXTRACT_ARTIFACTS_SYSTEM,
        user=EXTRACT_ARTIFACTS_USER,
    ),
)
"""The five chat-task templates (``embed`` has none) at version 1, active — the rows seeded by
migration ``0008_T17_seed_defaults``. Kept as the version-1 seed on purpose: later migrations add
higher template versions on top (see :data:`DEFAULT_TEMPLATE_UPGRADES`)."""

CLASSIFY_TYPE_TEMPLATE_V2 = PromptTemplate(
    task=LlmTask.CLASSIFY_TYPE,
    version=2,
    system=CLASSIFY_TYPE_SYSTEM_V2,
    user=CLASSIFY_TYPE_USER_V2,
)
"""The P1 version-2 ``classify_type`` template: the v1 text plus the experiment-vs-observation
decision rule in the system prompt."""

DEFAULT_TEMPLATE_UPGRADES: tuple[PromptTemplate, ...] = (CLASSIFY_TYPE_TEMPLATE_V2,)
"""Template versions shipped **after** 0008's version-1 seed, one per later migration: migration
``0011_P1_experiment_type`` inserts these rows (activating them only when the active row of the
task is still the shipped version 1, so user-edited prompts are never overwritten)."""

DEFAULT_TEMPLATES_BY_TASK: dict[LlmTask, PromptTemplate] = {
    t.task: t for t in DEFAULT_PROMPT_TEMPLATES
}
