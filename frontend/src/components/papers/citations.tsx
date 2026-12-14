/**
 * The References and Cited-by rows' panel (A3, slide 05; design §4.3). Loaded only when the row
 * opens (`GET /api/v1/papers/{id}/citations?direction=out|in`, one page of up to 200 edges).
 *
 * - A segmented control filters by citation type (All, each type present with its count — for
 *   references from the detail's `reference_counts.by_type`, so the bar is right before the list
 *   arrives — then Web when the detail counts web references, and Unresolved for the other raw
 *   edges); a menu sorts by list order, year, title or first author (the linked paper's first
 *   author's family name, else the first name the paper wrote in the reference; no author last;
 *   ties by title — the library's rules, `sort-keys`).
 * - The first ten rows, then "Show all N": the full list, windowed (`useWindowedList`, fixed
 *   56 px rows), so a paper with hundreds of references stays fast.
 * - A linked row (`library` or `stub` edge): the serif title linking to the paper page, first
 *   author, year, "In library" or "Not in library", and its context count (the quote mark opens
 *   the context card); its citation-type chips on the right open Change type.
 * - A web row (`web` edge): the title as written (`display_title`), not in italics and without a
 *   tag, the link's domain as quiet metadata, "Open link" to the raw URL, and "Show raw".
 * - A pending row (raw edge with `search_pending`, waiting for the background `reference-search`
 *   job): the title as written in italics, a quiet "Looking it up…" tag in place of "unresolved",
 *   "Open link" when the reference has a URL (never "Search Scholar"), and "Show raw".
 * - An unresolved row (searched, no match): as a pending row, with the "unresolved" tag (not
 *   found in Semantic Scholar or Crossref) and "Search Scholar" when it has no URL of its own.
 * - Opening a linked paper from here records the list for J / K on that paper's page.
 * - Out-of-date citation types or reference checks: the reason and a re-run, above the list.
 * - Foot: "Search papers citing this" (`/search?cites=<id>`).
 */

