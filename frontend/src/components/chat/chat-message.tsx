/**
 * One message of a chat thread (sprint 7). The user's message is a quiet surface block; the
 * assistant's answer renders as Markdown (`ChatMarkdown`) with its citation chips, the tool
 * activity line, the status and cost (`AnswerMetaLine`), and the live proposal card while the
 * turn streams. A stored message and its live copy are the same component, so the swap when the
 * turn settles is invisible; the component is memoized so a delta re-renders only the live one.
 */

import { memo } from "react";

import { AnswerMetaLine, emptyAnswerText } from "@/components/chat/answer-meta";
import { ChatMarkdown } from "@/components/chat/chat-markdown";
import { LiveAnswer } from "@/components/chat/live-answer";
import type { ChatMessageOut, ChatProposalOut } from "@/components/chat/chat-api";
import { liveProposalView, ProposalCard, proposalViewOf, type ProposalView } from "@/components/chat/proposal-card";
import { liveToActivityItems, toActivityItems, ToolActivityLine } from "@/components/chat/tool-activity";
import { useCachedPaperDetail } from "@/components/papers/use-papers";
import type { TurnStreamState } from "@/lib/chat-stream";
import { cn } from "@/lib/utils";

/** The user's message. */
export function UserMessage({ text, live }: { text: string; live?: boolean }) {
  return (
    <div className={cn("flex justify-end", live && "motion-safe:animate-in fade-in-0")} data-message-role="user">
      <div className="max-w-[85%] rounded-xl rounded-br-sm bg-surface-2 px-3.5 py-2.5 text-[0.9375rem] leading-[22px] whitespace-pre-wrap text-ink">
        {text}
      </div>
    </div>
  );
}

export interface AssistantMessageProps {
  conversationId: string;
  /** The stored message; absent while the turn streams (then `live` carries the answer). */
  message?: ChatMessageOut;
  /** The live view-model of the running turn. */
  live?: TurnStreamState;
}

function AssistantMessageView({ conversationId, message, live }: AssistantMessageProps) {
  const content = live?.text ?? message?.content_md ?? "";
  const citations = live ? live.citations : (message?.citations ?? null);
  const tools = live ? liveToActivityItems(live.tools) : toActivityItems(message?.tool_activity ?? []);
  const status = live ? (live.status ?? "running") : (message?.status ?? null);
  const cost = live ? live.costUsd : (message?.cost_usd ?? null);
  const error = live ? live.error : null;
  const proposal: ProposalView | null = live?.proposal
    ? liveProposalView(live.proposal, null)
    : null;
  // The live proposal's paper title, when the detail is already cached (paper page / reader).
  const cached = useCachedPaperDetail(proposal?.paperId ?? "");
  const proposalWithTitle = proposal === null ? null : liveProposalView(proposal, cached.data?.title ?? null);

  return (
    <div data-message-role="assistant" className="min-w-0">
      {content !== "" ? (
        // Stored answers render whole (ChatMarkdown): the block split is only for live
        // streaming, where split-rendering differences would otherwise be permanent.
        live !== undefined ? (
          <LiveAnswer content={content} citations={citations} />
        ) : (
          <ChatMarkdown content={content} citations={citations} />
        )
      ) : (
        // Empty answer: while streaming "…", a stored one says what happened.
        <p className="text-[0.9375rem] text-ink-2" aria-live="polite" data-testid="empty-answer">
          {live !== undefined && !live.done ? "…" : emptyAnswerText(status)}
        </p>
      )}
      {tools.length > 0 && <ToolActivityLine items={tools} />}
      {proposalWithTitle !== null && <ProposalCard conversationId={conversationId} proposal={proposalWithTitle} />}
      <AnswerMetaLine status={status} costUsd={cost} error={error} />
    </div>
  );
}

/** Memoized: while a turn streams, only the live message re-renders per delta. */
export const AssistantMessage = memo(AssistantMessageView);

/** The pending proposals of the conversation (the detail's list), as cards after the thread. */
export function PendingProposals({
  conversationId,
  proposals,
}: {
  conversationId: string;
  proposals: readonly ChatProposalOut[];
}) {
  const pending = proposals.filter((proposal) => proposal.status === "pending");
  if (pending.length === 0) return null;
  return (
    <>
      {pending.map((proposal) => (
        <ProposalCard key={proposal.id} conversationId={conversationId} proposal={proposalViewOf(proposal)} />
      ))}
    </>
  );
}
