/**
 * Revision history of a label's review page (design §6.8; A7, the "Revision history" row under
 * the article): the build bookkeeping (last build, built through, last full build) on one quiet
 * line, then the paginated list newest first — trigger, author (and model), time, the LLM build's
 * change summary — each with a diff against the current page text and "Restore" (which writes a
 * new `restore` revision, so restores are undoable too).
 */

import { useState } from "react";

import { QUIET_BUTTON, SMALL_BUTTON } from "@/components/papers/paper-ui";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { Button } from "@/components/ui/button";
import { DiffView } from "@/components/reviews/diff-view";
import { TRIGGER_LABELS } from "@/components/reviews/revision-format";
import { formatWhen } from "@/components/reviews/review-time";
import {
  useRestoreReviewRevision,
  useReviewRevision,
  useReviewRevisions,
  type ReviewPageOut,
  type ReviewRevisionSummary,
} from "@/components/reviews/use-reviews";
import { cn } from "@/lib/utils";

/** "Last built 5 Dec, 14:20 · built through 4 Dec, 09:00 · last full build 1 Dec, 10:00 (12 papers)". */
function BuildLine({ page }: { page: ReviewPageOut }) {
  const parts: string[] = [];
  if (page.last_built_at != null) parts.push(`Last built ${formatWhen(page.last_built_at)}`);
  if (page.built_through != null) parts.push(`papers through ${formatWhen(page.built_through)}`);
  if (page.last_full_build_at != null) {
    parts.push(
      `last full build ${formatWhen(page.last_full_build_at)}${
        page.papers_at_full_build != null ? ` (${page.papers_at_full_build} paper${page.papers_at_full_build === 1 ? "" : "s"})` : ""
      }`,
    );
  }
  if (parts.length === 0) return null;
  return <p className="mb-3 text-xs text-ink-2">{parts.join(" · ")}</p>;
}

export function RevisionsPanel({ labelId, currentPage }: { labelId: string; currentPage: ReviewPageOut }) {
  const revisions = useReviewRevisions(labelId);
  const restore = useRestoreReviewRevision(labelId);
  const [restoreWarning, setRestoreWarning] = useState<string | null>(null);

  if (revisions.isPending) {
    return (
      <div role="status" aria-label="Loading revisions" className="flex flex-col gap-3 py-1 motion-safe:animate-pulse">
        {[0, 1, 2].map((index) => (
          <SkeletonBlock key={index} className="h-3.5" style={{ width: `${72 - index * 14}%` }} />
        ))}
      </div>
    );
  }
  if (revisions.isError) {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-3 text-[0.8125rem] text-danger">
        <span>
          Could not load the revisions. {revisions.error instanceof Error ? revisions.error.message : "Unexpected error."}
        </span>
        <Button type="button" variant="outline" className={SMALL_BUTTON} onClick={() => void revisions.refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  const items = revisions.data.pages.flatMap((page) => page.items);

  const onRestore = (revisionId: string) => {
    restore.mutate(revisionId, {
      onSuccess: (response) => {
        if (response.overwrote_newer) {
          setRestoreWarning(
            "The restore overwrote a newer version of the page (both are kept in the history).",
          );
        } else {
          setRestoreWarning(null);
        }
      },
    });
  };

  return (
    <div className="flex flex-col">
      <BuildLine page={currentPage} />
      {restoreWarning && (
        <div role="alert" className="mb-3 flex items-start gap-3 rounded-md bg-amber-soft px-3.5 py-2.5 text-[0.8125rem] text-amber-ink">
          <p className="min-w-0 flex-1">
            <span className="font-semibold">Overwrote a newer version.</span> {restoreWarning}
          </p>
          <Button type="button" variant="ghost" size="xs" className="-my-0.5 text-amber-ink" onClick={() => setRestoreWarning(null)}>
            Dismiss
          </Button>
        </div>
      )}
      {restore.isError && (
        <p role="alert" className="mb-3 text-sm text-danger">
          {restore.error instanceof Error ? restore.error.message : "Restore failed."}
        </p>
      )}
      {items.length === 0 ? (
        <p className="text-[0.8125rem] text-ink-2">No revisions yet — the first build or edit writes one.</p>
      ) : (
        <ul aria-label="Revisions" className="flex flex-col">
          {items.map((revision, index) => (
            <RevisionRow
              key={revision.id}
              labelId={labelId}
              revision={revision}
              current={index === 0}
              currentContent={currentPage.content_md}
              onRestore={onRestore}
              restoring={restore.isPending}
            />
          ))}
        </ul>
      )}
      {revisions.hasNextPage && (
        <Button
          type="button"
          variant="outline"
          className={cn(SMALL_BUTTON, "mt-3 self-start")}
          onClick={() => void revisions.fetchNextPage()}
          disabled={revisions.isFetchingNextPage}
        >
          {revisions.isFetchingNextPage ? "Loading…" : "Load more revisions"}
        </Button>
      )}
    </div>
  );
}

function RevisionRow({
  labelId,
  revision,
  current,
  currentContent,
  onRestore,
  restoring,
}: {
  labelId: string;
  revision: ReviewRevisionSummary;
  current: boolean;
  currentContent: string;
  onRestore: (revisionId: string) => void;
  restoring: boolean;
}) {
  const [showDiff, setShowDiff] = useState(false);
  const content = useReviewRevision(labelId, revision.id, showDiff);
  return (
    <li className="border-t border-line py-2.5 first:border-t-0 first:pt-0">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <span className="inline-flex h-5 items-center rounded-xs bg-surface-2 px-1.5 text-[0.6875rem] font-semibold text-ink-2">
          {TRIGGER_LABELS[revision.trigger] ?? revision.trigger}
        </span>
        <span className="text-[0.8125rem] text-ink">
          {revision.author === "llm" ? "LLM" : "User"}
          {revision.model && <span className="text-ink-2"> · {revision.model}</span>}
        </span>
        <span className="text-xs text-ink-2 tabular-nums">{formatWhen(revision.created_at)}</span>
        {current && <span className="text-xs font-[560] text-accent-text">Current</span>}
        <span className="ml-auto flex gap-1">
          <Button
            type="button"
            variant="ghost"
            className={QUIET_BUTTON}
            aria-expanded={showDiff}
            onClick={() => setShowDiff((value) => !value)}
          >
            {showDiff ? "Hide diff" : "Diff"}
          </Button>
          <Button
            type="button"
            variant="ghost"
            className={QUIET_BUTTON}
            onClick={() => onRestore(revision.id)}
            disabled={restoring}
          >
            Restore
          </Button>
        </span>
      </div>
      {/* Sprint 4 (T48): the LLM build's change summary under the header; the full text stays
          available as the tooltip when it is long. */}
      {revision.change_summary && (
        <p className="mt-1 line-clamp-2 text-xs text-ink-2" title={revision.change_summary}>
          {revision.change_summary}
        </p>
      )}
      {showDiff && (
        <div className="mt-2.5">
          {content.isPending ? (
            <SkeletonBlock className="h-24 w-full motion-safe:animate-pulse" />
          ) : content.isError ? (
            <p role="alert" className="text-sm text-danger">
              {content.error instanceof Error ? content.error.message : "Could not load the revision."}
            </p>
          ) : (
            <DiffView before={content.data.content_md} after={currentContent} />
          )}
        </div>
      )}
    </li>
  );
}
