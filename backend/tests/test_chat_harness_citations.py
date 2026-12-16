"""The citation check's tests (lane C2, harness rule 7): parsing (groups, prefixes, locators,
dashes) and the three statuses against the ledger and the database."""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.chat.harness.citations import check_citations, parse_citation_items
from paperz.chat.harness.ledger import Ledger
from paperz.contracts.chat import (
    CitationStatus,
    Evidence,
    StepRecord,
    ToolCallRecord,
    TranscriptTurn,
    TurnStatus,
)
from paperz.models.papers import Paper
from tests.test_chat_harness_support import PAPER_ID, PAPER_KEY, fake_sessionmaker


def test_parse_single_citation() -> None:
    assert parse_citation_items(f"As shown [@{PAPER_KEY}, p. 4].") == [
        (f"@{PAPER_KEY}, p. 4", PAPER_KEY, 4, 4, True)
    ]


def test_parse_group_splits_items() -> None:
    items = parse_citation_items("See [@a, p. 3; @b] and [@c].")
    assert items == [
        ("@a, p. 3", "a", 3, 3, True),
        ("@b", "b", None, None, False),
        ("@c", "c", None, None, False),
    ]


def test_locator_without_a_comma_is_still_a_locator() -> None:
    assert parse_citation_items("[@k p. 40]") == [("@k p. 40", "k", 40, 40, True)]
    assert parse_citation_items("[@k pp. 4-6]") == [("@k pp. 4-6", "k", 4, 6, True)]


def test_non_citation_brackets_are_ignored() -> None:
    # a Markdown email link (bracket followed by "(") and an @ inside a word are not citations
    assert parse_citation_items("[support@example.com](mailto:support@example.com)") == []
    assert parse_citation_items("W[x@v] is a word") == []
    assert parse_citation_items("see [the docs](https://example.org)") == []


def test_parse_prefix_before_the_at_pandoc_style() -> None:
    assert parse_citation_items("[see @k, p. 4]") == [("see @k, p. 4", "k", 4, 4, True)]
    items = parse_citation_items("[@a; see also @b]")
    assert items == [("@a", "a", None, None, False), ("see also @b", "b", None, None, False)]


def test_parse_page_ranges_with_any_dash_and_page_words() -> None:
    assert parse_citation_items("[@k, pp. 4-6]") == [("@k, pp. 4-6", "k", 4, 6, True)]
    assert parse_citation_items("[@k, pp. 4\u20136]") == [
        ("@k, pp. 4\u20136", "k", 4, 6, True)
    ]  # en dash
    assert parse_citation_items("[@k, pp. 4\u20146]") == [
        ("@k, pp. 4\u20146", "k", 4, 6, True)
    ]  # em dash
    assert parse_citation_items("[@k, pp. 4--6]") == [
        ("@k, pp. 4--6", "k", 4, 6, True)
    ]  # double hyphen
    assert parse_citation_items("[@k, pages 7-8]") == [("@k, pages 7-8", "k", 7, 8, True)]
    assert parse_citation_items("[@k, page 9]") == [("@k, page 9", "k", 9, 9, True)]
    # a reversed range is normalized
    assert parse_citation_items("[@k, pp. 6-4]") == [("@k, pp. 6-4", "k", 4, 6, True)]
    # duplicates are kept by the parser; the check dedups them in the map
    assert len(parse_citation_items("[@k, p. 4] and again [@k, p. 4]")) == 2


def test_unparseable_locators_are_present_but_without_pages() -> None:
    for locator in ["pp. 40, 41", "p. 99a", "p. iv", "section 3", "fig. 2"]:
        items = parse_citation_items(f"[@k, {locator}]")
        assert items == [(f"@k, {locator}", "k", None, None, True)], locator


