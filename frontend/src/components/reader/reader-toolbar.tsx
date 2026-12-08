/**
 * The reader's thin toolbar (sprint 5, slide 08): one 44 px line over the top of the document —
 * the paper's title as the way back (R10), the outline, the page (n / N, type to jump) and the
 * search in the PDF in the middle, zoom (− value +, fit width), the annotations and More on the
 * right. It floats over the document, so hiding it (while the user scrolls, `use-auto-hide.ts`)
 * moves nothing: it slides up and fades (transform and opacity only), or only fades under
 * reduced motion. Below 900 px it is the window's one bar: the shell drops its top bar for the
 * reader and the toolbar starts with the sidebar button.
 *
 * No pdf.js here: the reader page uses these parts for its loading and no-PDF frames too.
 */

import { Link } from "@tanstack/react-router";
import {
  DownloadIcon,
  EllipsisIcon,
  ExternalLinkIcon,
  KeyboardIcon,
  MinusIcon,
  PlusIcon,
  ScanIcon,
} from "lucide-react";
import { forwardRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";

import { BACK_LINK_CLASS, BackLinkLabel } from "@/components/layout/back-link";
import { useShell } from "@/components/layout/shell-context";
import { SidebarButton } from "@/components/layout/sidebar-button";
import { TOOLBAR_HEIGHT } from "@/components/reader/reader-geometry";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

/** The deck's quiet small button (`rr-btn sm quiet`): 28 px, ink-2, raised while pressed/open. */
const TOOL_BUTTON = cn(
  "inline-flex h-7 shrink-0 cursor-default items-center justify-center gap-1.5 rounded-sm px-2 text-[0.78125rem] font-[560] whitespace-nowrap text-ink-2",
  "outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50",
  "disabled:pointer-events-none disabled:opacity-40 aria-pressed:bg-surface-2 aria-pressed:text-ink data-[state=open]:bg-surface-2 data-[state=open]:text-ink",
  "[&_svg]:size-3.5 [&_svg]:shrink-0",
);
const TOOL_ICON_BUTTON = cn(TOOL_BUTTON, "w-7 px-0");

export const ToolButton = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { icon?: boolean }>(
  function ToolButton({ icon = false, className, type = "button", ...props }, ref) {
    return <button ref={ref} type={type} className={cn(icon ? TOOL_ICON_BUTTON : TOOL_BUTTON, className)} {...props} />;
  },
);

export function ToolSeparator() {
  return <span aria-hidden className="mx-1 h-[18px] w-px shrink-0 bg-line" />;
}

/** The paper's title as the way back to its page (R10), ellipsized; the app's back link
 * (`layout/back-link.tsx`), at the same place as on the other pages. */
export function BackToPaper({ paperId, title, className }: { paperId: string; title: string | null; className?: string }) {
  const label = title ?? "(untitled)";
  return (
    <Link
      to="/papers/$paperId"
      params={{ paperId }}
      className={cn(BACK_LINK_CLASS, className)}
      aria-label={`Back to the paper: ${label}`}
      title={label}
      data-testid="reader-back"
    >
      <BackLinkLabel>{label}</BackLinkLabel>
    </Link>
  );
}

export interface ReaderToolbarProps {
  /** Slid away while the user scrolls (`use-auto-hide.ts`). */
  hidden?: boolean;
  /** Focus inside the toolbar brings it back. */
  onReveal?: () => void;
  /** Left: the way back (after the sidebar button in the narrow window). */
  start?: ReactNode;
  /** Middle: outline, page, search. */
  center?: ReactNode;
  /** Right: zoom, annotations, More. */
  end?: ReactNode;
}

export function ReaderToolbar({ hidden = false, onReveal, start, center, end }: ReaderToolbarProps) {
  // In the narrow window the toolbar takes the shell's top bar's place (`pageOwnsTopBar`): it
  // starts with the sidebar button, at the top bar's 20 px inset.
  const { mode } = useShell();
  const drawer = mode === "drawer";
  return (
    <div
      role="group"
      aria-label="Reader toolbar"
      data-testid="reader-toolbar"
      data-hidden={hidden ? "true" : undefined}
      onFocus={onReveal}
      style={{ height: TOOLBAR_HEIGHT }}
      className={cn(
        "absolute inset-x-0 top-0 z-20 flex items-center gap-2 border-b border-line bg-bg",
        drawer ? "px-5" : "px-3",
        "transition-[transform,opacity] duration-(--duration-base) ease-out motion-reduce:transition-opacity",
        hidden && "pointer-events-none opacity-0 motion-safe:-translate-y-full",
      )}
    >
      <div className="flex min-w-0 flex-1 items-center gap-2">
        {drawer && <SidebarButton />}
        {start}
      </div>
      <div className="flex shrink-0 items-center gap-1">{center}</div>
      <div className="flex min-w-0 flex-1 items-center justify-end gap-1 pl-2">{end}</div>
    </div>
  );
}

/** Current page (type a number and Enter to jump) and the page count. */
export function PageIndicator({
  page,
  numPages,
  onJump,
}: {
  page: number;
  numPages: number;
  onJump: (page: number) => void;
}) {
  const [draft, setDraft] = useState(String(page));
  // Follow the page when it changes from the outside (scroll, deep link): adjust the draft
  // during render instead of in an effect.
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

  const digits = Math.max(2, String(numPages).length);
  return (
    <span className="flex items-center gap-1.5 text-[0.78125rem] text-ink-2 tabular-nums">
      <input
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={commit}
        onFocus={(event) => event.currentTarget.select()}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            commit();
          } else if (event.key === "Escape") {
            setDraft(String(page));
            event.currentTarget.blur();
          }
        }}
        style={{ width: `calc(${digits}ch + 16px)` }}
        className="h-6 min-w-[30px] rounded-[6px] bg-surface px-1 text-center text-[0.8125rem] font-semibold text-ink shadow-xs outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        inputMode="numeric"
        aria-label="Page"
        data-testid="page-jump-input"
      />
      <span aria-hidden>/ {numPages}</span>
      <span className="sr-only">
        page {page} of {numPages}
      </span>
    </span>
  );
}