import { useMemo, useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { ArrowDownUpIcon, QuoteIcon } from "lucide-react";

import { outputByName } from "@/components/papers/analysis";
import {
  compareCitationTypes,
  contextCount,
  shortCitationTypeLabel,
} from "@/components/papers/citation-type-meta";
import { CitationContextCard, CitationTypeChips } from "@/components/papers/citation-types";
import { CitingSearchLink } from "@/components/papers/citing-search-link";
import { sourceLabel } from "@/components/papers/meta";
import { StaleOutputNote } from "@/components/papers/output-staleness";
import { rememberPaperList } from "@/components/papers/paper-list-context";
import { plural } from "@/components/papers/paper-previews";
import { LINK, PANEL_FOOT, QUIET_BUTTON } from "@/components/papers/paper-ui";
import {
  useCitations,
  type CitationDirection,
  type CitationEdge,
  type PaperDetail,
} from "@/components/papers/use-papers";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { useWindowedList } from "@/components/primitives/use-windowed-list";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { compareByAuthor, familyName, firstWrittenAuthorFamily } from "@/routes/library/sort-keys";

/** Rows shown before "Show all N". */
export const INITIAL_CITATION_ROWS = 10;
/** The fixed row height of reference lists (slide 05: 56 px). */
const CITATION_ROW_HEIGHT = 56;

const UNRESOLVED_TOOLTIP =
  "Not found in Semantic Scholar or Crossref; shown as written in this paper's reference list";
const PENDING_TOOLTIP =
  "Being looked up in Semantic Scholar and Crossref by the background search; shown as written in this paper's reference list";

type Segment = "all" | "unresolved" | "web" | `type:${string}`;
type SortOrder = "list" | "year" | "title" | "author";

/** Google Scholar title search — the fallback link when a searched reference has no URL of its own. */
function scholarSearchUrl(title: string): string {
  return `https://scholar.google.com/scholar?q=${encodeURIComponent(title)}`;
}

/** The link's host without a leading `www.` ("github.com"), or null when the URL does not parse. */
function urlHost(url: string): string | null {
  try {
    return new URL(url).hostname.replace(/^www\./i, "");
  } catch {
    return null;
  }
}

function otherSide(edge: CitationEdge, direction: CitationDirection) {
  return direction === "out" ? (edge.cited ?? null) : edge.citing;
}

/** What the paper wrote for an edge: the linked title, else the display / raw title or string. */
function shownTitle(edge: CitationEdge, direction: CitationDirection): string {
  const other = otherSide(edge, direction);
  return (
    other?.title ??
    edge.display_title ??
    edge.raw_title ??
    (edge.raw_reference != null && edge.raw_reference !== "" ? edge.raw_reference : null) ??
    "Unresolved reference"
  );
}

function edgeYear(edge: CitationEdge, direction: CitationDirection): number | null {
  return otherSide(edge, direction)?.year ?? edge.raw_year ?? null;
}

/** The first author's family name of the other side: its first author when it is a paper
 * with authors, else the first name written in the reference ("A. Radford, J. W. Kim et al."). */
function edgeFamily(edge: CitationEdge, direction: CitationDirection): string | null {
  const name = otherSide(edge, direction)?.authors[0]?.name;
  return (name === undefined ? null : familyName(name)) ?? firstWrittenAuthorFamily(edge.raw_authors);
}

function matchesSegment(edge: CitationEdge, direction: CitationDirection, segment: Segment): boolean {
  if (segment === "all") return true;
  if (segment === "unresolved") return otherSide(edge, direction) === null && edge.kind !== "web";
  if (segment === "web") return edge.kind === "web";
  const key = segment.slice("type:".length);
  return (edge.types ?? []).some((type) => type.key === key);
}

function sortEdges(edges: CitationEdge[], direction: CitationDirection, order: SortOrder): CitationEdge[] {
  if (order === "list") return edges;
  if (order === "author") {
    return edges
      .map((edge) => ({ edge, key: { family: edgeFamily(edge, direction), title: shownTitle(edge, direction) } }))
      .sort((a, b) => compareByAuthor(a.key, b.key))
      .map(({ edge }) => edge);
  }
  const sorted = [...edges];
  if (order === "year") {
    sorted.sort((a, b) => (edgeYear(b, direction) ?? -Infinity) - (edgeYear(a, direction) ?? -Infinity));
  } else {
    sorted.sort((a, b) => shownTitle(a, direction).localeCompare(shownTitle(b, direction)));
  }
  return sorted;
}

function Sep() {
  return (
    <span aria-hidden className="px-[5px] text-ink-3">
      ·
    </span>
  );
}

/** The quote mark: "❝ 2 contexts", opening the context card. */
function ContextButton({ edge }: { edge: CitationEdge }) {
  const count = contextCount(edge);
  if (count === 0) return null;
  return (
    <CitationContextCard edge={edge} align="start">
      <button
        type="button"
        className="inline-flex items-center gap-1 align-[-2px] text-ink-2 outline-none hover:text-accent-text focus-visible:text-accent-text focus-visible:underline data-[state=open]:text-accent-text"
      >
        <QuoteIcon aria-hidden className="size-3" />
        <span aria-hidden>{plural(count, "context")}</span>
        <span className="sr-only">{plural(count, "citation context")}</span>
      </button>
    </CitationContextCard>
  );
}

/** The type chips on the right: a button opening Change type. */
function TypeChipsButton({ edge }: { edge: CitationEdge }) {
  if ((edge.types ?? []).length === 0) return null;
  return (
    <CitationContextCard edge={edge} startWith="type">
      <button
        type="button"
        aria-label={`Citation type: ${(edge.types ?? []).map((type) => shortCitationTypeLabel(type.key)).join(", ")}. Change type`}
        className="rounded-xs outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
      >
        <CitationTypeChips edge={edge} showSuggestion={false} />
      </button>
    </CitationContextCard>
  );
}

function RawReferenceButton({ raw }: { raw: string }) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className={cn(LINK, "data-[state=open]:underline")}>
          Show raw
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[min(30rem,calc(100vw-2rem))] rounded-lg border-0 p-2 shadow-md">
        <p className="rounded-sm bg-surface-2 px-2.5 py-2 font-mono text-[0.71875rem] leading-4 text-ink-2" data-testid="raw-reference">
          {raw}
        </p>
      </PopoverContent>
    </Popover>
  );
}

