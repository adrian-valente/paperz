/**
 * The chat scope of the current route (sprint 7): on a paper's page and in its reader the chat
 * is about that paper; everywhere else it is about the whole library. The side panel opens with
 * this scope (its Ask buttons pass the paper explicitly).
 */

import { useRouterState } from "@tanstack/react-router";

import type { ChatScope } from "@/lib/chat-stream";

export interface ChatScopeInfo {
  scope: ChatScope;
  /** The paper of a `paper` scope; null for the library. */
  paperId: string | null;
}

const PAPER_ROUTE = /^\/papers\/([^/]+)(?:\/read)?\/?$/;

/** The scope of a pathname: `/papers/$id` and `/papers/$id/read` → that paper, else the library. */
export function chatScopeFromPath(pathname: string): ChatScopeInfo {
  const match = PAPER_ROUTE.exec(pathname);
  if (match !== null) {
    return { scope: "paper", paperId: decodeURIComponent(match[1] ?? "") };
  }
  return { scope: "library", paperId: null };
}

/** The scope of the current route (re-renders on navigation). */
export function useChatScope(): ChatScopeInfo {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  return chatScopeFromPath(pathname);
}
