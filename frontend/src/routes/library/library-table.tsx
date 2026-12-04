/**
 * The library table (objective 8 + sprint 2 / T23 + sprint 3 / T36): title (links to the paper
 * page), first author, year, venue, the paper-type column (badge + "analysis stale" indicator),
 * the labels column (pool-colored chips, truncated with "+N"), status badge, PDF indicator,
 * seed/depth, and when it was added. Cursor pagination via "Load more". Rows refresh live:
 * `paper.status` SSE events invalidate the `["papers"]` queries (T9's `useEvents`).
 *
 * Sprint 3 (T36): the type / pool / label filters are server-side (`GET /api/v1/papers`
 * parameters), so the table only applies `matchesTypeFilter` client-side for the "Not
 * classified" value, which the API cannot express.
 */

import { Link } from "@tanstack/react-router";

import { AnalysisStaleIndicator } from "@/components/papers/analysis-progress";
import { PaperStatusBadge, PdfStatusBadge } from "@/components/papers/badges";
import { LabelChips } from "@/components/papers/label-chips";
import { PaperTypeBadge } from "@/components/papers/type-badge";
import { usePaperList } from "@/components/papers/use-papers";
import { matchesTypeFilter, type LibraryQueryFilters } from "@/routes/library/library-filter-state";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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

export function LibraryTable({
  filters,
  typeFilter,
}: {
  filters: LibraryQueryFilters;
  /** Paper-type key, "unanalyzed", or "all". Real keys are filtered server-side (the `type`
   * parameter); only "unanalyzed" is applied client-side here. */
  typeFilter?: string;
}) {
  const query = usePaperList(filters);

  if (query.isPending) {
    return (
      <div className="flex flex-col gap-2">
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-10 w-full" />
      </div>
    );
  }
  if (query.isError) {
    return (
      <Alert variant="destructive">
        <AlertDescription>Could not load the library: {query.error.message}</AlertDescription>
      </Alert>
    );
  }

  const items = query.data.pages
    .flatMap((page) => page.items)
    .filter((paper) => matchesTypeFilter(paper, typeFilter ?? "all"));

  return (
    <div className="flex flex-col gap-3">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Title</TableHead>
            <TableHead>First author</TableHead>
            <TableHead className="w-16">Year</TableHead>
            <TableHead>Venue</TableHead>
            <TableHead>Type</TableHead>
            <TableHead>Labels</TableHead>
            <TableHead>Status</TableHead>
            <TableHead>PDF</TableHead>
            <TableHead>Origin</TableHead>
            <TableHead>Added</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {items.map((paper) => (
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
              <TableCell className="max-w-48 truncate">{paper.venue ?? "—"}</TableCell>
              <TableCell>
                <div className="flex items-center gap-1.5">
                  {paper.primary_type != null ? (
                    <PaperTypeBadge type={paper.primary_type} />
                  ) : (
                    <span className="text-sm text-muted-foreground">—</span>
                  )}
                  <AnalysisStaleIndicator paperId={paper.id} />
                </div>
              </TableCell>
              <TableCell>
                <LabelChips chips={paper.labels ?? []} max={3} priorityLabelId={filters.label_id} />
              </TableCell>
              <TableCell>
                <PaperStatusBadge status={paper.status} />
              </TableCell>
              <TableCell>
                <PdfStatusBadge status={paper.pdf_status} />
              </TableCell>
              <TableCell>
                {paper.is_seed ? (
                  <Badge variant="secondary">seed</Badge>
                ) : (
                  <span className="text-sm text-muted-foreground">depth {paper.min_depth}</span>
                )}
              </TableCell>
              <TableCell className="whitespace-nowrap text-muted-foreground">
                {formatDateTime(paper.created_at)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {items.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No papers match these filters. Add one with the “Add paper” button.
        </p>
      )}
      {query.hasNextPage && (
        <div>
          <Button
            variant="outline"
            onClick={() => void query.fetchNextPage()}
            disabled={query.isFetchingNextPage}
          >
            {query.isFetchingNextPage ? "Loading…" : "Load more"}
          </Button>
        </div>
      )}
    </div>
  );
}
