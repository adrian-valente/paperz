/**
 * Revision history of a label's review page (design §6.8): the paginated list (author, trigger,
 * model, time), a diff of any revision against the current page text, and "Restore" (which
 * writes a new `restore` revision, so restores are undoable too).
 */

import { useState } from "react";

import { formatDateTime } from "@/components/admin/format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { DiffView } from "@/components/reviews/diff-view";
import {
  useRestoreReviewRevision,
  useReviewRevision,
  useReviewRevisions,
  type ReviewPageOut,
  type ReviewRevisionSummary,
} from "@/components/reviews/use-reviews";

const TRIGGER_LABELS: Record<ReviewRevisionSummary["trigger"], string> = {
  nightly: "Nightly",
  manual: "Manual",
  auto_full: "Auto full",
  merge: "Merge",
  edit: "Edit",
  restore: "Restore",
};

export function RevisionsPanel({ labelId, currentPage }: { labelId: string; currentPage: ReviewPageOut }) {
  const revisions = useReviewRevisions(labelId);
  const restore = useRestoreReviewRevision(labelId);
  const [restoreWarning, setRestoreWarning] = useState<string | null>(null);

  if (revisions.isPending) return <Skeleton className="h-24 w-full" />;
  if (revisions.isError) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Could not load revisions</AlertTitle>
        <AlertDescription>
          {revisions.error instanceof Error ? revisions.error.message : "Unexpected error."}
        </AlertDescription>
      </Alert>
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
    <div className="flex flex-col gap-3">
      {restoreWarning && (
        <Alert variant="destructive">
          <AlertTitle>Overwrote a newer version</AlertTitle>
          <AlertDescription className="flex items-start justify-between gap-2">
            <span>{restoreWarning}</span>
            <Button type="button" variant="ghost" size="xs" onClick={() => setRestoreWarning(null)}>
              Dismiss
            </Button>
          </AlertDescription>
        </Alert>
      )}
      {restore.isError && (
        <p role="alert" className="text-sm text-destructive">
          {restore.error instanceof Error ? restore.error.message : "Restore failed."}
        </p>
      )}
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No revisions yet — the first build or edit writes one.</p>
      ) : (
        <ul aria-label="Revisions" className="flex flex-col gap-2">
          {items.map((revision) => (
            <RevisionRow
              key={revision.id}
              labelId={labelId}
              revision={revision}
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
          size="sm"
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
  currentContent,
  onRestore,
  restoring,
}: {
  labelId: string;
  revision: ReviewRevisionSummary;
  currentContent: string;
  onRestore: (revisionId: string) => void;
  restoring: boolean;
}) {
  const [showDiff, setShowDiff] = useState(false);
  const content = useReviewRevision(labelId, revision.id, showDiff);
  return (
    <li className="rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="secondary">{TRIGGER_LABELS[revision.trigger] ?? revision.trigger}</Badge>
        <span className="text-sm">
          {revision.author === "llm" ? "LLM" : "User"}
          {revision.model && <span className="text-muted-foreground"> ({revision.model})</span>}
        </span>
        <span className="text-xs text-muted-foreground">{formatDateTime(revision.created_at)}</span>
        <span className="ml-auto flex gap-2">
          <Button type="button" variant="outline" size="xs" onClick={() => setShowDiff((v) => !v)}>
            {showDiff ? "Hide diff" : "Diff"}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="xs"
            onClick={() => onRestore(revision.id)}
            disabled={restoring}
          >
            Restore
          </Button>
        </span>
      </div>
      {/* Sprint 4 (T48): the LLM build's change summary, a muted line under the header; the full
          text stays available as the tooltip when it is long. */}
      {revision.change_summary && (
        <p
          className="mt-1 line-clamp-2 text-xs text-muted-foreground"
          title={revision.change_summary}
        >
          {revision.change_summary}
        </p>
      )}
      {showDiff && (
        <div className="mt-3">
          {content.isPending ? (
            <Skeleton className="h-24 w-full" />
          ) : content.isError ? (
            <p role="alert" className="text-sm text-destructive">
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
