/**
 * One search result as a reading-list entry (A8, slide 07): the serif title (link to the paper,
 * the query's words marked), how it matched ("text + meaning"), one meta line as in the library
 * (seed, authors capped at 3 with "et al.", venue, year, type tag, labels; "Not in your library"
 * for a reference stub when the scope includes references), then up to three passages read as
 * quotations.
 *
 * A passage is a parsed-PDF chunk ("p. N ›" opens the reader at `page_from` and flashes the
 * passage via `q`) or a team annotation (its colour on the rule, "Your highlight" or "Highlight by
 * <author>", the link opens the reader at `?annotation=<id>`). Snippets render as text segments
 * with `<mark>` (never server HTML). The pure helpers live in `passage-utils.ts`.
 *
 * Rows skip rendering while off screen (`content-visibility: auto`, remembered size), which keeps
 * a page of results cheap without fixed row heights.
 */

import { Fragment, useMemo, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { ChevronRight, Sprout } from "lucide-react";

import { TypeTag } from "@/components/primitives/type-tag";
import {
  ANNOTATION_COLOR_CSS,
  authorsLabel,
  highlightTerms,
  matchedByLabel,
  pageRangeLabel,
  passageText,
  queryTerms,
} from "@/components/search/passage-utils";
import { Snippet } from "@/components/search/snippet";
import type { SearchPassage, SearchResult } from "@/components/search/use-search";
import type { SearchScope } from "@/routes/search/search-params";

/** Labels spelled out in the meta line before "+N". */
const META_LABELS = 3;

function PageLink({ paperId, passage }: { paperId: string; passage: SearchPassage }) {
  const pages = pageRangeLabel(passage.page_from, passage.page_to) ?? "Open";
  const className =
    "inline-flex shrink-0 items-center gap-0.5 rounded-sm pt-0.5 text-[0.78125rem] font-[560] whitespace-nowrap text-accent-text outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring/60 [&_svg]:size-3";
  if (passage.kind === "annotation" && passage.annotation_id != null) {
    return (
      <Link
        to="/papers/$paperId/read"
        params={{ paperId }}
        search={{ annotation: passage.annotation_id }}
        aria-label={`Open the highlight${pages === "Open" ? "" : ` on ${pages}`}`}
        className={className}
      >
        {pages}
        <ChevronRight aria-hidden />
      </Link>
    );
  }
  return (
    <Link
      to="/papers/$paperId/read"
      params={{ paperId }}
      search={{ page: passage.page_from ?? undefined, q: passageText(passage) }}
      aria-label={pages === "Open" ? "Open in the reader" : `Open at ${pages}`}
      className={className}
    >
      {pages}
      <ChevronRight aria-hidden />
    </Link>
  );
}

function Passage({
  paperId,
  passage,
  currentUserId,
}: {
  paperId: string;
  passage: SearchPassage;
  currentUserId?: string | null;
}) {
  const annotation = passage.kind === "annotation";
  const color = passage.color != null ? ANNOTATION_COLOR_CSS[passage.color] : undefined;
  const mine = annotation && currentUserId != null && passage.author?.id === currentUserId;
  return (
    <li
      data-testid="passage"
      data-kind={passage.kind}
      className="mt-2.5 grid grid-cols-[1fr_auto] gap-x-4 border-l-2 border-line-strong pl-3.5"
      style={annotation && color != null ? { borderLeftColor: color } : undefined}
    >
      <q className="font-serif text-[0.9375rem] leading-[1.4375rem] text-ink [overflow-wrap:anywhere]">
        <Snippet segments={passage.snippet} />
      </q>
      <PageLink paperId={paperId} passage={passage} />
      {annotation && (
        <p className="col-span-2 mt-0.5 flex items-center gap-1.5 text-xs text-ink-2">
          {color != null && (
            <span
              aria-hidden
              data-testid="annotation-color-dot"
              className="size-2 rounded-[2px]"
              style={{ backgroundColor: color }}
            />
          )}
          {mine ? (
            "Your highlight"
          ) : (
            <span>
              Highlight by <span>{passage.author?.name ?? "unknown"}</span>
            </span>
          )}
        </p>
      )}
    </li>
  );
}

/** One line, as in the library: what does not fit ends in an ellipsis. */
function MetaLine({ children }: { children: ReactNode[] }) {
  const parts = children.filter((part) => part != null && part !== false);
  return (
    <p className="mt-1 truncate text-sm text-ink-2">
      {parts.map((part, index) => (
        <Fragment key={index}>
          {index > 0 && (
            <span aria-hidden className="mx-1.5 text-ink-3">
              ·
            </span>
          )}
          {part}
        </Fragment>
      ))}
    </p>
  );
}

export function SearchResultCard({
  result,
  query = "",
  scope = "library",
  currentUserId,
}: {
  result: SearchResult;
  /** The query, to mark its words in the title. */
  query?: string;
  scope?: SearchScope;
  /** The signed-in user ("Your highlight"). */
  currentUserId?: string | null;
}) {
  const paper = result.paper;
  const passages = result.passages ?? [];
  const terms = useMemo(() => queryTerms(query), [query]);
  const labels = paper.labels ?? [];
  // A reference stub (never resolved) can only appear when the scope includes references.
  const outsideLibrary = scope === "all" && (paper.status === "queued" || paper.status === "resolving");
  const labelText =
    labels.length === 0
      ? null
      : labels
          .slice(0, META_LABELS)
          .map((label) => label.name)
          .join(", ") + (labels.length > META_LABELS ? ` +${labels.length - META_LABELS}` : "");

  return (
    <li
      data-testid="search-result"
      className="border-b border-line py-[18px] [contain-intrinsic-size:auto_160px] [content-visibility:auto]"
    >
      <div className="flex items-start justify-between gap-4">
        <h2 className="min-w-0 font-serif text-[1.15625rem] leading-[1.5625rem] font-semibold text-ink">
          <Link
            to="/papers/$paperId"
            params={{ paperId: paper.id }}
            className="rounded-sm underline-offset-[3px] outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring/60"
          >
            <Snippet segments={highlightTerms(paper.title ?? "(untitled)", terms)} />
          </Link>
        </h2>
        {result.matched_by.length > 0 && (
          <span
            data-testid="matched-by"
            title="How this paper matched the query"
            className="mt-[3px] inline-flex h-5 shrink-0 items-center rounded-full bg-surface-2 px-[7px] text-[0.6875rem] font-semibold whitespace-nowrap text-ink-2 capitalize"
          >
            {matchedByLabel(result.matched_by)}
          </span>
        )}
      </div>
      <MetaLine>
        {[
          paper.in_library && (
            <span key="seed" className="text-accent-text [&_svg]:mr-1 [&_svg]:inline [&_svg]:size-3 [&_svg]:align-[-1px]">
              <Sprout aria-hidden />
              Seed
            </span>
          ),
          paper.authors.length > 0 && <span key="authors">{authorsLabel(paper.authors)}</span>,
          paper.venue != null && paper.venue !== "" && <span key="venue">{paper.venue}</span>,
          paper.year != null && <span key="year">{paper.year}</span>,
          outsideLibrary ? (
            <span key="outside">Not in your library</span>
          ) : (
            <TypeTag key="type" type={paper.primary_type} className="align-top text-sm" />
          ),
          labelText != null && <span key="labels">{labelText}</span>,
        ]}
      </MetaLine>
      {passages.length > 0 && (
        <ul aria-label="Matching passages" className="mt-1">
          {passages.map((passage, index) => (
            <Passage
              key={passage.chunk_id ?? passage.annotation_id ?? index}
              paperId={paper.id}
              passage={passage}
              currentUserId={currentUserId}
            />
          ))}
        </ul>
      )}
    </li>
  );
}
