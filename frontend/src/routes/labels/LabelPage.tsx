/**
 * Label page (`/labels/$labelId`, design §6.8/§9.5): header (name, pool, aliases, counts, creator),
 * the live review page (rendered Markdown with `[@key]` citation hover cards, Update now / Full
 * rebuild with estimate, Markdown editor with preview and overwrite warning, revision history
 * with diff + restore), and the label's papers (source, confidence, basis) linking to paper
 * pages. SSE `review.updated` / `review.build` refresh the page live via the shared query keys.
 */

import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "@tanstack/react-router";

import { MergeLabelDialog, RenameLabelDialog } from "@/components/labels/label-dialogs";
import { labelDetailPapers, useLabelDetail, useLabelPools, type LabelOut } from "@/components/labels/use-labels";
import { papersByCitationKey } from "@/components/reviews/citations";
import { ReviewSection } from "@/components/reviews/review-section";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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

export function LabelPage() {
  const { labelId } = useParams({ from: "/labels/$labelId" });
  const detail = useLabelDetail(labelId);
  const pools = useLabelPools(true);
  const navigate = useNavigate();
  const [renameOpen, setRenameOpen] = useState(false);
  const [mergeOpen, setMergeOpen] = useState(false);

  const label: LabelOut | null = detail.data?.pages[0]?.label ?? null;
  const pool = pools.data?.find((p) => p.id === label?.pool_id);
  const papers = useMemo(() => labelDetailPapers(detail), [detail]);
  const citationLookup = useMemo(
    () => papersByCitationKey(papers.map((entry) => entry.paper)),
    [papers],
  );

  if (detail.isPending) {
    return (
      <section className="flex flex-col gap-6">
        <h1 className="text-2xl font-semibold tracking-tight">Label</h1>
        <Skeleton className="h-10 w-72" />
        <Skeleton className="h-64 w-full" />
      </section>
    );
  }
  if (detail.isError || label == null) {
    return (
      <section className="flex flex-col gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">Label not found</h1>
        <p role="alert" className="text-sm text-destructive">
          {detail.isError && detail.error instanceof Error ? detail.error.message : "This label does not exist."}
        </p>
        <p className="text-sm">
          <Link to="/labels" className="text-primary underline underline-offset-2">
            Back to labels
          </Link>
        </p>
      </section>
    );
  }

  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-2xl font-semibold tracking-tight">{label.name}</h1>
            <Badge variant={label.created_by === "llm" ? "default" : "secondary"}>
              {label.created_by === "llm" ? "created by LLM" : "created by user"}
            </Badge>
            {pool && <Badge variant="outline">{pool.name}</Badge>}
            {label.merged_into != null && <Badge variant="destructive">merged</Badge>}
          </div>
          <p className="text-sm text-muted-foreground">
            {label.paper_count} paper{label.paper_count === 1 ? "" : "s"}
            {label.aliases && label.aliases.length > 0 && <> · aliases: {label.aliases.join(", ")}</>}
            {" · created "}
            {formatDateTime(label.created_at)}
          </p>
          {label.description && <p className="max-w-2xl text-sm text-muted-foreground">{label.description}</p>}
        </div>
        <div className="flex gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => setRenameOpen(true)}>
            Rename
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setMergeOpen(true)}
            disabled={label.merged_into != null}
          >
            Merge…
          </Button>
        </div>
      </header>

      <ReviewSection labelId={label.id} papers={citationLookup} />

      <PapersCard detail={detail} />

      <RenameLabelDialog label={label} open={renameOpen} onOpenChange={setRenameOpen} />
      <MergeLabelDialog
        label={label}
        open={mergeOpen}
        onOpenChange={setMergeOpen}
        onMerged={(target) => void navigate({ to: "/labels/$labelId", params: { labelId: target.id } })}
      />
    </section>
  );
}

/** The label's papers: title (link), year, type, source, confidence, basis, rationale. */
function PapersCard({ detail }: { detail: ReturnType<typeof useLabelDetail> }) {
  const papers = labelDetailPapers(detail);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Papers</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {papers.length === 0 ? (
          <p className="text-sm text-muted-foreground">No papers carry this label yet.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Paper</TableHead>
                <TableHead>Year</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Source</TableHead>
                <TableHead>Confidence</TableHead>
                <TableHead>Basis</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {papers.map((entry) => (
                <TableRow key={`${entry.paper.id}-${entry.source}`}>
                  <TableCell>
                    <Link
                      to="/papers/$paperId"
                      params={{ paperId: entry.paper.id }}
                      className="font-medium text-primary hover:underline"
                      title={entry.rationale ?? undefined}
                    >
                      {entry.paper.title ?? "Untitled"}
                    </Link>
                    {entry.rejected && (
                      <Badge variant="destructive" className="ml-2">
                        removed by user
                      </Badge>
                    )}
                  </TableCell>
                  <TableCell>{entry.paper.year ?? "—"}</TableCell>
                  <TableCell>{entry.paper.primary_type?.name ?? "—"}</TableCell>
                  <TableCell>
                    <Badge variant={entry.source === "human" ? "secondary" : "outline"}>{entry.source}</Badge>
                  </TableCell>
                  <TableCell>
                    {entry.confidence != null ? `${Math.round(entry.confidence * 100)}%` : "—"}
                  </TableCell>
                  <TableCell>
                    {entry.basis === "abstract" ? (
                      <Badge variant="outline" title="Labelled from title + abstract; redone from the full text once the PDF is parsed">
                        from abstract
                      </Badge>
                    ) : (
                      "—"
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        {detail.hasNextPage && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="self-start"
            onClick={() => void detail.fetchNextPage()}
            disabled={detail.isFetchingNextPage}
          >
            {detail.isFetchingNextPage ? "Loading…" : "Load more papers"}
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
