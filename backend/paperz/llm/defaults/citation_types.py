"""Default citation types (design §6.5d table; T17).

Seven types ship active at version 1 (seeded by migration ``0008_T17_seed_defaults``). Each row
has a ``description`` (rendered into the ``classify_citations`` prompt, shared by every edge) and a
``prompt_hint`` (practical cue for the borderline decisions: what the context sentences usually look
like when the type applies).

Output is multi-label per edge (``ClassifyCitationsOutput``); edges the model cannot judge are
instructed to answer ``["background"]`` with low confidence (design §6.5d; edges with no context
sentences never reach the LLM — T21b labels them ``background`` at confidence 0.2 directly).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CitationTypeDefault:
    """One default row of the ``citation_types`` table (binding column names, shared schema
    agreement): key, name, description, prompt_hint, active=True, version=1."""

    key: str
    name: str
    description: str
    prompt_hint: str
    version: int = 1


DEFAULT_CITATION_TYPES: tuple[CitationTypeDefault, ...] = (
    CitationTypeDefault(
        key="uses_data",
        name="Uses data / resource",
        description=(
            "B uses a dataset, corpus, resource, or benchmark produced by A — not merely mentions"
            "it. "
            "Includes training/evaluating on A's dataset or using A's annotations."
        ),
        prompt_hint=(
            "Look for 'we use/train/evaluate on the dataset of [A]', 'based on [A]'s corpus', "
            "'[A]'s benchmark'. A dataset section that only cites [A] as related work is"
            "background."
        ),
    ),
    CitationTypeDefault(
        key="uses_method",
        name="Uses method / tool",
        description=(
            "B applies a method, model, tool, algorithm, or software from A: it is part of B's "
            "pipeline, model, or analysis, not just a comparison."
        ),
        prompt_hint=(
            "Methods-section mentions: 'we follow [A]', 'using [A]'s model', 'as in [A]', 'we apply"
            ""
            "[A] to ...'. If [A] only appears in a results table as a competitor, that is "
            "compares_against, not uses_method."
        ),
    ),
    CitationTypeDefault(
        key="builds_on",
        name="Builds on",
        description=(
            "B extends, adapts, or depends on A's framework, theory, model, or results as a"
            "starting "
            "point of its own contribution."
        ),
        prompt_hint=(
            "'building on [A]', 'we extend [A] to ...', 'following the framework of [A]', 'in the "
            "line of [A]'. The dependency must be on A's contribution, not on shared background."
        ),
    ),
    CitationTypeDefault(
        key="compares_against",
        name="Compares against",
        description=("A is a baseline or comparison point in B's evaluation or analysis."),
        prompt_hint=(
            "'we compare against [A]', baselines in tables/figures, 'outperforms [A]'. If B also "
            "uses A's method, prefer uses_method or add both labels."
        ),
    ),
    CitationTypeDefault(
        key="supports",
        name="Supports",
        description=("B's results confirm, agree with, or are consistent with A."),
        prompt_hint=(
            "'consistent with [A]', 'our results support/confirm [A]', 'in agreement with [A]'. The"
            ""
            "agreement must be about A's findings, not just shared topic."
        ),
    ),
    CitationTypeDefault(
        key="contradicts",
        name="Contradicts",
        description=("B disputes, fails to replicate, or refutes A."),
        prompt_hint=(
            "'contrary to [A]', 'we could not reproduce [A]', 'refuting [A]', 'challenges [A]'s "
            "claim'. Strong words or a failed replication in B's own experiments."
        ),
    ),
    CitationTypeDefault(
        key="background",
        name="Background",
        description=(
            "A is cited for general context, motivation, or related work with no direct dependency:"
            ""
            "B neither uses, builds on, compares against, nor takes a position on A."
        ),
        prompt_hint=(
            "Default label: introductory/related-work mentions with no specific use. Also the"
            "answer "
            "for edges whose context sentences do not allow a confident judgement — in that case"
            "set "
            "confidence low (<= 0.4)."
        ),
    ),
)

CITATION_TYPES_BY_KEY: dict[str, CitationTypeDefault] = {t.key: t for t in DEFAULT_CITATION_TYPES}
