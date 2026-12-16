"""The mock LLM's streaming chat answers (sprint 7, lane C1): the deterministic SSE scenarios
driving the E2E chat specs — chunk shape like C0's live recording, the stateless scenario
steps, and parseability by LiteLLM itself (no network: respx serves the mock's own SSE
body to a real ``litellm.acompletion(stream=True)`` call)."""

import json
import re
from typing import Any

import httpx
import pytest
from respx.router import MockRouter

from paperz.devtools.mock_llm import (
    LLM_CHAT_PATHS,
    SCENARIO_MARKERS,
    SLOW_DELTA_COUNT,
    stream_chunks_from_request,
)
from paperz.devtools.mock_sources import create_app

CHAT_URL = "https://api.mistral.ai/v1/chat/completions"

SYSTEM = (
    "You are the research assistant of a personal paper library (paperz).\n\n"
    "The conversation is about one paper:\n"
    "- citation key: @devlin2019bert\n"
    "- title: BERT\n"
)


def _body(
    user: str, *, tools: bool = True, extra_messages: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": user},
    ]
    if extra_messages:
        messages.extend(extra_messages)
    body: dict[str, Any] = {
        "model": "mistral/mistral-large-4",
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        body["tools"] = [
            {"type": "function", "function": {"name": "search_library", "parameters": {}}}
        ]
        body["tool_choice"] = "auto"
    return body


def _tool_message(name: str, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": "abc123def",
        "name": name,
        "content": json.dumps(result),
    }


def _search_result() -> dict[str, Any]:
    return {
        "query": "masking ratio",
        "passages": [
            {
                "paper_id": "111",
                "citation_key": "devlin2019bert",
                "title": "BERT",
                "section": "Method",
                "page_from": 4,
                "page_to": 4,
                "text": "We mask 15% of the tokens.",
            }
        ],
    }


def _read_result() -> dict[str, Any]:
    return {
        "paper": {"id": "111", "citation_key": "devlin2019bert", "title": "BERT"},
        "pages": {"from": 1, "to": 3},
        "text": "BERT pre-trains with a masked language model objective.",
    }


def _tool_calls(chunk: dict[str, Any]) -> list[dict[str, Any]]:
    choices = chunk.get("choices") or []
    if not choices:
        return []
    delta = choices[0].get("delta") or {}
    calls = delta.get("tool_calls") or []
    return list(calls)


def _text_of(chunks: list[dict[str, Any]]) -> str:
    return "".join(
        chunk["choices"][0]["delta"].get("content", "") for chunk in chunks if chunk["choices"]
    )


# --- chunk shape ----------------------------------------------------------------------------------


def test_default_first_step_is_one_complete_search_call_in_one_chunk() -> None:
    chunks = stream_chunks_from_request(_body("What masking ratio does BERT use?"))
    call_chunks = [c for c in chunks if _tool_calls(c)]
    assert len(call_chunks) == 1, "all calls arrive complete in a single chunk"
    calls = _tool_calls(call_chunks[0])
    assert len(calls) == 1
    call = calls[0]
    assert call["index"] == 0
    assert re.fullmatch(r"[0-9A-Za-z]{9}", call["id"]), "9-character alphanumeric id"
    assert call["type"] == "function"
    assert call["function"]["name"] == "search_library"
    assert json.loads(call["function"]["arguments"])["query"] == "What masking ratio does BERT use?"
    finish = [c for c in chunks if c["choices"] and c["choices"][0]["finish_reason"]]
    assert finish[-1]["choices"][0]["finish_reason"] == "tool_calls"
    usage = chunks[-1]
    assert usage["choices"] == [] and usage["usage"]["prompt_tokens"] > 0
    assert usage["usage"]["completion_tokens"] > 0


def test_default_second_step_answers_with_a_verified_citation() -> None:
    body = _body(
        "What masking ratio does BERT use?",
        extra_messages=[
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "abc123def",
                        "type": "function",
                        "function": {
                            "name": "search_library",
                            "arguments": json.dumps({"query": "What masking ratio does BERT use?"}),
                        },
                    }
                ],
            },
            _tool_message("search_library", _search_result()),
        ],
    )
    chunks = stream_chunks_from_request(body)
    assert not any(_tool_calls(c) for c in chunks)
    text = _text_of(chunks)
    assert "[@devlin2019bert, p. 4]" in text
    finish = [c for c in chunks if c["choices"] and c["choices"][0]["finish_reason"]]
    assert finish[-1]["choices"][0]["finish_reason"] == "stop"
    assert chunks[-1]["usage"]["completion_tokens"] > 0


