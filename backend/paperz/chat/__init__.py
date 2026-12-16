"""Chat with one paper or the library (sprint 7): an agent harness whose only access to the
library is the tool registry, the same registry the MCP server (``paperz.mcp``) exposes.

- :mod:`paperz.chat.tools` — the tool registry and the library tools
  (:func:`~paperz.chat.tools.build_tool_registry`);
- :mod:`paperz.chat.harness` — the turn runner, loop, budgets, context, evidence ledger and
  citation check (:func:`~paperz.chat.harness.build_chat_harness`);
- :mod:`paperz.chat.store` — Postgres persistence (:func:`~paperz.chat.store.build_chat_store`).

The interfaces are in :mod:`paperz.contracts.chat`.
"""
