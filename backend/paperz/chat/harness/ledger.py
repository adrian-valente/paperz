"""The evidence ledger (harness rule 7): everything the tools of a conversation returned to the
model, kept as :class:`~paperz.contracts.chat.Evidence` so the citation check can verify the
``[@key, p. N]`` citations of an answer against what was actually shown.

The ledger of a turn is loaded from the stored transcript (the finished turns before it) and
extended with the results of the current turn as they arrive.
"""

from collections.abc import Iterable, Sequence
from uuid import UUID

from paperz.contracts.chat import Evidence, TranscriptTurn

__all__ = ["PAGE_VERIFYING_KINDS", "Ledger"]

#: The evidence kinds that carry actual text and may therefore verify a cited page. Evidence of
#: kind ``outline`` (a get_outline result carries the pages of every section), ``paper`` and
#: ``notes`` makes the key known (a cited page there is ``page_unverified``, not ``unknown``) but
#: never verifies a page.
PAGE_VERIFYING_KINDS = frozenset({"passage", "references", "citing", "annotations", "figures"})


class Ledger:
    """The evidence of one conversation: the tool results of the earlier turns plus the current
    one. Lookups are by citation key (a citation names a key, never a paper id)."""

    def __init__(self, evidence: Iterable[Evidence] = ()) -> None:
        self._evidence: list[Evidence] = list(evidence)

    @classmethod
    def from_transcript(cls, turns: Sequence[TranscriptTurn]) -> "Ledger":
        """A ledger over the tool results of the given (finished) turns."""
        evidence: list[Evidence] = []
        for turn in turns:
            for step in turn.steps:
                for call in step.tool_calls:
                    evidence.extend(call.evidence)
        return cls(evidence)

    def add(self, evidence: Iterable[Evidence]) -> None:
        """Record the evidence of one tool result of the current turn."""
        self._evidence.extend(evidence)

    @property
    def evidence(self) -> list[Evidence]:
        return list(self._evidence)

    def keys(self) -> set[str]:
        """Every citation key some tool returned in this conversation."""
        return {ev.citation_key for ev in self._evidence if ev.citation_key is not None}

    def paper_id_for_key(self, key: str) -> UUID | None:
        """The paper id of a key the ledger knows (``None`` when no evidence carried the key)."""
        for ev in self._evidence:
            if ev.citation_key == key:
                return ev.paper_id
        return None

    def covers(self, key: str, page_from: int | None, page_to: int | None) -> bool:
        """Whether the ledger returned this key with the given page range.

        Without pages, any evidence carrying the key verifies it. With pages, only evidence of a
        text-carrying kind (:data:`PAGE_VERIFYING_KINDS`) whose range covers them does: a single
        page ``N`` is covered when an evidence range contains ``N``; a cited range ``N-M`` is
        verified when an evidence range overlaps it.
        """
        if page_from is None:
            return any(ev.citation_key == key for ev in self._evidence)
        if page_to is None:
            page_to = page_from
        for ev in self._evidence:
            if ev.citation_key != key or ev.page_from is None:
                continue
            if ev.kind not in PAGE_VERIFYING_KINDS:
                continue
            ev_to = ev.page_to if ev.page_to is not None else ev.page_from
            if ev.page_from <= page_to and ev_to >= page_from:
                return True
        return False
