"""The one effective-label rule (design §3 "human overrides win", §9.5 merges; sprint 4 T48).

A ``(paper, label)`` pair is **effective** when it has a non-rejected ``paper_labels`` row and
**no** rejected row for the same pair: a human removal writes ``source = human, rejected = true``
next to the kept LLM row, so the pair counts as removed and the LLM never re-adds it. A label
merged into another (``labels.merged_into``, followed transitively) counts as its merge target.

This module is the single implementation of that rule, as pure SQL building blocks (nothing here
executes a query):

- :func:`effective_row` — the predicate for one ``paper_labels`` row (pass the class or an alias);
- :func:`merged_label_ids` — ``PaperLabel.label_id IN (label_id plus everything merged into it,
  recursively)``;
- :func:`papers_with_label` — a ``papers`` filter: carries the label effectively, merged labels
  included;
- :func:`effective_label_pairs` — a ``SELECT (paper_id, label_id)`` of the effective pairs of the
  given papers, each label resolved to its merge target.

Callers: :mod:`paperz.labels.service` (the library label/pool filters, chips and counts),
:mod:`paperz.reviews.queries` (the review build inputs) and :mod:`paperz.graph.local` (the graph
node label ids). The search label filter (T44) uses the same module.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Select

from paperz.models.labels import Label, PaperLabel
from paperz.models.papers import Paper

__all__ = [
    "effective_label_pairs",
    "effective_row",
    "merged_label_ids",
    "papers_with_label",
]


def effective_row(row: Any = PaperLabel) -> ColumnElement[bool]:
    """The predicate for one ``paper_labels`` row: the row is effective when it is not rejected
    itself **and** no rejected row exists for the same (paper, label) pair (only human removals
    set ``rejected``). Combine with the row's own ``label_id``/``paper_id`` filters at the call
    site."""
    rejected = aliased(PaperLabel, name="pl_rejected")
    return and_(
        row.rejected.is_(False),
        ~select(1)
        .select_from(rejected)
        .where(
            rejected.paper_id == row.paper_id,
            rejected.label_id == row.label_id,
            rejected.rejected.is_(True),
        )
        .exists(),
    )


def merged_label_ids(label_id: UUID) -> ColumnElement[bool]:
    """``PaperLabel.label_id IN (… )``: ``label_id`` plus every label merged into it
    (transitively) — the labels whose rows count for ``label_id``. A merge repoints both the
    ``paper_labels`` rows and the ``merged_into`` pointers, so the chain is normally one hop; the
    recursion keeps the filter correct for any chain."""
    merged = (
        select(Label.id.label("label_id"))
        .where(Label.id == label_id)
        .cte(name="merged_labels", recursive=True)
    )
    merged = merged.union(select(Label.id).where(Label.merged_into == merged.c.label_id))
    return PaperLabel.label_id.in_(select(merged.c.label_id))


def papers_with_label(label_id: UUID) -> ColumnElement[bool]:
    """A filter on ``papers`` (``WHERE papers_with_label(id)``): the paper carries ``label_id``
    effectively — a non-rejected row with no rejected sibling, on ``label_id`` or on any label
    merged into it."""
    return (
        select(1)
        .select_from(PaperLabel)
        .where(PaperLabel.paper_id == Paper.id, merged_label_ids(label_id), effective_row())
        .exists()
    )


def effective_label_pairs(paper_ids: Sequence[UUID]) -> Select[Any]:
    """A ``SELECT paper_id, label_id`` (distinct) of the effective (paper, label) pairs among
    ``paper_ids``, each label resolved to its **merge target**: ``labels.merged_into`` is followed
    transitively, so a label merged into another counts as the target (a merge repoints the
    pointers, so the chain is normally one hop). Execute it and group by ``paper_id``."""
    ids = list(paper_ids)
    # walk(label_id, target_id): every label of the given papers' rows, extended along merged_into
    # until the target is no longer merged; the terminal row of each label is its final target.
    walk = (
        select(Label.id.label("label_id"), Label.id.label("target_id"))
        .where(Label.id.in_(select(PaperLabel.label_id).where(PaperLabel.paper_id.in_(ids))))
        .cte(name="label_target", recursive=True)
    )
    walk = walk.union(
        select(walk.c.label_id, Label.merged_into.label("target_id"))
        .join(Label, Label.id == walk.c.target_id)
        .where(Label.merged_into.is_not(None))
    )
    roots = (
        select(walk.c.label_id, walk.c.target_id)
        .where(
            ~select(1)
            .select_from(Label)
            .where(Label.id == walk.c.target_id, Label.merged_into.is_not(None))
            .exists()
        )
        .subquery("label_root")
    )
    return (
        select(PaperLabel.paper_id, roots.c.target_id.label("label_id"))
        .join(roots, roots.c.label_id == PaperLabel.label_id)
        .where(PaperLabel.paper_id.in_(ids), effective_row())
        .distinct()
    )
