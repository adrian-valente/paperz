/**
 * Needs-PDF page (`/needs-pdf`, objective 4): papers parked in `needs_pdf`, sorted by the number
 * of in-library papers that cite them (most-cited first — the `citing_count` field of
 * `GET /api/v1/papers`, computed server-side in one query), each row with a PDF upload that
 * resumes the paper. The list refreshes live on `paper.status` events.
 */

import { useMemo } from "react";
import { Link } from "@tanstack/react-router";

import { PaperStatusBadge } from "@/components/papers/badges";
import { PdfUpload } from "@/components/papers/pdf-upload";
import { usePaperList } from "@/components/papers/use-papers";
import { Alert, AlertDescription } from "@/components/ui/alert";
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

export function NeedsPdfPage() {
  const query = usePaperList({ status: "needs_pdf" });
  const papers = useMemo(
    () => (query.data?.pages ?? []).flatMap((page) => page.items),
    [query.data?.pages],
  );

  // Sort by the server-computed in-library citing count (no per-row citation queries).
  const rows = [...papers].sort(
    (a, b) =>
      (b.citing_count ?? 0) - (a.citing_count ?? 0) ||
      (a.title ?? "").localeCompare(b.title ?? ""),
  );

  return (
    <section className="flex flex-col gap-4">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold">Needs PDF</h1>
        <p className="text-sm text-muted-foreground">
          Papers parked because no open-access PDF was found, sorted by how many in-library papers
          cite them. Upload a PDF to resume processing.
        </p>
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
              <TableHead>Added</TableHead>
              <TableHead className="w-72">Upload PDF</TableHead>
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
                <TableCell className="whitespace-nowrap text-muted-foreground">
                  {formatDateTime(paper.created_at)}
                </TableCell>
                <TableCell>
                  <PdfUpload paperId={paper.id} />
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
