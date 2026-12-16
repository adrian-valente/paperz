/**
 * The chat side panel (sprint 7): opened from any page by the shell's Chat entry (or the Ask
 * buttons on a paper and in its reader), it floats on the right — a bottom sheet in a narrow
 * window — and shows the scope of the current route (a paper on its page and in the reader,
 * the library elsewhere) as a chip, the recent conversations of that scope, "New conversation",
 * and "Open in full page" (`/chat/$conversationId`, or `/chat` for the whole list).
 *
 * The provider lives in the app shell (`AppShell`), so every entry point shares one panel.
 */

import { useNavigate } from "@tanstack/react-router";
import { ArrowUpRight, ChevronLeft, MessagesSquare } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { ChatThread } from "@/components/chat/chat-thread";
import { ConversationList, NewConversationButton } from "@/components/chat/conversation-list";
import { useChatScope, type ChatScopeInfo } from "@/components/chat/chat-scope";
import { ScopeChip } from "@/components/chat/scope-chip";
import { useCreateConversation } from "@/components/chat/chat-api";
import { DRAWER_QUERY } from "@/components/layout/sidebar-state";
import { useMediaQuery } from "@/components/layout/use-media-query";
import { SideSheet } from "@/components/primitives/side-sheet";
import { useCachedPaperDetail } from "@/components/papers/use-papers";
import { ACTION_BUTTON } from "@/components/papers/paper-ui";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

// --- provider -------------------------------------------------------------------------------------

export interface ChatPanelValue {
  open: boolean;
  /** The scope the panel was opened with. */
  scope: ChatScopeInfo;
  /** The conversation shown in the panel; null for the list of recent ones. */
  conversationId: string | null;
  /** Open the panel (with the route's scope unless given). */
  openPanel: (scope?: ChatScopeInfo) => void;
  closePanel: () => void;
  selectConversation: (id: string | null) => void;
  /** Create a conversation in the panel's scope and show it. */
  newConversation: () => void;
  creating: boolean;
}

const ChatPanelContext = createContext<ChatPanelValue>({
  open: false,
  scope: { scope: "library", paperId: null },
  conversationId: null,
  openPanel: () => {},
  closePanel: () => {},
  selectConversation: () => {},
  newConversation: () => {},
  creating: false,
});

/** The panel's state; outside the shell every action is a no-op (unit tests). */
export function useChatPanel(): ChatPanelValue {
  return useContext(ChatPanelContext);
}

export function ChatPanelProvider({ children }: { children: ReactNode }) {
  const routeScope = useChatScope();
  const routeScopeRef = useRef(routeScope);
  useEffect(() => {
    routeScopeRef.current = routeScope;
  }, [routeScope]);
  const scopeRef = useRef(routeScope);
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState<ChatScopeInfo>(routeScope);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const create = useCreateConversation();

  const openPanel = useCallback((next?: ChatScopeInfo) => {
    const resolved = next ?? routeScopeRef.current;
    // A scope change resets the conversation: paper B's chip must not sit over paper A's thread.
    if (resolved.scope !== scopeRef.current.scope || resolved.paperId !== scopeRef.current.paperId) {
      setConversationId(null);
    }
    scopeRef.current = resolved;
    setScope(resolved);
    setOpen(true);
  }, []);
  const closePanel = useCallback(() => setOpen(false), []);
  const selectConversation = useCallback((id: string | null) => setConversationId(id), []);
  const newConversation = useCallback(() => {
    create.mutate(
      { scope: scope.scope, paper_id: scope.paperId ?? undefined },
      { onSuccess: (conversation) => setConversationId(conversation.id) },
    );
  }, [create, scope]);

  const value = useMemo<ChatPanelValue>(
    () => ({
      open,
      scope,
      conversationId,
      openPanel,
      closePanel,
      selectConversation,
      newConversation,
      creating: create.isPending,
    }),
    [open, scope, conversationId, openPanel, closePanel, selectConversation, newConversation, create.isPending],
  );

  return (
    <ChatPanelContext.Provider value={value}>
      {children}
      <ChatPanel />
    </ChatPanelContext.Provider>
  );
}

// --- the panel -------------------------------------------------------------------------------------

