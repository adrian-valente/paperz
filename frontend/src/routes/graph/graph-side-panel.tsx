/**
 * Side panel of the graph view (design §9.2): opens when a node is tapped and shows the paper's
 * title, year, primary type, in-library citation count, its authors (first 3, then "et al.") and
 * its tldr — authors and tldr come from `GET /papers/{id}`, fetched on selection via the shared
 * paper query (`authors.ts` formats the author line).
 */

import { Link } from "@tanstack/react-router";
import { X } from "lucide-react";

import { usePaper } from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { formatAuthorsShort } from "@/graph/authors";
import { paperTypeColor, paperTypeLabel } from "@/graph/paper-type-colors";
import type { GraphNode } from "@/graph/mapping";

export function GraphSidePanel({ node, onClose }: { node: GraphNode; onClose: () => void }) {
  const paper = usePaper(node.id);
  const tldr = paper.data?.summary?.tldr ?? null;
  const authorsText = formatAuthorsShort(paper.data?.authors ?? []);
  const typeKey = node.primary_type?.key ?? null;
  const typeName = node.primary_type?.name ?? null;

  return (
    <aside
      aria-label="Selected paper"
      className="flex w-80 shrink-0 flex-col gap-3 overflow-y-auto rounded-md border bg-background p-4"
    >
      <div className="flex items-start justify-between gap-2">
        <Link
          to="/papers/$paperId"
          params={{ paperId: node.id }}
          className="text-sm font-semibold hover:underline"
        >
          {node.title ?? "(untitled)"}
        </Link>
        <Button type="button" variant="ghost" size="icon-xs" aria-label="Close panel" onClick={onClose}>
          <X aria-hidden />
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {node.year != null && <Badge variant="outline">{node.year}</Badge>}
        <Badge variant="outline" style={{ borderColor: paperTypeColor(typeKey), color: paperTypeColor(typeKey) }}>
          {paperTypeLabel(typeKey, typeName)}
        </Badge>
        {node.status === "needs_pdf" && <Badge variant="outline">needs PDF</Badge>}
        <Badge variant="outline">
          {node.in_library_citations} in-library citation{node.in_library_citations === 1 ? "" : "s"}
        </Badge>
      </div>

      <div className="flex flex-col gap-1">
        <span className="text-xs font-medium text-muted-foreground">Authors</span>
        {paper.isPending ? (
          <Skeleton className="h-4 w-3/4" />
        ) : authorsText != null ? (
          <p className="text-sm">{authorsText}</p>
        ) : (
          <p className="text-sm text-muted-foreground">No authors listed.</p>
        )}
      </div>

      <Separator />

      <div className="flex flex-col gap-1">
        <span className="text-xs font-medium text-muted-foreground">TL;DR</span>
        {paper.isPending ? (
          <Skeleton className="h-12 w-full" />
        ) : tldr != null ? (
          <p className="text-sm">{tldr}</p>
        ) : (
          <p className="text-sm text-muted-foreground">No summary yet.</p>
        )}
      </div>

      <div className="mt-auto flex flex-col gap-1.5">
        <Button variant="outline" size="sm" asChild>
          <Link to="/papers/$paperId" params={{ paperId: node.id }}>
            Open paper
          </Link>
        </Button>
        <Button variant="ghost" size="sm" asChild>
          <Link to="/graph" search={{ center: node.id, hops: 1 }}>
            Center graph here
          </Link>
        </Button>
      </div>
    </aside>
  );
}
