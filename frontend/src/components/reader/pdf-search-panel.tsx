/**
 * Search in the PDF (sprint 5, slide 08): a popover under the toolbar's search button (or `/`,
 * ⌘F) with the query field and the hits as a compact list — the page, then the words around the
 * match — in fixed-height windowed rows. Enter jumps to the next hit, Shift+Enter to the
 * previous one, ↓ moves into the list; a jump scrolls the hit into view and flashes it. The text
 * is read from the PDF the first time the search opens (`pdf-search.ts`); a scan without a text
 * layer says so.
 */

import { ChevronDownIcon, ChevronUpIcon, SearchIcon } from "lucide-react";
import { useDeferredValue, useEffect, useMemo, useRef, useState, type RefObject } from "react";

import { useWindowedList } from "@/components/primitives/use-windowed-list";
import { searchPages, SEARCH_RESULT_LIMIT, type PdfTextIndex, type SearchHit } from "@/components/reader/pdf-search";
import { ToolButton } from "@/components/reader/reader-toolbar";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

const ROW_HEIGHT = 34;
/** Characters of context kept before a hit in its one-line row, so the match stays in view. */
const ROW_CONTEXT = 28;

/** The context before a hit, cut at a word near `ROW_CONTEXT` characters. */
function shortBefore(before: string): string {
  if (before.length <= ROW_CONTEXT) return before;
  const tail = before.slice(-ROW_CONTEXT);
  const space = tail.indexOf(" ");
  return `…${space >= 0 && space < tail.length - 1 ? tail.slice(space + 1) : tail}`;
}
const VISIBLE_ROWS = 7;

export const SEARCH_KEYSHORTCUTS = "/ Meta+F Control+F";

export interface SearchPopoverProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  query: string;
  onQueryChange: (query: string) => void;
  /** The hit last jumped to (index into the hits), -1 for none. */
  activeIndex: number;
  onActiveIndexChange: (index: number) => void;
  index: PdfTextIndex;
  onJump: (hit: SearchHit) => void;
  inputRef?: RefObject<HTMLInputElement | null>;
}

function statusText(index: PdfTextIndex, query: string, count: number, truncated: boolean): string | null {
  if (index.noText) return "This PDF has no text layer, so it cannot be searched.";
  const reading = index.read < index.total;
  if (query.trim() === "") return reading ? `Reading the PDF… page ${index.read} of ${index.total}` : null;
  if (count === 0) return reading ? `No match yet · reading page ${index.read} of ${index.total}` : "No match";
  const counted = truncated ? `${SEARCH_RESULT_LIMIT}+ matches` : `${count} ${count === 1 ? "match" : "matches"}`;
  return reading ? `${counted} so far · reading page ${index.read} of ${index.total}` : counted;
}

