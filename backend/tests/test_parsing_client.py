"""Tests for ``paperz.parsing.client.GrobidHttpClient`` (T15). Everything runs against respx with
a recording sleep and a deterministic rng — no live GROBID, no real waiting."""

import httpx
import pytest
import respx

from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.parsing import GrobidRejected, GrobidUnavailable
from paperz.core.settings import Settings
from paperz.devtools.record_grobid import _slug
from paperz.parsing.client import (
    BASE_DELAY_S,
    MAX_500_RETRIES,
    MAX_ATTEMPTS,
    MIN_RETRY_AFTER_S,
    GrobidHttpClient,
    GrobidServerError,
    _parse_version_body,
    build_grobid_client,
)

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


def mid_rng(lo: float, hi: float) -> float:
    return (lo + hi) / 2


def make_client(**kwargs: object) -> tuple[GrobidHttpClient, SleepLog]:
    sleep = SleepLog()
    client = GrobidHttpClient(BASE, sleep=sleep, rng=mid_rng, **kwargs)  # type: ignore[arg-type]
    return client, sleep


def version_route(
    router: respx.MockRouter, calls: list[httpx.Request], body: str = "0.9.1"
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, text=body)

    router.get(VERSION_URL).mock(side_effect=handler)


async def test_process_fulltext_success_and_form_fields() -> None:
    with respx.mock(assert_all_called=False) as router:
        version_calls: list[httpx.Request] = []
        version_route(router, version_calls)
        process_calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            process_calls.append(request)
            return httpx.Response(200, text=TEI, headers={"content-type": "application/xml"})

        router.post(PROCESS_URL).mock(side_effect=process)
        client, _ = make_client()
        result = await client.process_fulltext(PDF)
        # The version is cached: a second call does not re-fetch it.
        result2 = await client.process_fulltext(PDF)
        await client.aclose()

    assert result.tei == TEI and result.grobid_version == "0.9.1"
    assert result2.grobid_version == "0.9.1"
    assert len(version_calls) == 1
    assert len(process_calls) == 2

    request = process_calls[0]
    assert request.method == "POST"
    content_type = request.headers["content-type"]
    assert content_type.startswith("multipart/form-data")
    body = request.content
    # The PDF travels in the "input" file field.
    assert b'name="input"; filename="paper.pdf"' in body
    assert b"application/pdf" in body
    assert PDF in body
    # Consolidation off, sentence segmentation on.
    assert b'name="consolidateHeader"\r\n\r\n0' in body
    assert b'name="consolidateCitations"\r\n\r\n0' in body
    assert b'name="segmentSentences"\r\n\r\n1' in body
    # teiCoordinates is repeated for s, ref and head.
    assert body.count(b'name="teiCoordinates"') == 3
    for element in (b"\r\n\r\ns", b"\r\n\r\nref", b"\r\n\r\nhead"):
        assert b'name="teiCoordinates"' + element in body


async def test_503_then_success_retries_with_backoff() -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) <= 2:
                return httpx.Response(503, text="Service unavailable: header processing")
            return httpx.Response(200, text=TEI)

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        result = await client.process_fulltext(PDF)
        await client.aclose()

    assert result.tei == TEI
    assert len(calls) == 3
    # Exponential backoff with the deterministic mid-jitter rng: attempt 1 -> 1s, 2 -> 2s.
    assert sleep.calls == [BASE_DELAY_S / 2, BASE_DELAY_S]


async def test_503_exhausted_becomes_grobid_unavailable() -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(503, text="busy")

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidUnavailable) as excinfo:
            await client.process_fulltext(PDF)
        await client.aclose()

    exc = excinfo.value
    assert isinstance(exc, ServiceUnavailable)  # the runner defers on this
    assert exc.retry_after_s >= MIN_RETRY_AFTER_S
    assert "503" in str(exc)
    assert len(calls) == MAX_ATTEMPTS
    assert len(sleep.calls) == MAX_ATTEMPTS - 1


async def test_retry_after_header_is_honoured() -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])

        def process(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="busy", headers={"retry-after": "120"})

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidUnavailable) as excinfo:
            await client.process_fulltext(PDF)
        await client.aclose()

    assert excinfo.value.retry_after_s >= 120
    # The wait between attempts is the Retry-After value, not the computed backoff.
    assert all(d >= 120 for d in sleep.calls)


async def test_retry_after_is_capped_for_the_in_client_sleep() -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])

        def process(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="busy", headers={"retry-after": "3600"})

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidUnavailable) as excinfo:
            await client.process_fulltext(PDF)
        await client.aclose()

    assert sleep.calls and all(d <= 300 for d in sleep.calls)  # capped at MAX_RETRY_AFTER_S
    assert 30 <= excinfo.value.retry_after_s <= 300


