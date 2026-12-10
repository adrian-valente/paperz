"""Shared helpers for the R6 tests (reference reconciliation + the LLM check).

Not a test module itself (the filename does not start with ``test_``). Loads the reference
fixture sets, re-runs the TEI parser on them (wrapping ``tei_list_bibl`` in a minimal TEI
document, so ``grobid:<key>`` items are addressed by GROBID's ``xml:id``), builds the
reconciliation plan, and provides the oracle LLM client that answers
``check_references`` from the hand labels.

Two fixture sets share the benchmark's file format:

- ``fixtures/reference_cases/`` — the **public** set of invented cases (see its README);
- ``fixtures_private/reference_eval/`` — the **private** benchmark built from a real
  library (moved out of the public export; tests using it carry
  ``@pytest.mark.private_fixtures`` and are skipped when the directory is absent).

The generic tests parametrize over both sets (:data:`SETS`); tests pinned to specific
papers use the per-set names they need.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.fakes import LlmResponder
from paperz.contracts.parsing import ParsedDocument, ParsedReference
from paperz.contracts.sources import SourceRef
from paperz.models.papers import Citation, Paper
from paperz.parsing.tei import parse_tei
from paperz.references.triage import Plan, plan_reconciliation
from paperz.schemas.llm_outputs_references import (
    CheckReferencesItemOutput,
    CheckReferencesOutput,
)

EVAL_DIR = Path(__file__).parent / "fixtures_private" / "reference_eval"
CASES_DIR = Path(__file__).parent / "fixtures" / "reference_cases"


@dataclass(frozen=True)
class FixtureSet:
    """One reference fixture set (the public invented cases, or the private benchmark)."""

    name: str
    dir: Path
    private: bool


CASES = FixtureSet("cases", CASES_DIR, private=False)
EVAL = FixtureSet("eval", EVAL_DIR, private=True)
SETS = (CASES, EVAL)


def set_by_name(name: str) -> FixtureSet:
    for s in SETS:
        if s.name == name:
            return s
    raise KeyError(name)


def set_params() -> list[Any]:
    """pytest params over both fixture sets; the private set's params carry the
    ``private_fixtures`` mark (skipped when ``fixtures_private/`` is absent)."""
    import pytest

    return [
        pytest.param(CASES.name, id="cases"),
        pytest.param(EVAL.name, id="eval", marks=pytest.mark.private_fixtures),
    ]


#: The private benchmark's paper names. Used to keep the eval paper params collected (and then
#: skipped) in the public export, where ``fixtures_private/`` is absent and the names cannot
#: be read from the directory.
EVAL_PAPERS = [
    "agents_last_exam",
    "alpa_citing",
    "altclip",
    "ancre",
    "bat_mers_mutations",
    "bert",
    "c_eval",
    "clipstral",
    "cmmlu",
    "codex_humaneval",
    "deepnet",
    "divide_conquer_combine",
    "freehand",
    "interactomics",
    "laurel",
    "llama",
    "model_eats_stack",
    "modeling_relations",
    "nii_trecvid",
    "resnet",
    "scaling_laws",
    "scaling_transformer_inference",
    "segclip",
    "unmasked_teacher",
]


def paper_params() -> list[Any]:
    """pytest params ``(set_name, paper)`` over every paper of both fixture sets."""
    import pytest

    out: list[Any] = []
    for s in SETS:
        marks = [pytest.mark.private_fixtures] if s.private else []
        if (s.dir / "papers").is_dir():
            names = sorted(load_fixtures_in(s.dir))
        else:
            names = list(EVAL_PAPERS) if s.private else []
        for name in names:
            out.append(pytest.param(s.name, name, id=f"{s.name}:{name}", marks=marks))
    return out


def load_fixtures_in(directory: Path) -> dict[str, dict[str, Any]]:
    """Every ``papers/<name>.json`` of one fixture set, keyed by name ({} when absent)."""
    out: dict[str, dict[str, Any]] = {}
    papers = directory / "papers"
    if not papers.is_dir():
        return out
    for path in sorted(papers.glob("*.json")):
        out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return out


def load_labels_in(directory: Path) -> list[dict[str, Any]]:
    """The hand-labelled items of one fixture set's ``labels.jsonl``."""
    path = directory / "labels.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def labels_by_paper_in(directory: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """``{paper: {item: label}}`` of one fixture set."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for label in load_labels_in(directory):
        out.setdefault(label["paper"], {})[label["item"]] = label
    return out


def fixtures_of(set_name: str) -> dict[str, dict[str, Any]]:
    return load_fixtures_in(set_by_name(set_name).dir)


