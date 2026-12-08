/**
 * The selection popover of the reader (planning T47, objective 2; sprint 5 slide 08, the deck's
 * pill): when the user selects text in a page (with the mouse, or Shift + arrows), this popover
 * offers five colour swatches, "Highlight" (plain highlight) and "Add note" (highlight + Markdown
 * note with a `MAX_NOTE_CHARS` counter; ⌘Enter saves). Escape cancels. Creating is
 * optimistic (`useCreateAnnotation`): on error the popover stays open with the API's error and
 * the optimistic row is rolled back by the hook.
 *
 * Lifecycle: the popover is anchored to the selection's client rect, so it closes (and clears the
 * browser selection) when the anchor moves or the user clicks elsewhere — on reader scroll, on
 * zoom (toolbar buttons or the `+`/`-` keys), on a mousedown/click outside the popover (a click
 * inside a page is ignored: that is the trailing click of the mouseup that opened the popover),
 * on Escape, on cancel and after a successful save. A selection that normalizes to zero rects
 * cannot be saved (the contract requires `rects` min_length 1), so the buttons are disabled with
 * an explanation instead of POSTing `rects: []`.
 *
 * Multi-page selections: the viewer reports the start page only, so the annotation is created
 * on that page with the rects on it, and the popover says so.
 */

import { HighlighterIcon, PencilLineIcon } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { ANNOTATION_COLORS, COLOR_SWATCH_CLASS, type AnnotationColor } from "@/components/annotations/colors";
import { clientRectsToNormalized } from "@/components/annotations/rects";
import { MAX_NOTE_CHARS, MAX_QUOTE_CHARS, useCreateAnnotation } from "@/components/annotations/use-annotations";
import type { TextSelectionInfo } from "@/components/reader/reader-types";
import { cn } from "@/lib/utils";

/** A selection plus whether it spans several pages (reported for the start page only). */
export interface SelectionState extends TextSelectionInfo {
  multiPage: boolean;
}

export interface AnnotationPopoverProps {
  paperId: string;
  /** The PDF artifact the reader currently shows; the annotation is bound to it. */
  artifactId: string;
  selection: SelectionState;
  onClose: () => void;
}

/** Zoom keys handled by the viewer (`PdfViewer`): closing the popover on them keeps it from going stale. */
const ZOOM_KEYS = new Set(["+", "=", "-", "_"]);

/** Sizes used to place the popover: the pill, the note editor, and the lowest top (under the
 * reader's toolbar). */
const MENU_WIDTH = 380;
const MENU_HEIGHT = 40;
const NOTE_WIDTH = 320;
const NOTE_HEIGHT = 230;
const MIN_TOP = 56;

/** The pill's text buttons (`rr-btn sm quiet`, in ink). */
const PILL_BUTTON = cn(
  "inline-flex h-7 items-center gap-1.5 rounded-full px-2.5 text-[0.8125rem] font-[560] whitespace-nowrap text-ink",
  "outline-none hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-40 [&_svg]:size-3.5 [&_svg]:text-ink-2",
);
const SAVE_BUTTON =
  "inline-flex h-7 items-center rounded-sm bg-primary px-3 text-[0.8125rem] font-[560] text-primary-foreground outline-none hover:bg-accent-hover focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-40";