def test_read_scenario_walks_outline_then_read_then_answer() -> None:
    user = "Summarize the method. [e2e:read]"
    step1 = stream_chunks_from_request(_body(user))
    assert _tool_calls(step1[0])[0]["function"]["name"] == "get_outline"
    assert (
        json.loads(_tool_calls(step1[0])[0]["function"]["arguments"])["paper"] == "devlin2019bert"
    )

    outline_result = {"paper": {"citation_key": "devlin2019bert"}, "sections": []}
    step2_body = _body(
        user,
        extra_messages=[
            {"role": "assistant", "content": "", "tool_calls": _tool_calls(step1[0])},
            _tool_message("get_outline", outline_result),
        ],
    )
    step2 = stream_chunks_from_request(step2_body)
    call = _tool_calls(step2[0])[0]
    assert call["function"]["name"] == "read_paper"
    assert json.loads(call["function"]["arguments"])["paper"] == "devlin2019bert"

    step3_body = _body(
        user,
        extra_messages=[
            {"role": "assistant", "content": "", "tool_calls": _tool_calls(step1[0])},
            _tool_message("get_outline", outline_result),
            {"role": "assistant", "content": "", "tool_calls": _tool_calls(step2[0])},
            _tool_message("read_paper", _read_result()),
        ],
    )
    step3 = stream_chunks_from_request(step3_body)
    assert not any(_tool_calls(c) for c in step3)
    assert "[@devlin2019bert, p. 1]" in _text_of(step3)


def test_general_scenario_answers_with_a_marked_block_and_no_tool() -> None:
    chunks = stream_chunks_from_request(_body("Who invented backprop? [e2e:general]"))
    assert not any(_tool_calls(c) for c in chunks)
    text = _text_of(chunks)
    assert "> [!GENERAL]" in text
    assert text.count("[!GENERAL]") == 1, "exactly one general-knowledge block"
    assert "[@" not in text.split("> [!GENERAL]")[1], "no citations inside the marked block"


def test_note_scenario_proposes_a_note_on_the_scope_paper() -> None:
    user = "Add this to my notes: masking is 15%. [e2e:note]"
    step1 = stream_chunks_from_request(_body(user))
    call = _tool_calls(step1[0])[0]
    assert call["function"]["name"] == "propose_note"
    args = json.loads(call["function"]["arguments"])
    assert args["paper"] == "devlin2019bert"
    assert args["mode"] == "append"
    assert "masking is 15%" in args["text"]

    step2_body = _body(
        user,
        extra_messages=[
            {"role": "assistant", "content": "", "tool_calls": [call]},
            _tool_message("propose_note", {"status": "awaiting_user_confirmation"}),
        ],
    )
    step2 = stream_chunks_from_request(step2_body)
    assert not any(_tool_calls(c) for c in step2)
    assert "confirm" in _text_of(step2)


def test_slow_scenario_streams_about_twenty_deltas() -> None:
    chunks = stream_chunks_from_request(_body("Tell me slowly. [e2e:slow]"))
    deltas = [c for c in chunks if c["choices"] and c["choices"][0]["delta"].get("content")]
    assert len(deltas) == SLOW_DELTA_COUNT
    assert not any(_tool_calls(c) for c in chunks)


def test_streaming_is_deterministic_per_request_body() -> None:
    body = _body("What masking ratio does BERT use?")
    assert stream_chunks_from_request(body) == stream_chunks_from_request(body)
    assert stream_chunks_from_request(_body("Another question")) != stream_chunks_from_request(body)


