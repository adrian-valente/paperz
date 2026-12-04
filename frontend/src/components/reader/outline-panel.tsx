/**
 * The collapsible outline (table of contents) side panel of the reader (planning T43), built from
 * `pdf.getOutline()`. Clicking an entry navigates through the viewer's `onNavigate(dest)`, which
 * resolves the destination (named, explicit array, or numeric ref) to a page and scrolls there.
 * Entries with a `url` open in a new tab instead.
 */

import { XIcon } from "lucide-react";

import type { PdfOutlineItem } from "@/components/reader/reader-types";
import { Button } from "@/components/ui/button";

interface FlatItem {
  title: string;
  dest: string | unknown[] | null;
  url?: string | null;
  depth: number;
}

function flatten(items: PdfOutlineItem[], depth: number, out: FlatItem[]): void {
  for (const item of items) {
    out.push({ title: item.title, dest: item.dest, url: item.url ?? null, depth });
    if (item.items != null && item.items.length > 0) flatten(item.items, depth + 1, out);
  }
}

export function OutlinePanel({
  items,
  onNavigate,
  onClose,
}: {
  items: PdfOutlineItem[];
  onNavigate: (dest: string | unknown[] | null) => void;
  onClose: () => void;
}) {
  const flat: FlatItem[] = [];
  flatten(items, 0, flat);
  return (
    <nav
      aria-label="Table of contents"
      data-testid="outline-panel"
      className="flex w-64 shrink-0 flex-col gap-1 overflow-y-auto border-r p-2"
    >
      <div className="flex items-center justify-between px-1 pb-1">
        <span className="text-xs font-medium text-muted-foreground">Contents</span>
        <Button variant="ghost" size="icon" className="size-6" onClick={onClose} aria-label="Close the table of contents">
          <XIcon className="size-3.5" aria-hidden />
        </Button>
      </div>
      <ul className="flex flex-col gap-0.5">
        {flat.map((item, index) => (
          <li key={`${item.depth}:${index}:${item.title}`}>
            {item.url != null ? (
              <a
                href={item.url}
                target="_blank"
                rel="noopener noreferrer"
                className="block w-full rounded px-2 py-1 text-left text-xs hover:bg-muted"
                style={{ paddingLeft: `${0.5 + item.depth * 0.75}rem` }}
                title={item.title}
              >
                {item.title}
              </a>
            ) : (
              <button
                type="button"
                onClick={() => onNavigate(item.dest)}
                className="w-full rounded px-2 py-1 text-left text-xs hover:bg-muted"
                style={{ paddingLeft: `${0.5 + item.depth * 0.75}rem` }}
                title={item.title}
              >
                {item.title}
              </button>
            )}
          </li>
        ))}
      </ul>
    </nav>
  );
}
