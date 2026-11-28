"""Admin: paper types and citation types, versioned (design §4.3, §4.4, §9.1).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.

Versioning contract: taxonomies are never edited in place — ``PUT`` creates ``version + 1`` of
the key (version 1 when the key is new) and marks dependent outputs (classifications, summaries)
stale; ``POST .../activate`` makes one version the active one. All routes require
``AdminUser``.

T19 stub style (as in T8a): the handlers return fixed, schema-valid example data (the six
default paper types and seven default citation types of design §6.5) and never touch the
database, so the admin UI (T25) can be built against the contract now. T22 replaces the bodies;
paths, request/response models and status codes are the contract. The stubs 404 on unknown
keys.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException
from fastapi import status as http_status

from paperz.auth.deps import AdminUser
from paperz.schemas.admin import (
    ActivateVersionRequest,
    CitationTypeListResponse,
    CitationTypeOut,
    CitationTypeUpdate,
    PaperTypeListResponse,
    PaperTypeOut,
    PaperTypeUpdate,
)

router = APIRouter(tags=["admin"])

_STUB_T0 = datetime(2026, 11, 28, 9, 0, 0, tzinfo=UTC)


def _type_uuid(kind: str, key: str) -> UUID:
    return uuid5(UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8"), f"paperz/{kind}/{key}")


def _field(label: str, description: str, type_: str = "string") -> dict[str, Any]:
    return {"type": type_, "title": label, "description": description}


# The six default paper types (design §6.5(a) table): key, name, description and the default
# summary-schema fields. ``secondary_fields`` are the fields added when the type is secondary.
_PAPER_TYPES: list[dict[str, Any]] = [
    {
        "key": "observation",
        "name": "Observation / new data",
        "description": "A new observation, dataset or measurement; no new method.",
        "fields": [
            ("system_or_sample", "System or sample", "What was observed."),
            ("what_was_measured", "What was measured", "The measured quantities."),
            ("data_collection", "Data collection", "How the data was gathered."),
            ("key_findings", "Key findings", "The main empirical results."),
            ("novelty", "Novelty", "What is new relative to prior observations."),
            ("data_availability", "Data availability", "Where the data is available."),
            ("caveats", "Caveats", "Limitations of the observation."),
        ],
        "secondary_fields": ["data_availability", "caveats"],
        "instructions": "Summarize the observation: what was measured, on what sample, with which "
        "headline results and caveats.",
    },
    {
        "key": "method",
        "name": "Method / tool / algorithm",
        "description": "A new method, tool, model or algorithm, with an evaluation.",
        "fields": [
            ("problem", "Problem", "The problem the method solves."),
            ("prior_limitations", "Prior limitations", "Why existing methods fall short."),
            ("key_idea", "Key idea", "The core mechanism, in one or two sentences."),
            ("approach", "Approach", "How the method works."),
            ("evaluation", "Evaluation", "Datasets, baselines, metrics."),
            ("results", "Results", "The headline quantitative results."),
            ("limitations", "Limitations", "Stated limitations."),
            ("code_availability", "Code availability", "Where the code is available."),
        ],
        "secondary_fields": ["code_availability", "limitations"],
        "instructions": "Summarize the method: problem, key idea, approach, evaluation and "
        "results.",
    },
    {
        "key": "theory",
        "name": "Theoretical framework / model",
        "description": "A new theoretical framework, model or analysis.",
        "fields": [
            ("phenomena_addressed", "Phenomena addressed", "What the theory explains."),
            ("assumptions", "Assumptions", "The stated assumptions."),
            ("core_constructs", "Core constructs", "The central definitions and objects."),
            ("predictions", "Predictions", "Testable predictions."),
            (
                "relation_to_prior_frameworks",
                "Relation to prior frameworks",
                "How it relates to earlier theory.",
            ),
            ("empirical_support", "Empirical support", "Evidence for or against."),
        ],
        "secondary_fields": ["empirical_support"],
        "instructions": "Summarize the theory: constructs, assumptions, predictions and relation "
        "to prior work.",
    },
    {
        "key": "proof",
        "name": "Proof / formal result",
        "description": "A formal result with a proof.",
        "fields": [
            ("statement", "Statement", "The theorem or result."),
            ("assumptions", "Assumptions", "Hypotheses of the statement."),
            ("proof_technique", "Proof technique", "How it is proved."),
            ("significance", "Significance", "Why it matters."),
            (
                "generalizes_or_improves",
                "Generalizes or improves",
                "What it generalizes or improves on.",
            ),
        ],
        "secondary_fields": [],
        "instructions": "Summarize the formal result and its proof technique.",
    },
    {
        "key": "review",
        "name": "Review / survey",
        "description": "A review or survey of a field.",
        "fields": [
            ("scope", "Scope", "What the review covers."),
            ("organization", "Organization", "How it is structured."),
            ("consensus_points", "Consensus points", "Established findings."),
            ("controversies", "Controversies", "Open disputes."),
            ("open_questions", "Open questions", "What remains unsolved."),
            ("key_references", "Key references", "The most important cited works."),
        ],
        "secondary_fields": ["open_questions"],
        "instructions": "Summarize the review: scope, consensus, controversies and open questions.",
    },
    {
        "key": "opinion",
        "name": "Opinion / perspective / commentary",
        "description": "An opinion, perspective or commentary piece.",
        "fields": [
            ("thesis", "Thesis", "The central claim."),
            ("arguments", "Arguments", "The main arguments."),
            ("evidence_cited", "Evidence cited", "The evidence offered."),
            ("counterarguments_addressed", "Counterarguments addressed", "Objections considered."),
            ("recommendations", "Recommendations", "What the author recommends."),
        ],
        "secondary_fields": ["recommendations"],
        "instructions": "Summarize the opinion: thesis, arguments and recommendations.",
    },
]

# The seven default citation types (design §6.5(d) table).
_CITATION_TYPES: list[dict[str, Any]] = [
    {
        "key": "uses_data",
        "name": "Uses data",
        "description": "B uses a dataset or resource produced by A.",
        "hint": "Look for dataset names, accessions or resource descriptions in the context.",
    },
    {
        "key": "uses_method",
        "name": "Uses method",
        "description": "B uses a method, tool, or software from A.",
        "hint": "Look for adoption of A's method, model or tool.",
    },
    {
        "key": "builds_on",
        "name": "Builds on",
        "description": "B extends or depends on A's framework, theory, or results.",
        "hint": "Look for 'we extend', 'based on', 'following'.",
    },
    {
        "key": "compares_against",
        "name": "Compares against",
        "description": "A is a baseline or comparison point in B's evaluation.",
        "hint": "Look for tables or benchmarks where A appears as a baseline.",
    },
    {
        "key": "supports",
        "name": "Supports",
        "description": "B's results confirm or agree with A.",
        "hint": "Look for agreement or confirmation language.",
    },
    {
        "key": "contradicts",
        "name": "Contradicts",
        "description": "B disputes, fails to replicate, or refutes A.",
        "hint": "Look for disagreement, replication failure or refutation.",
    },
    {
        "key": "background",
        "name": "Background",
        "description": "Same problem or general context, with no direct dependency.",
        "hint": "Default for context-less edges; general motivation only.",
    },
]


def _paper_type_out(
    entry: dict[str, Any], *, version: int = 1, active: bool = True
) -> PaperTypeOut:
    properties = {key: _field(label, description) for key, label, description in entry["fields"]}
    return PaperTypeOut(
        id=_type_uuid("paper-type", entry["key"]),
        key=entry["key"],
        name=entry["name"],
        description=entry["description"],
        summary_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": [key for key, _, _ in entry["fields"]],
        },
        summary_instructions=entry["instructions"],
        secondary_fields=list(entry["secondary_fields"]),
        active=active,
        version=version,
        created_at=_STUB_T0,
    )


def _citation_type_out(
    entry: dict[str, Any], *, version: int = 1, active: bool = True
) -> CitationTypeOut:
    return CitationTypeOut(
        id=_type_uuid("citation-type", entry["key"]),
        key=entry["key"],
        name=entry["name"],
        description=entry["description"],
        prompt_hint=entry["hint"],
        active=active,
        version=version,
        created_at=_STUB_T0,
    )


def _paper_type_entry(key: str) -> dict[str, Any]:
    for entry in _PAPER_TYPES:
        if entry["key"] == key:
            return entry
    raise HTTPException(
        status_code=http_status.HTTP_404_NOT_FOUND, detail=f"unknown paper type key: {key}"
    )


def _citation_type_entry(key: str) -> dict[str, Any]:
    for entry in _CITATION_TYPES:
        if entry["key"] == key:
            return entry
    raise HTTPException(
        status_code=http_status.HTTP_404_NOT_FOUND, detail=f"unknown citation type key: {key}"
    )


@router.get("/admin/taxonomy/paper-types", response_model=PaperTypeListResponse)
async def list_paper_types(user: AdminUser) -> PaperTypeListResponse:
    """The active version of every paper type, ordered by key. T22 reads ``paper_types`` where
    ``active``; T19 stub returns the six defaults at version 1."""
    return PaperTypeListResponse(
        items=sorted((_paper_type_out(e) for e in _PAPER_TYPES), key=lambda t: t.key)
    )


@router.put("/admin/taxonomy/paper-types/{key}", response_model=PaperTypeOut)
async def put_paper_type(
    key: str,
    body: PaperTypeUpdate,
    user: AdminUser,
) -> PaperTypeOut:
    """Create ``version + 1`` of the paper type (version 1 when the key is new), copying the
    previous version's fields and applying the body's changes; dependent outputs are marked
    stale. T22 implements it; the T19 stub echoes the example with ``version + 1``."""
    entry = next((e for e in _PAPER_TYPES if e["key"] == key), None)
    if entry is None:
        # New key: version 1 of a type with the submitted fields only.
        entry = {
            "key": key,
            "name": body.name or key,
            "description": body.description,
            "fields": [],
            "secondary_fields": body.secondary_fields or [],
            "instructions": body.summary_instructions,
        }
        out = _paper_type_out(entry, version=1)
        if body.summary_schema is not None:
            out.summary_schema = body.summary_schema
        return out
    out = _paper_type_out(entry, version=2)
    for field_name in ("name", "description", "summary_instructions", "secondary_fields"):
        value = getattr(body, field_name)
        if value is not None:
            setattr(out, field_name, value)
    if body.summary_schema is not None:
        out.summary_schema = body.summary_schema
    return out


@router.post("/admin/taxonomy/paper-types/{key}/activate", response_model=PaperTypeOut)
async def activate_paper_type(
    key: str,
    body: ActivateVersionRequest,
    user: AdminUser,
) -> PaperTypeOut:
    """Make ``body.version`` the active version of the paper type (all other versions become
    inactive). T22 implements it; the T19 stub echoes the example at the requested version."""
    return _paper_type_out(_paper_type_entry(key), version=body.version)


@router.get("/admin/taxonomy/citation-types", response_model=CitationTypeListResponse)
async def list_citation_types(user: AdminUser) -> CitationTypeListResponse:
    """The active version of every citation type, ordered by key. T22 reads ``citation_types``
    where ``active``; T19 stub returns the seven defaults at version 1."""
    return CitationTypeListResponse(
        items=sorted((_citation_type_out(e) for e in _CITATION_TYPES), key=lambda t: t.key)
    )


@router.put("/admin/taxonomy/citation-types/{key}", response_model=CitationTypeOut)
async def put_citation_type(
    key: str,
    body: CitationTypeUpdate,
    user: AdminUser,
) -> CitationTypeOut:
    """Create ``version + 1`` of the citation type (version 1 when the key is new); dependent
    citation classifications are marked stale. T22 implements it; the T19 stub echoes the
    example with ``version + 1``."""
    entry = next((e for e in _CITATION_TYPES if e["key"] == key), None)
    if entry is None:
        entry = {
            "key": key,
            "name": body.name or key,
            "description": body.description,
            "hint": body.prompt_hint,
        }
        out = _citation_type_out(entry, version=1)
        return out
    out = _citation_type_out(entry, version=2)
    for field_name in ("name", "description", "prompt_hint"):
        value = getattr(body, field_name)
        if value is not None:
            setattr(out, field_name, value)
    return out


@router.post("/admin/taxonomy/citation-types/{key}/activate", response_model=CitationTypeOut)
async def activate_citation_type(
    key: str,
    body: ActivateVersionRequest,
    user: AdminUser,
) -> CitationTypeOut:
    """Make ``body.version`` the active version of the citation type. T22 implements it; the
    T19 stub echoes the example at the requested version."""
    return _citation_type_out(_citation_type_entry(key), version=body.version)