def labels_of(set_name: str) -> dict[str, dict[str, dict[str, Any]]]:
    return labels_by_paper_in(set_by_name(set_name).dir)


def load_eval_fixtures() -> dict[str, dict[str, Any]]:
    """Every ``papers/<name>.json`` of the private benchmark, keyed by name."""
    return load_fixtures_in(EVAL_DIR)


def load_labels() -> list[dict[str, Any]]:
    """The hand-labelled items of the private benchmark's ``labels.jsonl``."""
    return load_labels_in(EVAL_DIR)


def labels_by_paper() -> dict[str, dict[str, dict[str, Any]]]:
    """``{paper: {item: label}}`` of the private benchmark."""
    return labels_by_paper_in(EVAL_DIR)


def load_cases() -> dict[str, dict[str, Any]]:
    """Every ``papers/<name>.json`` of the public invented set, keyed by name."""
    return load_fixtures_in(CASES_DIR)


def load_case_labels() -> list[dict[str, Any]]:
    """The hand-labelled items of the public set's ``labels.jsonl``."""
    return load_labels_in(CASES_DIR)


def case_labels_by_paper() -> dict[str, dict[str, dict[str, Any]]]:
    """``{paper: {item: label}}`` of the public invented set."""
    return labels_by_paper_in(CASES_DIR)


#: A minimal TEI document wrapping a ``<listBibl>`` fragment so ``parse_tei`` runs on it.
TEI_WRAPPER = """\
<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc>
      <titleStmt><title type="main">eval fixture</title></titleStmt>
      <sourceDesc><biblStruct><monogr><title>eval fixture</title></monogr></biblStruct></sourceDesc>
    </fileDesc>
    <appInfo><application ident="GROBID" version="0.9.1"/></appInfo>
  </teiHeader>
  <text><body><div><head>References</head>{list_bibl}</div></body></text>
</TEI>
"""

#: label verdict -> the LLM verdict the oracle answers.
VERDICT_BY_LABEL = {
    "reference": "same_work",
    "correct_link": "same_work",
    "duplicate_entry": "same_work",
    "wrong_link": "different_work",
    "noise": "not_a_reference",
    "not_a_reference": "not_a_reference",
}

_ITEM_IDS_RE = re.compile(r"Item ids: (\[.*\])\s*$", re.DOTALL)


def parsed_refs(fixture: dict[str, Any]) -> list[ParsedReference]:
    """The parser's references of one fixture (re-running the parser on the wrapped
    ``tei_list_bibl``)."""
    doc = parse_tei(TEI_WRAPPER.format(list_bibl=fixture["tei_list_bibl"]))
    return doc.references


def parsed_doc(fixture: dict[str, Any]) -> ParsedDocument:
    """The full parsed document of one fixture."""
    return parse_tei(TEI_WRAPPER.format(list_bibl=fixture["tei_list_bibl"]))


def s2_refs(fixture: dict[str, Any]) -> list[SourceRef]:
    return [SourceRef.model_validate(item) for item in fixture["s2_refs"]]


def plan_for(fixture: dict[str, Any]) -> Plan:
    """The reconciliation plan of one fixture."""
    return plan_reconciliation(parsed_refs(fixture), s2_refs(fixture))


def oracle_bases(fixture: dict[str, Any]) -> dict[str, str]:
    """``item_key -> basis`` the oracle states for a ``different_work``: R6c, a wrong link is
    unlinked only with positive evidence - ``contradicting_written_entry`` when the item's
    production payload marks a strong written title match (and the reference side is a GROBID
    entry), else ``implausible_candidate`` (the candidate is implausible on its own)."""
    from paperz.references.written import s2_check_payloads

    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    bases: dict[str, str] = {}
    for s2_item in plan.s2:
        if s2_item.check is None:
            continue
        payloads = s2_check_payloads(plan, doc, s2_item, stub_view=None)
        strong = bool(payloads.reference_json.get("grobid_key")) and bool(
            payloads.reference_json.get("strong_written_match")
        )
        bases[f"s2:{s2_item.index}"] = (
            "contradicting_written_entry" if strong else "implausible_candidate"
        )
    for grobid_item in plan.grobid:
        if grobid_item.check is not None:
            bases[f"grobid:{grobid_item.key}"] = "none"
    return bases


