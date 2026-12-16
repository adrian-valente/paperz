/**
 * The chat thread (sprint 7): the stored messages plus the live turn, and the composer at the
 * bottom. Used by the side panel and by the Chat page (`/chat/$conversationId`), which key it by
 * conversation id so switching conversations never carries a live turn over.
 *
 * While a turn streams, only its stored assistant message is replaced by the live copy (the user's
 * question stays); on reload during a turn, `useLiveTurn` re-attaches through the detail's
 * `running_turn_id`. The scroll sticks to the bottom only while the user is already near it.
 */

import { useEffect, useRef } from "react";

import { AssistantMessage, PendingProposals, UserMessage } from "@/components/chat/chat-message";
import { Composer } from "@/components/chat/composer";
import { useChatConversation, useInvalidateChat, type ChatConversationDetail } from "@/components/chat/chat-api";
import { isNearBottom, useLiveTurn } from "@/components/chat/use-live-turn";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { cn } from "@/lib/utils";

function DetailSkeleton() {
  return (
    <div className="flex flex-col gap-4" role="status" aria-label="Loading the conversation">
      <SkeletonBlock className="h-4 w-2/3" />
      <SkeletonBlock className="h-16 w-full" />
      <SkeletonBlock className="h-4 w-1/2" />
    </div>
  );
}

export function ChatThread({
  conversationId,
  placeholder,
  className,
}: {
  conversationId: string;
  placeholder: string;
  className?: string;
}) {
  const query = useChatConversation(conversationId);
  const invalidate = useInvalidateChat();
  const detail: ChatConversationDetail | undefined = query.data;
  const turn = useLiveTurn(conversationId, detail, invalidate);
  const scrollRef = useRef<HTMLDivElement>(null);
  const nearBottomRef = useRef(true);

  // Keep the newest frame in view while the answer streams — but only when already near the
  // bottom (the user scrolled up to read: don't yank them down).
  const lastSeq = turn.live?.lastSeq ?? 0;
  useEffect(() => {
    const element = scrollRef.current;
    if (element !== null && nearBottomRef.current) element.scrollTop = element.scrollHeight;
  }, [lastSeq, detail?.messages.length]);

  let body;
  if (query.isPending) {
    body = <DetailSkeleton />;
  } else if (query.isError) {
    body = (
      <p role="alert" className="text-[0.875rem] text-danger">
        {query.error instanceof Error ? query.error.message : "Could not load the conversation."}
      </p>
    );
  } else {
    const messages = detail?.messages ?? [];
    // Only the assistant message of the live turn is rendered live (same turn id); the user's
    // question stays visible on re-attach.
    const liveTurnId = turn.live?.turnId ?? null;
    const shown =
      liveTurnId === null
        ? messages
        : messages.filter((message) => !(message.role === "assistant" && message.turn_id === liveTurnId));
    // A refetch during the turn already stores the user's message: don't show the bubble twice.
    const storedUserMessage =
      liveTurnId !== null && messages.some((message) => message.role === "user" && message.turn_id === liveTurnId);
    // The live proposal card and the stored pending card must not both show.
    const liveProposalId = turn.live?.proposal?.proposalId ?? null;
    const proposals = (detail?.pending_proposals ?? []).filter(
      (proposal) => proposal.id !== liveProposalId,
    );
    body = (
      <>
        {shown.map((message) =>
          message.role === "user" ? (
            <UserMessage key={message.id} text={message.content_md} />
          ) : (
            <AssistantMessage key={message.id} conversationId={conversationId} message={message} />
          ),
        )}
        {turn.pendingUserMessage !== null && !storedUserMessage && <UserMessage text={turn.pendingUserMessage} live />}
        {turn.live !== null && <AssistantMessage conversationId={conversationId} live={turn.live} />}
        <PendingProposals conversationId={conversationId} proposals={proposals} />
      </>
    );
  }

  return (
    <div className={cn("flex min-h-0 flex-1 flex-col", className)} data-testid="chat-thread">
      <div
        ref={scrollRef}
        onScroll={() => {
          const element = scrollRef.current;
          if (element !== null) nearBottomRef.current = isNearBottom(element);
        }}
        className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto overscroll-contain pr-1"
      >
        {body}
      </div>
      {turn.error !== null && (
        <p role="alert" className="mt-2 text-xs text-danger" data-testid="chat-error">
          {turn.error}
        </p>
      )}
      <Composer
        className="mt-2 shrink-0"
        placeholder={placeholder}
        running={turn.running}
        sending={turn.sending}
        stopEnabled={turn.stopEnabled}
        onSend={turn.send}
        onStop={turn.stop}
      />
    </div>
  );
}
