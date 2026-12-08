/**
 * Human editor for a label's review page (design §6.8 "last write wins"), opened in place of the
 * article (A7: "Edit review" in the label's More menu). Write / Preview, Save (also ⌘/Ctrl+Enter)
 * and Done (with a confirm before discarding unsaved changes). Saving sends `base_updated_at`
 * (the `updated_at` the edit is based on) as optimistic concurrency; when the response reports
 * `overwrote_newer`, the save still won but a warning is shown.
 *
 * Sync with the server page (an SSE `review.updated` refetches `queryKeys.reviews.page`):
 * - with **no unsaved edits** the editor follows the new page (the draft is derived from `page`
 *   whenever `edit == null`, so a refetch shows the new content immediately and Save stays
 *   disabled — a stale draft can never be PUT over a fresh build by accident);
 * - **while editing**, the draft is kept and a notice offers "Reload the new version" or "Keep
 *   editing"; saving then sends the original `base_updated_at` (never silently updated) and the
 *   server's `overwrote_newer` warning shows.
 */

import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import { TextArea } from "@/components/admin/fields";
import { SMALL_BUTTON } from "@/components/papers/paper-ui";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ReviewMarkdown } from "@/components/reviews/review-markdown";
import type { PaperListItem } from "@/components/reviews/citations";
import { formatWhen } from "@/components/reviews/review-time";
import { useSaveReviewPage, type ReviewPageOut } from "@/components/reviews/use-reviews";

/** The editor's text field (the label page focuses it when "Edit review" is chosen). */
export const REVIEW_EDITOR_TEXT_ID = "review-editor-text";

/** The in-progress edit: content + the server version (`updated_at`) it is based on. */
interface EditState {
  content: string;
  base: string;
}

export function ReviewEditor({
  labelId,
  page,
  papers,
  onClose,
}: {
  labelId: string;
  page: ReviewPageOut;
  papers: ReadonlyMap<string, PaperListItem>;
  /** Leaves the editor (the article comes back); asks first when there are unsaved changes. */
  onClose?: () => void;
}) {
  const save = useSaveReviewPage(labelId);
  // `null` = clean: the editor shows the server page and follows refetches.
  const [edit, setEdit] = useState<EditState | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  // The `updated_at` of the remote revision the user chose to keep editing over (notice dismissed).
  const [dismissedFor, setDismissedFor] = useState<string | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const inPlace = onClose !== undefined;

  // Opened in place of the article: the cursor goes to the text.
  useEffect(() => {
    if (inPlace) textareaRef.current?.focus({ preventScroll: true });
  }, [inPlace]);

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
    if (!dirty || save.isPending) return;
    save.mutate(
      { content_md: draft, base_updated_at: baseUpdatedAt },
      {
        onSuccess: (response) => {
          setEdit(null);
          setDismissedFor(null);
          if (response.overwrote_newer) {
            setWarning(
              `Your save overwrote a newer version of the page (saved ${formatWhen(response.page.updated_at)}). ` +
                "The revision history keeps both.",
            );
          } else {
            setWarning(null);
          }
        },
      },
    );
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      onSave();
    }
  };

  const close = () => {
    if (dirty) setConfirmDiscard(true);
    else onClose?.();
  };

  return (
    <div className="flex flex-col gap-3" data-testid="review-editor">
      {warning && (
        <div role="alert" className="flex items-start gap-3 rounded-md bg-amber-soft px-3.5 py-2.5 text-[0.8125rem] text-amber-ink">
          <p className="min-w-0 flex-1">
            <span className="font-semibold">Overwrote a newer version.</span> {warning}
          </p>
          <Button type="button" variant="ghost" size="xs" className="-my-0.5 text-amber-ink" onClick={() => setWarning(null)}>
            Dismiss
          </Button>
        </div>
      )}
      {remoteChanged && (
        <div
          role="status"
          className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-md bg-surface-2 px-3.5 py-2.5 text-[0.8125rem] text-ink"
        >
          <span className="min-w-0 flex-1">
            This page changed since you started editing (saved {formatWhen(page.updated_at)} by{" "}
            {page.updated_by === "llm" ? "the LLM" : "a user"}). Your edits are kept.
          </span>
          <span className="flex gap-2">
            <Button
              type="button"
              variant="outline"
              className={SMALL_BUTTON}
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
        <p role="alert" className="text-sm text-danger">
          {save.error instanceof Error ? save.error.message : "Save failed."} Your draft is kept.
        </p>
      )}
      <Tabs defaultValue="write">
        <TabsList>
          <TabsTrigger value="write">Write</TabsTrigger>
          <TabsTrigger value="preview">Preview</TabsTrigger>
        </TabsList>
        <TabsContent value="write">
          <TextArea
            ref={textareaRef}
            id={REVIEW_EDITOR_TEXT_ID}
            aria-label="Review page Markdown"
            className="min-h-[28rem] bg-surface font-mono text-[0.8125rem] leading-[21px]"
            value={draft}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <p className="mt-2 text-xs text-ink-2">
            Based on the version saved {formatWhen(baseUpdatedAt)}. Cite papers with{" "}
            <code className="font-mono">[@citation_key]</code>; they read as author and year, linked to the
            label&apos;s papers.
          </p>
        </TabsContent>
        <TabsContent value="preview">
          <div className="min-h-[28rem] rounded-md border border-line bg-surface p-5">
            {draft.trim() !== "" ? (
              <ReviewMarkdown content={draft} papers={papers} variant="compact" />
            ) : (
              <p className="text-sm text-ink-2">Nothing to preview yet.</p>
            )}
          </div>
        </TabsContent>
      </Tabs>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" className="h-8 rounded-sm" onClick={onSave} disabled={!dirty || save.isPending}>
          {save.isPending ? "Saving…" : dirty ? "Save" : "Saved"}
        </Button>
        {onClose !== undefined && (
          <Button type="button" variant="outline" className={SMALL_BUTTON} onClick={close} disabled={save.isPending}>
            Done
          </Button>
        )}
        {dirty && <span className="text-xs text-ink-2">Unsaved changes.</span>}
        <span className="ml-auto text-xs text-ink-2">Cmd/Ctrl+Enter saves</span>
      </div>

      <Dialog open={confirmDiscard} onOpenChange={setConfirmDiscard}>
        <DialogContent className="bg-popover">
          <DialogHeader>
            <DialogTitle>Discard unsaved changes?</DialogTitle>
            <DialogDescription>
              Your edit of the review is not saved. Discard it and show the saved review?
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setConfirmDiscard(false)}>
              Keep editing
            </Button>
            <Button
              type="button"
              variant="destructive"
              onClick={() => {
                setConfirmDiscard(false);
                setEdit(null);
                onClose?.();
              }}
            >
              Discard changes
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