/** More: download the PDF, open it in the browser's own viewer, the paper's external pages
 * (`items`), the keyboard shortcuts. */
export function ReaderMoreMenu({
  file,
  items,
  open,
  onOpenChange,
}: {
  /** The PDF's file URL; `null` while there is none. */
  file: string | null;
  items?: ReactNode;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { openShortcuts } = useShell();
  return (
    <DropdownMenu open={open} onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>
        <ToolButton icon aria-label="More" title="More: download, open the PDF, external pages" data-testid="reader-more">
          <EllipsisIcon aria-hidden />
        </ToolButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" sideOffset={8} className="min-w-60">
        {file != null && (
          <>
            <DropdownMenuItem asChild>
              <a href={file} download>
                <DownloadIcon aria-hidden />
                Download the PDF
              </a>
            </DropdownMenuItem>
            <DropdownMenuItem asChild>
              <a href={file} target="_blank" rel="noreferrer">
                <ExternalLinkIcon aria-hidden />
                Open the PDF in a new tab
              </a>
            </DropdownMenuItem>
          </>
        )}
        {items}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={openShortcuts}>
          <KeyboardIcon aria-hidden />
          Keyboard shortcuts
          <span className="ml-auto pl-3 text-xs text-ink-2">?</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Zoom out, the zoom (relative to fit width), zoom in, fit width. */
export function ZoomControls({
  zoom,
  onZoomIn,
  onZoomOut,
  onFit,
}: {
  zoom: number;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onFit: () => void;
}) {
  return (
    <>
      <ToolButton icon onClick={onZoomOut} title="Zoom out (−)" aria-label="Zoom out" aria-keyshortcuts="-">
        <MinusIcon aria-hidden />
      </ToolButton>
      <output
        className="w-10 text-center text-[0.78125rem] text-ink-2 tabular-nums"
        aria-label="Zoom"
        data-testid="zoom-readout"
      >
        {Math.round(zoom * 100)}%
      </output>
      <ToolButton icon onClick={onZoomIn} title="Zoom in (+)" aria-label="Zoom in" aria-keyshortcuts="+">
        <PlusIcon aria-hidden />
      </ToolButton>
      <ToolButton icon onClick={onFit} title="Fit width" aria-label="Fit width" disabled={zoom === 1}>
        <ScanIcon aria-hidden />
      </ToolButton>
    </>
  );
}
