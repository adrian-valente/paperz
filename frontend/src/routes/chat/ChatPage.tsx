/**
 * Chat page (`/chat`, `/chat/$conversationId`; sprint 7): the list of all the user's
 * conversations (title, scope or paper, date, cost — rename and delete with a confirm) and, when
 * one is open, its thread with the composer — the same components as the side panel, with more
 * room. `/chat` without an id shows the list alone.
 */

import { useNavigate, useParams } from "@tanstack/react-router";

import { ChatThread } from "@/components/chat/chat-thread";
import { ConversationList } from "@/components/chat/conversation-list";
import { useChatConversation } from "@/components/chat/chat-api";
import { ScopeChip } from "@/components/chat/scope-chip";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { cn } from "@/lib/utils";

export function ChatPage() {
  const params = useParams({ strict: false });
  const conversationId = typeof params.conversationId === "string" ? params.conversationId : null;
  const navigate = useNavigate();
  const detail = useChatConversation(conversationId);
  const conversation = detail.data?.conversation;

  const select = (id: string) => void navigate({ to: "/chat/$conversationId", params: { conversationId: id } });
  const deleted = (id: string) => {
    if (id === conversationId) void navigate({ to: "/chat" });
  };

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-5 py-4">
      <header className="flex flex-wrap items-baseline gap-x-3 gap-y-2">
        <h1 className="font-serif text-2xl text-ink">Chat</h1>
        {conversation !== undefined && (
          <ScopeChip scope={conversation.scope} paperTitle={conversation.paper?.title} />
        )}
        {conversationId !== null && detail.isPending && <SkeletonBlock className="h-4 w-40" />}
      </header>
      <div
        className={cn(
          "flex min-h-0 gap-6",
          conversationId === null ? "flex-col" : "flex-col lg:flex-row lg:items-start",
        )}
      >
        <aside
          className={cn(
            "min-w-0 shrink-0",
            conversationId === null ? "w-full" : "w-full lg:w-80 lg:sticky lg:top-6",
          )}
          aria-label="Conversations"
        >
          <ConversationList
            selectedId={conversationId}
            onSelect={select}
            onDeleted={deleted}
            filters={{ limit: 50 }}
          />
        </aside>
        {conversationId !== null && (
          <section className="flex min-h-[60vh] min-w-0 flex-1 flex-col lg:h-[calc(100dvh-11rem)]" aria-label="Conversation">
            {/* Keyed by conversation: switching conversations never carries a live turn over. */}
            <ChatThread
              key={conversationId}
              conversationId={conversationId}
              placeholder={
                conversation?.scope === "paper" ? "Ask about this paper…" : "Ask your library…"
              }
            />
          </section>
        )}
      </div>
    </div>
  );
}
