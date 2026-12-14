"""Candidate labels for the one ``label_paper`` call of a paper, and name resolution
(design §6.5c; follow-up round 2026-12-14: one library-wide vocabulary, no pools).

- :func:`load_labels` / :func:`load_aliases` are the plain ``SELECT`` loaders (no row locks — they
  run before the LLM call). Every non-merged label is a candidate, **including labels created by
  hand**.
- :func:`select_candidates` implements the candidate union: the union, without repeats and in
  this order, of (1) the top-``labels.top_k`` labels by cosine similarity between the paper
  embedding (the ``papers.embedding`` row when it was produced by the current embed model, else a
  fresh embedding of title + abstract) and the label embeddings, (2) the labels whose normalized
  name or alias occurs as whole words in the paper's title, abstract, TL;DR or contributions, and
  (3) the top-``labels.top_k`` most used labels (non-rejected ``paper_labels`` count on **library**
  papers). While the vocabulary has at most ``top_k`` labels, **all** of them are sent, closest
  first.
- :func:`build_name_index` / :func:`resolve_label_name` (re-exported from
  :mod:`paperz.labels.dedup`) map an LLM-returned name back to a label: case/whitespace-insensitive
  exact match on candidate names **and** aliases, following ``merged_into`` chains to the surviving
  label (design §9.5).
"""

import re
from collections.abc import Awaitable, Callable, Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.llm import LlmClient
from paperz.labels.dedup import (
    build_name_index,
    cosine_similarity,
    ensure_label_embeddings,
    resolve_label_name,
)
from paperz.llm.defaults.labels import LabelCandidate
from paperz.models.labels import Label, LabelAlias, PaperLabel
from paperz.models.papers import Paper

__all__ = [
    "build_name_index",
    "label_aliases_by_id",
    "load_aliases",
    "load_labels",
    "normalize_match_text",
    "paper_text_for_embedding",
    "resolve_label_name",
    "select_candidates",
    "text_matched_labels",
]


async def load_labels(session: AsyncSession, *, include_merged: bool = False) -> list[Label]:
    """The vocabulary's labels, ordered by name. Merged labels (``merged_into`` set) are excluded
    unless ``include_merged`` — they are not candidates, but their names/aliases still resolve
    through the merge chain."""
    stmt = select(Label)
    if not include_merged:
        stmt = stmt.where(Label.merged_into.is_(None))
    rows = (await session.execute(stmt.order_by(Label.name, Label.id))).scalars()
    return list(rows.all())


async def load_aliases(session: AsyncSession) -> list[LabelAlias]:
    """All ``label_aliases`` rows, ordered by alias."""
    rows = (
        await session.execute(select(LabelAlias).order_by(LabelAlias.alias, LabelAlias.id))
    ).scalars()
    return list(rows.all())


def label_aliases_by_id(aliases: Sequence[LabelAlias]) -> dict[UUID, tuple[str, ...]]:
    """``{label_id: (alias, ...)}`` for the candidate views."""
    out: dict[UUID, list[str]] = {}
    for alias in aliases:
        out.setdefault(alias.label_id, []).append(alias.alias)
    return {label_id: tuple(values) for label_id, values in out.items()}


def paper_text_for_embedding(paper: Paper, abstract: str) -> str:
    """The text embedded for candidate ranking when the paper has no usable ``papers.embedding``
    row: title + abstract (design §6.5c)."""
    return "\n\n".join(part for part in (paper.title or "", abstract) if part)


#: Characters treated as word separators when matching label names in paper text (hyphens,
#: underscores and repeated spaces all count as one space).
_SEPARATOR_RE = re.compile(r"[-_\s]+")


def normalize_match_text(text: str, *, lower: bool = True) -> str:
    """Normalize a text for whole-word label matching: hyphens, underscores and whitespace runs
    become one space, the result is stripped (and lowercased unless ``lower`` is false)."""
    normalized = _SEPARATOR_RE.sub(" ", text).strip()
    return normalized.lower() if lower else normalized


def _whole_word_pattern(name: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])")


def _name_occurs_as_whole_words(
    name: str, texts_ci: Sequence[str], texts_cs: Sequence[str]
) -> bool:
    """Whether ``name`` occurs as whole words in any of the paper texts. Case-insensitive, except
    names of 3 characters or fewer, which match case-sensitively (a short name like ``RNN`` must
    not match ``rnn``)."""
    normalized = normalize_match_text(name, lower=False)
    if not normalized:
        return False
    if len(normalized) <= 3:
        pattern = _whole_word_pattern(normalized)
        return any(pattern.search(text) for text in texts_cs)
    pattern = _whole_word_pattern(normalized.lower())
    return any(pattern.search(text) for text in texts_ci)


