"""Default paper types (design §6.5a table; T17, extended by P1).

Seven types ship active at version 1: the six of design §6.5a (seeded by migration
``0008_T17_seed_defaults``, kept verbatim in :data:`DEFAULT_PAPER_TYPES_V1`) plus the P1
``experiment`` type (added by migration ``0011_P1_experiment_type``; :data:`DEFAULT_PAPER_TYPES`
is the current seven). Each row has:

- ``description`` — rendered into the ``classify_type`` prompt; written as a precise definition
  plus the decision rules for the borderline cases the sprint plan calls out (a method paper with a
  new dataset, a review that proposes a framework, a benchmark paper);
- ``summary_schema`` — a JSON schema object whose ``properties`` carry per-field ``description``s.
  The frontend renders the summary fields in schema order with these descriptions as
  labels/tooltips; the LLM output model is built from the same schema
  (``paperz.schemas.llm_outputs.build_summary_fields_model``). Every field is nullable so the
  model can answer ``null`` for "not reported";
- ``summary_instructions`` — the type-directed section of the ``summarize`` prompt;
- ``secondary_fields`` — the subset of the type's fields that is added to another type's summary
  when this type is a *secondary* classification (design §6.5b: a method paper that is also an
  observation gets ``data_availability``).
"""

from dataclasses import dataclass, field
from typing import Any


def _text_field(description: str) -> dict[str, Any]:
    return {"type": ["string", "null"], "description": description}


def _list_field(description: str) -> dict[str, Any]:
    return {
        "type": ["array", "null"],
        "items": {"type": "string"},
        "description": description,
    }


