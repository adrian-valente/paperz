"""The chat harness: turn runner, loop, budgets, context, evidence ledger, citation check
(sprint 7, lane C2).

- :mod:`paperz.chat.harness.runner` — the turn runner: one asyncio task per turn, the per-turn
  frame buffer (``events(after_seq)``), cancellation, retention of finished turns;
- :mod:`paperz.chat.harness.loop` — the turn loop: model steps, tool execution, budgets,
  cancellation, failure handling, persistence;
- :mod:`paperz.chat.harness.context` — the context builder (harness rule 11) with compaction;
- :mod:`paperz.chat.harness.ledger` / :mod:`paperz.chat.harness.citations` — the evidence ledger
  and the citation check (rule 7);
- :mod:`paperz.chat.harness.prompt` — the system prompt of a turn (the active ``chat`` prompt
  row, the paper header for the paper scope).

The interfaces are in :mod:`paperz.contracts.chat`.
"""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.chat.harness.runner import Harness
from paperz.contracts.chat import ChatHarness, ChatStore, ToolRegistry
from paperz.contracts.llm import ChatLlmClient, PromptRepo

__all__ = ["Harness", "build_chat_harness"]


def build_chat_harness(
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    llm: ChatLlmClient,
    registry: ToolRegistry,
    store: ChatStore,
    prompts: PromptRepo,
) -> ChatHarness:
    """The harness the API runs turns on.

    - ``sessionmaker`` is only used for short sessions (the prompt's paper header, the citation
      check, the tools' own sessions through ``ToolContext``): no session is held while the
      model streams;
    - ``llm`` streams the steps (``stream_chat`` with the registry's chat tools);
    - ``registry`` executes the tool calls;
    - ``store`` persists the turn (``begin_turn`` … ``finish_turn``, ``record_step``,
      ``save_partial``, ``create_proposal``, cancellation);
    - ``prompts`` gives the active ``chat`` prompt (the shipped default when no row exists).

    Lifecycle: call :meth:`ChatHarness.aclose` on API shutdown — it cancels the running turns,
    which are stored as ``cancelled``. Finished turns stay attachable in this process for
    :data:`paperz.chat.harness.runner.FINISHED_TURN_RETENTION_S` seconds.
    """
    return Harness(
        sessionmaker=sessionmaker, llm=llm, registry=registry, store=store, prompts=prompts
    )
