"""Chunking of a parsed paper into ~500-token passages (design §4.2, §6.4 step 4; T20).

The parse step stores the parsed document's sections in ``paper_sections`` and this module turns
them into ``chunks``: passages of roughly :data:`CHUNK_TARGET_TOKENS` tokens that **never span a
section boundary** (each chunk points at its ``section_id``), with page ranges for the reader and
the full-text-search vector ``tsv`` filled by SQL (``to_tsvector('english', text)``). Embeddings
stay NULL — they are T21a's job.

**Token heuristic** (documented, no tokenizer dependency): one token ≈ 4 characters of English
text (:func:`estimate_tokens`), the usual rule of thumb. Chunks are packed greedily over the
section's sentences up to the target; a single sentence larger than
:data:`CHUNK_MAX_TOKENS` is hard-split on word boundaries so no chunk explodes.

**Page ranges:** a chunk's range always *covers its text*: the union of its section's
``page_from``/``page_to`` (the bound on where the chunk's text can appear) and the pages of the
GROBID citation mentions whose sentence falls inside the chunk — so a chunk never gets a range
narrower than its own text (e.g. a single mention page inside a section spanning pages 1-9).
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, func, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.parsing import CitationMention, ParsedSection
from paperz.models.analysis import Chunk

__all__ = [
    "CHUNK_MAX_TOKENS",
    "CHUNK_TARGET_TOKENS",
    "ChunkDraft",
    "build_chunks",
    "chunk_text",
    "estimate_tokens",
    "store_chunks",
]

#: Target size of one chunk, in estimated tokens (design §6.4: "roughly 500 tokens").
CHUNK_TARGET_TOKENS = 500

#: Hard cap: a chunk never exceeds this many estimated tokens (oversized single sentences are
#: split on word boundaries, and a single unbreakable word on character boundaries), so an
#: embedding/LLM call cannot blow up on one passage.
CHUNK_MAX_TOKENS = 750

#: Characters per estimated token (English rule of thumb).
CHARS_PER_TOKEN = 4

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def estimate_tokens(text: str) -> int:
    """Estimated token count of ``text``: ``ceil(len(text) / CHARS_PER_TOKEN)``."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def chunk_text(
    text: str,
    *,
    target_tokens: int = CHUNK_TARGET_TOKENS,
    max_tokens: int = CHUNK_MAX_TOKENS,
) -> list[str]:
    """Split ``text`` into chunks of at most ``max_tokens`` and (when possible) around
    ``target_tokens`` estimated tokens, never splitting inside a sentence unless the sentence
    alone exceeds ``max_tokens``.

    Sentences are split on sentence-final punctuation followed by whitespace; chunks are joined
    with single spaces (the parser already whitespace-collapses section texts).
    """
    sentences = [s for s in _SENTENCE_SPLIT_RE.split(text.strip()) if s]
    chunks: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for sentence in sentences:
        tokens = estimate_tokens(sentence)
        if tokens > max_tokens:
            if current:
                chunks.append(" ".join(current))
                current, current_tokens = [], 0
            chunks.extend(_split_oversized(sentence, max_tokens))
            continue
        if current and current_tokens + tokens > target_tokens:
            chunks.append(" ".join(current))
            current, current_tokens = [sentence], tokens
        else:
            current.append(sentence)
            current_tokens += tokens
    if current:
        chunks.append(" ".join(current))
    return chunks


def _split_oversized(sentence: str, max_tokens: int) -> list[str]:
    """Hard-split one oversized sentence into <= ``max_tokens`` chunks: on word boundaries, and
    on character boundaries for a single word longer than the cap (DNA/protein sequences,
    base64 blobs, long URLs — unbreakable by spaces)."""
    max_chars = max_tokens * CHARS_PER_TOKEN
    words = sentence.split(" ")
    parts: list[str] = []
    current: list[str] = []
    current_chars = 0
    for word in words:
        if len(word) > max_chars:
            # One unbreakable token longer than the cap: flush, then cut the word itself.
            if current:
                parts.append(" ".join(current))
                current, current_chars = [], 0
            parts.extend(word[i : i + max_chars] for i in range(0, len(word), max_chars))
            continue
        if current and current_chars + len(word) + 1 > max_chars:
            parts.append(" ".join(current))
            current, current_chars = [word], len(word)
        else:
            current.append(word)
            current_chars += len(word) + 1
    if current:
        parts.append(" ".join(current))
    return parts


@dataclass(frozen=True)
class ChunkDraft:
    """One chunk to insert, before it gets a row id."""

    ordinal: int
    section_ordinal: int
    text: str
    page_from: int | None
    page_to: int | None


def build_chunks(
    sections: Sequence[ParsedSection],
    *,
    mentions: Sequence[CitationMention] = (),
    target_tokens: int = CHUNK_TARGET_TOKENS,
    max_tokens: int = CHUNK_MAX_TOKENS,
) -> list[ChunkDraft]:
    """Chunk every section, respecting section boundaries. ``ordinal`` is global over the paper
    (0-based, in document order); ``section_ordinal`` links back to the section.

    Page ranges cover the chunk's text: the section's range unioned with the pages of the
    ``mentions`` whose sentence falls inside the chunk.
    """
    drafts: list[ChunkDraft] = []
    ordinal = 0
    for section in sections:
        if not section.text.strip():
            continue
        for piece in chunk_text(section.text, target_tokens=target_tokens, max_tokens=max_tokens):
            page_from, page_to = section.page_from, section.page_to
            pages = [
                m.page
                for m in mentions
                if m.page is not None and m.sentence and m.sentence in piece
            ]
            if pages:
                page_from, page_to = min(pages), max(pages)
            drafts.append(
                ChunkDraft(
                    ordinal=ordinal,
                    section_ordinal=section.ordinal,
                    text=piece,
                    page_from=page_from,
                    page_to=page_to,
                )
            )
            ordinal += 1
    return drafts


async def store_chunks(
    session: AsyncSession,
    paper_id: UUID,
    section_id_by_ordinal: dict[int, UUID],
    drafts: Sequence[ChunkDraft],
) -> int:
    """REPLACE the paper's ``chunks`` with ``drafts`` (idempotent re-parse) and fill ``tsv``
    with ``to_tsvector('english', text)`` in one UPDATE. ``embedding``/``embedding_model`` stay
    NULL (T21a embeds chunks later).

    Returns the number of chunks stored.
    """
    await session.execute(delete(Chunk).where(Chunk.paper_id == paper_id))
    for draft in drafts:
        session.add(
            Chunk(
                paper_id=paper_id,
                section_id=section_id_by_ordinal.get(draft.section_ordinal),
                ordinal=draft.ordinal,
                text=draft.text,
                page_from=draft.page_from,
                page_to=draft.page_to,
            )
        )
    await session.flush()
    # tsv is maintained by SQL (the TSVECTOR type has no Python type): one UPDATE per paper.
    await session.execute(
        update(Chunk)
        .where(Chunk.paper_id == paper_id)
        .values(tsv=func.to_tsvector(text("'english'::regconfig"), Chunk.text))
    )
    await session.flush()
    return len(drafts)
