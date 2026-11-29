"""Review tests (T20): chunking invariants.

The module documents: "a chunk never exceeds :data:`CHUNK_MAX_TOKENS` estimated tokens
(oversized single sentences are split on word boundaries)". ``_split_oversized`` splits on spaces
only, so a single unbreakable token (a long DNA/protein sequence, a base64 blob, a long URL — all
common in methods sections) is emitted as ONE chunk far above the cap (a 8000-char sequence is
~2000 estimated tokens vs the 750 cap). That breaks the invariant the embedding/LLM steps rely on
for context budgeting.

Expected to FAIL against the current implementation; hard-splitting overlong words on character
boundaries makes them pass. The packing tests are expected to PASS (regression coverage).
"""

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import ParsedSection
from paperz.pipeline.chunking import (
    CHUNK_MAX_TOKENS,
    CHUNK_TARGET_TOKENS,
    build_chunks,
    chunk_text,
    estimate_tokens,
)


def test_unbreakable_token_respects_the_hard_cap() -> None:
    sequence = "ATGC" * 2000  # one 8000-char word, no spaces -> 2000 estimated tokens
    chunks = chunk_text(
        sequence + ".", target_tokens=CHUNK_TARGET_TOKENS, max_tokens=CHUNK_MAX_TOKENS
    )
    assert chunks, "the text must still be chunked"
    for c in chunks:
        assert estimate_tokens(c) <= CHUNK_MAX_TOKENS, (
            f"chunk of {estimate_tokens(c)} tokens exceeds the {CHUNK_MAX_TOKENS} cap"
        )


def test_build_chunks_unbreakable_token_respects_the_hard_cap() -> None:
    section = ParsedSection(
        ordinal=0,
        kind=SectionKind.METHODS,
        heading="Methods",
        text="The primer sequence was " + "ACGT" * 3000 + ".",
        page_from=1,
        page_to=2,
    )
    drafts = build_chunks([section])
    assert drafts
    for d in drafts:
        assert estimate_tokens(d.text) <= CHUNK_MAX_TOKENS


def test_oversized_sentence_is_split_and_text_preserved() -> None:
    text = "word " * 5000  # one sentence, 25k chars
    chunks = chunk_text(
        text.strip(), target_tokens=CHUNK_TARGET_TOKENS, max_tokens=CHUNK_MAX_TOKENS
    )
    assert len(chunks) > 1
    assert all(estimate_tokens(c) <= CHUNK_MAX_TOKENS for c in chunks)
    assert " ".join(chunks) == text.strip()


def test_normal_packing_within_target() -> None:
    text = " ".join(f"Sentence number {i} of the test." for i in range(100))
    chunks = chunk_text(text, target_tokens=CHUNK_TARGET_TOKENS, max_tokens=CHUNK_MAX_TOKENS)
    assert len(chunks) > 1
    assert all(estimate_tokens(c) <= CHUNK_TARGET_TOKENS for c in chunks)
    assert " ".join(chunks) == text
