"""Mock LLM endpoint: an OpenAI/Mistral-compatible ``/v1/chat/completions`` and
``/v1/embeddings`` that answer **deterministically and schema-validly**, so the E2E stack can
run the full analysis pipeline with no real provider and no network.

Point the app at it with ``PAPERZ_LLM_API_BASE=http://mock:8099/llm/v1`` (LiteLLM then posts to
``<api_base>/chat/completions`` and ``<api_base>/embeddings``). The base may also be given
without the ``/v1`` segment; both spellings are served (as are the bare ``/v1/...`` and
``/chat/completions`` paths, in case the base is the mock root).

Chat completions
----------------

The request's ``response_format.json_schema.schema`` is read and a **deterministic, schema-valid
JSON object** is generated from it by :func:`generate_from_schema`, a small generator over the
JSON-Schema subset Pydantic emits (and LiteLLM forwards): ``object`` (``properties``,
``required``, ``additionalProperties`` false/dict), ``array`` (``items``, ``prefixItems``,
``minItems``/``maxItems``), ``string`` (``enum``, ``format`` uri/email/date/uuid), ``number``,
``integer`` (``minimum``/``maximum``, exclusive bounds), ``boolean``, ``enum``, ``const``,
``$ref`` into ``$defs``/``definitions``, and nullability via ``anyOf`` or ``type`` lists.
Strings are derived from the field name and a hash of the whole request, so outputs are **stable
per input** and differ across inputs. Enums pick a hash-based member.

Edge-id echo: when the schema has an array whose items carry a string ``edge_id`` (or ``id``)
field and the prompt's user message contains a JSON list of edge ids (strings, or objects with
an ``edge_id``/``id`` key — how the ``classify_citations`` prompt batches edges), the mock
returns **one array item per edge id**, in order, with that field set to the id.

Semantic answerers: requests whose ``response_format.json_schema.name`` is a key of
:data:`SCHEMA_ANSWERERS` (``LabelPaperOutput``, ``LabelDedupOutput``, ``ReviewUpdateOutput``,
``ReviewNotesOutput``, ``ReviewRebuildOutput``, ``CheckReferencesOutput``) are answered by a
**semantic answerer** that parses the rendered prompt (the default templates of
:mod:`paperz.llm.defaults.labels`, :mod:`paperz.llm.defaults.reviews` and
:mod:`paperz.llm.defaults.references`) and produces a plausible, deterministic answer on top of
:func:`generate_from_schema` (so the result is always schema-valid):

- ``label_paper`` assigns existing candidate labels whose name (or an alias) shares a word with
  the paper's title/tldr; otherwise it proposes 1-2 new short Title-Case labels built from the
  title's first content words, respecting the ``max_labels`` cap stated in the prompt, with
  confidence in [0.5, 0.95];
- ``label_dedup`` answers ``same`` when the two label names share their first word;
- ``review_update`` / ``review_rebuild`` write Markdown with the default sections (design §6.8)
  citing only the allowed ``[@key]``s parsed from the prompt, plus one invented key
  (:data:`INVENTED_CITATION_KEY`) so the engine's key-stripping path is exercised end to end;
  ``review_notes`` answers short notes plus themes;
- ``check_references`` answers one item per ``item_id`` (see :func:`check_references_answer`).

The response is the OpenAI chat-completion shape LiteLLM expects (``choices[0].message.content``
holds the JSON string) with a ``usage`` object (tokens approximated at 4 chars/token). No API key
is checked; none is ever logged.

Embeddings
----------

``POST .../embeddings`` returns one deterministic unit vector of length
:data:`~paperz.contracts.llm.EMBEDDING_DIM` per input text, computed with
:func:`paperz.contracts.fakes.fake_embedding` (the same function the contract fake uses, so
mock-LLM embeddings and fake-client embeddings agree), with ``index`` per item.

Streaming chat (sprint 7)
-------------------------

A request with ``"stream": true`` (the chat harness's ``stream_chat`` sends
``stream_options={"include_usage": true}``) is answered with OpenAI-style **SSE chunks in the
shape of C0's live recording**: tool calls arrive complete in one chunk (each with its ``index``,
a 9-character alphanumeric ``id``, its ``name`` and its full ``arguments``), ``finish_reason``
on the last content chunk, and a final chunk with ``usage``. The stream is **stateless**: the next
step is decided from the request's messages only — the scenario marker in the **last user
message**, and how many ``tool`` results the request already carries.

Scenarios (chosen by a marker in the last user message; lane C6's E2E specs drive them):

- **default** — one ``search_library`` call (``query`` = the user's question), then an answer
  citing the first returned passage as ``[@key, p. N]`` (parsed from the tool result in the
  request, so the citation matches what the tools actually returned);
- ``[e2e:read]`` — ``get_outline`` on the scope paper, then ``read_paper``, then an answer citing
  the read pages;
- ``[e2e:general]`` — no tool call; an answer whose general-knowledge part is a
  ``> [!GENERAL]`` block;
- ``[e2e:note]`` — a ``propose_note`` on the scope paper (its citation key is read from the system
  message's ``citation key: @...`` line), then an answer saying the proposal awaits confirmation;
- ``[e2e:slow]`` — no tool call; the answer streams slowly (about 20 deltas, 300 ms apart) so
  Stop can be tested mid-answer.

The non-streaming behaviour above is unchanged.

This module is a dev tool: it is only mounted by :mod:`paperz.devtools.mock_sources`.
"""

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from paperz.contracts.fakes import fake_embedding

logger = logging.getLogger("paperz.devtools.mock_llm")

__all__ = [
    "INVENTED_CITATION_KEY",
    "LLM_CHAT_PATHS",
    "LLM_EMBEDDING_PATHS",
    "SCENARIO_MARKERS",
    "SCHEMA_ANSWERERS",
    "SLOW_DELTA_COUNT",
    "SLOW_DELTA_DELAY_S",
    "attach_llm_routes",
    "check_references_answer",
    "complete_from_request",
    "embeddings_from_request",
    "extract_echo_ids",
    "generate_from_schema",
    "label_dedup_answer",
    "label_paper_answer",
    "review_notes_answer",
    "review_page_answer",
    "stream_chunks_from_request",
]

