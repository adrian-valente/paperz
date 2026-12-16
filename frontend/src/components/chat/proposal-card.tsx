/**
 * The note-proposal card (sprint 7): the chat proposes text for a paper's note; it is written
 * only when the user confirms (or edits, then confirms). The card shows the paper, whether the
 * text is appended or replaces the note, the editable text, and Confirm / Dismiss.
 *
 * A 409 `note_changed_since_proposal` shows the conflict box with the current `note_md` (an empty
 * note shown as such), disables Confirm (the snapshot does not change, it would 409 again)
 * and offers "Open your note" and Dismiss. Any other 409 (already decided) refetches and shows
 * the proposal's real status. After a successful decision the card shows the decided state.
 */

import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { CheckIcon, XIcon } from "lucide-react";

import {
  ProposalConflictError,
  useConfirmProposal,
  useRejectProposal,
  type ChatProposalOut,
} from "@/components/chat/chat-api";
import type { LiveProposal } from "@/lib/chat-stream";
import { useCachedPaperDetail } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";

/** A proposal as the card sees it: the stored `ChatProposalOut`, or the live `proposal` frame. */
export interface ProposalView {
  proposalId: string;
  paperId: string;
  mode: "append" | "replace";
  text: string;
  /** The paper's list item's title, when known (stored proposals carry it). */
  paperTitle: string | null;
}

export function proposalViewOf(proposal: ChatProposalOut): ProposalView {
  return {
    proposalId: proposal.id,
    paperId: proposal.paper.id,
    mode: proposal.mode,
    text: proposal.text,
    paperTitle: proposal.paper.title,
  };
}

export function liveProposalView(proposal: LiveProposal, paperTitle: string | null): ProposalView {
  return {
    proposalId: proposal.proposalId,
    paperId: proposal.paperId,
    mode: proposal.mode,
    text: proposal.text,
    paperTitle,
  };
}

export function ProposalCard({ conversationId, proposal }: { conversationId: string; proposal: ProposalView }) {
  const confirm = useConfirmProposal(conversationId);
  const reject = useRejectProposal();
  const [text, setText] = useState(proposal.text);
  // The conflict box shows on any note_changed 409; the note text is a string, null when the
  // note is empty, undefined when the 409 carried no note (unknown — not shown as the note).
  const [conflict, setConflict] = useState(false);
  const [conflictNote, setConflictNote] = useState<string | null | undefined>(undefined);
  const [decided, setDecided] = useState<"confirmed" | "rejected" | null>(null);
  // The paper's title: from the list item when there is one, else the cached detail (on the
  // paper's page or in its reader the detail query is already in the cache).
  const cached = useCachedPaperDetail(proposal.paperId);
  const title = proposal.paperTitle ?? cached.data?.title ?? null;
  const busy = confirm.isPending || reject.isPending;

  const onConfirm = () => {
    if (busy || conflict) return;
    confirm.mutate(
      { proposalId: proposal.proposalId, text: text === proposal.text ? undefined : text },
      {
        onSuccess: () => setDecided("confirmed"),
        onError: (error) => {
          if (error instanceof ProposalConflictError) {
            setConflict(true);
            setConflictNote(error.note);
          }
        },
      },
    );
  };

  if (decided !== null) {
    return (
      <section
        aria-label="Proposed note"
        data-testid="proposal-card"
        className="mt-3 rounded-lg border border-line bg-surface-2 p-3"
      >
        <p className="flex items-center gap-1.5 text-xs text-ink-2" data-testid="proposal-decided">
          {decided === "confirmed" ? (
            <>
              <CheckIcon aria-hidden className="size-3.5 text-accent-text" />
              Note updated on {title ?? "the paper"}.
            </>
          ) : (
            <>
              <XIcon aria-hidden className="size-3.5" />
              Proposal dismissed — nothing was written.
            </>
          )}
        </p>
      </section>
    );
  }

  return (
    <section
      aria-label="Proposed note"
      data-testid="proposal-card"
      className="mt-3 rounded-lg border border-line bg-surface-2 p-3"
    >
      <div className="flex flex-wrap items-baseline gap-x-2 text-xs text-ink-2">
        <span className="font-[560] text-ink">Proposed note</span>
        {title !== null ? (
          <Link
            to="/papers/$paperId"
            params={{ paperId: proposal.paperId }}
            className="min-w-0 truncate text-accent-text hover:underline"
          >
            {title}
          </Link>
        ) : (
          <span>paper {proposal.paperId.slice(0, 8)}</span>
        )}
        <span aria-hidden>·</span>
        <span>{proposal.mode === "append" ? "Appends to your note" : "Replaces your note"}</span>
      </div>
      <textarea
        aria-label="Proposed note text"
        className="mt-2 h-28 w-full resize-y rounded-md border border-line bg-surface px-2 py-1.5 font-mono text-xs leading-5 text-ink outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        value={text}
        disabled={busy || conflict}
        onChange={(event) => setText(event.target.value)}
      />
      {conflict && (
        <div
          role="alert"
          className="mt-2 rounded-md border border-amber bg-amber-soft px-2.5 py-2 text-xs"
          data-testid="proposal-conflict"
        >
          <p className="font-[560] text-amber-ink">Your note changed since; review it</p>
          {conflictNote !== undefined && (
            <blockquote className="mt-1 max-h-24 overflow-y-auto border-l-2 border-line-strong pl-2 whitespace-pre-wrap text-ink-2">
              {conflictNote === null ? "(Your note is empty.)" : conflictNote}
            </blockquote>
          )}
          <p className="mt-1.5">
            <Link
              to="/papers/$paperId"
              params={{ paperId: proposal.paperId }}
              className="text-accent-text underline underline-offset-2 hover:decoration-2"
              data-testid="open-your-note"
            >
              Open your note
            </Link>
          </p>
        </div>
      )}
      <div className="mt-2 flex items-center gap-2">
        <Button
          type="button"
          size="sm"
          onClick={onConfirm}
          // On a conflict the snapshot does not change: confirming would 409 again.
          disabled={busy || text.trim() === "" || conflict}
          data-testid="proposal-confirm"
        >
          <CheckIcon aria-hidden />
          Confirm
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            if (busy) return;
            reject.mutate(proposal.proposalId, { onSuccess: () => setDecided("rejected") });
          }}
          disabled={busy}
          data-testid="proposal-dismiss"
        >
          <XIcon aria-hidden />
          Dismiss
        </Button>
        {confirm.isError && !(confirm.error instanceof ProposalConflictError) && (
          <span role="alert" className="text-xs text-danger">
            {confirm.error instanceof Error ? confirm.error.message : "Could not confirm."}
          </span>
        )}
      </div>
    </section>
  );
}
