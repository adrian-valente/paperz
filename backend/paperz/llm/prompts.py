"""Prompt rendering (design §12; ``contracts.llm.PromptTemplate``).

An active ``prompt_templates`` row carries two Jinja2 templates (``system``, ``user``). Rendering
uses ``StrictUndefined`` (a missing variable is a bug in the template or the caller, not something
to silently render as empty) and autoescape off (prompts are plain text, not HTML). The rendered
messages plus :func:`prompt_version` are what a caller passes to
:meth:`LlmClient.complete_structured`; the version string is part of the cache key and is stored
with every output, so a template or taxonomy edit never reuses stale results.
"""

from collections.abc import Mapping
from typing import Any

from jinja2 import Environment, StrictUndefined

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmMessage, PromptRepo, PromptTemplate

__all__ = ["load_and_render", "prompt_version", "render_prompt"]

#: One shared environment: no autoescape (plain-text prompts), strict undefined variables.
_JINJA = Environment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True)


def render_prompt(template: PromptTemplate, **variables: Any) -> list[LlmMessage]:
    """Render ``template`` with ``variables`` into chat messages.

    The system message is omitted when the template's ``system`` is blank; the user message is
    always present.
    """
    messages: list[LlmMessage] = []
    if template.system.strip():
        messages.append(
            {"role": "system", "content": _JINJA.from_string(template.system).render(**variables)}
        )
    messages.append(
        {"role": "user", "content": _JINJA.from_string(template.user).render(**variables)}
    )
    return messages


def prompt_version(
    task: LlmTask,
    template: PromptTemplate,
    taxonomy_versions: Mapping[str, int] | None = None,
) -> str:
    """The version string identifying the prompt that produced some messages: ``"<task>@v<n>"``
    plus, sorted by name, one ``"<taxonomy>@v<n>"`` per taxonomy version the caller rendered in
    (e.g. ``{"paper_types": 3, "citation_types": 2}``). Joined with ``|`` so it stays one string
    for the ``llm_cache.prompt_version`` column and the cache key."""
    parts = [f"{task.value}@v{template.version}"]
    for name, version in sorted((taxonomy_versions or {}).items()):
        parts.append(f"{name}@v{version}")
    return "|".join(parts)


async def load_and_render(
    prompts: PromptRepo,
    task: LlmTask,
    *,
    taxonomy_versions: Mapping[str, int] | None = None,
    **variables: Any,
) -> tuple[list[LlmMessage], str]:
    """Load the active template for ``task`` and render it: returns the messages and the
    ``prompt_version`` to pass to :meth:`LlmClient.complete_structured` (both go into the cache
    key and are stored with the output)."""
    template = await prompts.active(task)
    return render_prompt(template, **variables), prompt_version(task, template, taxonomy_versions)
