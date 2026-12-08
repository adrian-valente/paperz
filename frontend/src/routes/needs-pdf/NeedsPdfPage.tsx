/**
 * Needs-PDF page (`/needs-pdf`, objective 4 + sprint-4 T48): papers parked in `needs_pdf`, sorted by
 * the number of in-library papers that cite them (most-cited first — the `citing_count` field of
 * `GET /api/v1/papers`, computed server-side in one query), each row with a PDF upload that
 * resumes the paper.
 *
 * Sprint 4 (T48) adds the open-access PDF re-search: a "Last searched" column (`pdf_searched_at`,
 * relative time, "never" when null), a "Search again" action per row and a "Search all again"
 * button whose confirm dialog states how many papers would be re-searched and that a found PDF
 * triggers the paid analysis. The re-search only re-queues the `pdf_search` work at the lowest
 * queue priority — the worker runs it one paper at a time through the normal queue.
 *
 * The list refreshes live on `paper.status` events.
 *
 * Sprint 5 (U2): the list is the library's A5 reading list (slide 13): each row is the serif
 * title and one meta line (authors, year, in-library citations, last searched, added), with its
 * Upload PDF and Search again actions at the right; the upload's progress and result take the
 * meta line, so the row keeps its fixed height.
 *
 * Sprint 5 (W1): the page sits in the library's frame (the same 848 px column, the serif title
 * with its count, the note under it, "Search all again" at the right of the title), so the
 * sidebar's four library places read as one place.
 */

import { RotateCw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { usePaperList } from "@/components/papers/use-papers";
import { SkeletonList } from "@/components/primitives/skeletons";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { ReadingList } from "@/routes/library/reading-list";
import { papersCountLabel } from "@/routes/library/reading-list-entries";
import { NeedsPdfRow } from "@/routes/needs-pdf/needs-pdf-row";
import {
  useEstimatePdfResearchAll,
  usePdfResearchAll,
} from "@/routes/needs-pdf/use-pdf-research";

/** Rows per request: the whole list is loaded, so "most cited first" covers every paper. */
const NEEDS_PDF_PAGE_SIZE = 200;

export function NeedsPdfPage() {
  const query = usePaperList({ status: "needs_pdf" }, { pageSize: NEEDS_PDF_PAGE_SIZE });
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = query;

  // Load every page before sorting: a partial list sorted by citations would reorder as pages
  // arrive. The list is a work queue, short in practice.
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && !isFetchNextPageError) {
      void fetchNextPage({ cancelRefetch: false });
    }
  }, [hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage]);

  // Sort by the server-computed in-library citing count (no per-row citation queries).
  const rows = useMemo(
    () =>
      (query.data?.pages ?? [])
        .flatMap((page) => page.items)
        .sort(
          (a, b) =>
            (b.citing_count ?? 0) - (a.citing_count ?? 0) ||
            (a.title ?? "").localeCompare(b.title ?? ""),
        ),
    [query.data],
  );
  const loading = query.isPending || (hasNextPage && !isFetchNextPageError);

  return (
    <section className="mx-auto flex w-full max-w-[848px] flex-col pb-10">
      <header className="flex items-end gap-3 pt-5 pb-1.5">
        <h1 className="min-w-0 truncate font-serif text-page font-semibold tracking-[-0.01em] text-ink">Needs PDF</h1>
        <span className="shrink-0 pb-1 text-sm whitespace-nowrap text-ink-2">
          {loading ? (
            <span aria-hidden className="inline-block h-3 w-16 rounded-[6px] bg-surface-sunk align-middle" />
          ) : query.isError && query.data === undefined ? null : (
            <>{papersCountLabel(rows.length)} · most cited first</>
          )}
        </span>
        <span className="flex-1" />
        <div className="shrink-0">
          <SearchAllAgainButton disabled={rows.length === 0} />
        </div>
      </header>
      <p className="max-w-[70ch] pb-4 text-sm text-ink-2">
        Papers parked because no open-access PDF was found, sorted by how many in-library papers
        cite them. Upload a PDF to resume processing, or search again for an open-access copy.
      </p>
      <div>
        {loading ? (
          <SkeletonList rows={6} label="Loading papers without a PDF" />
        ) : query.isError && query.data === undefined ? (
          <div className="flex flex-col items-start gap-3 py-6 text-sm text-ink-2">
            <p>Could not load the list: {query.error.message}</p>
            <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
              Try again
            </Button>
          </div>
        ) : rows.length === 0 ? (
          <div className="flex max-w-[60ch] flex-col items-start gap-3 pt-10 pb-10 text-sm text-ink-2">
            <h2 className="font-serif text-lead text-ink">Nothing is waiting for a PDF.</h2>
            <p>Papers whose PDF cannot be found are parked here.</p>
          </div>
        ) : (
          <ReadingList
            items={rows}
            label="Papers without a PDF"
            backLabel="Needs PDF"
            groupByDay={false}
            hasNextPage={false}
            isFetchingNextPage={false}
            fetchNextPage={() => void fetchNextPage({ cancelRefetch: false })}
            renderRow={(item, { tabbable }) => <NeedsPdfRow item={item} tabbable={tabbable} />}
          />
        )}
      </div>
    </section>
  );
}

/**
 * The "Search all again" button with its confirm dialog: opening the dialog fetches the estimate
 * (`estimate_only: true`), which states how many papers would be re-searched and that a found PDF
 * triggers the paid analysis; confirming enqueues them (`estimate_only: false`, admin only).
 */
function SearchAllAgainButton({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const estimate = useEstimatePdfResearchAll();
  const enqueue = usePdfResearchAll();

  const openDialog = (next: boolean) => {
    setOpen(next);
    if (next) estimate.mutate(); // fresh count every time the dialog opens
  };

  const confirm = () => {
    enqueue.mutate(undefined, { onSuccess: () => setOpen(false) });
  };

  return (
    <Dialog open={open} onOpenChange={openDialog}>
      <DialogTrigger asChild>
        <Button type="button" variant="outline" size="sm" disabled={disabled}>
          <RotateCw aria-hidden />
          Search all again
        </Button>
      </DialogTrigger>
      <DialogContent className="bg-popover">
        <DialogHeader>
          <DialogTitle>Re-search open-access PDFs for all needs-PDF papers?</DialogTitle>
          <DialogDescription>
            {estimate.isPending
              ? "Counting the papers…"
              : estimate.data
                ? `${estimate.data.papers} paper${estimate.data.papers === 1 ? "" : "s"} would be re-searched (papers already queued are skipped). Each is queued at the lowest priority and processed one at a time.`
                : "Could not count the papers."}
          </DialogDescription>
        </DialogHeader>
        <Alert>
          <AlertDescription>
            When the search finds a PDF, the paper continues through parsing and the paid LLM
            analysis — that is the cost of clicking confirm.
          </AlertDescription>
        </Alert>
        {enqueue.isError && (
          <p role="alert" className="text-sm text-destructive">
            {enqueue.error instanceof Error ? enqueue.error.message : "The re-search failed."}
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            onClick={confirm}
            disabled={estimate.isPending || estimate.data === undefined || estimate.data.papers === 0 || enqueue.isPending}
          >
            {enqueue.isPending ? "Queuing…" : "Search all again"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
