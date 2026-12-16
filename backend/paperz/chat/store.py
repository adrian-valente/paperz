"""Chat persistence over Postgres (sprint 7, lane C3): conversations, messages, tool calls,
note proposals. Every method opens and closes its own short session."""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.chat import ChatStore


def build_chat_store(sessionmaker: async_sessionmaker[AsyncSession]) -> ChatStore:
    """The Postgres chat store. Implemented by lane C3."""
    raise NotImplementedError("the chat store is implemented by sprint 7 lane C3")