def test_all_scenario_markers_are_distinct_and_each_starts_its_own_first_step() -> None:
    assert len(SCENARIO_MARKERS) == len(set(SCENARIO_MARKERS)) == 4
    first_step = {
        "[e2e:read]": "get_outline",
        "[e2e:general]": None,  # no tool call
        "[e2e:note]": "propose_note",
        "[e2e:slow]": None,
    }
    for marker in SCENARIO_MARKERS:
        chunks = stream_chunks_from_request(_body(f"question {marker}"))
        calls = [c for c in chunks if _tool_calls(c)]
        expected = first_step[marker]
        if expected is None:
            assert not calls and _text_of(chunks), marker
        else:
            assert calls and _tool_calls(calls[0])[0]["function"]["name"] == expected, marker


# --- the route serves SSE, and LiteLLM parses it ------------------------------------------------


async def test_streaming_route_serves_sse_and_plain_requests_stay_json() -> None:
    app = create_app(synthetic=True)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.test") as client:
        response = await client.post(
            LLM_CHAT_PATHS[0], json=_body("What masking ratio does BERT use?")
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = [line for line in response.text.splitlines() if line.startswith("data: ")]
        assert lines[-1] == "data: [DONE]"
        chunks = [json.loads(line[len("data: ") :]) for line in lines[:-1]]
        assert chunks == stream_chunks_from_request(_body("What masking ratio does BERT use?"))
        # A non-streaming request still gets the plain JSON completion.
        plain = await client.post(LLM_CHAT_PATHS[0], json={**_body("hi"), "stream": False})
        assert plain.status_code == 200
        assert plain.headers["content-type"].startswith("application/json")
        assert "choices" in plain.json()


@pytest.fixture
def router() -> Any:
    with MockRouter(assert_all_mocked=True, assert_all_called=False) as mock_router:
        yield mock_router


@pytest.fixture(autouse=True)
def fresh_litellm_http_clients() -> Any:
    import litellm
    from litellm.caching.llm_caching_handler import LLMClientCache

    litellm.in_memory_llm_clients_cache = LLMClientCache()
    yield
    litellm.in_memory_llm_clients_cache = LLMClientCache()


async def test_litellm_parses_the_mock_stream_end_to_end(router: MockRouter) -> None:
    """The mock's SSE body, served to a real ``litellm.acompletion(stream=True)``: tool-call
    chunk and usage chunk come through in the shape ``LiteLlmClient.stream_chat`` reads."""
    import litellm

    body = _body("What masking ratio does BERT use?")
    chunks = stream_chunks_from_request(body)
    sse = (
        b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"
    )
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)
    )
    stream = await litellm.acompletion(
        model="mistral/mistral-large-4",
        messages=body["messages"],
        tools=body["tools"],
        tool_choice="auto",
        stream=True,
        stream_options={"include_usage": True},
        api_key="sk-mock-not-a-real-key",
        num_retries=0,
        timeout=30,
    )
    tool_calls: list[Any] = []
    async for chunk in stream:
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        delta = getattr(choices[0], "delta", None)
        for fragment in getattr(delta, "tool_calls", None) or []:
            tool_calls.append(fragment)
    assert len(tool_calls) == 1
    assert tool_calls[0].function.name == "search_library"
    assert json.loads(tool_calls[0].function.arguments)["query"].startswith("What masking")
    # The recorded chunks carry the provider usage (what stream_chat reads for StreamEnd).
    from paperz.llm.client import _reported_usage_of_stream

    reported = _reported_usage_of_stream(stream)
    assert reported is not None and reported[0] > 0 and reported[1] > 0


# --- M1/M2/M3: multi-turn state, scope-key parsing, tool_choice=none --------------------------


def _turn2_body(user: str, tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
    """A second-turn request: an earlier user message with its (stubbed) tool result BEFORE
    the new user message (how the harness builds the context)."""
    body = _body(user)
    body["messages"] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "first question"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "index": 0,
                    "id": "old12345",
                    "type": "function",
                    "function": {"name": tool_name, "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "old12345",
            "name": tool_name,
            "content": json.dumps(result),
        },
        {"role": "user", "content": user},
    ]
    return body