def text_matched_labels(
    labels: Sequence[Label],
    aliases: Sequence[LabelAlias],
    paper_texts: Sequence[str],
) -> list[Label]:
    """The labels (of ``labels``) whose normalized name **or alias** occurs as whole words in the
    paper's texts (title, abstract, TL;DR, contributions), ordered by name. Matching is
    case-insensitive; hyphens, underscores and repeated spaces count as one space; names of 3
    characters or fewer match case-sensitively."""
    texts_ci = [normalize_match_text(t) for t in paper_texts if t and t.strip()]
    texts_cs = [normalize_match_text(t, lower=False) for t in paper_texts if t and t.strip()]
    if not texts_ci:
        return []
    aliases_by_id = label_aliases_by_id(aliases)
    matched: list[Label] = []
    for label in labels:
        names = [label.name, *aliases_by_id.get(label.id, ())]
        if any(_name_occurs_as_whole_words(name, texts_ci, texts_cs) for name in names):
            matched.append(label)
    matched.sort(key=lambda label: (label.name.lower(), label.id))
    return matched


async def _most_used_labels(
    session: AsyncSession, labels: Sequence[Label], top_k: int
) -> list[Label]:
    """The top-``top_k`` most used labels of ``labels`` — non-rejected ``paper_labels`` rows on
    **library** papers, most used first (then name, id)."""
    if not labels:
        return []
    rows = (
        await session.execute(
            select(PaperLabel.label_id, func.count().label("uses"))
            .join(Paper, Paper.id == PaperLabel.paper_id)
            .where(PaperLabel.label_id.in_([label.id for label in labels]))
            .where(PaperLabel.rejected.is_(False), Paper.in_library.is_(True))
            .group_by(PaperLabel.label_id)
        )
    ).all()
    usage = {row.label_id: int(row.uses) for row in rows}
    by_id = {label.id: label for label in labels}
    most_used = [by_id[label_id] for label_id in usage if label_id in by_id]
    most_used.sort(key=lambda label: (-usage[label.id], label.name.lower(), str(label.id)))
    return most_used[:top_k]


async def select_candidates(
    session: AsyncSession,
    *,
    labels: Sequence[Label],
    aliases: Sequence[LabelAlias],
    llm: LlmClient,
    embed_model: str,
    paper_embedding: Callable[[], Awaitable[list[float] | None]],
    top_k: int,
    paper_texts: Sequence[str],
) -> tuple[LabelCandidate, ...]:
    """The candidate labels of the vocabulary sent to the one ``label_paper`` call.

    While the vocabulary has at most ``top_k`` labels, **all** of them are sent, closest first
    (by cosine similarity to the paper embedding; labels without an embedding sort last, by
    name). A larger vocabulary sends the union, without repeats and in this order: (1) the
    top-``top_k`` by cosine similarity, (2) the whole-word text matches
    (:func:`text_matched_labels`), (3) the top-``top_k`` most used labels."""
    aliases_by_id = label_aliases_by_id(aliases)

    def view(label: Label) -> LabelCandidate:
        return LabelCandidate(
            name=label.name,
            description=label.description or "",
            aliases=aliases_by_id.get(label.id, ()),
        )

    if len(labels) <= top_k:
        await ensure_label_embeddings(session, llm, list(labels), embed_model=embed_model)
        embedding = await paper_embedding()
        ranked = sorted(
            labels,
            key=lambda label: (
                -cosine_similarity(embedding, label.embedding or [])
                if embedding is not None and label.embedding is not None
                else float("inf"),
                label.name.lower(),
                str(label.id),
            ),
        )
        return tuple(view(label) for label in ranked)

    await ensure_label_embeddings(session, llm, list(labels), embed_model=embed_model)
    embedding = await paper_embedding()
    by_similarity: list[Label] = list(labels)
    if embedding is not None:
        by_similarity = sorted(
            (label for label in labels if label.embedding is not None),
            key=lambda label: (
                -cosine_similarity(embedding, label.embedding or []),
                label.name.lower(),
                str(label.id),
            ),
        )
    selected: list[Label] = list(by_similarity[:top_k])
    selected_ids = {label.id for label in selected}
    for label in text_matched_labels(labels, aliases, paper_texts):
        if label.id not in selected_ids:
            selected.append(label)
            selected_ids.add(label.id)
    for label in await _most_used_labels(session, labels, top_k):
        if label.id not in selected_ids:
            selected.append(label)
            selected_ids.add(label.id)
    return tuple(view(label) for label in selected)
