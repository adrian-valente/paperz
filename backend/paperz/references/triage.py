"""The reconciliation plan over GROBID's and S2's reference lists (R6).

:func:`plan_reconciliation` is the pure (no-database) heart of the deterministic layer: given
the parsed references and S2's reference list, it decides every item —

- **drop**: a clear parsing artifact (GROBID side) or an unpaired id-less S2 entry of a parsed
  paper (duplicate/noise);
- **keep**: a reference, possibly paired with its counterpart on the other side (the pair
  becomes **one** edge: S2's link plus GROBID's raw fields and contexts);
- **check**: an ambiguous item, recorded as a pending ``reference_checks`` row and sent to the
  LLM by the ``check_references`` sub-step.

The DB application of the plan is :mod:`paperz.references.reconcile`.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from paperz.contracts.parsing import ParsedReference
from paperz.contracts.references import ReferenceCheckKind
from paperz.contracts.sources import SourceRef
from paperz.references.artifacts import (
    ArtifactDecision,
    artifact_titled,
    triage_grobid_reference,
)
from paperz.references.pairing import (
    ReferencePair,
    pair_references,
    s2_title_is_short_or_venue_like,
)

__all__ = ["GrobidPlanItem", "Plan", "S2PlanItem", "plan_reconciliation"]


@dataclass(frozen=True)
class GrobidPlanItem:
    """One GROBID reference's plan."""

    ref: ParsedReference
    artifact: ArtifactDecision
    pair: ReferencePair | None = None
    check: ReferenceCheckKind | None = None
    """Set when the item is routed to the LLM check (gray artifact, or a mismatch pair)."""

    @property
    def drop(self) -> bool:
        return self.artifact is ArtifactDecision.DROP

    @property
    def key(self) -> str:
        return self.ref.key


@dataclass
class S2PlanItem:
    """One S2 entry's plan."""

    index: int
    ref: SourceRef
    pair: ReferencePair | None = None
    drop: bool = False
    """Id-less and unpaired on a parsed paper: not stored (duplicate of a GROBID entry it did
    not pair with, or noise)."""
    check: ReferenceCheckKind | None = None

    @property
    def key(self) -> str:
        return f"s2:{self.index}"


@dataclass
class Plan:
    """The whole reconciliation plan of one citing paper."""

    grobid: list[GrobidPlanItem] = field(default_factory=list)
    s2: list[S2PlanItem] = field(default_factory=list)
    pairs: list[ReferencePair] = field(default_factory=list)

    @property
    def check_item_keys(self) -> list[str]:
        """The canonical item keys of the routed checks (``grobid:<xml:id>`` / ``s2:<index>``) -
        the keys :func:`paperz.references.checks.record_check` stores them under."""
        out: list[str] = []
        for grobid_item in self.grobid:
            if grobid_item.check is not None:
                out.append(f"grobid:{grobid_item.key}")
        for s2_item in self.s2:
            if s2_item.check is not None:
                out.append(f"s2:{s2_item.index}")
        return out

    @property
    def checks(self) -> list[tuple[str, ReferenceCheckKind]]:
        """The ``(item_key, kind)`` routed to the LLM check."""
        out: list[tuple[str, ReferenceCheckKind]] = []
        for grobid_item in self.grobid:
            if grobid_item.check is not None:
                out.append((grobid_item.key, grobid_item.check))
        for s2_item in self.s2:
            if s2_item.check is not None:
                out.append((s2_item.key, s2_item.check))
        return out


def _drop_id_duplicated_artifacts(grobid_refs: Sequence[ParsedReference]) -> set[str]:
    """Keys of refs to drop because they share a DOI/arXiv id with a *plausible*-titled sibling
    in the same document while their own title is artifact-ish (a table caption that inherited
    the reference's DOI). The surviving sibling matches the id and fills the correct fields."""
    from paperz.references.identifiers import is_valid_arxiv_id, is_valid_doi

    by_id: dict[str, list[ParsedReference]] = {}
    for ref in grobid_refs:
        if ref.doi and is_valid_doi(ref.doi):
            by_id.setdefault(f"doi:{ref.doi.lower()}", []).append(ref)
        if ref.arxiv_id and is_valid_arxiv_id(ref.arxiv_id):
            by_id.setdefault(f"arxiv:{ref.arxiv_id}", []).append(ref)
    drop: set[str] = set()
    for refs in by_id.values():
        if len(refs) < 2:
            continue
        plausible = [r for r in refs if not artifact_titled(r)]
        if not plausible:
            continue
        for ref in refs:
            if ref.key not in {r.key for r in plausible} and artifact_titled(ref):
                drop.add(ref.key)
    return drop


def plan_reconciliation(
    grobid_refs: Sequence[ParsedReference], s2_refs: Sequence[SourceRef]
) -> Plan:
    """Decide every item of both lists (see the module docstring). Pure: no database, no
    network."""
    id_dup_artifacts = _drop_id_duplicated_artifacts(grobid_refs)
    pairs = pair_references(grobid_refs, s2_refs)
    pair_by_grobid = {p.grobid_key: p for p in pairs}
    pair_by_s2 = {p.s2_index: p for p in pairs}

    plan = Plan(pairs=pairs)
    for grobid_ref in grobid_refs:
        artifact = (
            ArtifactDecision.DROP
            if grobid_ref.key in id_dup_artifacts
            else triage_grobid_reference(grobid_ref)
        )
        pair = pair_by_grobid.get(grobid_ref.key)
        check: ReferenceCheckKind | None = None
        if artifact is ArtifactDecision.DROP:
            check = None
        elif artifact is ArtifactDecision.GRAY:
            # A gray artifact pairs with its S2 counterpart (if any) for the check's candidate.
            check = ReferenceCheckKind.ARTIFACT_CHECK
        elif pair is not None and not pair.agree:
            check = ReferenceCheckKind.PAIR_MISMATCH
        plan.grobid.append(
            GrobidPlanItem(ref=grobid_ref, artifact=artifact, pair=pair, check=check)
        )

    for index, s2_ref in enumerate(s2_refs):
        pair = pair_by_s2.get(index)
        item = S2PlanItem(index=index, ref=s2_ref, pair=pair)
        if s2_ref.ids.is_empty():
            # Id-less S2 entries merge into their GROBID pair; unpaired ones are dropped when
            # the paper was parsed (duplicates of entries GROBID also has, or noise).
            if pair is None or not pair.agree:
                item.drop = True
        else:
            if pair is not None and not pair.agree:
                item.check = ReferenceCheckKind.PAIR_MISMATCH
            elif pair is None and s2_title_is_short_or_venue_like(s2_ref.title):
                item.check = ReferenceCheckKind.LINK_CHECK
        plan.s2.append(item)
    return plan