/** The panel's scope chip; a paper scope's title comes from the cached paper detail. */
function PanelScopeChip({ scope }: { scope: ChatScopeInfo }) {
  const cached = useCachedPaperDetail(scope.paperId ?? "");
  return <ScopeChip scope={scope.scope} paperTitle={scope.paperId === null ? null : (cached.data?.title ?? null)} />;
}

function ChatPanel() {
  const panel = useChatPanel();
  const navigate = useNavigate();
  const narrow = useMediaQuery(DRAWER_QUERY);


  const openInFullPage = () => {
    panel.closePanel();
    void navigate(panel.conversationId === null ? { to: "/chat" } : { to: "/chat/$conversationId", params: { conversationId: panel.conversationId } });
  };
  const openAllConversations = () => {
    panel.closePanel();
    void navigate({ to: "/chat" });
  };

  return (
    <SideSheet
      variant="floating"
      side={narrow ? "bottom" : "right"}
      open={panel.open}
      onOpenChange={(next) => (next ? panel.openPanel() : panel.closePanel())}
      // The panel is not modal: interacting with the page behind it (Ask on another paper,
      // a link) must not close it.
      onInteractOutside={(event) => event.preventDefault()}
      // Escape closes the panel only when the focus is inside it: Escape in the reader's or the
      // notes editor's field (or in another dialog) must not close the chat. Radix calls this
      // only when the panel is the top layer, without stopping propagation.
      onEscapeKeyDown={(event) => {
        const content = document.querySelector('[data-testid="chat-panel"]');
        const active = document.activeElement;
        if (content !== null && active !== null && content.contains(active)) return; // let Radix close it
        event.preventDefault();
      }}
      title="Chat"
      eyebrow={<PanelScopeChip scope={panel.scope} />}
      closeLabel="Close chat"
      testId="chat-panel"
      className={cn("w-[min(440px,calc(100vw-1.5rem))] sm:max-w-none")}
    >
      <div className="flex h-[calc(100%-4.5rem)] min-h-0 flex-col px-[22px] pt-3 pb-4">
        {panel.conversationId !== null ? (
          <div className="flex min-h-0 flex-1 flex-col">
            <div className="flex shrink-0 items-center gap-2 pb-2">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => panel.selectConversation(null)}
                data-testid="chat-back-to-list"
              >
                <ChevronLeft aria-hidden />
                Conversations
              </Button>
              <span className="flex-1" />
              <Button type="button" variant="ghost" size="sm" onClick={openInFullPage} data-testid="open-full-page">
                <ArrowUpRight aria-hidden />
                Open in full page
              </Button>
            </div>
            {/* Keyed by conversation: switching conversations never carries a live turn over. */}
            <ChatThread
              key={panel.conversationId}
              conversationId={panel.conversationId}
              placeholder={panel.scope.scope === "paper" ? "Ask about this paper…" : "Ask your library…"}
            />
          </div>
        ) : (
          <>
            <div className="flex shrink-0 items-center gap-2 pb-2">
              <NewConversationButton onCreate={panel.newConversation} busy={panel.creating} />
              <Button type="button" variant="ghost" size="sm" onClick={openAllConversations} data-testid="all-conversations">
                <ArrowUpRight aria-hidden />
                All conversations
              </Button>
            </div>
            <ConversationList
              filters={{ scope: panel.scope.scope, paper_id: panel.scope.paperId ?? undefined, limit: 10 }}
              onSelect={(id) => panel.selectConversation(id)}
              className="min-h-0 flex-1"
            />
          </>
        )}
      </div>
    </SideSheet>
  );
}

// --- entry points ----------------------------------------------------------------------------------

/** The "Ask" button of a paper's page and of its reader: opens the panel in that paper's scope. */
export function AskChatButton({ paperId, className }: { paperId: string; className?: string }) {
  const { openPanel } = useChatPanel();
  return (
    <button
      type="button"
      className={cn(ACTION_BUTTON, "inline-flex items-center", className)}
      onClick={() => openPanel({ scope: "paper", paperId })}
      aria-label="Ask about this paper"
      title="Ask about this paper"
      data-testid="ask-chat-button"
    >
      <MessagesSquare aria-hidden />
      Ask
    </button>
  );
}
