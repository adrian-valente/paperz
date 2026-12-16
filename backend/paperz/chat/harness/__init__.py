"""The chat harness: turn runner, loop, budgets, context, evidence ledger, citation check
(sprint 7, lane C2)."""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.chat import ChatHarness, ChatStore, ToolRegistry
from paperz.contracts.llm import ChatLlmClient, PromptRepo


def build_chat_harness(
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    llm: ChatLlmClient,
    registry: ToolRegistry,
    store: ChatStore,
    prompts: PromptRepo,
) -> ChatHarness:
    """The harness the API runs turns on. Implemented by lane C2."""
    raise NotImplementedError("the chat harness is implemented by sprint 7 lane C2")
