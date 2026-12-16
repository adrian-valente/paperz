/**
 * The conversation list (sprint 7): every conversation of a scope (the panel) or all of them
 * (the Chat page) — title, scope or paper, date, cost — with rename (inline) and delete (with a
 * confirm dialog). Rows select the conversation; the Chat page navigates to `/chat/$id` instead.
 */

import { useState } from "react";
import { Pencil, Plus, Trash2 } from "lucide-react";

import {
  useChatConversations,
  useDeleteConversation,
  useRenameConversation,
  type ChatConversationFilters,
  type ChatConversationOut,
} from "@/components/chat/chat-api";
import { ScopeChip } from "@/components/chat/scope-chip";
import { formatChatCost } from "@/components/chat/answer-meta";
import { formatQueueTime } from "@/components/queue/queue-labels";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { cn } from "@/lib/utils";

/** The meta line of a row: the scope, the date, the cost when the conversation spent any. */
function conversationMeta(conversation: ChatConversationOut): string {
  const parts = [conversation.scope === "paper" ? "Paper" : "Library", formatQueueTime(conversation.updated_at)];
  if (conversation.total_cost_usd > 0) parts.push(formatChatCost(conversation.total_cost_usd));
  return parts.join(" · ");
}

function ConversationRow({
  conversation,
  selected,
  onSelect,
  onDeleted,
}: {
  conversation: ChatConversationOut;
  selected: boolean;
  onSelect: (id: string) => void;
  onDeleted?: (id: string) => void;
}) {
  const rename = useRenameConversation(conversation.id);
  const del = useDeleteConversation(conversation.id);
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(conversation.title);
  const [confirming, setConfirming] = useState(false);

  const commitRename = () => {
    const next = title.trim();
    setEditing(false);
    if (next !== "" && next !== conversation.title) rename.mutate(next);
    else setTitle(conversation.title);
  };

  return (
    <li
      className={cn(
        "group flex min-w-0 items-start gap-1.5 rounded-md px-2 py-2 outline-none",
        selected ? "bg-surface-2" : "hover:bg-surface-2/60",
      )}
      data-testid="conversation-row"
      data-conversation-id={conversation.id}
    >
      {editing ? (
        // While renaming, the input replaces the row's button (never nested inside it).
        <Input
          aria-label="Conversation title"
          value={title}
          autoFocus
          onChange={(event) => setTitle(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") commitRename();
            if (event.key === "Escape") {
              setTitle(conversation.title);
              setEditing(false);
            }
          }}
          onBlur={commitRename}
          className="h-8 min-w-0 flex-1 text-[0.875rem]"
        />
      ) : (
        <button
          type="button"
          onClick={() => onSelect(conversation.id)}
          aria-label={conversation.title}
          aria-current={selected ? "true" : undefined}
          className="min-w-0 flex-1 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <span className="block truncate text-[0.875rem] font-[560] text-ink">{conversation.title}</span>
          <span className="mt-0.5 flex min-w-0 items-center gap-2 text-xs text-ink-2">
            <ScopeChip scope={conversation.scope} paperTitle={conversation.paper?.title} className="max-w-40 py-0.5 text-[0.6875rem]" />
            <span className="truncate">{conversationMeta(conversation)}</span>
          </span>
        </button>
      )}
      {/* Visible on hover, keyboard focus and touch devices (no hover there). */}
      <span className="flex shrink-0 items-center gap-0.5 opacity-100 [@media(hover:hover)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100">
        <button
          type="button"
          aria-label={`Rename "${conversation.title}"`}
          title="Rename"
          className="grid size-7 place-items-center rounded-sm text-ink-2 outline-none hover:bg-surface hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50"
          onClick={() => {
            setTitle(conversation.title);
            setEditing(true);
          }}
        >
          <Pencil aria-hidden className="size-3.5" />
        </button>
        <button
          type="button"
          aria-label={`Delete "${conversation.title}"`}
          title="Delete"
          className="grid size-7 place-items-center rounded-sm text-ink-2 outline-none hover:bg-surface hover:text-danger focus-visible:ring-2 focus-visible:ring-ring/50"
          onClick={() => setConfirming(true)}
        >
          <Trash2 aria-hidden className="size-3.5" />
        </button>
      </span>
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Delete this conversation?</DialogTitle>
            <DialogDescription>
              “{conversation.title}” and its {conversation.message_count}{" "}
              {conversation.message_count === 1 ? "message" : "messages"} are deleted. Papers and notes are not
              touched.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setConfirming(false)} disabled={del.isPending}>
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={del.isPending}
              onClick={() =>
                del.mutate(undefined, {
                  onSuccess: () => {
                    setConfirming(false);
                    onDeleted?.(conversation.id);
                  },
                })
              }
            >
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </li>
  );
}

/**
 * The conversation list. `filters` scopes it (the panel passes its scope and paper); the Chat
 * page passes none for all conversations. `onSelect` opens one (the page navigates, the panel
 * switches to it).
 */
export function ConversationList({
  filters = {},
  selectedId = null,
  onSelect,
  onDeleted,
  className,
}: {
  filters?: ChatConversationFilters;
  selectedId?: string | null;
  onSelect: (id: string) => void;
  onDeleted?: (id: string) => void;
  className?: string;
}) {
  const query = useChatConversations(filters);
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];

  if (query.isPending) {
    return (
      <div role="status" aria-label="Loading conversations" className={cn("flex flex-col gap-2", className)}>
        {[0, 1, 2].map((index) => (
          <SkeletonBlock key={index} className="h-11 w-full" />
        ))}
      </div>
    );
  }
  if (query.isError) {
    return (
      <p role="alert" className={cn("text-[0.875rem] text-danger", className)}>
        {query.error instanceof Error ? query.error.message : "Could not load the conversations."}
      </p>
    );
  }
  if (items.length === 0) {
    return (
      <p className={cn("px-2 py-4 text-[0.875rem] text-ink-2", className)} data-testid="conversations-empty">
        No conversations yet.
      </p>
    );
  }
  return (
    <div className={cn("flex min-h-0 flex-col", className)}>
      <ul aria-label="Conversations" className="flex min-h-0 flex-col gap-0.5 overflow-y-auto overscroll-contain">
        {items.map((conversation) => (
          <ConversationRow
            key={conversation.id}
            conversation={conversation}
            selected={conversation.id === selectedId}
            onSelect={onSelect}
            onDeleted={onDeleted}
          />
        ))}
      </ul>
      {query.hasNextPage && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="mt-1 self-start"
          onClick={() => void query.fetchNextPage()}
          disabled={query.isFetchingNextPage}
        >
          Load more
        </Button>
      )}
    </div>
  );
}

/** The "New conversation" button of the panel header. */
export function NewConversationButton({ onCreate, busy }: { onCreate: () => void; busy: boolean }) {
  return (
    <Button type="button" variant="outline" size="sm" onClick={onCreate} disabled={busy} data-testid="new-conversation">
      <Plus aria-hidden />
      New
    </Button>
  );
}