async def test_check_statuses_against_the_ledger() -> None:
    ledger = Ledger(
        [
            Evidence(
                paper_id=PAPER_ID,
                citation_key=PAPER_KEY,
                page_from=4,
                page_to=6,
                kind="passage",
            )
        ]
    )
    text = (
        f"verified [@{PAPER_KEY}, p. 4] and range [@{PAPER_KEY}, pp. 5-6], "
        f"page_unverified [@{PAPER_KEY}, p. 9], unknown [@nope2021paper, p. 2], "
        f"group [@{PAPER_KEY}, p. 4; @nope2021paper]"
    )
    records = await check_citations(text, ledger, fake_sessionmaker())
    assert set(records) == {
        f"@{PAPER_KEY}, p. 4",
        f"@{PAPER_KEY}, pp. 5-6",
        f"@{PAPER_KEY}, p. 9",
        "@nope2021paper, p. 2",
        "@nope2021paper",
    }
    assert records[f"@{PAPER_KEY}, p. 4"].status is CitationStatus.VERIFIED
    assert records[f"@{PAPER_KEY}, p. 4"].paper_id == PAPER_ID
    assert records[f"@{PAPER_KEY}, pp. 5-6"].status is CitationStatus.VERIFIED
    assert records[f"@{PAPER_KEY}, pp. 5-6"].page_from == 5
    assert records[f"@{PAPER_KEY}, pp. 5-6"].page_to == 6
    assert records[f"@{PAPER_KEY}, p. 9"].status is CitationStatus.PAGE_UNVERIFIED
    assert records[f"@{PAPER_KEY}, p. 9"].paper_id == PAPER_ID
    assert records["@nope2021paper, p. 2"].status is CitationStatus.UNKNOWN
    assert records["@nope2021paper, p. 2"].paper_id is None
    assert records["@nope2021paper"].status is CitationStatus.UNKNOWN
    # a range partially covered is still verified (overlap); a bare key needs no page
    records2 = await check_citations(
        f"[@{PAPER_KEY}, pp. 6-9] and [@{PAPER_KEY}] and [see @{PAPER_KEY}, p. 5]",
        ledger,
        fake_sessionmaker(),
    )
    assert records2[f"@{PAPER_KEY}, pp. 6-9"].status is CitationStatus.VERIFIED
    assert records2[f"@{PAPER_KEY}"].status is CitationStatus.VERIFIED
    assert records2[f"see @{PAPER_KEY}, p. 5"].status is CitationStatus.VERIFIED
    assert records2[f"see @{PAPER_KEY}, p. 5"].citation_key == PAPER_KEY


async def test_unparseable_locators_are_never_verified() -> None:
    ledger = Ledger(
        [
            Evidence(
                paper_id=PAPER_ID,
                citation_key=PAPER_KEY,
                page_from=4,
                page_to=6,
                kind="passage",
            )
        ]
    )
    text = (
        f"[@{PAPER_KEY}, pp. 40--60] [@{PAPER_KEY}, pp. 40, 41] [@{PAPER_KEY}, p. 99a] "
        f"[@{PAPER_KEY}, p. iv] [@{PAPER_KEY}, section 3] [@{PAPER_KEY}, fig. 2] "
        f"[@{PAPER_KEY}, pp. 6-4]"
    )
    records = await check_citations(text, ledger, fake_sessionmaker())
    for written in [
        f"@{PAPER_KEY}, pp. 40--60",
        f"@{PAPER_KEY}, pp. 40, 41",
        f"@{PAPER_KEY}, p. 99a",
        f"@{PAPER_KEY}, p. iv",
        f"@{PAPER_KEY}, section 3",
        f"@{PAPER_KEY}, fig. 2",
    ]:
        assert records[written].status is CitationStatus.PAGE_UNVERIFIED, written
        assert records[written].paper_id == PAPER_ID
    # the reversed range was normalized to 4-6 and is covered
    assert records[f"@{PAPER_KEY}, pp. 6-4"].status is CitationStatus.VERIFIED
    assert (
        records[f"@{PAPER_KEY}, pp. 6-4"].page_from,
        records[f"@{PAPER_KEY}, pp. 6-4"].page_to,
    ) == (4, 6)


