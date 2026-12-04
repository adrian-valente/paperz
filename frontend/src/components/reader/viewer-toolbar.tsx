/**
 * The reader toolbar (planning T43): zoom out / in / fit-width with the current zoom percentage,
 * the current page with a jump input and the page count, and the toggle for the outline panel.
 * Keyboard `+`/`-` are handled by the viewer itself; the buttons call the same handlers.
 */

import { useState } from "react";

import { ListTreeIcon, MinusIcon, PlusIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";

export interface ViewerToolbarProps {
  /** Current page (1-based). */
  page: number;
  numPages: number;
  /** Zoom factor relative to fit width (1 = fit width). */
  zoom: number;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onZoomFit: () => void;
  onJump: (page: number) => void;
  outlineAvailable: boolean;
  outlineOpen: boolean;
  onToggleOutline: () => void;
}

export function ViewerToolbar({
  page,
  numPages,
  zoom,
  onZoomIn,
  onZoomOut,
  onZoomFit,
  onJump,
  outlineAvailable,
  outlineOpen,
  onToggleOutline,
}: ViewerToolbarProps) {
  const [draft, setDraft] = useState(String(page));
  // Keep the input in sync when the page changes from the outside (scroll, deep link): adjust
  // the draft during render instead of in an effect.
  const [syncedPage, setSyncedPage] = useState(page);
  if (syncedPage !== page) {
    setSyncedPage(page);
    setDraft(String(page));
  }

  const commit = (): void => {
    const n = Number.parseInt(draft, 10);
    if (Number.isInteger(n) && n >= 1 && n <= numPages) onJump(n);
    else setDraft(String(page));
  };

  return (
    <div
      className="flex flex-wrap items-center gap-1 rounded-md border bg-muted/40 px-2 py-1"
      data-testid="reader-toolbar"
    >
      <Button
        variant="ghost"
        size="icon"
        className="size-7"
        onClick={onZoomOut}
        title="Zoom out (-)"
        aria-label="Zoom out"
      >
        <MinusIcon className="size-4" aria-hidden />
      </Button>
      <Button variant="ghost" size="sm" className="h-7 px-1.5 text-xs" onClick={onZoomFit} title="Fit width">
        {Math.round(zoom * 100)}%
      </Button>
      <Button
        variant="ghost"
        size="icon"
        className="size-7"
        onClick={onZoomIn}
        title="Zoom in (+)"
        aria-label="Zoom in"
      >
        <PlusIcon className="size-4" aria-hidden />
      </Button>
      <Separator orientation="vertical" className="mx-1 h-5" />
      <span className="flex items-center gap-1 text-xs text-muted-foreground">
        <Input
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={commit}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              commit();
            }
          }}
          className="h-7 w-14 px-1.5 text-center text-xs"
          inputMode="numeric"
          aria-label="Page"
          data-testid="page-jump-input"
        />
        <span aria-hidden>/ {numPages}</span>
        <span className="sr-only">
          page {page} of {numPages}
        </span>
      </span>
      {outlineAvailable && (
        <>
          <Separator orientation="vertical" className="mx-1 h-5" />
          <Button
            variant={outlineOpen ? "secondary" : "ghost"}
            size="icon"
            className="size-7"
            onClick={onToggleOutline}
            title="Toggle the table of contents"
            aria-label="Toggle the table of contents"
            aria-pressed={outlineOpen}
            data-testid="outline-toggle"
          >
            <ListTreeIcon className="size-4" aria-hidden />
          </Button>
        </>
      )}
    </div>
  );
}