#: Every path spelling under which the mock serves the chat endpoint (base with/without ``/v1``,
#: with/without the ``/llm`` mount segment used by ``docker-compose.e2e.yml``).
LLM_CHAT_PATHS = (
    "/llm/v1/chat/completions",
    "/llm/chat/completions",
    "/v1/chat/completions",
    "/chat/completions",
)
LLM_EMBEDDING_PATHS = tuple(
    path.replace("chat/completions", "embeddings") for path in LLM_CHAT_PATHS
)

#: Property names treated as the per-item id when echoing edge ids (the ``classify_citations``
#: and ``check_references`` batch prompts).
ECHO_ID_PROPERTIES = ("edge_id", "id", "item_id")

_STRING_WORDS = (
    "mock",
    "synthetic",
    "deterministic",
    "sample",
    "result",
    "evidence",
    "paper",
    "analysis",
    "value",
    "example",
)


def _hash_int(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)


def _pick(seed: str, options: Sequence[Any]) -> Any:
    """Deterministically pick one of ``options`` for ``seed``."""
    return options[_hash_int(seed) % len(options)]


def _resolve_ref(root: Any, ref: str) -> Any:
    """Resolve a local ``#/...`` JSON-pointer ``$ref`` against ``root`` (``$defs`` included)."""
    if not ref.startswith("#/"):
        return None
    node: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list) and part.isdigit():
            node = node[int(part)]
        else:
            return None
    return node


def _merge_all_of(schema: dict[str, Any], root: Any) -> dict[str, Any]:
    """Shallow-merge an ``allOf`` list (plus the sibling keys) into one schema."""
    merged: dict[str, Any] = {k: v for k, v in schema.items() if k != "allOf"}
    for sub in schema.get("allOf") or []:
        if not isinstance(sub, dict):
            continue
        if isinstance(sub.get("$ref"), str):
            target = _resolve_ref(root, sub["$ref"])
            if isinstance(target, dict):
                sub = {**target, **{k: v for k, v in sub.items() if k != "$ref"}}
        for key, value in sub.items():
            if key == "properties" and isinstance(value, dict):
                existing = merged.setdefault("properties", {})
                if isinstance(existing, dict):
                    existing.update(value)
            elif key == "required" and isinstance(value, list):
                existing = merged.setdefault("required", [])
                if isinstance(existing, list):
                    existing.extend(v for v in value if v not in existing)
            else:
                merged[key] = value
    return merged


