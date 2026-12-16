"""The citation check (harness rule 7): parse every ``[@…]`` group of an answer and check each
item against the conversation's :class:`~paperz.chat.harness.ledger.Ledger` and the database.

Parsing extends :mod:`paperz.reviews.citations` (its bracket groups, semicolon-separated) with
Pandoc-style prefixes (``[see @key, p. 4]``) and locators: ``[@key]``, ``[@key, p. 4]``,
``[@key, pp. 4-6]`` (a hyphen, ``--``, an en dash or an em dash; ``p.``/``pp.``/``page``/``pages``).
The citation key of an item is its ``@``-token; the map key is the item as written inside the
brackets, without them and trimmed (``"@devlin2019bert, p. 4"``), exactly as
:class:`CitationsFrame` documents.

A locator that is present but does not parse (``pp. 40, 41``, ``p. 99a``, ``p. iv``,
``section 3``, ``fig. 2``) never verifies a page: the item is ``page_unverified`` when the paper is
known and ``unknown`` otherwise. Reversed ranges (``pp. 6-4``) are normalized.
"""

import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.chat.harness.ledger import Ledger
from paperz.contracts.chat import CitationRecord, CitationStatus
from paperz.models.papers import Paper

__all__ = [
    "CHAT_CITATION_RE",
    "CITATION_LOCATOR_RE",
    "check_citations",
    "parse_citation_items",
]

#: One citation group: brackets containing an ``@`` that starts an item or follows whitespace
#: (so ``W[x@v]`` is not a citation), and not immediately followed by ``(`` (a Markdown link).
CHAT_CITATION_RE = re.compile(r"\[([^\[\]]*@([^\[\]]+))\](?!\()")

#: The ``@``-token of an item: the citation key (at the item's start or after whitespace).
_AT_TOKEN_RE = re.compile(r"(?:^|\s)@([^\s,;\]]+)")

#: One item's locator: ``p. 4``, ``pp. 4-6``, ``pp. 4--6``, ``pages 4-6`` (any dash).
CITATION_LOCATOR_RE = re.compile(
    r"^(?:pp?|pages?)\.?\s*(\d+)\s*(?:(?:--|[-\u2013\u2014])\s*(\d+))?$",
    re.IGNORECASE,
)


def _parse_item(written: str) -> tuple[str, int | None, int | None, bool]:
    """One citation as written: ``(key, page_from, page_to, locator_present)``.

    ``page_from``/``page_to`` are ``None`` without a locator; a single page gives ``(N, N)`` and a
    reversed range is normalized. Any non-empty remainder after the key is a locator (the comma is
    optional), parsed or not: ``locator_present`` is ``True`` whenever a locator follows the key.
    """
    token = _AT_TOKEN_RE.search(written)
    if token is None:
        return "", None, None, False
    key = token.group(1)
    rest = written[token.end() :]
    locator = rest[1:].strip() if rest.startswith(",") else rest.strip()
    page_from: int | None = None
    page_to: int | None = None
    if not locator:
        return key, None, None, False
    match = CITATION_LOCATOR_RE.match(locator)
    if match is None:
        return key, None, None, True
    page_from = int(match.group(1))
    page_to = int(match.group(2)) if match.group(2) is not None else page_from
    if page_to < page_from:
        page_from, page_to = page_to, page_from
    return key, page_from, page_to, True


def parse_citation_items(text: str) -> list[tuple[str, str, int | None, int | None, bool]]:
    """Every citation item of ``text``: ``(written, key, page_from, page_to, locator_present)``, in
    order of appearance, duplicates kept. ``written`` is the item as written inside the
    brackets, trimmed."""
    items: list[tuple[str, str, int | None, int | None, bool]] = []
    for match in CHAT_CITATION_RE.finditer(text):
        for raw in match.group(1).split(";"):
            written = raw.strip()
            if not written:
                continue
            key, page_from, page_to, locator_present = _parse_item(written)
            if not key:
                continue  # no @-token at an item start or after whitespace: not a citation
            items.append((written, key, page_from, page_to, locator_present))
    return items


async def _known_paper_id(sessionmaker: async_sessionmaker[AsyncSession], key: str) -> UUID | None:
    """The paper a citation key names, looked up with a short session (``None`` when unknown)."""
    async with sessionmaker.begin() as session:
        return (
            await session.execute(select(Paper.id).where(Paper.citation_key == key))
        ).scalar_one_or_none()


async def check_citations(
    text: str,
    ledger: Ledger,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> dict[str, CitationRecord]:
    """Check every citation of ``text`` against the ledger and the database.

    Returns the map keyed by the citation as written (``"@key, p. 4"``):
    - ``verified``: the ledger returned the key with the page (or range overlap); a citation without
      a locator is verified by the key alone;
    - ``page_unverified``: a paper paperz knows (the ledger or the database), but no returned page
      covers the citation (a present locator that does not parse never verifies);
    - ``unknown``: not a paper paperz knows.
    """
    records: dict[str, CitationRecord] = {}
    for written, key, page_from, page_to, locator_present in parse_citation_items(text):
        if written in records or not key:
            continue
        if locator_present and page_from is None:
            verified = False  # an unparseable locator never verifies a page
        else:
            verified = ledger.covers(key, page_from, page_to)
        if verified:
            status = CitationStatus.VERIFIED
            paper_id = ledger.paper_id_for_key(key)
        else:
            paper_id = ledger.paper_id_for_key(key)
            if paper_id is None:
                paper_id = await _known_paper_id(sessionmaker, key)
            status = (
                CitationStatus.PAGE_UNVERIFIED if paper_id is not None else CitationStatus.UNKNOWN
            )
        records[written] = CitationRecord(
            citation_key=key,
            paper_id=paper_id,
            page_from=page_from,
            page_to=page_to,
            status=status,
        )
    return records
