/**
 * The selection popover of the reader (planning T47, objective 2): when the user selects text
 * in a page, this popover offers color swatches, "Highlight" (plain highlight) and "Add note"
 * (highlight + Markdown note with a `MAX_NOTE_CHARS` counter). Escape cancels. Creating is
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

import { useCallback, useEffect, useMemo, useState } from "react";

import { ANNOTATION_COLORS, COLOR_SWATCH_CLASS, type AnnotationColor } from "@/components/annotations/colors";
import { clientRectsToNormalized } from "@/components/annotations/rects";
import { MAX_NOTE_CHARS, MAX_QUOTE_CHARS, useCreateAnnotation } from "@/components/annotations/use-annotations";
import type { TextSelectionInfo } from "@/components/reader/reader-types";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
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

  // Anchor at the bottom of the selection's last rect, kept inside the viewport.
  const anchor = selection.clientRects.at(-1);
  const left = Math.max(8, Math.min(anchor?.left ?? 40, window.innerWidth - 320));
  const top = Math.max(8, (anchor?.bottom ?? 80) + 6);

  return (
    <div
      role="dialog"
      aria-label="Annotate selection"
      data-testid="annotation-popover"
      className="fixed z-50 w-72 rounded-md border bg-popover p-3 text-popover-foreground shadow-md"
      style={{ left, top }}
    >
      <div className="flex flex-col gap-2">
        {selection.multiPage && (
          <p className="text-xs text-muted-foreground" data-testid="popover-multipage-note">
            The selection spans several pages — only the part on page {selection.pageNumber} is highlighted.
          </p>
        )}
        {!canSave && (
          <p className="text-xs text-muted-foreground" data-testid="popover-no-rects">
            This selection has no measurable area on page {selection.pageNumber}, so it cannot be
            highlighted.
          </p>
        )}
        <div className="flex items-center gap-1.5" role="group" aria-label="Highlight color">
          {ANNOTATION_COLORS.map((candidate) => (
            <button
              key={candidate}
              type="button"
              aria-label={`Color ${candidate}`}
              aria-pressed={color === candidate}
              data-testid={`popover-color-${candidate}`}
              className={cn(
                "size-6 rounded-full border border-black/10",
                COLOR_SWATCH_CLASS[candidate],
                color === candidate && "ring-2 ring-offset-1 ring-foreground/60",
              )}
              onClick={() => setColor(candidate)}
            />
          ))}
        </div>
        {mode === "menu" ? (
          <div className="flex items-center gap-2">
            <Button
              type="button"
              size="sm"
              data-testid="popover-highlight"
              disabled={create.isPending || !canSave}
              onClick={submit}
            >
              Highlight
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="popover-add-note"
              disabled={create.isPending || !canSave}
              onClick={() => setMode("note")}
            >
              Add note
            </Button>
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            <textarea
              aria-label="Note (Markdown)"
              data-testid="popover-note-input"
              className="h-24 w-full rounded-md border bg-background p-2 text-sm"
              maxLength={MAX_NOTE_CHARS}
              placeholder="Markdown note…"
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground" data-testid="popover-note-counter">
                {note.length}/{MAX_NOTE_CHARS}
              </span>
              <div className="flex items-center gap-2">
                <Button type="button" variant="ghost" size="sm" data-testid="popover-cancel" onClick={close}>
                  Cancel
                </Button>
                <Button
                  type="button"
                  size="sm"
                  data-testid="popover-save-note"
                  disabled={create.isPending || !canSave}
                  onClick={submit}
                >
                  Save note
                </Button>
              </div>
            </div>
          </div>
        )}
        {create.isError && (
          <Alert variant="destructive" data-testid="popover-error">
            <AlertDescription>Could not save the annotation: {create.error.message}</AlertDescription>
          </Alert>
        )}
      </div>
    </div>
  );
}