async def test_500_without_bad_input_body_is_retried_then_plain_error() -> None:
    """A transient 500 (no bad-input body) is retried a couple of times in-client; if it
    persists the client raises GrobidServerError — a plain error, neither GrobidUnavailable
    (which would defer forever without consuming an attempt) nor GrobidRejected (the input may
    be fine), so the runner's normal attempts + backoff apply."""
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(500, text="Internal Server Error: OOM")

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidServerError) as excinfo:
            await client.process_fulltext(PDF)
        await client.aclose()

    assert not isinstance(excinfo.value, ServiceUnavailable)
    assert not isinstance(excinfo.value, GrobidRejected)
    assert "500" in str(excinfo.value)
    assert len(calls) == 1 + MAX_500_RETRIES  # initial try + a couple of retries
    assert len(sleep.calls) == MAX_500_RETRIES


async def test_500_then_200_succeeds() -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(500, text="transient OOM")
            return httpx.Response(200, text=TEI)

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        result = await client.process_fulltext(PDF)
        await client.aclose()

    assert result.tei == TEI
    assert len(calls) == 2 and len(sleep.calls) == 1


@pytest.mark.parametrize(
    "body",
    ["BAD_INPUT_DATA", "Cannot process PDF: corrupt stream", "not a valid pdf file"],
)
async def test_500_with_bad_input_body_is_rejected_immediately(body: str) -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(500, text=body)

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidRejected):
            await client.process_fulltext(PDF)
        await client.aclose()

    assert len(calls) == 1 and sleep.calls == []  # no retry on a bad-input 500


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
async def test_transport_errors_and_timeouts_become_unavailable(error: httpx.HTTPError) -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            raise error

        router.post(PROCESS_URL).mock(side_effect=process)
        client, _ = make_client()
        with pytest.raises(GrobidUnavailable):
            await client.process_fulltext(PDF)
        await client.aclose()
    assert len(calls) == MAX_ATTEMPTS


@pytest.mark.parametrize("status", [400, 404, 413, 415, 422])
async def test_bad_input_is_rejected_without_retry(status: int) -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        calls: list[httpx.Request] = []

        def process(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(status, text="cannot process this PDF")

        router.post(PROCESS_URL).mock(side_effect=process)
        client, sleep = make_client()
        with pytest.raises(GrobidRejected) as excinfo:
            await client.process_fulltext(PDF)
        await client.aclose()

    assert not isinstance(excinfo.value, ServiceUnavailable)  # permanent: the item fails
    assert str(status) in str(excinfo.value)
    assert "cannot process this PDF" in str(excinfo.value)
    assert len(calls) == 1  # no retry
    assert sleep.calls == []


async def test_200_with_non_xml_body_is_rejected() -> None:
    with respx.mock(assert_all_called=False) as router:
        version_route(router, [])
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, text="ok but not xml"))
        client, _ = make_client()
        with pytest.raises(GrobidRejected, match="non-XML"):
            await client.process_fulltext(PDF)
        await client.aclose()


async def test_version_endpoint_missing_still_parses() -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(VERSION_URL).mock(return_value=httpx.Response(404, text="not found"))
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, text=TEI))
        client, _ = make_client()
        result = await client.process_fulltext(PDF)
        await client.aclose()
    assert result.tei == TEI and result.grobid_version is None


async def test_version_endpoint_down_means_unavailable() -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(VERSION_URL).mock(return_value=httpx.Response(503, text="busy"))
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, text=TEI))
        client, _ = make_client()
        with pytest.raises(GrobidUnavailable):
            await client.process_fulltext(PDF)
        await client.aclose()


def test_build_grobid_client_uses_settings_url() -> None:
    settings = Settings(env="test", grobid_url="http://grobid-internal:8070/")
    client = build_grobid_client(settings)
    assert client.base_url == "http://grobid-internal:8070"  # trailing slash stripped


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('{"version":"0.9.1","revision":"0.9.1"}', "0.9.1"),  # GROBID 0.9.x JSON answer
        ('{"revision":"0.8.0"}', "0.8.0"),  # no "version" key: fall back to revision
        ("0.9.1", "0.9.1"),  # older plain-text answer
        (" 0.9.1\n", "0.9.1"),
        ('"0.9.1"', "0.9.1"),
        ("", None),
        ("{}", None),
    ],
)
def test_parse_version_body(body: str, expected: str | None) -> None:
    assert _parse_version_body(body) == expected


async def test_version_endpoint_json_body_is_parsed() -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(VERSION_URL).mock(
            return_value=httpx.Response(200, json={"version": "0.9.1", "revision": "0.9.1"})
        )
        router.post(PROCESS_URL).mock(return_value=httpx.Response(200, text=TEI))
        client, _ = make_client()
        result = await client.process_fulltext(PDF)
        await client.aclose()
    assert result.grobid_version == "0.9.1"  # not the raw JSON body


def test_record_grobid_slug_strips_extension() -> None:
    assert _slug("/tmp/rec/cell_2019_ms4a3_fate_mapping.pdf") == "cell_2019_ms4a3_fate_mapping"
    assert _slug("arxiv:1706.03762") == "arxiv_1706_03762"
    assert _slug("Some Paper.PDF") == "some_paper"