def _is_null_schema(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    if schema.get("type") == "null" or (
        schema.get("const") is None and "enum" in schema and all(v is None for v in schema["enum"])
    ):
        return True
    types = schema.get("type")
    return isinstance(types, list) and set(types) == {"null"}


def _string_value(schema: dict[str, Any], *, seed: str, field: str) -> str:
    """A deterministic string derived from the field name and the request hash."""
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    short = digest[:8]
    fmt = schema.get("format")
    if fmt in ("uri", "url"):
        value = f"https://example.org/{short}"
    elif fmt == "email":
        value = f"user{short}@example.org"
    elif fmt == "date":
        value = "2024-05-17"
    elif fmt == "date-time":
        value = "2024-05-17T12:00:00Z"
    elif fmt == "uuid":
        value = str(uuid.UUID(digest[:32]))
    else:
        words = [field.replace("_", " ").strip() or "value"]
        words.extend(
            _pick(f"{seed}:w{i}", _STRING_WORDS) for i in range(3 + _hash_int(seed + ":n") % 4)
        )
        value = " ".join(words) + f" ({short})."
    min_length = schema.get("minLength")
    if (
        isinstance(min_length, int)
        and len(value) < min_length
        and fmt
        not in (
            "uri",
            "url",
            "email",
            "date",
            "date-time",
            "uuid",
        )
    ):
        value = value + " padding" * (min_length // 8 + 1)
    max_length = schema.get("maxLength")
    if isinstance(max_length, int) and fmt is None and len(value) > max_length > 0:
        value = value[:max_length]
    return value


def _int_value(schema: dict[str, Any], *, seed: str) -> int:
    lo = schema.get("minimum", 0)
    hi = schema.get("maximum", 100)
    exclusive_lo = schema.get("exclusiveMinimum")
    exclusive_hi = schema.get("exclusiveMaximum")
    if isinstance(exclusive_lo, (int, float)) and not isinstance(exclusive_lo, bool):
        lo = exclusive_lo + 1
    if isinstance(exclusive_hi, (int, float)) and not isinstance(exclusive_hi, bool):
        hi = exclusive_hi - 1
    if not isinstance(lo, (int, float)) or isinstance(lo, bool):
        lo = 0
    if not isinstance(hi, (int, float)) or isinstance(hi, bool):
        hi = 100
    hi = max(hi, lo)
    return int(lo) + _hash_int(seed) % max(1, int(hi) - int(lo) + 1)


def _number_value(schema: dict[str, Any], *, seed: str) -> float:
    lo = schema.get("minimum", 0.0)
    hi = schema.get("maximum", 1.0)
    if not isinstance(lo, (int, float)) or isinstance(lo, bool):
        lo = 0.0
    if not isinstance(hi, (int, float)) or isinstance(hi, bool):
        hi = 1.0
    hi = max(float(hi), float(lo))
    return round(float(lo) + (_hash_int(seed) % 1001) / 1000.0 * (float(hi) - float(lo)), 4)


def _echo_id_property(items: Any) -> str | None:
    """The ``edge_id``/``id`` string property of an array's ``items`` schema, if any."""
    if not isinstance(items, dict):
        return None
    props = items.get("properties")
    if not isinstance(props, dict):
        return None
    for name in ECHO_ID_PROPERTIES:
        sub = props.get(name)
        if isinstance(sub, dict) and (
            sub.get("type") == "string" or "enum" in sub or "const" in sub
        ):
            return name
    return None


def generate_from_schema(
    schema: Any,
    *,
    seed: str,
    root: Any = None,
    path: str = "root",
    echo_ids: list[str] | None = None,
) -> Any:
    """Generate a deterministic, schema-valid value for ``schema``.

    ``seed`` makes the output stable per request; ``echo_ids`` (mutated when consumed) carries
    the edge ids to echo into the first array whose items have an ``edge_id``/``id`` field.
    """
    if root is None:
        root = schema
    if not isinstance(schema, dict):
        return None
    if "$ref" in schema:
        target = _resolve_ref(root, str(schema["$ref"]))
        if target is None:
            return None
        siblings = {k: v for k, v in schema.items() if k != "$ref"}
        if siblings:
            target = {**target, **siblings} if isinstance(target, dict) else siblings
        return generate_from_schema(target, seed=seed, root=root, path=path, echo_ids=echo_ids)
    if "allOf" in schema:
        schema = _merge_all_of(schema, root)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        return _pick(f"{seed}:{path}:enum", list(schema["enum"]))
    for combiner in ("anyOf", "oneOf"):
        options = schema.get(combiner)
        if isinstance(options, list) and options:
            non_null = [s for s in options if not _is_null_schema(s)]
            choices = non_null if non_null else list(options)
            chosen = _pick(f"{seed}:{path}:{combiner}", choices)
            return generate_from_schema(chosen, seed=seed, root=root, path=path, echo_ids=echo_ids)

    type_value = schema.get("type")
    if isinstance(type_value, list):
        non_null = [t for t in type_value if t != "null"]
        type_value = _pick(f"{seed}:{path}:type", non_null or list(type_value))
    if type_value is None:
        if "properties" in schema or "required" in schema:
            type_value = "object"
        elif "items" in schema or "prefixItems" in schema:
            type_value = "array"
        else:
            type_value = "string"

    if type_value == "object":
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        required = schema.get("required")
        required = set(required) if isinstance(required, list) else set()
        obj: dict[str, Any] = {}
        for name, sub in props.items():
            if name in required or _hash_int(f"{seed}:{path}:{name}:include") % 2 == 0:
                obj[name] = generate_from_schema(
                    sub, seed=seed, root=root, path=f"{path}.{name}", echo_ids=echo_ids
                )
        additional = schema.get("additionalProperties", True)
        if isinstance(additional, dict):
            for i in range(_hash_int(f"{seed}:{path}:additional") % 3):
                key = f"extra_{_hash_int(f'{seed}:{path}:additional:{i}') % 1000}"
                obj[key] = generate_from_schema(
                    additional, seed=seed, root=root, path=f"{path}.{key}", echo_ids=None
                )
        return obj

    if type_value == "array":
        prefix = schema.get("prefixItems")
        out: list[Any] = []
        if isinstance(prefix, list):
            for i, sub in enumerate(prefix):
                out.append(
                    generate_from_schema(
                        sub, seed=seed, root=root, path=f"{path}[{i}]", echo_ids=echo_ids
                    )
                )
        items = schema.get("items")
        id_prop = _echo_id_property(items)
        if id_prop is not None and echo_ids:
            # One item per echoed edge id, in the prompt's order, id field set to the id.
            for edge_id in echo_ids:
                item = generate_from_schema(
                    items,
                    seed=f"{seed}:{path}:{edge_id}",
                    root=root,
                    path=f"{path}[{edge_id}]",
                    echo_ids=None,
                )
                if isinstance(item, dict):
                    item[id_prop] = edge_id
                out.append(item)
            return out
        min_items = schema.get("minItems", 0)
        max_items = schema.get("maxItems")
        if not isinstance(min_items, int) or min_items < 0:
            min_items = 0
        if isinstance(max_items, int) and max_items >= min_items:
            count = min_items + _hash_int(f"{seed}:{path}:count") % min(
                3, max_items - min_items + 1
            )
        else:
            count = min_items + (1 if min_items == 0 else 0) + _hash_int(f"{seed}:{path}:count") % 2
        if isinstance(items, dict):
            for i in range(count):
                out.append(
                    generate_from_schema(
                        items, seed=seed, root=root, path=f"{path}[{i}]", echo_ids=echo_ids
                    )
                )
        return out

    field = path.rsplit(".", 1)[-1].strip("[]0123456789") or "value"
    if type_value == "string":
        return _string_value(schema, seed=f"{seed}:{path}", field=field)
    if type_value == "integer":
        return _int_value(schema, seed=f"{seed}:{path}")
    if type_value == "number":
        return _number_value(schema, seed=f"{seed}:{path}")
    if type_value == "boolean":
        return _hash_int(f"{seed}:{path}:bool") % 2 == 0
    return None  # "null" or an unknown type


def extract_echo_ids(messages: Sequence[Any]) -> list[str]:
    """Edge ids listed in the prompt's user messages: every JSON array whose items are all
    strings or objects with an ``edge_id``/``id`` key counts, in order, deduplicated."""
    ids: list[str] = []
    decoder = json.JSONDecoder()
    for message in messages:
        if not isinstance(message, dict):
            continue
        text = message.get("content")
        if not isinstance(text, str) or "[" not in text:
            continue
        scanned = 0
        for index, char in enumerate(text):
            if char != "[":
                continue
            scanned += 1
            if scanned > 64:  # bound the work on very long prompts
                break
            try:
                parsed, _end = decoder.raw_decode(text, index)
            except ValueError:
                continue
            if not isinstance(parsed, list) or not parsed:
                continue
            candidates: list[str] = []
            for item in parsed:
                if isinstance(item, str):
                    candidates.append(item)
                elif isinstance(item, dict):
                    candidate = next(
                        (item[k] for k in ECHO_ID_PROPERTIES if isinstance(item.get(k), str)), None
                    )
                    if candidate is not None:
                        candidates.append(candidate)
                else:
                    candidates = []  # not an id list (numbers, nested objects, ...)
                    break
            for candidate in candidates:
                if candidate not in ids:
                    ids.append(candidate)
    return ids


# --- semantic answerers -------------------------------------------------------------------
#
# These tasks get answers derived from the rendered prompt (the default templates), not from
# the generic generator: labels must be plausible names built from the paper's title, and
# review pages must cite only the allowed keys. Each answerer starts from
# :func:`generate_from_schema` so the result always satisfies the request's schema, then
# overrides the semantic fields.

#: The invented citation key the review answerers emit once: never a real paper key, so the
#: engine's unknown-key stripping (design §6.8) removes it — the E2E suite asserts it never
#: reaches the rendered page as a link.
INVENTED_CITATION_KEY = "mock-invented-key"

#: Words ignored when deriving label names from a title (plus any 1-letter token).
_LABEL_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "of",
        "on",
        "or",
        "study",
        "synthetic",
        "that",
        "the",
        "this",
        "to",
        "via",
        "with",
        "without",
        "using",
        "toward",
        "towards",
    }
)