@pytest.mark.db
async def test_page_unverified_resolves_a_known_paper_from_the_database(
    db_session: AsyncSession,
) -> None:
    db_paper = Paper(
        title="A known library paper",
        citation_key="known2022paper",
        in_library=True,
    )
    db_session.add(db_paper)
    await db_session.flush()
    assert db_session.bind is not None
    sm = async_sessionmaker(
        bind=db_session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    ledger = Ledger()
    records = await check_citations("[@known2022paper, p. 3] and [@ghost2023paper]", ledger, sm)
    assert records["@known2022paper, p. 3"].status is CitationStatus.PAGE_UNVERIFIED
    assert records["@known2022paper, p. 3"].paper_id == db_paper.id
    assert records["@ghost2023paper"].status is CitationStatus.UNKNOWN
    assert records["@ghost2023paper"].paper_id is None


async def test_only_text_carrying_evidence_verifies_a_page() -> None:
    outline_only = Ledger(
        [
            Evidence(
                paper_id=PAPER_ID,
                citation_key=PAPER_KEY,
                page_from=1,
                page_to=12,
                kind="outline",  # a get_outline result: the pages of every section
            )
        ]
    )
    records = await check_citations(
        f"[@{PAPER_KEY}, p. 5] and [@{PAPER_KEY}]", outline_only, fake_sessionmaker()
    )
    # the outline makes the key known, but never verifies a page
    assert records[f"@{PAPER_KEY}, p. 5"].status is CitationStatus.PAGE_UNVERIFIED
    assert records[f"@{PAPER_KEY}, p. 5"].paper_id == PAPER_ID
    assert records[f"@{PAPER_KEY}"].status is CitationStatus.VERIFIED  # the bare key is verified
    # after a passage on p. 5 was returned, the page is verified
    with_passage = Ledger(
        [
            Evidence(
                paper_id=PAPER_ID,
                citation_key=PAPER_KEY,
                page_from=1,
                page_to=12,
                kind="outline",
            ),
            Evidence(
                paper_id=PAPER_ID,
                citation_key=PAPER_KEY,
                page_from=5,
                page_to=5,
                kind="passage",
            ),
        ]
    )
    records2 = await check_citations(f"[@{PAPER_KEY}, p. 5]", with_passage, fake_sessionmaker())
    assert records2[f"@{PAPER_KEY}, p. 5"].status is CitationStatus.VERIFIED
    # paper / notes evidence behaves like outline: key known, page not verified
    for kind in ("paper", "notes"):
        ledger = Ledger(
            [Evidence(paper_id=PAPER_ID, citation_key=PAPER_KEY, page_from=1, page_to=9, kind=kind)]
        )
        records3 = await check_citations(f"[@{PAPER_KEY}, p. 5]", ledger, fake_sessionmaker())
        assert records3[f"@{PAPER_KEY}, p. 5"].status is CitationStatus.PAGE_UNVERIFIED


async def test_ledger_from_transcript_collects_the_evidence_of_earlier_turns() -> None:
    turn = TranscriptTurn(
        turn_id=uuid.uuid4(),
        user_content="q",
        assistant_content="a",
        status=TurnStatus.COMPLETED,
        steps=[
            StepRecord(
                step=1,
                tool_calls=[
                    ToolCallRecord(
                        call_id="c1",
                        tool_name="read_paper",
                        arguments={"paper": PAPER_KEY},
                        result={"text": "..."},
                        evidence=[
                            Evidence(
                                paper_id=PAPER_ID,
                                citation_key=PAPER_KEY,
                                page_from=4,
                                page_to=6,
                                kind="passage",
                            )
                        ],
                    )
                ],
            )
        ],
    )
    ledger = Ledger.from_transcript([turn])
    assert ledger.keys() == {PAPER_KEY}
    assert ledger.paper_id_for_key(PAPER_KEY) == PAPER_ID
    assert ledger.covers(PAPER_KEY, 5, 5)
    assert not ledger.covers(PAPER_KEY, 7, 7)
    assert not ledger.covers("other", None, None)