function SearchResults({
  hits,
  activeIndex,
  onPick,
  listRef,
}: {
  hits: SearchHit[];
  activeIndex: number;
  onPick: (index: number) => void;
  listRef: RefObject<{ focusFirst: () => void } | null>;
}) {
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const list = useWindowedList({ count: hits.length, rowHeight: ROW_HEIGHT, scrollElement: scrollEl, overscan: 4 });
  const { scrollToIndex, focusIndex } = list;
  useEffect(() => {
    if (activeIndex >= 0) scrollToIndex(activeIndex, { align: "auto" });
  }, [activeIndex, scrollToIndex]);
  useEffect(() => {
    listRef.current = { focusFirst: () => focusIndex(Math.max(0, activeIndex)) };
  }, [listRef, focusIndex, activeIndex]);

  return (
    <div
      ref={setScrollEl}
      className="overflow-y-auto border-t border-line p-1"
      style={{ maxHeight: VISIBLE_ROWS * ROW_HEIGHT + 8 }}
    >
      <div role="list" aria-label="Matches" {...list.listProps}>
        {list.rows.map(({ index }) => {
          const hit = hits[index]!;
          return (
            <div
              role="listitem"
              key={`${hit.page}:${hit.occurrence}`}
              {...list.getRowProps(index)}
              aria-label={`Page ${hit.page}: ${hit.before}${hit.match}${hit.after}`}
              className="rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  onPick(index);
                }
              }}
            >
              <button
                type="button"
                tabIndex={-1}
                onClick={() => onPick(index)}
                aria-current={index === activeIndex ? "true" : undefined}
                data-testid="pdf-search-hit"
                className={cn(
                  "grid h-[30px] w-full grid-cols-[2.75rem_minmax(0,1fr)] items-center gap-2 rounded-sm px-2 text-left text-[0.8125rem]",
                  "outline-none hover:bg-surface-2",
                  index === activeIndex && "bg-surface-2",
                )}
              >
                <span className="text-xs font-[560] text-accent-text tabular-nums">p. {hit.page}</span>
                <span className="truncate text-ink-2">
                  {shortBefore(hit.before)}
                  <mark className="rounded-[3px] bg-hl-yellow/70 px-px text-ink dark:bg-hl-yellow/45">{hit.match}</mark>
                  {hit.after}
                </span>
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function SearchPopover({
  open,
  onOpenChange,
  query,
  onQueryChange,
  activeIndex,
  onActiveIndexChange,
  index,
  onJump,
  inputRef,
}: SearchPopoverProps) {
  const deferredQuery = useDeferredValue(query);
  const { hits, truncated } = useMemo(() => searchPages(index.pages, deferredQuery), [index.pages, deferredQuery]);
  const listRef = useRef<{ focusFirst: () => void } | null>(null);
  const { readAll } = index;

  useEffect(() => {
    if (open) readAll();
  }, [open, readAll]);

  const pick = (next: number): void => {
    const hit = hits[next];
    if (hit == null) return;
    onActiveIndexChange(next);
    onJump(hit);
  };
  const step = (delta: number): void => {
    if (hits.length === 0) return;
    const from = activeIndex < 0 ? (delta > 0 ? -1 : 0) : activeIndex;
    pick((from + delta + hits.length) % hits.length);
  };

  const status = statusText(index, deferredQuery, hits.length, truncated);
  const position = activeIndex >= 0 && activeIndex < hits.length ? `${activeIndex + 1} / ${hits.length}` : null;

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <ToolButton
          icon
          title={index.noText ? "Search is not available: this PDF has no text layer (a scan)" : "Search in the PDF (/)"}
          aria-label="Search in the PDF"
          aria-keyshortcuts={SEARCH_KEYSHORTCUTS}
          disabled={index.noText}
          data-testid="pdf-search-toggle"
        >
          <SearchIcon aria-hidden />
        </ToolButton>
      </PopoverTrigger>
      <PopoverContent
        align="center"
        sideOffset={8}
        className="w-[min(380px,calc(100vw-24px))] overflow-hidden rounded-lg border-0 p-0 shadow-md"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          inputRef?.current?.focus();
          inputRef?.current?.select();
        }}
        data-testid="pdf-search-panel"
      >
        <div className="flex h-11 items-center gap-1.5 pr-1.5 pl-3">
          <SearchIcon aria-hidden className="size-3.5 shrink-0 text-ink-3" />
          <input
            ref={inputRef}
            type="search"
            value={query}
            onChange={(event) => {
              onQueryChange(event.target.value);
              onActiveIndexChange(-1);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                step(event.shiftKey ? -1 : 1);
              } else if (event.key === "ArrowDown" && hits.length > 0) {
                event.preventDefault();
                listRef.current?.focusFirst();
              }
            }}
            placeholder="Search in the PDF"
            aria-label="Search in the PDF"
            className="h-8 min-w-0 flex-1 bg-transparent text-sm text-ink outline-none placeholder:text-ink-2 [&::-webkit-search-cancel-button]:hidden"
            data-testid="pdf-search-input"
          />
          {position != null && <span className="shrink-0 text-xs text-ink-2 tabular-nums">{position}</span>}
          <ToolButton icon aria-label="Previous match" title="Previous match (Shift+Enter)" disabled={hits.length === 0} onClick={() => step(-1)}>
            <ChevronUpIcon aria-hidden />
          </ToolButton>
          <ToolButton icon aria-label="Next match" title="Next match (Enter)" disabled={hits.length === 0} onClick={() => step(1)}>
            <ChevronDownIcon aria-hidden />
          </ToolButton>
        </div>
        {status != null && (
          <p role="status" className="border-t border-line px-3 py-2 text-xs text-ink-2" data-testid="pdf-search-status">
            {status}
          </p>
        )}
        {hits.length > 0 && <SearchResults hits={hits} activeIndex={activeIndex} onPick={pick} listRef={listRef} />}
      </PopoverContent>
    </Popover>
  );
}