function CitationRow({
  edge,
  direction,
  onOpenPaper,
}: {
  edge: CitationEdge;
  direction: CitationDirection;
  onOpenPaper: () => void;
}) {
  const other = otherSide(edge, direction);
  const title = shownTitle(edge, direction);

  if (other === null) {
    const meta = [edge.raw_authors, edge.raw_year, edge.raw_venue].filter(
      (part): part is string | number => part != null && part !== "",
    );
    const url = edge.raw_url != null && edge.raw_url !== "" ? edge.raw_url : null;
    // A raw edge comes in three kinds: a web reference (never searched), a pending one (the
    // background reference-search job is still looking it up), and an unresolved one (searched,
    // no match).
    const isWeb = edge.kind === "web";
    const isPending = !isWeb && edge.search_pending === true;
    const host = url !== null ? urlHost(url) : null;
    return (
      <>
        <div className="min-w-0">
          <div
            className={cn(
              "truncate font-serif text-[0.9375rem] leading-5 text-ink-2",
              !isWeb && "italic",
            )}
            title={edge.raw_reference ?? title}
          >
            {title}
          </div>
          <div className="mt-0.5 flex min-w-0 items-center overflow-hidden text-[0.78125rem] leading-[17px] whitespace-nowrap text-ink-2">
            {isWeb && host !== null && (
              <>
                <span className="shrink-0 text-ink-3" title={url ?? undefined}>
                  {host}
                </span>
                <Sep />
              </>
            )}
            {meta.length > 0 && (
              <>
                <span className="min-w-0 truncate">{meta.join(" · ")}</span>
                <Sep />
              </>
            )}
            {isWeb
              ? url !== null && (
                  <a
                    href={url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={cn(LINK, "shrink-0")}
                    title={url}
                  >
                    Open link
                  </a>
                )
              : // A pending row never gets the "Search Scholar" fallback — the background job is
                // already looking the title up.
                (url !== null || !isPending) && (
                  <a
                    href={url ?? scholarSearchUrl(edge.raw_title ?? title)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={cn(LINK, "shrink-0")}
                    title={url ?? "Search this title on Google Scholar"}
                  >
                    {url !== null ? "Open link" : "Search Scholar"}
                  </a>
                )}
            {edge.raw_reference != null && edge.raw_reference !== "" && (
              <>
                <Sep />
                <span className="shrink-0">
                  <RawReferenceButton raw={edge.raw_reference} />
                </span>
              </>
            )}
            {contextCount(edge) > 0 && (
              <>
                <Sep />
                <span className="shrink-0">
                  <ContextButton edge={edge} />
                </span>
              </>
            )}
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          <span className="hidden @min-[600px]/paper:inline-flex">
            <TypeChipsButton edge={edge} />
          </span>
          {isWeb ? null : isPending ? (
            <span
              className="inline-flex h-5 items-center rounded-xs px-[7px] text-[0.6875rem] font-semibold text-ink-3 shadow-[inset_0_0_0_1px_var(--color-line)]"
              title={PENDING_TOOLTIP}
            >
              Looking it up…
            </span>
          ) : (
            <span
              className="inline-flex h-5 items-center rounded-xs px-[7px] text-[0.6875rem] font-semibold text-ink-2 shadow-[inset_0_0_0_1px_var(--color-line-strong)]"
              title={UNRESOLVED_TOOLTIP}
            >
              unresolved
            </span>
          )}
        </div>
      </>
    );
  }

  // In the references list (direction "out"), a quiet mark tells the references already in the
  // library from the others; cited-by rows are all library papers and carry no mark.
  const showLibraryMark = direction === "out";
  const firstAuthor = other.authors[0]?.name ?? null;
  const author = firstAuthor === null ? null : other.authors.length > 1 ? `${firstAuthor} et al.` : firstAuthor;
  const sources = (edge.sources ?? []).map((source) => sourceLabel(source)).filter((label) => label !== null);
  const tooltip = [
    title,
    [other.authors.map((a) => a.name).slice(0, 6).join(", "), other.year, other.venue].filter(Boolean).join(" · "),
    sources.length > 0 ? `Linked by ${sources.join(", ")}` : null,
  ]
    .filter(Boolean)
    .join("\n");
  return (
    <>
      <div className="min-w-0">
        <Link
          to="/papers/$paperId"
          params={{ paperId: other.id }}
          onClick={onOpenPaper}
          title={tooltip}
          className="block truncate font-serif text-[0.9375rem] leading-5 text-ink underline-offset-2 outline-none hover:underline focus-visible:underline"
        >
          {title}
        </Link>
        <div className="mt-0.5 flex min-w-0 items-center overflow-hidden text-[0.78125rem] leading-[17px] whitespace-nowrap text-ink-2">
          {author !== null && (
            <>
              <span className="min-w-0 truncate">{author}</span>
              <Sep />
            </>
          )}
          {other.year != null && (
            <>
              <span className="shrink-0">{other.year}</span>
              <Sep />
            </>
          )}
          {showLibraryMark &&
            (other.in_library ? (
              <span className="inline-flex shrink-0 items-center gap-1 text-ink-2" title="In your library">
                <span aria-hidden className="size-1.5 rounded-full bg-accent-text" />
                In library
              </span>
            ) : (
              <span className="shrink-0 text-ink-3" title={`Not in the library (${other.status.replaceAll("_", " ")})`}>
                Reference
              </span>
            ))}
          {contextCount(edge) > 0 && (
            <>
              <Sep />
              <span className="shrink-0">
                <ContextButton edge={edge} />
              </span>
            </>
          )}
        </div>
      </div>
      <div className="flex items-center gap-1.5">
        <TypeChipsButton edge={edge} />
      </div>
    </>
  );
}

const ROW = "grid h-14 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 border-t border-line";

function SkeletonRows({ count }: { count: number }) {
  return (
    <div role="status" aria-label="Loading the list" className="motion-safe:animate-pulse">
      {Array.from({ length: count }, (_, index) => (
        <div key={index} className={ROW}>
          <div className="flex flex-col gap-2">
            <SkeletonBlock className="h-3.5" style={{ width: `${[72, 58, 81, 64, 76][index % 5]}%` }} />
            <SkeletonBlock className="h-2.5" style={{ width: `${[34, 28, 40, 31, 37][index % 5]}%` }} />
          </div>
          <SkeletonBlock className="h-[22px] w-16 rounded-xs" />
        </div>
      ))}
    </div>
  );
}

/** Every row, windowed: only the visible ones (plus overscan) are in the DOM. */
function WindowedRows({
  edges,
  label,
  renderRow,
}: {
  edges: CitationEdge[];
  label: string;
  renderRow: (edge: CitationEdge) => ReactNode;
}) {
  const list = useWindowedList({ count: edges.length, rowHeight: CITATION_ROW_HEIGHT, scrollPaddingTop: 52 });
  return (
    <div role="list" aria-label={label} {...list.listProps}>
      {list.rows.map(({ index }) => {
        const edge = edges[index];
        if (edge === undefined) return null;
        return (
          <div key={edge.id} role="listitem" className={cn(ROW, "outline-none focus-visible:bg-surface-2")} {...list.getRowProps(index)}>
            {renderRow(edge)}
          </div>
        );
      })}
    </div>
  );
}

function SortMenu({ order, onChange, direction }: { order: SortOrder; onChange: (order: SortOrder) => void; direction: CitationDirection }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" className={cn(QUIET_BUTTON, "w-7 px-0")} aria-label="Sort the list">
          <ArrowDownUpIcon aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>Sort</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={order} onValueChange={(value) => onChange(value as SortOrder)}>
          <DropdownMenuRadioItem value="list">{direction === "out" ? "Reference order" : "Library order"}</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="year">Year, newest first</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="title">Title</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="author">First author (A–Z)</DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function CitationsPanel({ paper, direction }: { paper: PaperDetail; direction: CitationDirection }) {
  const query = useCitations(paper.id, direction);
  const [segment, setSegment] = useState<Segment>("all");
  const [order, setOrder] = useState<SortOrder>("list");
  const [showAll, setShowAll] = useState(false);
  const items = useMemo(() => query.data?.items ?? [], [query.data?.items]);
  const noun = direction === "out" ? "reference" : "citing paper";

  const segments = useMemo(() => {
    const counts = new Map<string, number>();
    const byType = direction === "out" ? paper.reference_counts?.by_type : undefined;
    if (byType !== undefined && Object.keys(byType).length > 0) {
      for (const [key, count] of Object.entries(byType)) if (count > 0) counts.set(key, count);
    } else {
      for (const edge of items) {
        for (const type of edge.types ?? []) counts.set(type.key, (counts.get(type.key) ?? 0) + 1);
      }
    }
    const total = direction === "out" ? (paper.reference_counts?.total ?? items.length) : items.length;
    // Web references and unresolved raw edges are counted by the detail's reference_counts (web
    // is excluded from `unresolved`); the items are the fallback before the detail arrives.
    const unresolved =
      direction === "out"
        ? (paper.reference_counts?.unresolved ??
          items.filter((edge) => edge.cited == null && edge.kind !== "web").length)
        : 0;
    const web =
      direction === "out"
        ? (paper.reference_counts?.web ?? items.filter((edge) => edge.kind === "web").length)
        : 0;
    return [
      { value: "all" as Segment, label: "All", count: total },
      ...[...counts.keys()].sort(compareCitationTypes).map((key) => ({
        value: `type:${key}` as Segment,
        label: shortCitationTypeLabel(key),
        count: counts.get(key) ?? 0,
      })),
      ...(web > 0 ? [{ value: "web" as Segment, label: "Web", count: web }] : []),
      ...(unresolved > 0 ? [{ value: "unresolved" as Segment, label: "Unresolved", count: unresolved }] : []),
    ];
  }, [direction, items, paper.reference_counts]);

  const shown = useMemo(
    () => sortEdges(items.filter((edge) => matchesSegment(edge, direction, segment)), direction, order),
    [items, direction, segment, order],
  );

  const openPaper = () => {
    rememberPaperList({
      ids: shown.map((edge) => otherSide(edge, direction)?.id).filter((id): id is string => id != null),
      label: paper.title ?? (direction === "out" ? "References" : "Cited by"),
      href: `/papers/${paper.id}`,
    });
  };
  const renderRow = (edge: CitationEdge) => <CitationRow edge={edge} direction={direction} onOpenPaper={openPaper} />;

  const expected = direction === "out" ? (paper.reference_counts?.total ?? 0) : (paper.cited_by_count ?? 0);
  const listLabel = direction === "out" ? "References" : "Papers citing this one";

  let body: ReactNode;
  if (query.isPending) {
    body = <SkeletonRows count={Math.max(1, Math.min(INITIAL_CITATION_ROWS, expected))} />;
  } else if (query.isError) {
    body = (
      <p role="alert" className="border-t border-line py-3 text-[0.84375rem] text-danger">
        Could not load the list: {query.error.message}
      </p>
    );
  } else if (items.length === 0) {
    body = (
      <p className="py-1 text-[0.84375rem] text-ink-2">
        {direction === "out" ? "No references recorded yet." : "No paper in this library cites it yet."}
      </p>
    );
  } else if (shown.length === 0) {
    body = <p className="border-t border-line py-3 text-[0.84375rem] text-ink-2">No {noun} of this type.</p>;
  } else if (showAll && shown.length > INITIAL_CITATION_ROWS) {
    body = <WindowedRows edges={shown} label={listLabel} renderRow={renderRow} />;
  } else {
    body = (
      <>
        <ul aria-label={listLabel} className="m-0 list-none p-0">
          {shown.slice(0, INITIAL_CITATION_ROWS).map((edge) => (
            <li key={edge.id} className={ROW}>
              {renderRow(edge)}
            </li>
          ))}
        </ul>
        {shown.length > INITIAL_CITATION_ROWS && (
          <button
            type="button"
            onClick={() => setShowAll(true)}
            className="flex h-10 w-full items-center justify-center gap-2 border-t border-line text-[0.8125rem] font-[560] text-accent-text outline-none hover:bg-surface-2 focus-visible:bg-surface-2"
          >
            Show all {shown.length}
          </button>
        )}
      </>
    );
  }

  const showBar = items.length > 0 || (query.isPending && expected > 0);
  return (
    <div data-testid={direction === "out" ? "references-panel" : "cited-by-panel"}>
      {direction === "out" && (
        <>
          <StaleOutputNote paperId={paper.id} output={outputByName(paper.analysis_outputs, "citation_types")} className="mb-1.5" />
          <StaleOutputNote paperId={paper.id} output={outputByName(paper.analysis_outputs, "reference_checks")} className="mb-1.5" />
        </>
      )}
      {showBar && (
        <div className="mt-1 mb-1.5 flex items-center gap-2">
          <div className="min-w-0 overflow-x-auto">
            <SegmentedControl
              aria-label={direction === "out" ? "Citation type" : "Citation type of the citing papers"}
              value={segment}
              onValueChange={(value) => {
                setSegment(value);
                setShowAll(false);
              }}
              options={segments}
            />
          </div>
          <span className="flex-1" />
          <SortMenu order={order} onChange={setOrder} direction={direction} />
        </div>
      )}
      {body}
      <div className={cn(PANEL_FOOT, "mt-0 pb-0.5")}>
        <CitingSearchLink paperId={paper.id} />
        <span className="flex-1" />
        {items.length > 0 && (
          <span>
            {plural(items.length, noun)} · citation types by LLM · click a chip to override
          </span>
        )}
      </div>
    </div>
  );
}
