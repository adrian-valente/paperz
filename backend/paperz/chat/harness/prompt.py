"""The chat system prompt (harness rule 11): rendered per turn from the active ``chat``
``prompt_templates`` row, falling back to the shipped :data:`CHAT_TEMPLATE` when no row exists.

For the paper scope the paper header (citation key, title, year, authors, TL;DR, outline) is
loaded with a short session and rendered into the system template's ``paper`` variable; the user
template wraps the user's message unchanged.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.chat import ChatScope
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import PromptRepo, PromptTemplate
from paperz.llm.defaults.chat import CHAT_TEMPLATE
from paperz.llm.prompts import prompt_version, render_prompt
from paperz.models.analysis import PaperSection, Summary
from paperz.models.papers import Author, Paper, PaperAuthor

__all__ = [
    "load_chat_template",
    "load_paper_header",
    "render_chat_messages",
]

#: The delimiters of the paper header at the end of the system message; delimiter-like tags are
#: stripped from the header's values (they come from PDFs and LLM output, so they are data).
_HEADER_TAG_RE = re.compile(r"</?paper_header>", re.IGNORECASE)


def _sanitize_header_value(value: str) -> str:
    return _HEADER_TAG_RE.sub("", value)


async def load_chat_template(
    prompts: PromptRepo,
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    scope: ChatScope,
    paper_id: UUID | None,
) -> tuple[PromptTemplate, dict[str, Any] | None]:
    """The active ``chat`` template (the shipped default when no active row exists) and, for the
    paper scope, the paper header variables (``None`` for the library scope or a missing paper)."""
    try:
        template = await prompts.active(LlmTask.CHAT)
    except LookupError:
        template = CHAT_TEMPLATE
    paper: dict[str, Any] | None = None
    if scope is ChatScope.PAPER and paper_id is not None:
        paper = await load_paper_header(sessionmaker, paper_id)
    return template, paper


def render_chat_messages(
    template: PromptTemplate,
    *,
    scope: ChatScope,
    paper: Mapping[str, Any] | None,
    content: str,
) -> tuple[str, str, str]:
    """Render the template for one turn: ``(system_text, user_text, prompt_version)``."""
    today = datetime.now(UTC).date().isoformat()
    messages = render_prompt(template, scope=scope.value, paper=paper, today=today, content=content)
    system = next((m["content"] for m in messages if m["role"] == "system"), "")
    user = next((m["content"] for m in messages if m["role"] == "user"), content)
    return system, user, prompt_version(LlmTask.CHAT, template)


async def load_paper_header(
    sessionmaker: async_sessionmaker[AsyncSession], paper_id: UUID
) -> dict[str, Any] | None:
    """The paper header variables of a paper chat, loaded with one short session: citation key,
    title, year, authors (in order), the latest summary's TL;DR and the outline (the sections with
    their number, heading and first page). ``None`` when the paper does not exist."""
    async with sessionmaker.begin() as session:
        paper = (
            await session.execute(select(Paper).where(Paper.id == paper_id))
        ).scalar_one_or_none()
        if paper is None:
            return None
        authors = (
            (
                await session.execute(
                    select(Author.name)
                    .join(PaperAuthor, PaperAuthor.author_id == Author.id)
                    .where(PaperAuthor.paper_id == paper_id)
                    .order_by(PaperAuthor.position, Author.id)
                )
            )
            .scalars()
            .all()
        )
        tldr = (
            await session.execute(
                select(Summary.tldr)
                .where(Summary.paper_id == paper_id)
                .order_by(Summary.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        sections = (
            await session.execute(
                select(PaperSection.number, PaperSection.heading, PaperSection.page_from)
                .where(PaperSection.paper_id == paper_id)
                .order_by(PaperSection.ordinal)
            )
        ).all()
    return {
        "citation_key": _sanitize_header_value(paper.citation_key or ""),
        "title": _sanitize_header_value(paper.title or ""),
        "year": paper.year,
        "authors": _sanitize_header_value(", ".join(authors)),
        "tldr": _sanitize_header_value(tldr or ""),
        "outline": [
            {
                "number": _sanitize_header_value(number) if number else None,
                "heading": _sanitize_header_value(heading or ""),
                "page_from": page_from,
            }
            for number, heading, page_from in sections
        ],
    }
