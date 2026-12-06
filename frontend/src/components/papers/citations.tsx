/**
 * References / cited-by lists for the paper page (`GET /api/v1/papers/{id}/citations`,
 * design §4.3). `direction=out` lists the paper's references, `direction=in` the in-library
 * papers that cite it. Each edge is one of:
 * - `library` — the other side is a full library paper, linked to its page;
 * - `stub` — a discovered reference that exists as a stub paper, linked with its status;
 * - `unresolved` — only the raw reference is known.
 *
 * R1: an unresolved edge with a title (`raw_title`) renders that title in place of the paper
 * title (not a link), a muted "unresolved" badge (tooltip: not found in Semantic Scholar or
 * Crossref), and authors · year · venue on the second line. The link button opens the
 * reference's own `raw_url` when it has one, otherwise a Google Scholar search for the title;
 * the full raw string stays available behind a "show raw" toggle.
 *
 * R6: every reference shows what the paper wrote — the server-side `display_title` (linked
 * title, else GROBID's title, else a title parsed from the raw string, else "authors (year)",
 * else the URL's host and path). The frontend never shows "Unresolved reference" or
 * "(untitled)" when anything is known; the "unresolved" badge and link (URL, else a Google
 * Scholar search) stay.
 *
 * Sprint 2 (T23): every edge also shows its citation-type chips with the human override
 * popover (`PATCH /citations/{id}`) and its in-text citation contexts in a hover card.
 */

import { useState } from "react";

import { Link } from "@tanstack/react-router";
import { LinkIcon, SearchIcon } from "lucide-react";

import { PaperStatusBadge } from "@/components/papers/badges";
import {
  CitationContexts,
  CitationTypeChips,
  CitationTypeOverridePopover,
} from "@/components/papers/citation-types";
import { sourceLabel } from "@/components/papers/meta";
import { useCitations, type CitationDirection, type CitationEdge } from "@/components/papers/use-papers";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";

/** Tooltip of the "unresolved" badge on an unresolved edge shown by its title. */
const UNRESOLVED_TOOLTIP =
  "Not found in Semantic Scholar or Crossref; shown as written in this paper's reference list";

/** Google Scholar title search — the fallback link when the reference has no URL of its own. */
function scholarSearchUrl(title: string): string {
  return `https://scholar.google.com/scholar?q=${encodeURIComponent(title)}`;
}

/** The link an unresolved edge offers: its `raw_url` when present, else a title search. */
function RawReferenceLink({ edge }: { edge: CitationEdge }) {
  if (edge.raw_url != null && edge.raw_url !== "") {
    return (
      <a
        href={edge.raw_url}
        target="_blank"
        rel="noopener noreferrer"
        title={edge.raw_url}
        className="inline-flex items-center gap-1 text-xs text-muted-foreground underline-offset-2 hover:underline"
      >
        <LinkIcon className="size-3.5" aria-hidden />
        <span className="sr-only">Open the reference's link in a new tab</span>
      </a>
    );
  }
  return (
    <a
      href={scholarSearchUrl(edge.raw_title ?? "")}
      target="_blank"
      rel="noopener noreferrer"
      title="Search this title on Google Scholar"
      className="inline-flex items-center gap-1 text-xs text-muted-foreground underline-offset-2 hover:underline"
    >
      <SearchIcon className="size-3.5" aria-hidden />
      Search
    </a>
  );
}

/** The full raw string of an unresolved edge with a title, collapsed behind a toggle. */
function RawReferenceToggle({ raw }: { raw: string }) {
  const [open, setOpen] = useState(false);
  return (
    <span className="inline-flex flex-col items-start">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="text-xs text-muted-foreground underline-offset-2 hover:underline"
      >
        {open ? "hide raw" : "show raw"}
      </button>
      {open && <p className="text-xs italic text-muted-foreground">{raw}</p>}
    </span>
  );
}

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
        // R6: what the paper wrote — the server-side display title, else the raw fields, else
        // the raw string; "Unresolved reference" only when literally nothing is known.
        const shownTitle =
          edge.display_title ??
          edge.raw_title ??
          (edge.raw_reference != null && edge.raw_reference !== "" ? edge.raw_reference : null);
        const unresolvedWithTitle = other == null && shownTitle != null;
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
                  {other.title ?? edge.display_title ?? "(untitled)"}
                </Link>
              ) : unresolvedWithTitle ? (
                <>
                  <span className="font-medium">{shownTitle}</span>
                  <Badge
                    variant="outline"
                    className="font-normal text-muted-foreground"
                    title={UNRESOLVED_TOOLTIP}
                  >
                    unresolved
                  </Badge>
                  <RawReferenceLink edge={edge} />
                </>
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
            {unresolvedWithTitle && (
              <p className="text-xs text-muted-foreground">
                {[edge.raw_authors, edge.raw_year, edge.raw_venue]
                  .filter((part) => part != null && part !== "")
                  .join(" · ")}
              </p>
            )}
            {edge.raw_reference != null && !unresolvedWithTitle && (
              <p className="text-xs text-muted-foreground italic">{edge.raw_reference}</p>
            )}
            {unresolvedWithTitle && edge.raw_reference != null && (
              <RawReferenceToggle raw={edge.raw_reference} />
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