#: The default review-page sections (design §6.8).
_REVIEW_SECTIONS = (
    "Overview",
    "Main threads",
    "Methods landscape",
    "Datasets & resources",
    "Key results & points of disagreement",
    "Open questions",
    "Timeline",
)

_CANDIDATES_MARKER = "Existing labels of the vocabulary (the candidates):"
_ALLOWED_KEY_RE = re.compile(r"^\s*-\s*\[@([^\]\s,;]+)\]\s*$", re.MULTILINE)
_PAPER_KEY_RE = re.compile(r"^###\s*\[@([^\]\s,;]+)\]", re.MULTILINE)
_MAX_LABELS_RE = re.compile(r"at most (\d+) labels")
_TITLE_LINE_RE = re.compile(r"^Title:\s*(.+)$", re.MULTILINE)
_TLDR_LINE_RE = re.compile(r"^tldr:\s*(.+)$", re.MULTILINE)
_WORD_RE = re.compile(r"[a-z]+")


def _role_text(messages: Sequence[Any], role: str) -> str:
    """All message contents of one role, concatenated."""
    return "\n".join(
        str(m.get("content", "")) for m in messages if isinstance(m, dict) and m.get("role") == role
    )


def _content_words(text: str) -> list[str]:
    """Lowercase alphabetic words of ``text`` without stopwords or 1-letter tokens (this also
    drops the ``(ab12cd34)`` hash suffix of synthetic titles)."""
    return [
        word
        for word in _WORD_RE.findall(text.lower())
        if len(word) > 1 and word not in _LABEL_STOPWORDS
    ]


def _title_case(text: str) -> str:
    return " ".join(word.capitalize() for word in text.split())


def _parse_label_candidates(system: str) -> list[tuple[str, list[str]]]:
    """The vocabulary's candidate labels as rendered in the ``label_paper`` v2 system prompt:
    ``(name, aliases)`` per ``### name`` heading after the candidates marker."""
    marker = system.find(_CANDIDATES_MARKER)
    if marker < 0:
        return []
    candidates: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    for line in system[marker:].splitlines()[1:]:
        if line.startswith("### "):
            current = (line[4:].strip(), [])
            candidates.append(current)
        elif current is not None and line.startswith("Aliases:"):
            aliases = [a.strip() for a in line[len("Aliases:") :].split(",") if a.strip()]
            current = (current[0], aliases)
            candidates[-1] = current
    return [(name, aliases) for name, aliases in candidates if name]


def _parse_max_labels(system: str) -> int:
    match = _MAX_LABELS_RE.search(system)
    return int(match.group(1)) if match else 5


def _confidence(seed: str, name: str) -> float:
    """A deterministic confidence in [0.5, 0.95]."""
    return round(0.5 + (_hash_int(f"{seed}:confidence:{name}") % 46) / 100.0, 4)


def label_paper_answer(schema: Any, messages: Sequence[Any], seed: str) -> Any:
    """``LabelPaperOutput``: assign candidate labels sharing a word with the title/tldr, else
    propose 1-2 new Title-Case labels from the title's first content words, capped at the
    prompt's ``max_labels``."""
    base = generate_from_schema(schema, seed=seed)
    system, user = _role_text(messages, "system"), _role_text(messages, "user")
    candidates = _parse_label_candidates(system)
    max_labels = max(1, _parse_max_labels(system))
    title_match = _TITLE_LINE_RE.search(user)
    tldr_match = _TLDR_LINE_RE.search(user)
    title = title_match.group(1).strip() if title_match else ""
    tldr = tldr_match.group(1).strip() if tldr_match else ""
    haystack = set(_content_words(title)) | set(_content_words(tldr))

    candidate_words = [
        (name, set(_content_words(name)) | {w for alias in aliases for w in _content_words(alias)})
        for name, aliases in candidates
    ]
    existing: list[dict[str, Any]] = []
    for name, words in candidate_words:
        if len(existing) >= max_labels:
            break
        if words & haystack:
            shared = sorted(words & haystack)[0]
            existing.append(
                {
                    "name": name,
                    "confidence": _confidence(seed, name),
                    "rationale": (
                        f"Mock: the title or tldr mentions “{shared}”, which the label covers."
                    ),
                }
            )

    # Prefer existing (the prompt's rule): new labels are proposed only when no candidate fits.
    new: list[dict[str, Any]] = []
    if not existing and max_labels > 0:
        taken = {name.lower() for name, _ in candidates}
        taken |= {alias.lower() for _, aliases in candidates for alias in aliases}
        title_words = _content_words(title) or _content_words(tldr) or ["mock", "topic"]
        proposals = [_title_case(title_words[0])]
        if len(title_words) > 1:
            proposals.append(f"{_title_case(title_words[0])} {_title_case(title_words[1])}")
        for proposal in proposals:
            if len(new) >= min(2, max_labels):
                break
            if proposal.lower() in taken:
                continue
            new.append(
                {
                    "name": proposal,
                    "description": f"Mock label for papers about {proposal.lower()}.",
                    "rationale": (
                        f"Mock: no candidate covers {proposal.lower()}; the paper's title "
                        f"is about {title_words[0]}."
                    ),
                }
            )
            taken.add(proposal.lower())

    base["existing_labels"] = existing
    base["new_labels"] = new
    return base


