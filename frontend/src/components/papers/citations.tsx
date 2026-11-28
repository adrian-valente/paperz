/**
 * References / cited-by lists for the paper page (`GET /api/v1/papers/{id}/citations`,
 * design §4.3). `direction=out` lists the paper's references, `direction=in` the in-library
 * papers that cite it. Each edge is one of:
 * - `library` — the other side is a full library paper, linked to its page;
 * - `stub` — a discovered reference that exists as a stub paper, linked with its status;
 * - `unresolved` — only `raw_reference` text is known.
 *
 * Sprint 2 (T23): every edge also shows its citation-type chips with the human override
 * popover (`PATCH /citations/{id}`) and its in-text citation contexts in a hover card.
 */

import { Link } from "@tanstack/react-router";

import { PaperStatusBadge } from "@/components/papers/badges";
import {
  CitationContexts,
  CitationTypeChips,
  CitationTypeOverridePopover,
} from "@/components/papers/citation-types";
import { sourceLabel } from "@/components/papers/meta";
import { useCitations, type CitationDirection } from "@/components/papers/use-papers";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";

export function CitationList({
  paperId,
  direction,
}: {
  paperId: string;
  direction: CitationDirection;
}) {
  const query = useCitations(paperId, direction);

  if (query.isPending) {
    return (
      <div className="flex flex-col gap-2">
        <Skeleton className="h-6 w-full" />
        <Skeleton className="h-6 w-5/6" />
        <Skeleton className="h-6 w-4/6" />
      </div>
    );
  }
  if (query.isError) {
    return (
      <Alert variant="destructive">
        <AlertDescription>{query.error.message}</AlertDescription>
      </Alert>
    );
  }

  const items = query.data.items;
  if (items.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        {direction === "out" ? "No references recorded yet." : "No in-library papers cite this one yet."}
      </p>
    );
  }

  return (
    <ul className="flex flex-col divide-y">
      {items.map((edge) => {
        const other = direction === "out" ? edge.cited : edge.citing;
        const sources = (edge.sources ?? [])
          .map((source) => sourceLabel(source))
          .filter((label): label is string => label !== null);
        return (
          <li key={edge.id} className="flex flex-col gap-1 py-2 first:pt-0 last:pb-0">
            <div className="flex flex-wrap items-center gap-2">
              {other != null ? (
                <Link
                  to="/papers/$paperId"
                  params={{ paperId: other.id }}
                  className="font-medium hover:underline"
                >
                  {other.title ?? "(untitled)"}
                </Link>
              ) : (
                <span className="font-medium">Unresolved reference</span>
              )}
              {edge.kind === "stub" && <Badge variant="secondary">stub</Badge>}
              {other != null && <PaperStatusBadge status={other.status} />}
              {sources.length > 0 && (
                <span className="text-xs text-muted-foreground">· {sources.join(", ")}</span>
              )}
            </div>
            {other != null && (
              <p className="text-xs text-muted-foreground">
                {[other.authors[0]?.name, other.year, other.venue]
                  .filter((part) => part != null && part !== "")
                  .join(" · ")}
              </p>
            )}
            {edge.raw_reference != null && (
              <p className="text-xs text-muted-foreground italic">{edge.raw_reference}</p>
            )}
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <CitationTypeChips edge={edge} />
              <CitationTypeOverridePopover edge={edge} />
              <CitationContexts edge={edge} />
            </div>
          </li>
        );
      })}
    </ul>
  );
}