def test_multi_turn_default_scenario_counts_only_this_turns_tool_results() -> None:
    """M1: turn 2 of the default scenario (an old tool stub before the new user message) must
    still issue the search call, not answer immediately."""
    body = _turn2_body("What about dropout?", "search_library", {"passages": []})
    chunks = stream_chunks_from_request(body)
    calls = [c for c in chunks if _tool_calls(c)]
    assert calls, "the old turn's tool stub did not count: this turn still searches"
    assert (
        json.loads(_tool_calls(calls[0])[0]["function"]["arguments"])["query"]
        == "What about dropout?"
    )


def test_read_scenario_turn2_repeats_the_first_step_not_the_answer() -> None:
    """M1: an old turn's stubbed get_outline result (before the new user message) must not
    make turn 2 answer or skip to read_paper — only this turn's tool results count, so turn 2
    starts again at get_outline."""
    body = _turn2_body("Summarize. [e2e:read]", "get_outline", {"sections": []})
    chunks = stream_chunks_from_request(body)
    calls = [c for c in chunks if _tool_calls(c)]
    assert calls and _tool_calls(calls[0])[0]["function"]["name"] == "get_outline"


def test_scope_key_is_parsed_case_insensitively_without_at_and_trailing_punctuation() -> None:
    """M2: `Citation Key: Devlin2019BERT.` in the system header resolves the scope (no @, wrong
    case, trailing period stripped)."""
    body = _body("Add to my notes. [e2e:note]")
    body["messages"][0]["content"] = (
        "<paper_header>\nCitation Key: Devlin2019BERT.\n</paper_header>"
    )
    chunks = stream_chunks_from_request(body)
    call = _tool_calls(next(c for c in chunks if _tool_calls(c)))[0]
    assert call["function"]["name"] == "propose_note"
    assert json.loads(call["function"]["arguments"])["paper"] == "Devlin2019BERT"


def test_library_scope_ignores_a_key_mentioned_only_in_a_user_message() -> None:
    """M2 nit: with a system message present but no paper header (library scope), a citation-key
    line in a user message is not a scope paper."""
    body = _body("Add to my notes. [e2e:note]")
    body["messages"][0]["content"] = "The conversation covers the user's whole library."
    body["messages"][1]["content"] += "\n(citation key: devlin2019bert somewhere)"
    chunks = stream_chunks_from_request(body)
    assert not any(_tool_calls(c) for c in chunks)
    assert "could not find the scope paper" in _text_of(chunks)


def test_missing_scope_key_fails_visibly_instead_of_using_a_bogus_key() -> None:
    """M2: no citation-key line anywhere -> a visible answer, no propose_note on a bogus key."""
    body = _body("Add to my notes. [e2e:note]")
    body["messages"] = [
        {
            "role": "system",
            "content": "You are the assistant. The conversation covers the library.",
        },
        {"role": "user", "content": "Add to my notes. [e2e:note]"},
    ]
    chunks = stream_chunks_from_request(body)
    assert not any(_tool_calls(c) for c in chunks)
    text = _text_of(chunks)
    assert "could not find the scope paper" in text


def test_tool_choice_none_answers_with_text_only() -> None:
    """M3: the harness's final budget call (tool_choice="none") gets no tool call."""
    body = _body("Summarize what you found.")
    body["tool_choice"] = "none"
    chunks = stream_chunks_from_request(body)
    assert not any(_tool_calls(c) for c in chunks)
    assert _text_of(chunks)
    # no tools at all in the request: same
    body2 = _body("Summarize what you found.")
    body2.pop("tools")
    chunks2 = stream_chunks_from_request(body2)
    assert not any(_tool_calls(c) for c in chunks2)
    # but with tools allowed, the default scenario still searches first
    chunks3 = stream_chunks_from_request(_body("What masking ratio?"))
    assert any(_tool_calls(c) for c in chunks3)