def _parse_dedup_names(user: str) -> list[str]:
    """The two label names of a rendered ``label_dedup`` user prompt (``Label A:`` / ``Label B:``
    each followed by a ``### name`` heading)."""
    names: list[str] = []
    lines = user.splitlines()
    for index, line in enumerate(lines):
        if line.strip() in ("Label A:", "Label B:") and index + 1 < len(lines):
            heading = lines[index + 1]
            if heading.startswith("### "):
                names.append(heading[4:].strip())
    return names


def label_dedup_answer(schema: Any, messages: Sequence[Any], seed: str) -> Any:
    """``LabelDedupOutput``: ``same`` when the two names share their first word (deterministic)."""
    base = generate_from_schema(schema, seed=seed)
    names = _parse_dedup_names(_role_text(messages, "user"))
    same = (
        len(names) == 2
        and bool(names[0].split())
        and names[0].split()[0].lower() == names[1].split()[0].lower()
    )
    base["same"] = same
    if len(names) == 2:
        base["rationale"] = f"Mock: “{names[0]}” and “{names[1]}” " + (
            "share their first word, so they denote the same concept."
            if same
            else "do not share their first word, so they are different concepts."
        )
    else:
        base["rationale"] = "Mock: could not parse both label names from the prompt."
    return base


def _parse_label_name(system: str, user: str) -> str:
    """The label name of a rendered review prompt (``Label: ### name`` in the system message of
    ``review_update``, ``Label: name — …`` in the user message of the others)."""
    for text in (system, user):
        marker = text.find("Label:")
        if marker < 0:
            continue
        rest = text[marker + len("Label:") :].lstrip()
        if rest.startswith("### "):
            return rest[4:].splitlines()[0].strip()
        first = rest.splitlines()[0] if rest.splitlines() else ""
        return first.split("—")[0].strip() or "label"
    return "label"


def _review_content_md(label_name: str, keys: Sequence[str], *, include_invented: bool) -> str:
    """Markdown with the default sections (design §6.8), citing the given keys round-robin and
    (for the update/rebuild tasks) one invented key that the engine must strip."""
    lines = [f"# {label_name} — literature review (mock)", ""]
    for index, section in enumerate(_REVIEW_SECTIONS):
        lines.append(f"## {section}")
        lines.append("")
        if keys:
            key = keys[index % len(keys)]
            lines.append(f"Mock {section.lower()} note, citing [@{key}].")
        else:
            lines.append(f"Mock {section.lower()} note.")
        if include_invented and section == "Open questions":
            lines.append(f"An invented citation the system must strip: [@{INVENTED_CITATION_KEY}].")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def review_page_answer(schema: Any, messages: Sequence[Any], seed: str) -> Any:
    """``ReviewUpdateOutput`` / ``ReviewRebuildOutput``: a full Markdown page with the default
    sections, citing only the allowed keys parsed from the prompt's allowed-keys list (the new
    papers' keys for an incremental update) plus one invented key."""
    base = generate_from_schema(schema, seed=seed)
    system, user = _role_text(messages, "system"), _role_text(messages, "user")
    # The allowed-keys list is in the system message of ``review_update`` and in the user
    # message of ``review_rebuild`` — parse both.
    allowed = _ALLOWED_KEY_RE.findall(system) + _ALLOWED_KEY_RE.findall(user)
    new_paper_keys = _PAPER_KEY_RE.findall(user)
    keys = new_paper_keys or allowed
    label_name = _parse_label_name(system, user)
    base["content_md"] = _review_content_md(label_name, keys, include_invented=True)
    cited = len(keys)
    base["change_summary"] = (
        f"Mock update of the “{label_name}” page: integrated {cited} paper(s) into the existing "
        "sections. Existing content was preserved where not contradicted. Citations use only the "
        "allowed keys."
    )
    return base


def review_notes_answer(schema: Any, messages: Sequence[Any], seed: str) -> Any:
    """``ReviewNotesOutput``: short cluster notes plus themes."""
    base = generate_from_schema(schema, seed=seed)
    system, user = _role_text(messages, "system"), _role_text(messages, "user")
    allowed = _ALLOWED_KEY_RE.findall(system) + _ALLOWED_KEY_RE.findall(user)
    paper_keys = _PAPER_KEY_RE.findall(user)
    keys = paper_keys or allowed
    label_name = _parse_label_name(system, user)
    label_words = _content_words(label_name)
    themes = [word.capitalize() for word in label_words[:3]] or ["Mock Theme"]
    lines = [f"## Cluster notes for {label_name} (mock)", ""]
    for index, theme in enumerate(themes):
        lines.append(f"- {theme}: mock observation")
        if keys:
            lines[-1] += f" (see [@{keys[index % len(keys)]}])"
        lines.append("")
    base["notes_md"] = "\n".join(lines).rstrip() + "\n"
    base["themes"] = themes
    return base


_ITEM_BLOCK_RE = re.compile(r"^Item (\S+):$", re.MULTILINE)
_ITEM_TITLE_RE = re.compile(r"^  title: (.+)$", re.MULTILINE)


def _parse_check_items(user: str) -> list[tuple[str, str | None, str | None]]:
    """The items of a rendered ``check_references`` user prompt: ``(item_id, reference title,
    candidate title)`` per ``Item <id>:`` block (the first ``title:`` line is the reference's,
    the one after a ``Candidate`` line the candidate's)."""
    blocks = _ITEM_BLOCK_RE.split(user)
    # split yields [prefix, id1, body1, id2, body2, ...]
    out: list[tuple[str, str | None, str | None]] = []
    for index in range(1, len(blocks) - 1, 2):
        item_id, body = blocks[index], blocks[index + 1]
        titles = _ITEM_TITLE_RE.findall(body)
        reference_title = titles[0] if titles else None
        candidate_title = titles[1] if len(titles) > 1 else None
        out.append((item_id, reference_title, candidate_title))
    return out


