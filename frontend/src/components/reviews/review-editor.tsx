/**
 * Human editor for a label's review page (design §6.8 "last write wins"). Saving sends
 * `base_updated_at` (the `updated_at` the edit is based on) as optimistic concurrency; when the
 * response reports `overwrote_newer`, the save still won but a warning is shown.
 *
 * Sync with the server page (an SSE `review.updated` refetches `queryKeys.reviews.page`):
 * - with **no unsaved edits** the editor follows the new page (the draft is derived from `page`
 *   whenever `edit == null`, so a refetch shows the new content immediately and Save stays
 *   disabled — a stale draft can never be PUT over a fresh build by accident);
 * - **while editing**, the draft is kept and a notice offers "Reload the new version" or "Keep
 *   editing"; saving then sends the original `base_updated_at` (never silently updated) and the
 *   server's `overwrote_newer` warning shows.
 */

import { useState } from "react";

import { TextArea } from "@/components/admin/fields";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ReviewMarkdown } from "@/components/reviews/review-markdown";
import type { PaperListItem } from "@/components/reviews/citations";
import { useSaveReviewPage, type ReviewPageOut } from "@/components/reviews/use-reviews";
import { formatDateTime } from "@/lib/format";

/** The in-progress edit: content + the server version (`updated_at`) it is based on. */
interface EditState {
  content: string;
  base: string;
}

export function ReviewEditor({
  labelId,
  page,
  papers,
}: {
  labelId: string;
  page: ReviewPageOut;
  papers: ReadonlyMap<string, PaperListItem>;
}) {
  const save = useSaveReviewPage(labelId);
  // `null` = clean: the editor shows the server page and follows refetches.
  const [edit, setEdit] = useState<EditState | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  // The `updated_at` of the remote revision the user chose to keep editing over (notice dismissed).
  const [dismissedFor, setDismissedFor] = useState<string | null>(null);

  const draft = edit?.content ?? page.content_md;
  const baseUpdatedAt = edit?.base ?? page.updated_at;
  const dirty = edit != null;
  // A newer revision arrived while the user has unsaved edits.
  const remoteChanged = edit != null && page.updated_at !== edit.base && dismissedFor !== page.updated_at;

  const onChange = (value: string) => {
    setWarning(null);
    setEdit({ content: value, base: edit?.base ?? page.updated_at });
  };

  const onSave = () => {
    save.mutate(
      { content_md: draft, base_updated_at: baseUpdatedAt },
      {
        onSuccess: (response) => {
          setEdit(null);
          setDismissedFor(null);
          if (response.overwrote_newer) {
            setWarning(
              `Your save overwrote a newer version of the page (saved ${formatDateTime(response.page.updated_at)}). ` +
                "The revision history keeps both; check the History tab.",
            );
          } else {
            setWarning(null);
          }
        },
      },
    );
  };

  return (
    <div className="flex flex-col gap-3">
      {warning && (
        <Alert variant="destructive">
          <AlertTitle>Overwrote a newer version</AlertTitle>
          <AlertDescription className="flex items-start justify-between gap-2">
            <span>{warning}</span>
            <Button type="button" variant="ghost" size="xs" onClick={() => setWarning(null)}>
              Dismiss
            </Button>
          </AlertDescription>
        </Alert>
      )}
      {remoteChanged && (
        <div
          role="status"
          className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm"
        >
          <span>
            This page changed since you started editing (saved {formatDateTime(page.updated_at)} by{" "}
            {page.updated_by === "llm" ? "the LLM" : "a user"}). Your edits are kept.
          </span>
          <span className="ml-auto flex gap-2">
            <Button
              type="button"
              variant="outline"
              size="xs"
              onClick={() => {
                // Reload the new version: drop the local edit, follow the page.
                setEdit(null);
                setDismissedFor(null);
              }}
            >
              Reload the new version
            </Button>
            <Button type="button" variant="ghost" size="xs" onClick={() => setDismissedFor(page.updated_at)}>
              Keep editing
            </Button>
          </span>
        </div>
      )}
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {save.error instanceof Error ? save.error.message : "Save failed."}
        </p>
      )}
      <Tabs defaultValue="write">
        <TabsList>
          <TabsTrigger value="write">Write</TabsTrigger>
          <TabsTrigger value="preview">Preview</TabsTrigger>
        </TabsList>
        <TabsContent value="write">
          <TextArea
            aria-label="Review page Markdown"
            className="min-h-96 font-mono text-xs"
            value={draft}
            onChange={(event) => onChange(event.target.value)}
          />
          <p className="text-xs text-muted-foreground">
            Based on the version saved {formatDateTime(baseUpdatedAt)}. Citations use{" "}
            <code>[@citation_key]</code> and link to the label&apos;s papers.
          </p>
        </TabsContent>
        <TabsContent value="preview">
          <div className="rounded-md border border-border p-4">
            <ReviewMarkdown content={draft} papers={papers} />
          </div>
        </TabsContent>
      </Tabs>
      <div className="flex items-center gap-2">
        <Button type="button" onClick={onSave} disabled={!dirty || save.isPending}>
          {save.isPending ? "Saving…" : dirty ? "Save" : "Saved"}
        </Button>
        {dirty && <span className="text-xs text-muted-foreground">Unsaved changes.</span>}
      </div>
    </div>
  );
}