def oracle_responder(
    labels: dict[str, dict[str, Any]], bases: dict[str, str] | None = None
) -> LlmResponder:
    """A ``check_references`` responder that answers from the hand labels: the item ids are
    read from the prompt's ``Item ids: [...]`` list; each item's label gives the verdict
    (:data:`VERDICT_BY_LABEL`) and ``bases`` (R6c) the ``basis`` a ``different_work`` states.
    Unlabelled routed items get ``same_work`` (a benign default)."""

    def respond(messages: Sequence[Any], output_model: Any) -> CheckReferencesOutput:
        user = next(
            str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"
        )
        match = _ITEM_IDS_RE.search(user)
        item_ids = json.loads(match.group(1)) if match else []
        items = []
        for item_id in item_ids:
            label = labels.get(item_id)
            verdict = VERDICT_BY_LABEL[label["verdict"]] if label else "same_work"
            basis = (bases or {}).get(item_id, "none") if verdict == "different_work" else "none"
            items.append(
                CheckReferencesItemOutput(
                    item_id=item_id,
                    verdict=cast(Any, verdict),
                    basis=cast(Any, basis),
                    kind=cast(Any, (label or {}).get("kind") or "paper"),
                    confidence=0.9,
                    reason=f"oracle: label {label['verdict'] if label else 'unlabelled'}",
                )
            )
        return CheckReferencesOutput(items=items)

    return respond


async def make_citing_paper(session: AsyncSession, fixture: dict[str, Any]) -> Paper:
    """The citing paper of one eval fixture (seed row)."""
    citing = fixture["citing"]
    paper = Paper(
        id=UUID(citing["id"]),
        title=citing.get("title"),
        year=citing.get("year"),
        arxiv_id=citing.get("arxiv_id"),
        doi=citing.get("doi"),
        status="ready",
    )
    session.add(paper)
    await session.flush()
    return paper


async def edges_of(session: AsyncSession, citing_id: UUID) -> list[Citation]:
    return list(
        (
            await session.execute(
                select(Citation)
                .where(Citation.citing_id == citing_id)
                .order_by(Citation.created_at, Citation.id)
            )
        )
        .scalars()
        .all()
    )


def raw_text_of(ref: Any) -> str | None:
    """The raw reference string of a parsed reference (synthesized when GROBID gave none), or
    of an S2 entry (composed the way the resolve step stores it)."""
    raw = getattr(ref, "raw", None)
    if raw:
        return str(raw)
    if hasattr(ref, "ids"):  # SourceRef
        parts: list[str] = []
        if ref.authors:
            parts.append(", ".join(ref.authors))
        if ref.title:
            parts.append(ref.title)
        if ref.year is not None:
            parts.append(f"({ref.year})")
        return ". ".join(parts) or None
    from paperz.pipeline.references import synthesize_raw_reference

    return synthesize_raw_reference(ref)


def find_raw_edge(edges: Sequence[Citation], ref: Any) -> Citation | None:
    """The unresolved edge matching a parsed reference (by raw string, else title
    containment)."""
    from paperz.pipeline.references import canonical_title

    text = raw_text_of(ref)
    if text:
        for edge in edges:
            if edge.cited_id is None and edge.raw_reference == text:
                return edge
    title = getattr(ref, "title", None)
    if title:
        wanted = canonical_title(title)
        if len(wanted) >= 8:
            for edge in edges:
                if edge.cited_id is not None:
                    continue
                hay = canonical_title(edge.raw_reference or "")
                if len(hay) >= 8 and (wanted in hay or hay in wanted):
                    return edge
    return None


def find_linked_edge_by_ids(
    edges: Sequence[Citation], ids: Any, papers_by_id: dict[UUID, Paper]
) -> Citation | None:
    """The linked edge whose cited paper carries one of ``ids``."""
    from paperz.references.identifiers import sanitize_external_ids

    sanitized = sanitize_external_ids(ids)
    for edge in edges:
        if edge.cited_id is None:
            continue
        paper = papers_by_id.get(edge.cited_id)
        if paper is None:
            continue
        if sanitized.doi and paper.doi == sanitized.doi:
            return edge
        if sanitized.arxiv_id and paper.arxiv_id == sanitized.arxiv_id:
            return edge
        if sanitized.s2_id and paper.s2_id == sanitized.s2_id:
            return edge
        if sanitized.pmid and paper.pmid == sanitized.pmid:
            return edge
    return None


async def papers_by_id(session: AsyncSession, edges: Sequence[Citation]) -> dict[UUID, Paper]:
    ids = {e.cited_id for e in edges if e.cited_id is not None}
    if not ids:
        return {}
    return {
        p.id: p
        for p in (await session.execute(select(Paper).where(Paper.id.in_(ids)))).scalars().all()
    }
