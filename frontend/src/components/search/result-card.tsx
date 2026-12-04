/**
 * One search result card (design §7): the paper's title (link to the paper page), authors capped
 * at 3 with "et al.", year, the primary type badge, label chips and `matched_by` badges
 * ("text" / "meaning"), and below it the paper's matching passages.
 *
 * A passage is a parsed-PDF chunk (page range, links to the reader at `page_from` with the
 * passage text flashed via `q`) or a team annotation (author + color dot, links to the reader's
 * `?annotation=<id>`). Snippets render as text segments with `<mark>` (never server HTML).
 * The pure helpers live in `passage-utils.ts`.
 */

import type { ReactNode } from "react";
import { Link } from "@tanstack/react-router";

import { LabelChips } from "@/components/papers/label-chips";
import { PaperTypeBadge } from "@/components/papers/type-badge";
import {
  ANNOTATION_COLOR_HEX,
  authorsLabel,
  MATCHED_BY_LABELS,
  pageRangeLabel,
  passageText,
} from "@/components/search/passage-utils";
import { Snippet } from "@/components/search/snippet";
import type { SearchPassage, SearchResult } from "@/components/search/use-search";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";

function PassageLink({
  paperId,
  passage,
  children,
}: {
  paperId: string;
  passage: SearchPassage;
  children: ReactNode;
}) {
  if (passage.kind === "annotation" && passage.annotation_id != null) {
    return (
      <Link
        to="/papers/$paperId/read"
        params={{ paperId }}
        search={{ annotation: passage.annotation_id }}
        className="underline-offset-2 hover:underline"
      >
        {children}
      </Link>
    );
  }
  return (
    <Link
      to="/papers/$paperId/read"
      params={{ paperId }}
      search={{ page: passage.page_from ?? undefined, q: passageText(passage) }}
      className="underline-offset-2 hover:underline"
    >
      {children}
    </Link>
  );
}

function Passage({ paperId, passage }: { paperId: string; passage: SearchPassage }) {
  const pages = pageRangeLabel(passage.page_from, passage.page_to);
  const color = passage.color != null ? ANNOTATION_COLOR_HEX[passage.color] : undefined;
  return (
    <li className="flex flex-col gap-1 border-l-2 pl-3" data-testid="passage" data-kind={passage.kind}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
        {pages != null && <span>{pages}</span>}
        {passage.kind === "annotation" && (
          <span className="inline-flex items-center gap-1">
            {color != null && (
              <span
                className="size-2 rounded-full"
                style={{ backgroundColor: color }}
                aria-hidden
                data-testid="annotation-color-dot"
              />
            )}
            {passage.author?.name ?? "unknown"}
          </span>
        )}
      </div>
      <PassageLink paperId={paperId} passage={passage}>
        <Snippet segments={passage.snippet} />
      </PassageLink>
    </li>
  );
}

export function SearchResultCard({ result }: { result: SearchResult }) {
  const paper = result.paper;
  const passages = result.passages ?? [];
  return (
    <Card data-testid="search-result">
      <CardContent className="flex flex-col gap-2 p-4">
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
          <Link
            to="/papers/$paperId"
            params={{ paperId: paper.id }}
            className="text-base font-medium underline-offset-2 hover:underline"
          >
            {paper.title ?? "(untitled)"}
          </Link>
          <div className="flex flex-wrap items-center gap-1">
            {result.matched_by.map((match) => (
              <Badge key={match} variant="secondary" data-testid="matched-by">
                {MATCHED_BY_LABELS[match] ?? match}
              </Badge>
            ))}
          </div>
        </div>
        <p className="text-sm text-muted-foreground">
          {authorsLabel(paper.authors)}
          {paper.year != null && ` · ${paper.year}`}
        </p>
        <div className="flex flex-wrap items-center gap-1">
          <PaperTypeBadge type={paper.primary_type} />
          {(paper.labels ?? []).length > 0 && <LabelChips chips={paper.labels ?? []} max={5} />}
        </div>
        {passages.length > 0 && (
          <ul className="mt-1 flex flex-col gap-2">
            {passages.map((passage, index) => (
              <Passage
                key={passage.chunk_id ?? passage.annotation_id ?? index}
                paperId={paper.id}
                passage={passage}
              />
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
