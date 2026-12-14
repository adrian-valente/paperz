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

This module is a dev tool: it is only mounted by :mod:`paperz.devtools.mock_sources`.
"""

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from paperz.contracts.fakes import fake_embedding

logger = logging.getLogger("paperz.devtools.mock_llm")

__all__ = [
    "INVENTED_CITATION_KEY",
    "LLM_CHAT_PATHS",
    "LLM_EMBEDDING_PATHS",
    "SCHEMA_ANSWERERS",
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


def attach_llm_routes(app: FastAPI) -> None:
    """Mount the mock LLM endpoints on ``app`` (call before any catch-all route)."""

    async def chat_completions(request: Request) -> Response:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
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