def _shared_word_share(a: str | None, b: str | None) -> float:
    """The share of the shorter title's content words that also occur in the longer one."""
    if not a or not b:
        return 0.0
    wa = {w for w in _WORD_RE.findall(a.lower()) if w not in _LABEL_STOPWORDS}
    wb = {w for w in _WORD_RE.findall(b.lower()) if w not in _LABEL_STOPWORDS}
    if not wa or not wb:
        return 0.0
    smaller, larger = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    return len(smaller & larger) / len(smaller)


def check_references_answer(schema: Any, messages: Sequence[Any], seed: str) -> Any:
    """``CheckReferencesOutput``: one item per echoed ``item_id``; ``same_work`` when
    the reference and candidate titles share most words, else ``different_work``; an item without
    a candidate and without a title is ``not_a_reference``. A ``different_work`` states its
    ``basis``: ``contradicting_written_entry`` when the item's block carries a STRONG WRITTEN
    MATCH (titles equivalent), else ``implausible_candidate``; other verdicts use ``none``."""
    base = generate_from_schema(schema, seed=seed)
    user = _role_text(messages, "user")
    items = _parse_check_items(user)
    out: list[dict[str, Any]] = []
    blocks = _ITEM_BLOCK_RE.split(user)
    bodies = {blocks[i]: blocks[i + 1] for i in range(1, len(blocks) - 1, 2)}
    for item_id, reference_title, candidate_title in items:
        if candidate_title is None:
            verdict = "same_work" if reference_title else "not_a_reference"
        elif _shared_word_share(reference_title, candidate_title) >= 0.5:
            verdict = "same_work"
        else:
            verdict = "different_work"
        if verdict == "different_work":
            basis = (
                "contradicting_written_entry"
                if "STRONG WRITTEN MATCH" in bodies.get(item_id, "")
                else "implausible_candidate"
            )
        else:
            basis = "none"
        out.append(
            {
                "item_id": item_id,
                "verdict": verdict,
                "basis": basis,
                "kind": "web" if "url:" in bodies.get(item_id, "") else "paper",
                "confidence": 0.8,
                "reason": (
                    f"Mock: reference title {reference_title!r} vs candidate {candidate_title!r} "
                    f"-> {verdict} (basis {basis})."
                ),
            }
        )
    base["items"] = out
    return base


#: ``response_format.json_schema.name`` -> the semantic answerer for that output model.
SCHEMA_ANSWERERS: dict[str, Callable[[Any, Sequence[Any], str], Any]] = {
    "CheckReferencesOutput": check_references_answer,
    "LabelPaperOutput": label_paper_answer,
    "LabelDedupOutput": label_dedup_answer,
    "ReviewUpdateOutput": review_page_answer,
    "ReviewRebuildOutput": review_page_answer,
    "ReviewNotesOutput": review_notes_answer,
}


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _response_schema(body: dict[str, Any]) -> tuple[Any, str]:
    """The ``(schema, name)`` of the request's ``response_format``, or ``(None, "")``."""
    response_format = body.get("response_format")
    if not isinstance(response_format, dict):
        return None, ""
    if response_format.get("type") == "json_schema":
        json_schema = response_format.get("json_schema")
        if isinstance(json_schema, dict):
            schema = json_schema.get("schema")
            name = json_schema.get("name")
            return (schema if isinstance(schema, dict) else None), str(name or "")
    return None, ""


def complete_from_request(body: dict[str, Any]) -> dict[str, Any]:
    """Build the OpenAI chat-completion response for one request body (deterministic per body)."""
    model = str(body.get("model") or "mock-llm")
    raw_messages = body.get("messages")
    messages: list[Any] = list(raw_messages) if isinstance(raw_messages, list) else []
    schema, schema_name = _response_schema(body)
    canonical = json.dumps(
        {"model": model, "messages": messages, "response_format": body.get("response_format")},
        sort_keys=True,
        default=str,
    )
    seed = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    echo_ids = extract_echo_ids(messages)
    answerer = SCHEMA_ANSWERERS.get(schema_name) if schema is not None else None
    if answerer is not None:
        content_obj = answerer(schema, messages, seed)
    elif schema is not None:
        content_obj = generate_from_schema(schema, seed=seed, echo_ids=echo_ids)
    else:
        content_obj = {"mock_llm_note": f"no json_schema response format requested ({seed[:8]})"}
    content = json.dumps(content_obj, ensure_ascii=False)
    prompt_tokens = sum(
        _approx_tokens(str(m.get("content", ""))) for m in messages if isinstance(m, dict)
    )
    completion_tokens = _approx_tokens(content)
    logger.info(
        "mock llm: chat completion model=%s schema=%s echo_ids=%d seed=%s",
        model,
        schema_name or "-",
        len(echo_ids),
        seed[:12],
    )
    return {
        "id": f"chatcmpl-{seed[:12]}",
        "object": "chat.completion",
        "created": 1_700_000_000 + _hash_int(seed) % 100_000_000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def embeddings_from_request(body: dict[str, Any]) -> dict[str, Any]:
    """Build the OpenAI embeddings response for one request body (deterministic per body)."""
    model = str(body.get("model") or "mock-embed")
    raw_input = body.get("input")
    if isinstance(raw_input, str):
        texts = [raw_input]
    elif isinstance(raw_input, list):
        texts = [item if isinstance(item, str) else str(item) for item in raw_input]
    else:
        texts = []
    prompt_tokens = sum(_approx_tokens(text) for text in texts)
    logger.info("mock llm: embeddings model=%s inputs=%d", model, len(texts))
    return {
        "object": "list",
        "data": [
            {"object": "embedding", "index": index, "embedding": fake_embedding(text)}
            for index, text in enumerate(texts)
        ],
        "model": model,
        "usage": {"prompt_tokens": prompt_tokens, "total_tokens": prompt_tokens},
    }


async def _read_json_body(request: Request) -> dict[str, Any] | JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": "mock llm: malformed JSON body",
                    "type": "invalid_request_error",
                }
            },
        )
    if not isinstance(body, dict):
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": "mock llm: body must be a JSON object",
                    "type": "invalid_request_error",
                }
            },
        )
    return body


# --- streaming chat (sprint 7) -------------------------------------------------------------------
#
# See the module docstring for the scenarios. The mock is stateless: everything it needs is in
# the request (the marker in the last user message, the tool results already in the messages,
# the scope paper's key in the system message).

#: The scenario markers recognized in the last user message (see the module docstring).
SCENARIO_MARKERS = ("[e2e:read]", "[e2e:general]", "[e2e:note]", "[e2e:slow]")

#: ``[e2e:slow]``: how many text deltas the answer streams in, and the delay between them.
SLOW_DELTA_COUNT = 20
SLOW_DELTA_DELAY_S = 0.3

#: The scope paper's citation key, from a ``citation key: @<key>`` line in any message (the
#: harness's system message keeps it inside a paper-header block; the ``@`` is optional and
#: the match is case-insensitive).
_SCOPE_KEY_RE = re.compile(r"citation\s+key:\s*@?([A-Za-z0-9_.\-]+)", re.IGNORECASE)


def _last_user_text(messages: Sequence[Any]) -> str:
    """The content of the last ``user`` message (markers included)."""
    for message in reversed(list(messages)):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
    return ""


def _last_user_index(messages: Sequence[Any]) -> int:
    """The index of the last ``user`` message, or ``-1``."""
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], dict) and messages[index].get("role") == "user":
            return index
    return -1


def _tool_result_count(messages: Sequence[Any]) -> int:
    """How many ``tool`` messages (tool results) the request carries **after the last user
    message** — earlier turns' stubs do not count as this turn's tool calls."""
    last_user = _last_user_index(messages)
    return sum(
        1
        for index, m in enumerate(messages)
        if index > last_user and isinstance(m, dict) and m.get("role") == "tool"
    )


def _scope_paper_key(messages: Sequence[Any]) -> str | None:
    """The scope paper's citation key, or ``None`` when there is none.

    The key is read from a ``citation key: @<key>`` line (case-insensitive, the ``@`` optional,
    trailing punctuation stripped). In a **library-scope** conversation the system message has no
    paper header, and then only a system message's header line counts — a key mentioned in a user
    message of a library chat is not a scope paper. Without any system message, all messages
    are searched."""
    system_contents = [
        str(m.get("content"))
        for m in messages
        if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str)
    ]
    search_in = (
        system_contents
        if system_contents
        else [
            str(m.get("content"))
            for m in messages
            if isinstance(m, dict) and isinstance(m.get("content"), str)
        ]
    )
    for content in search_in:
        match = _SCOPE_KEY_RE.search(content)
        if match is not None:
            return match.group(1).rstrip(".,;:!?)")
    if system_contents:
        return None  # a system message exists but has no paper header: library scope
    return None


def _last_tool_result(messages: Sequence[Any]) -> Any:
    """The parsed JSON content of the last ``tool`` message, or ``None``."""
    for message in reversed(list(messages)):
        if isinstance(message, dict) and message.get("role") == "tool":
            content = message.get("content")
            if isinstance(content, str):
                try:
                    return json.loads(content)
                except ValueError:
                    return content
    return None


def _find_first_dict(node: Any, required: tuple[str, ...]) -> dict[str, Any] | None:
    """The first dict (depth-first) that carries all of ``required`` keys with usable values."""
    if isinstance(node, dict):
        if all(key in node for key in required):
            return node
        for value in node.values():
            found = _find_first_dict(value, required)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_first_dict(value, required)
            if found is not None:
                return found
    return None


def _stream_chunk(delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-mock-stream",
        "object": "chat.completion.chunk",
        "created": 1_700_000_000,
        "model": "mock-llm",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def _stream_usage_chunk(prompt_tokens: int, completion_tokens: int) -> dict[str, Any]:
    return {
        "id": "chatcmpl-mock-stream",
        "object": "chat.completion.chunk",
        "created": 1_700_000_000,
        "model": "mock-llm",
        "choices": [],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _tool_call_chunk(seed: str, calls: Sequence[tuple[str, str, dict[str, Any]]]) -> dict[str, Any]:
    """One chunk carrying every tool call **complete** (the recording's shape: same chunk, each
    with ``index``, a 9-character alphanumeric ``id``, ``name`` and the full ``arguments``)."""
    tool_calls = []
    for index, (name, _arg_seed, arguments) in enumerate(calls):
        call_id = hashlib.sha256(f"{seed}:call:{index}".encode()).hexdigest()[:9]
        tool_calls.append(
            {
                "index": index,
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        )
    return _stream_chunk({"role": "assistant", "tool_calls": tool_calls})


def _split_answer(text: str, parts: int) -> list[str]:
    """Split ``text`` into about ``parts`` deltas (word groups); concatenating the deltas
    reproduces the text."""
    words = text.split(" ")
    if len(words) <= parts:
        return [text]
    per = -(-len(words) // parts)  # ceil
    out: list[str] = []
    for start in range(0, len(words), per):
        piece = " ".join(words[start : start + per])
        if start + per < len(words):
            piece += " "
        out.append(piece)
    return out


def stream_chunks_from_request(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The SSE chunks answering one streaming chat request, deterministic per request body.

    The scenario comes from the marker in the last user message and the tool results already
    in the request (see the module docstring); the last chunk carries the usage."""
    model = str(body.get("model") or "mock-llm")
    raw_messages = body.get("messages")
    messages: list[Any] = list(raw_messages) if isinstance(raw_messages, list) else []
    canonical = json.dumps({"model": model, "messages": messages}, sort_keys=True, default=str)
    seed = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    last_user = _last_user_text(messages)
    marker = next((m for m in SCENARIO_MARKERS if m in last_user), None)
    question = last_user
    for m in SCENARIO_MARKERS:
        question = question.replace(m, "")
    question = " ".join(question.split()) or "the question"
    n_tools = _tool_result_count(messages)
    paper_key = _scope_paper_key(messages)
    # The harness's final budget call sends tool_choice="none" (or no tools): answer with
    # text only, no tool call.
    allow_tools = (
        body.get("tool_choice") != "none"
        and isinstance(body.get("tools"), list)
        and len(body["tools"]) > 0
    )

    def answer_chunks(answer: str, parts: int = 4) -> list[dict[str, Any]]:
        deltas = _split_answer(answer, parts)
        chunks = [_stream_chunk({"content": piece}) for piece in deltas]
        chunks.append(_stream_chunk({}, finish_reason="stop"))
        return chunks

    def tool_chunks(calls: Sequence[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
        return [_tool_call_chunk(seed, calls), _stream_chunk({}, finish_reason="tool_calls")]

    produced = ""
    if marker == "[e2e:general]":
        answer = (
            "Backpropagation was popularized by Rumelhart, Hinton and Williams in 1986.\n\n"
            "> [!GENERAL]\n"
            "> This is general knowledge, not from your papers: the gradient is computed with "
            "the chain rule.\n"
            "> No citation applies here."
        )
        chunks = answer_chunks(answer)
        produced = answer
    elif marker == "[e2e:slow]":
        answer = " ".join(
            f"Delta {i + 1} of the slow mock answer streams in on its own."
            for i in range(SLOW_DELTA_COUNT)
        )
        chunks = answer_chunks(answer, parts=SLOW_DELTA_COUNT)
        produced = answer
    elif marker == "[e2e:note]":
        if paper_key is None:
            answer = (
                "I could not find the scope paper of this conversation (no `citation key:` line "
                "in the context), so I cannot propose a note for it."
            )
            chunks = answer_chunks(answer)
            produced = answer
        elif n_tools == 0 and allow_tools:
            chunks = tool_chunks(
                [
                    (
                        "propose_note",
                        "note",
                        {
                            "paper": paper_key,
                            "text": f"Mock note about: {question}.",
                            "mode": "append",
                        },
                    )
                ]
            )
            produced = json.dumps({"paper": paper_key, "text": question})
        else:
            answer = (
                f"I proposed a note on @{paper_key} for you to confirm or dismiss; nothing is "
                "saved until you do."
            )
            chunks = answer_chunks(answer)
            produced = answer
    elif marker == "[e2e:read]":
        if paper_key is None:
            answer = (
                "I could not find the scope paper of this conversation (no `citation key:` "
                "line in the context), so I cannot read it."
            )
            chunks = answer_chunks(answer)
            produced = answer
        elif n_tools == 0 and allow_tools:
            chunks = tool_chunks([("get_outline", "outline", {"paper": paper_key})])
            produced = json.dumps({"paper": paper_key})
        elif n_tools == 1 and allow_tools:
            chunks = tool_chunks([("read_paper", "read", {"paper": paper_key, "pages": "1-3"})])
            produced = json.dumps({"paper": paper_key, "pages": "1-3"})
        else:
            result = _last_tool_result(messages)
            key_dict = _find_first_dict(result, ("citation_key",)) if result is not None else None
            pages_dict = _find_first_dict(result, ("pages",)) if result is not None else None
            key = key_dict.get("citation_key") if key_dict else None
            page_from = None
            if pages_dict is not None and isinstance(pages_dict.get("pages"), dict):
                page_from = pages_dict["pages"].get("from")
            citation = f" [@{key}, p. {page_from}]" if key and page_from else ""
            scope_name = paper_key or "the scope paper"
            answer = f"Here is what @{scope_name} says at the start of the paper{citation}."
            chunks = answer_chunks(answer)
            produced = answer
    else:  # default: search, then answer with a verified citation
        if n_tools == 0 and allow_tools:
            chunks = tool_chunks([("search_library", "search", {"query": question, "limit": 8})])
            produced = json.dumps({"query": question})
        else:
            result = _last_tool_result(messages)
            passage = _find_first_dict(result, ("citation_key", "page_from")) if result else None
            if passage is not None and passage.get("page_from") is not None:
                citation = f" [@{passage['citation_key']}, p. {passage['page_from']}]"
            elif passage is not None:
                citation = f" [@{passage['citation_key']}]"
            else:
                citation = ""
            answer = f'According to your library, here is the answer to "{question}"{citation}.'
            chunks = answer_chunks(answer)
            produced = answer

    prompt_tokens = sum(
        _approx_tokens(str(m.get("content", ""))) for m in messages if isinstance(m, dict)
    )
    completion_tokens = _approx_tokens(produced)
    chunks.append(_stream_usage_chunk(prompt_tokens, completion_tokens))
    logger.info(
        "mock llm: stream model=%s marker=%s tool_results=%d chunks=%d seed=%s",
        model,
        marker or "default",
        n_tools,
        len(chunks),
        seed[:12],
    )
    return chunks


async def _sse_lines(
    chunks: Sequence[dict[str, Any]], *, delay_s: float = 0.0
) -> AsyncIterator[bytes]:
    """The SSE body of a streaming answer: one ``data:`` line per chunk, then ``[DONE]``."""
    for index, item in enumerate(chunks):
        yield b"data: " + json.dumps(item).encode() + b"\n\n"
        if delay_s and index < len(chunks) - 1:
            await asyncio.sleep(delay_s)
    yield b"data: [DONE]\n\n"


def attach_llm_routes(app: FastAPI) -> None:
    """Mount the mock LLM endpoints on ``app`` (call before any catch-all route)."""

    async def chat_completions(request: Request) -> Response:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        if body.get("stream") is True:
            chunks = stream_chunks_from_request(body)
            raw_messages = body.get("messages")
            message_list: list[Any] = list(raw_messages) if isinstance(raw_messages, list) else []
            slow = "[e2e:slow]" in _last_user_text(message_list)
            return StreamingResponse(
                _sse_lines(chunks, delay_s=SLOW_DELTA_DELAY_S if slow else 0.0),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache"},
            )
        return JSONResponse(complete_from_request(body))

    async def embeddings(request: Request) -> Response:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        return JSONResponse(embeddings_from_request(body))

    for path in LLM_CHAT_PATHS:
        app.add_api_route(path, chat_completions, methods=["POST"], include_in_schema=False)
    for path in LLM_EMBEDDING_PATHS:
        app.add_api_route(path, embeddings, methods=["POST"], include_in_schema=False)
