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
 */

import { useState } from "react";
import { Link } from "@tanstack/react-router";

import { PaperStatusBadge } from "@/components/papers/badges";
import { PdfUpload } from "@/components/papers/pdf-upload";
import { usePaperList } from "@/components/papers/use-papers";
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
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDateTime } from "@/lib/format";
import { formatRelativeTime } from "@/routes/needs-pdf/format-relative";
import {
  useEstimatePdfResearchAll,
  usePdfResearchAll,
  usePdfResearchOne,
} from "@/routes/needs-pdf/use-pdf-research";

export function NeedsPdfPage() {
  const query = usePaperList({ status: "needs_pdf" });
  const papers = [...(query.data?.pages ?? []).flatMap((page) => page.items)];

  // Sort by the server-computed in-library citing count (no per-row citation queries).
  const rows = [...papers].sort(
    (a, b) =>
      (b.citing_count ?? 0) - (a.citing_count ?? 0) ||
      (a.title ?? "").localeCompare(b.title ?? ""),
  );

  return (
    <section className="flex flex-col gap-4">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-col gap-1">
          <h1 className="text-2xl font-semibold">Needs PDF</h1>
          <p className="text-sm text-muted-foreground">
            Papers parked because no open-access PDF was found, sorted by how many in-library
            papers cite them. Upload a PDF to resume processing, or search again for an
            open-access copy.
          </p>
        </div>
        <SearchAllAgainButton disabled={rows.length === 0} />
      </header>
      {query.isPending ? (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      ) : query.isError ? (
        <Alert variant="destructive">
          <AlertDescription>Could not load the list: {query.error.message}</AlertDescription>
        </Alert>
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          Nothing waiting for a PDF right now.
        </p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Title</TableHead>
              <TableHead>First author</TableHead>
              <TableHead className="w-16">Year</TableHead>
              <TableHead className="w-28">Cited by</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>Last searched</TableHead>
              <TableHead>Added</TableHead>
              <TableHead className="w-72">Upload PDF</TableHead>
              <TableHead className="w-36">Re-search</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((paper) => {
              const citingCount = paper.citing_count ?? 0;
              return (
                <TableRow key={paper.id}>
                  <TableCell className="max-w-md">
                    <Link
                      to="/papers/$paperId"
                      params={{ paperId: paper.id }}
                      className="line-clamp-1 font-medium hover:underline"
                    >
                      {paper.title ?? "(untitled)"}
                    </Link>
                  </TableCell>
                  <TableCell className="whitespace-nowrap">
                    {paper.authors[0]?.name ?? "—"}
                  </TableCell>
                  <TableCell>{paper.year ?? "—"}</TableCell>
                  <TableCell>
                    <span title="In-library papers citing this one">
                      {citingCount} {citingCount === 1 ? "paper" : "papers"}
                    </span>
                  </TableCell>
                  <TableCell>
                    <PaperStatusBadge status={paper.status} />
                  </TableCell>
                  <TableCell
                    className="whitespace-nowrap text-muted-foreground"
                    title={paper.pdf_searched_at ? formatDateTime(paper.pdf_searched_at) : "never"}
                  >
                    {formatRelativeTime(paper.pdf_searched_at)}
                  </TableCell>
                  <TableCell className="whitespace-nowrap text-muted-foreground">
                    {formatDateTime(paper.created_at)}
                  </TableCell>
                  <TableCell>
                    <PdfUpload paperId={paper.id} />
                  </TableCell>
                  <TableCell>
                    <SearchAgainButton paperId={paper.id} />
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
    </section>
  );
}

/** The per-row "Search again" action: `POST /api/v1/papers/{id}/pdf-research` (any user). */
function SearchAgainButton({ paperId }: { paperId: string }) {
  const research = usePdfResearchOne(paperId);
  const done = research.data?.enqueued === true;
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={() => research.mutate()}
      disabled={research.isPending || done}
      title="Re-run the open-access PDF search for this paper (queued at the lowest priority)"
    >
      {research.isPending ? "Queuing…" : done ? "Queued" : "Search again"}
    </Button>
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
          Search all again
        </Button>
      </DialogTrigger>
      <DialogContent>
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