def _object_field(description: str, properties: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": ["object", "null"],
        "description": description,
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _summary_schema(title: str, properties: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": "object",
        "title": title,
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


@dataclass(frozen=True)
class PaperTypeDefault:
    """One default row of the ``paper_types`` table (binding column names, shared schema
    agreement): key, name, description, summary_schema, summary_instructions, secondary_fields,
    active=True, version=1."""

    key: str
    name: str
    description: str
    summary_schema: dict[str, Any]
    summary_instructions: str
    secondary_fields: tuple[str, ...] = field(default_factory=tuple)
    version: int = 1


OBSERVATION = PaperTypeDefault(
    key="observation",
    name="Observation / dataset",
    description=(
        "The paper's main contribution is new empirical knowledge: measurements, a new dataset, a "
        "characterization study, a systematic comparison of existing approaches, or a confirmed "
        "empirical finding. It does not primarily propose a new method, model, or formal result. "
        "Borderline: a paper introducing both a new method and a new dataset is `method` when the "
        "method is the headline contribution (the dataset only serves its evaluation) and "
        "`observation` when the dataset/measurements are the headline; a pure benchmark that "
        "reuses existing datasets and methods and only reports measurements is `observation`; a "
        "measurement or dataset study whose explicit purpose is to test a stated hypothesis is "
        "`experiment`, not `observation`."
    ),
    summary_schema=_summary_schema(
        "ObservationSummary",
        {
            "system_or_sample": _text_field(
                "What was studied: organism, system, population, or sample, with size and selection"
                "criteria."
            ),
            "what_was_measured": _text_field(
                "The quantities, variables, or phenomena measured, and the instruments or metrics"
                "used."
            ),
            "data_collection": _text_field(
                "How and when the data was collected (protocol, source, preprocessing); null if not"
                "reported."
            ),
            "key_findings": _list_field(
                "The 1-5 central empirical findings, each with the number or effect that supports"
                "it."
            ),
            "novelty": _text_field("What is new relative to prior measurements or datasets."),
            "data_availability": _text_field(
                "Where the underlying data can be obtained (repository, accession, DOI); null if"
                "not stated."
            ),
            "caveats": _text_field(
                "Limitations, threats to validity, and scope conditions the authors themselves"
                "state."
            ),
        },
    ),
    summary_instructions=(
        "Fill every field from the paper's text; use null for anything the paper does not report — "
        "never invent numbers, accessions, or limitations. Quote a short measurement when a finding"
        ""
        "needs its evidence. `key_findings` is the heart of the summary: lead with the strongest,"
        "most "
        "specific result (with its effect size or count), not with background. `caveats` must only "
        "contain limitations the authors state, not your own doubts."
    ),
    secondary_fields=("novelty", "data_availability", "caveats"),
)

EXPERIMENT = PaperTypeDefault(
    key="experiment",
    name="Experiment",
    description=(
        "The paper's main contribution is a controlled test of a specific, stated hypothesis: it "
        "creates the conditions to test whether a claim holds — an intervention or manipulation, a "
        "comparison of conditions against controls, or a measurement designed to decide between "
        "competing explanations — and it concludes with a verdict on that hypothesis. Borderline: "
        "an `observation` paper collects or measures data and is generally hypothesis-agnostic (it "
        "reports what was found, not whether a prior claim holds), while a measurement study whose "
        "explicit purpose is to test a stated hypothesis is `experiment`; a `method` paper's own "
        "evaluation of the new method (benchmarks, ablations) is not an `experiment`, but a paper "
        "testing a hypothesis about a system with a new protocol is `experiment` (add `method` "
        "secondary when the protocol itself is a contribution); a pure benchmark over existing "
        "methods and datasets stays `observation`."
    ),
    summary_schema=_summary_schema(
        "ExperimentSummary",
        {
            "hypothesis": _text_field(
                "The hypothesis the paper sets out to test, as the paper states it (paraphrased), "
                "including the predicted direction when given."
            ),
            "experimental_design": _object_field(
                "What makes this an experiment: the manipulation, the conditions compared, the "
                "controls, and any randomization or blinding.",
                {
                    "manipulation": _text_field(
                        "The intervention or manipulation applied — what was changed and how; null "
                        "when the study is purely comparative (no intervention)."
                    ),
                    "conditions": _list_field(
                        "The conditions compared (treatment arms, groups, scenarios), with sample "
                        "sizes per condition where reported."
                    ),
                    "controls": _text_field(
                        "The control or baseline condition(s) each condition is compared against; "
                        "null when there is none."
                    ),
                    "randomization_blinding": _text_field(
                        "Randomization, blinding, or other bias controls, where relevant; null "
                        "when not reported or not applicable."
                    ),
                },
            ),
            "system_or_sample": _text_field(
                "The system, organism, population, or sample the experiment runs on, with size and "
                "selection criteria."
            ),
            "measurements": _list_field(
                "What was measured in each condition, and with which metric, instrument, or assay."
            ),
            "results": _text_field(
                "The main result per condition with the headline numbers (effect sizes, "
                "differences, significance); null if the experiment reports no quantitative "
                "outcome."
            ),
            "verdict_on_hypothesis": _text_field(
                "The paper's verdict on the hypothesis — supported, refuted, or inconclusive — "
                "with the evidence that decides it; null when the paper states no verdict."
            ),
            "limitations": _text_field(
                "Limitations and threats to validity the authors themselves state."
            ),
            "data_availability": _text_field(
                "Where the underlying data can be obtained (repository, accession, DOI); null if "
                "not stated."
            ),
        },
    ),
    summary_instructions=(
        "Fill every field from the paper's text; use null for anything the paper does not report — "
        "never invent hypotheses, conditions, numbers, or accessions. `hypothesis` must be the "
        "paper's own stated hypothesis, not a reformulation of its topic. `experimental_design` "
        "records the parts that make this an experiment: the manipulation, the conditions "
        "compared, "
        "the controls, and any randomization or blinding — null for the parts not reported or not "
        "applicable. `verdict_on_hypothesis` must name supported, refuted, or inconclusive and "
        "point to the decisive evidence in `results`; if the paper hedges, say inconclusive and "
        "why. `limitations` only contains limitations the authors state."
    ),
    secondary_fields=(
        "hypothesis",
        "experimental_design",
        "verdict_on_hypothesis",
        "limitations",
        "data_availability",
    ),
)

METHOD = PaperTypeDefault(
    key="method",
    name="Method / tool / algorithm",
    description=(
        "The paper's main contribution is a new method, tool, algorithm, model, or evaluation "
        "protocol. Borderline: a mostly empirical paper that only applies existing methods is "
        "`observation`; a review that proposes a new organizing framework is `review` (primary)"
        "with "
        "`theory` secondary; a method paper evaluated on a new dataset is still `method` (the "
        "dataset belongs in `evaluation` and `code_availability`); a benchmark paper whose "
        "contribution is a new evaluation protocol or new metrics over existing datasets is"
        "`method`. The method's own evaluation (benchmarks, ablations) is not an `experiment`; a "
        "paper that tests a hypothesis about a system with a new protocol is `experiment`."
    ),
    summary_schema=_summary_schema(
        "MethodSummary",
        {
            "problem": _text_field("The task, use case, or gap the method addresses."),
            "prior_limitations": _text_field(
                "What existing approaches cannot do, as the paper motivates it in its own words."
            ),
            "key_idea": _text_field("The core idea in one or two sentences."),
            "approach": _text_field(
                "How the method works — architecture, algorithm, training or inference procedure —"
                "in "
                "enough detail to reimplement it."
            ),
            "evaluation": _object_field(
                "The evaluation setup: datasets, baselines, metrics.",
                {
                    "datasets": _list_field(
                        "Datasets used, with any new dataset the paper introduces."
                    ),
                    "baselines": _list_field("Baseline methods compared against."),
                    "metrics": _list_field(
                        "Metrics and evaluation protocol (including new metrics)."
                    ),
                },
            ),
            "results": _text_field(
                "The main quantitative outcomes and ablations, with the headline numbers; null if"
                "the "
                "paper has no quantitative evaluation."
            ),
            "limitations": _text_field("Limitations and failure modes the authors state."),
            "code_availability": _text_field(
                "Where the implementation is available (URL, license); null if not stated."
            ),
        },
    ),
    summary_instructions=(
        "Fill every field from the paper's text; use null for anything not reported — never invent "
        "numbers, dataset names, or a code URL. `key_idea` and `approach` carry the summary:"
        "explain "
        "the mechanism, not just the name of the model. `evaluation` records the setup exactly "
        "(datasets, baselines, metrics); `results` records only what was measured, with numbers. "
        "If the paper introduces a dataset as part of the method's evaluation, name it under "
        "`evaluation.datasets` — that does not make the paper an `observation`."
    ),
    secondary_fields=("evaluation", "results", "limitations", "code_availability"),
)

THEORY = PaperTypeDefault(
    key="theory",
    name="Theory / framework",
    description=(
        "The paper's main contribution is a new theoretical framework, model, or conceptual"
        "analysis: "
        "constructs, definitions, propositions, or explanations of a phenomenon. Borderline: a"
        "review "
        "that proposes a new organizing framework is `review` primary with `theory` secondary; a "
        "method paper with a formal analysis is `method` primary; a theory whose main content is a "
        "proof is `proof`."
    ),
    summary_schema=_summary_schema(
        "TheorySummary",
        {
            "phenomena_addressed": _text_field(
                "The phenomenon or question the framework addresses."
            ),
            "assumptions": _list_field("The explicit assumptions the framework rests on."),
            "core_constructs": _list_field(
                "The central definitions, constructs, or propositions, in the order the paper"
                "introduces them."
            ),
            "predictions": _list_field(
                "Derived predictions or testable consequences; null if the framework makes none."
            ),
            "relation_to_prior_frameworks": _text_field(
                "How the framework differs from, unifies, or extends the prior frameworks it cites."
            ),
            "empirical_support": _text_field(
                "What empirical evidence the paper presents for the framework; null if purely"
                "formal."
            ),
        },
    ),
    summary_instructions=(
        "Fill every field from the paper's text; use null for anything not reported."
        "`core_constructs` "
        "should paraphrase each construct precisely (a definition, not a section title). Keep "
        "`predictions` to consequences the paper actually derives — do not invent testable claims. "
        "`relation_to_prior_frameworks` must name the specific prior frameworks and the specific "
        "difference, not just 'builds on prior work'."
    ),
    secondary_fields=("predictions", "empirical_support"),
)

PROOF = PaperTypeDefault(
    key="proof",
    name="Proof / formal result",
    description=(
        "The paper's main contribution is a formal result: a theorem, lemma, proof, or a "
        "complexity/correctness analysis. Borderline: a theory paper whose headline is a proof is "
        "`proof` when the proof is the contribution and `theory` when the framework around it is;"
        "an "
        "algorithm paper with a correctness or complexity proof is `method` primary with `proof` "
        "secondary."
    ),
    summary_schema=_summary_schema(
        "ProofSummary",
        {
            "statement": _text_field(
                "The main theorem/result, stated precisely (paraphrased, not copied)."
            ),
            "assumptions": _list_field("The hypotheses and assumptions the result depends on."),
            "proof_technique": _text_field(
                "The proof technique(s) used (induction, reduction, coupling, ...), and where they"
                "are applied."
            ),
            "significance": _text_field("Why the result matters: what it settles or enables."),
            "generalizes_or_improves": _text_field(
                "Which prior result it generalizes, tightens, or improves, and how; null if none."
            ),
        },
    ),
    summary_instructions=(
        "Fill every field from the paper's text; use null for anything not reported. `statement`"
        "must "
        "be a faithful paraphrase of the main result including its conditions — do not strengthen"
        "or "
        "weaken it. `proof_technique` names the techniques and the key step, not a"
        "section-by-section "
        "summary. Only claim a generalization when the paper explicitly compares to a prior result."
    ),
    secondary_fields=("significance", "generalizes_or_improves"),
)

REVIEW = PaperTypeDefault(
    key="review",
    name="Review / survey",
    description=(
        "The paper's main contribution is a synthesis of a field: a survey, systematic review, "
        "meta-analysis, or taxonomy that organizes and compares prior work rather than proposing a "
        "new method, dataset, or result. Borderline: a review that proposes a new framework is "
        "`review` primary with `theory` secondary; a review that contributes a new benchmark"
        "dataset "
        "is `review` primary with `observation` secondary."
    ),
    summary_schema=_summary_schema(
        "ReviewSummary",
        {
            "scope": _text_field(
                "The field, question, or class of methods the review covers, and its"
                "inclusion criteria."
            ),
            "organization": _text_field(
                "How the review is structured (taxonomy dimensions, chronological, by theme)."
            ),
            "consensus_points": _list_field(
                "Where the reviewed literature agrees, with the supporting evidence."
            ),
            "controversies": _list_field(
                "Open disagreements in the field, naming the competing claims."
            ),
            "open_questions": _list_field("The gaps and open questions the review identifies."),
            "key_references": _list_field(
                "The 3-8 most central references, each as 'Authors (year), Title'."
            ),
        },
    ),
    summary_instructions=(
        "Fill every field from the paper's text; use null for anything not reported."
        "`consensus_points`, "
        "`controversies`, and `open_questions` are the heart of the summary — attribute claims to"
        "the "
        "review's own argument, and do not add controversies the review does not raise."
        "`key_references` "
        "must be references the review itself treats as central, formatted 'Authors (year), Title'."
    ),
    secondary_fields=("controversies", "open_questions", "key_references"),
)

OPINION = PaperTypeDefault(
    key="opinion",
    name="Opinion / perspective",
    description=(
        "The paper's main contribution is an argument, position, or recommendation: an essay, "
        "perspective, commentary, or critical analysis with little or no new data or method. "
        "Borderline: an empirical study with a strong discussion section is not `opinion`; a "
        "perspective that also reports a small original study is `opinion` only when the argument, "
        "not the study, is the headline."
    ),
    summary_schema=_summary_schema(
        "OpinionSummary",
        {
            "thesis": _text_field("The paper's central claim or position in one or two sentences."),
            "arguments": _list_field(
                "The main arguments in support, in the order the paper makes them."
            ),
            "evidence_cited": _list_field(
                "The evidence the paper cites for each argument (studies, reports, examples)."
            ),
            "counterarguments_addressed": _list_field(
                "The objections the paper raises and how it answers them; null if none."
            ),
            "recommendations": _list_field(
                "Concrete recommendations or calls to action; null if none."
            ),
        },
    ),
    summary_instructions=(
        "Fill every field from the paper's text; use null for anything not reported. `thesis` must"
        "be "
        "the paper's own position, stated fairly. Distinguish `arguments` (the reasoning) from "
        "`evidence_cited` (the external results it leans on) — do not present cited results as the "
        "paper's findings. `recommendations` only when the paper actually makes them."
    ),
    secondary_fields=("counterarguments_addressed", "recommendations"),
)

DEFAULT_PAPER_TYPES_V1: tuple[PaperTypeDefault, ...] = (
    OBSERVATION,
    METHOD,
    THEORY,
    PROOF,
    REVIEW,
    OPINION,
)
"""The six version-1 default rows seeded by migration ``0008_T17_seed_defaults`` (T17), kept
verbatim so later migrations can tell shipped rows from user-edited ones."""

DEFAULT_PAPER_TYPES: tuple[PaperTypeDefault, ...] = (
    OBSERVATION,
    EXPERIMENT,
    METHOD,
    THEORY,
    PROOF,
    REVIEW,
    OPINION,
)
"""The seven shipped default paper types (design §6.5a plus the P1 `experiment` type), in display
order. The `experiment` row is added on top of :data:`DEFAULT_PAPER_TYPES_V1` by migration
``0011_P1_experiment_type``, never by 0008."""

PAPER_TYPES_BY_KEY: dict[str, PaperTypeDefault] = {t.key: t for t in DEFAULT_PAPER_TYPES}


def merged_summary_schema(
    primary: PaperTypeDefault,
    secondaries: tuple[PaperTypeDefault, ...] | list[PaperTypeDefault] = (),
) -> dict[str, Any]:
    """The effective ``summary_schema`` for a paper: the primary type's schema plus the
    ``secondary_fields`` of each secondary type (design §6.5b). Secondary fields keep their own
    description, prefixed with the secondary type they come from; fields already present in the
    primary schema win."""
    properties = dict(primary.summary_schema["properties"])
    for secondary in secondaries:
        for field_name in secondary.secondary_fields:
            if field_name in properties or field_name not in secondary.summary_schema["properties"]:
                continue
            prop = secondary.summary_schema["properties"][field_name]
            properties[field_name] = {
                **prop,
                "description": (
                    f"{prop.get('description', '')} [secondary type: {secondary.key}]"
                ).strip(),
            }
    return {
        "type": "object",
        "title": str(primary.summary_schema.get("title", "Summary")),
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }
