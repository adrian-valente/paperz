"""Review tests for ``paperz.parsing.client`` (T15): retry/timeout/error classification.

All against respx with a recording sleep — no live GROBID. Most of these lock in behavior
that is already correct (regression guards); they are also the evidence for the
classification tradeoffs discussed in the review (e.g. 500 is permanent).
"""

import httpx
import pytest
import respx

from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.parsing import GrobidRejected, GrobidResult, GrobidUnavailable
from paperz.parsing.client import GrobidHttpClient

BASE = "http://grobid:8070"
VERSION_URL = f"{BASE}/api/version"
PROCESS_URL = f"{BASE}/api/processFulltextDocument"
TEI = '<?xml version="1.0"?><TEI xmlns="http://www.tei-c.org/ns/1.0"><text/></TEI>'
PDF = b"%PDF-1.4 fake pdf bytes"


class SleepLog:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def make_client(**kwargs: object) -> tuple[GrobidHttpClient, SleepLog]:
    sleep = SleepLog()
    client = GrobidHttpClient(BASE, sleep=sleep, rng=lambda lo, hi: (lo + hi) / 2, **kwargs)  # type: ignore[arg-type]
    return client, sleep


def mock_version(router: respx.MockRouter, body: str = "0.9.1") -> None:
    router.get(VERSION_URL).mock(return_value=httpx.Response(200, text=body))


async def test_204_empty_body_is_rejected_permanently() -> None:
    """GROBID answers 204 No Content when it extracts nothing from the input: that is a
    permanent 'cannot parse this file' answer, not something to retry forever."""
    with respx.mock(assert_all_called=False) as router:
        mock_version(router)
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(204)

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidRejected):
            await client.process_fulltext(PDF)
        await client.aclose()
    assert len(calls) == 1
    assert sleep.calls == []


async def test_500_without_bad_input_body_is_retried_then_plain_error() -> None:
    """A transient 500 (no bad-input body) is retried a couple of times in-client; if it
    persists, the client raises GrobidServerError — a plain error that is neither
    GrobidUnavailable (the runner would defer it forever without consuming an attempt) nor
    GrobidRejected (the input may be fine), so the runner's normal attempts + backoff apply."""
    from paperz.parsing.client import MAX_500_RETRIES, GrobidServerError

    with respx.mock(assert_all_called=False) as router:
        mock_version(router)
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(500, text="Internal Server Error")  # no bad-input body

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidServerError) as excinfo:
            await client.process_fulltext(PDF)
        await client.aclose()
    assert not isinstance(excinfo.value, ServiceUnavailable)
    assert not isinstance(excinfo.value, GrobidRejected)
    assert len(calls) == 1 + MAX_500_RETRIES
    assert len(sleep.calls) == MAX_500_RETRIES


async def test_500_then_200_succeeds_after_retry() -> None:
    """A single transient 500 before a success is retried in-client (like 503), so the
    parse succeeds."""
    with respx.mock(assert_all_called=False) as router:
        mock_version(router)
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(500, text="transient OOM")
            return httpx.Response(200, text=TEI)

        router.post(PROCESS_URL).mock(side_effect=process)
        client, _ = make_client()
        result = await client.process_fulltext(PDF)
        await client.aclose()
    assert result.tei == TEI
    assert len(calls) == 2


async def test_500_with_bad_input_body_is_rejected_immediately() -> None:
    """GROBID's 500 for a corrupt/non-PDF input carries a bad-input body (BAD_INPUT_DATA /
    'cannot be processed'): that is a GrobidRejected with no retry."""
    with respx.mock(assert_all_called=False) as router:
        mock_version(router)
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(500, text="BAD_INPUT_DATA: cannot be processed")

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidRejected):
            await client.process_fulltext(PDF)
        await client.aclose()
    assert len(calls) == 1 and sleep.calls == []


async def test_retry_after_value_is_honoured_but_capped() -> None:
    """A huge Retry-After is honoured for the in-client sleep, capped at MAX_RETRY_AFTER_S
    (300 s): an internal service must not make the worker sleep an hour between attempts."""
    from paperz.parsing.client import MAX_RETRY_AFTER_S

    with respx.mock(assert_all_called=False) as router:
        mock_version(router)

        def process(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="busy", headers={"retry-after": "3600"})

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidUnavailable) as excinfo:
            await client.process_fulltext(PDF)
        await client.aclose()
    assert excinfo.value.retry_after_s <= MAX_RETRY_AFTER_S
    assert sleep.calls and all(0 < d <= MAX_RETRY_AFTER_S for d in sleep.calls)


async def test_version_endpoint_500_does_not_block_processing() -> None:
    """A 500 on /api/version is a GrobidRejected internally, swallowed: version becomes None
    and processing proceeds."""
    with respx.mock(assert_all_called=False) as router:
        router.get(VERSION_URL).mock(return_value=httpx.Response(500, text="boom"))
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, text=TEI))
        client, _ = make_client()
        result = await client.process_fulltext(PDF)
        await client.aclose()
    assert result.tei == TEI and result.grobid_version is None


async def test_version_outage_defers_then_next_call_proceeds_without_version() -> None:
    """A persistently-503 /api/version raises GrobidUnavailable (defer) on the first call;
    the fetched-flag is latched, so the next process call skips the version fetch and
    proceeds (version metadata None)."""
    with respx.mock(assert_all_called=False) as router:
        router.get(VERSION_URL).mock(return_value=httpx.Response(503, text="busy"))
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, text=TEI))
        client, _ = make_client()
        with pytest.raises(GrobidUnavailable):
            await client.process_fulltext(PDF)
        result = await client.process_fulltext(PDF)
        await client.aclose()
    assert result.grobid_version is None  # latched: never re-fetched
    assert result.tei == TEI


async def test_version_transient_503_recovers_within_the_same_call() -> None:
    """A single 503 on /api/version is retried in-call (4 attempts), so the version is
    still fetched and attached."""
    with respx.mock(assert_all_called=False) as router:
        state = {"n": 0}

        def version(request: httpx.Request) -> httpx.Response:
            state["n"] += 1
            if state["n"] == 1:
                return httpx.Response(503, text="busy")
            return httpx.Response(200, text='{"version": "0.9.1"}')

        router.get(VERSION_URL).mock(side_effect=version)
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, text=TEI))
        client, _ = make_client()
        result = await client.process_fulltext(PDF)
        await client.aclose()
    assert result.grobid_version == "0.9.1"


async def test_success_response_root_is_tei_xml() -> None:
    """The 200 body must start with '<'; a JSON/text error body with 200 is rejected."""
    with respx.mock(assert_all_called=False) as router:
        mock_version(router)
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, json={"error": "nope"}))
        client, _ = make_client()
        with pytest.raises(GrobidRejected, match="non-XML"):
            await client.process_fulltext(PDF)
        await client.aclose()


def test_grobid_result_carries_parsed_version() -> None:
    assert GrobidResult(tei=TEI, grobid_version="0.9.1").grobid_version == "0.9.1"
