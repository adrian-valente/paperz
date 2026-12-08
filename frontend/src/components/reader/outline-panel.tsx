/**
 * The PDF's outline (table of contents, R4; planning T43, restyled in sprint 5): a popover under
 * the toolbar's outline button. Each entry shows its page (resolved once when the outline
 * opens) and the section being read is marked. Clicking an entry navigates through the viewer's
 * `onNavigate(dest)` and keeps the outline open, so the next section is one click away; Esc, a
 * click outside or the button close it. Entries with a `url` open in a new tab instead.
 */

import { TableOfContentsIcon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { ToolButton } from "@/components/reader/reader-toolbar";
import type { PdfOutlineItem } from "@/components/reader/reader-types";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

type Dest = string | unknown[] | null;

interface FlatItem {
  title: string;
  dest: Dest;
  url: string | null;
  depth: number;
}

function flatten(items: PdfOutlineItem[], depth: number, out: FlatItem[]): void {
  for (const item of items) {
    out.push({ title: item.title, dest: item.dest, url: item.url ?? null, depth });
    if (item.items != null && item.items.length > 0) flatten(item.items, depth + 1, out);
  }
}

const ENTRY = cn(
  "flex w-full min-w-0 items-baseline gap-3 rounded-sm py-[5px] pr-2 text-left text-[0.8125rem] leading-[18px] text-ink",
  "outline-none hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/50",
);

export function OutlinePanel({
  items,
  onNavigate,
  resolvePage,
  currentPage,
}: {
  items: PdfOutlineItem[];
  onNavigate: (dest: Dest) => void;
  /** The 1-based page of a destination (`null` when it cannot be resolved). */
  resolvePage?: (dest: Dest) => Promise<number | null>;
  currentPage?: number;
}) {
  const flat = useMemo(() => {
    const out: FlatItem[] = [];
    flatten(items, 0, out);
    return out;
  }, [items]);
  const [pages, setPages] = useState<(number | null)[] | null>(null);

  useEffect(() => {
    if (resolvePage == null) return;
    let cancelled = false;
    void Promise.all(flat.map((item) => (item.url != null ? Promise.resolve(null) : resolvePage(item.dest).catch(() => null)))).then(
      (resolved) => {
        if (!cancelled) setPages(resolved);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [flat, resolvePage]);

  // The section being read: the last entry starting at or before the current page.
  let current = -1;
  if (pages != null && currentPage != null) {
    pages.forEach((page, index) => {
      if (page != null && page <= currentPage) current = index;
    });
  }

  return (
    <nav aria-label="Table of contents" data-testid="outline-panel" className="flex flex-col">
      <div className="caps px-2 pt-1 pb-1.5">Contents</div>
      <ul className="flex flex-col">
        {flat.map((item, index) => {
          const indent = { paddingLeft: `${0.5 + item.depth * 0.875}rem` };
          const page = pages?.[index];
          const isCurrent = index === current;
          return (
            <li key={`${item.depth}:${index}:${item.title}`}>
              {item.url != null ? (
                <a href={item.url} target="_blank" rel="noopener noreferrer" className={ENTRY} style={indent} title={item.title}>
                  <span className="min-w-0 flex-1 truncate">{item.title}</span>
                </a>
              ) : (
                <button
                  type="button"
                  onClick={() => onNavigate(item.dest)}
                  className={cn(ENTRY, item.depth === 0 && "font-[560]", isCurrent && "text-accent-text")}
                  style={indent}
                  title={item.title}
                  aria-current={isCurrent ? "location" : undefined}
                >
                  <span className="min-w-0 flex-1 truncate">{item.title}</span>
                  {page != null && (
                    <span aria-hidden className="shrink-0 text-xs font-normal text-ink-2 tabular-nums">
                      {page}
                    </span>
                  )}
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** The toolbar's outline button and its popover. */
export function OutlinePopover({
  items,
  open,
  onOpenChange,
  onNavigate,
  resolvePage,
  currentPage,
}: {
  items: PdfOutlineItem[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onNavigate: (dest: Dest) => void;
  resolvePage?: (dest: Dest) => Promise<number | null>;
  currentPage?: number;
}) {
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <ToolButton icon title="Contents" aria-label="Table of contents" data-testid="outline-toggle">
          <TableOfContentsIcon aria-hidden />
        </ToolButton>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        sideOffset={8}
        className="max-h-[min(70vh,560px)] w-[320px] overflow-y-auto rounded-lg border-0 p-1.5 pb-3 shadow-md"
      >
        <OutlinePanel items={items} onNavigate={onNavigate} resolvePage={resolvePage} currentPage={currentPage} />
      </PopoverContent>
    </Popover>
  );
}