export function AnnotationPopover({ paperId, artifactId, selection, onClose }: AnnotationPopoverProps) {
  const create = useCreateAnnotation(paperId);
  const [color, setColor] = useState<AnnotationColor>("yellow");
  const [mode, setMode] = useState<"menu" | "note">("menu");
  const [note, setNote] = useState("");

  const rects = useMemo(
    () => clientRectsToNormalized(selection.clientRects, selection.pageRect),
    [selection],
  );
  // The contract requires at least one rect (`rects` min_length 1): never POST `rects: []`.
  const canSave = rects.length > 0;

  // Close and clear the browser text selection (so it does not stay highlighted behind the
  // closed popover and re-open it on the next mouseup).
  const close = useCallback(() => {
    window.getSelection()?.removeAllRanges();
    onClose();
  }, [onClose]);

  // Lifecycle: the popover is anchored to the selection's rect, so anything that moves the page
  // (scroll, zoom) or clicks elsewhere closes it.
  useEffect(() => {
    const insidePopover = (target: EventTarget | null): boolean =>
      target instanceof Element && target.closest('[data-testid="annotation-popover"]') != null;
    const insidePage = (target: EventTarget | null): boolean =>
      target instanceof Element && target.closest("[data-reader-page]") != null;
    // Any scroll (the reader's container or the window) moves the anchor.
    const onScroll = (): void => close();
    // A mousedown outside the popover (toolbar, sidebar, header) closes it.
    const onMouseDown = (event: Event): void => {
      if (!insidePopover(event.target)) close();
    };
    // A click outside the popover and outside the pages closes it too (the zoom buttons); a click
    // inside a page is the trailing click of the mouseup that opened the popover — keep it open.
    const onClick = (event: Event): void => {
      if (!insidePopover(event.target) && !insidePage(event.target)) close();
    };
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape" || ZOOM_KEYS.has(event.key)) {
        event.preventDefault();
        close();
      }
    };
    window.addEventListener("scroll", onScroll, true);
    document.addEventListener("mousedown", onMouseDown, true);
    document.addEventListener("click", onClick, true);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("scroll", onScroll, true);
      document.removeEventListener("mousedown", onMouseDown, true);
      document.removeEventListener("click", onClick, true);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [close]);

  const submit = (): void => {
    if (!canSave) return;
    create.mutate(
      {
        artifact_id: artifactId,
        page: selection.pageNumber,
        quote: selection.text.slice(0, MAX_QUOTE_CHARS),
        rects,
        color,
        note_md: mode === "note" && note !== "" ? note : null,
      },
      { onSuccess: () => close() },
    );
  };

  // Anchor: the pill sits above the selection's first line (below its last one when there is no
  // room under the toolbar); the note editor opens below the selection, above it near the bottom
  // of the window. Kept inside the window.
  const first = selection.clientRects.reduce<DOMRect | undefined>(
    (top, rect) => (top == null || rect.top < top.top ? rect : top),
    undefined,
  );
  const last = selection.clientRects.at(-1);
  const width = mode === "menu" ? MENU_WIDTH : NOTE_WIDTH;
  const left = Math.max(8, Math.min(first?.left ?? 40, window.innerWidth - width - 8));
  const aboveTop = (first?.top ?? 80) - MENU_HEIGHT - 8;
  const belowTop = (last?.bottom ?? 80) + 8;
  const top =
    mode === "menu"
      ? aboveTop >= MIN_TOP
        ? aboveTop
        : belowTop
      : belowTop + NOTE_HEIGHT <= window.innerHeight - 8
        ? belowTop
        : Math.max(MIN_TOP, (first?.top ?? 80) - NOTE_HEIGHT - 8);

  const swatches = (
    <div className="flex items-center gap-1" role="group" aria-label="Highlight color">
      {ANNOTATION_COLORS.map((candidate) => (
        <button
          key={candidate}
          type="button"
          aria-label={`Color ${candidate}`}
          aria-pressed={color === candidate}
          data-testid={`popover-color-${candidate}`}
          className={cn(
            "grid size-7 place-items-center rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
          )}
          onClick={() => setColor(candidate)}
        >
          <span
            aria-hidden
            className={cn(
              "size-[18px] rounded-full shadow-[inset_0_0_0_1px_rgb(0_0_0/0.12)]",
              COLOR_SWATCH_CLASS[candidate],
              color === candidate && "ring-2 ring-ink-2 ring-offset-2 ring-offset-surface",
            )}
          />
        </button>
      ))}
    </div>
  );

  const notices = (
    <>
      {selection.multiPage && (
        <p className="px-1 text-xs text-ink-2" data-testid="popover-multipage-note">
          The selection spans several pages — only the part on page {selection.pageNumber} is highlighted.
        </p>
      )}
      {!canSave && (
        <p className="px-1 text-xs text-ink-2" data-testid="popover-no-rects">
          This selection has no measurable area on page {selection.pageNumber}, so it cannot be
          highlighted.
        </p>
      )}
      {create.isError && (
        <p role="alert" className="px-1 text-xs text-danger" data-testid="popover-error">
          Could not save the annotation: {create.error.message}
        </p>
      )}
    </>
  );

  return (
    <div
      role="dialog"
      aria-label="Annotate selection"
      data-testid="annotation-popover"
      className="fixed z-50 flex flex-col gap-2 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:zoom-in-[0.97] motion-safe:duration-(--duration-base)"
      style={{ left, top, width }}
    >
      {mode === "menu" ? (
        <>
          <div className="flex h-10 items-center gap-1 rounded-full bg-popover px-1.5 shadow-md">
            {swatches}
            <span aria-hidden className="mx-1 h-5 w-px bg-line" />
            <button
              type="button"
              className={PILL_BUTTON}
              data-testid="popover-highlight"
              disabled={create.isPending || !canSave}
              onClick={submit}
            >
              <HighlighterIcon aria-hidden />
              Highlight
            </button>
            <button
              type="button"
              className={PILL_BUTTON}
              data-testid="popover-add-note"
              disabled={create.isPending || !canSave}
              onClick={() => setMode("note")}
            >
              <PencilLineIcon aria-hidden />
              Add note
            </button>
          </div>
          {(selection.multiPage || !canSave || create.isError) && (
            <div className="flex flex-col gap-1 rounded-lg bg-popover p-2 shadow-md">{notices}</div>
          )}
        </>
      ) : (
        <div className="flex flex-col gap-2 rounded-lg bg-popover p-3 shadow-md">
          {swatches}
          {notices}
          <textarea
            aria-label="Note (Markdown)"
            data-testid="popover-note-input"
            className="h-24 w-full resize-none rounded-sm bg-surface-2 p-2 text-[0.8125rem] leading-[19px] text-ink outline-none placeholder:text-ink-2 focus-visible:ring-2 focus-visible:ring-ring/50"
            maxLength={MAX_NOTE_CHARS}
            placeholder="Markdown note…"
            value={note}
            // The editor opens from "Add note"; its field takes the typing.
            autoFocus
            onChange={(event) => setNote(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                event.preventDefault();
                submit();
              }
            }}
          />
          <div className="flex items-center justify-between gap-2">
            <span className="text-[0.6875rem] text-ink-2 tabular-nums" data-testid="popover-note-counter">
              {note.length}/{MAX_NOTE_CHARS}
            </span>
            <div className="flex items-center gap-1.5">
              <button type="button" className={PILL_BUTTON} data-testid="popover-cancel" onClick={close}>
                Cancel
              </button>
              <button
                type="button"
                className={SAVE_BUTTON}
                data-testid="popover-save-note"
                disabled={create.isPending || !canSave}
                onClick={submit}
                title="Save note (⌘Enter)"
              >
                Save note
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
