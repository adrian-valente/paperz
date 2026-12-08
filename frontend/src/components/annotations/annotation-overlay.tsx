/**
 * The per-page annotation overlay (planning T47; sprint 5 U5): drawn through the viewer's
 * `renderPageOverlay` slot (`components/reader/reader-types.ts`), above the text layer, in page
 * coordinates. Each annotation of the page whose artifact is the current PDF is drawn as
 * absolutely positioned boxes at `x0 * width`, `y0 * height`, … (the rects are normalized, so
 * this is correct at any zoom), in the paper colours, multiplied over the page (`reader.css`).
 *
 * The boxes are `pointer-events-none` on purpose: they sit above the text layer, and a
 * pointer-capturing box (especially a `<button>` — form controls are not drag-selectable in any
 * major browser) would swallow the mousedown and make the highlighted text unselectable. The
 * pointer reaches them through the viewer's page-pointer callback instead (hover, click), and
 * each annotation has a narrow, keyboard-accessible handle at the left edge of its first rect,
 * which leaves the text layer selectable. The selected annotation's boxes get a ring, the
 * flashed one pulses (2 × 300 ms). In the narrow reader (no margin) the selected annotation's
 * note opens under it (`renderPeek`).
 */

import type { ReactNode } from "react";

import { COLOR_OVERLAY_BG, COLOR_RING_CLASS } from "@/components/annotations/colors";
import { annotationTooltip } from "@/components/annotations/format";
import { rectToPixels } from "@/components/annotations/rects";
import type { AnnotationOut } from "@/components/annotations/use-annotations";
import type { PageRenderInfo } from "@/components/reader/reader-types";
import { cn } from "@/lib/utils";

/** Width of the click handle at the left edge of the first rect, in px. */
const HANDLE_WIDTH_PX = 8;
/** Minimum handle height, in px. */
const HANDLE_MIN_HEIGHT_PX = 14;
/** Width of the note opened under a selected highlight, and the room it needs below it. */
export const PEEK_WIDTH_PX = 296;
const PEEK_ROOM_PX = 200;

export interface AnnotationOverlayProps {
  page: PageRenderInfo;
  /** All annotations of the current PDF (`PaperAnnotationsResponse.current`). */
  annotations: readonly AnnotationOut[];
  /** The artifact of the PDF the reader currently shows; other artifacts' annotations are not drawn. */
  artifactId: string | null;
  selectedId: string | null;
  flashId: string | null;
  onSelect: (annotationId: string) => void;
  /** The note of the selected annotation, opened under its highlight (narrow reader). */
  renderPeek?: (annotation: AnnotationOut) => ReactNode;
}

function peekPosition(annotation: AnnotationOut, page: PageRenderInfo): { left: number; top?: number; bottom?: number } {
  const x0 = Math.min(...annotation.rects.map((rect) => rect.x0));
  const y0 = Math.min(...annotation.rects.map((rect) => rect.y0));
  const y1 = Math.max(...annotation.rects.map((rect) => rect.y1));
  const left = Math.max(8, Math.min(x0 * page.width, page.width - PEEK_WIDTH_PX - 8));
  const below = y1 * page.height + 8;
  return below + PEEK_ROOM_PX <= page.height ? { left, top: below } : { left, bottom: page.height - y0 * page.height + 8 };
}

export function AnnotationOverlay({
  page,
  annotations,
  artifactId,
  selectedId,
  flashId,
  onSelect,
  renderPeek,
}: AnnotationOverlayProps) {
  const pageAnnotations = annotations.filter(
    (annotation) => annotation.artifact_id === artifactId && annotation.page === page.pageNumber,
  );
  return (
    <>
      {pageAnnotations.map((annotation) => {
        const firstRect = annotation.rects[0];
        const selected = annotation.id === selectedId;
        const flashed = annotation.id === flashId;
        const tooltip = annotationTooltip(annotation);
        const peek = selected && renderPeek != null ? renderPeek(annotation) : null;
        return (
          <div
            key={annotation.id}
            className="pointer-events-none absolute inset-0"
            data-testid={`annotation-${annotation.id}`}
          >
            {annotation.rects.map((rect, index) => (
              <div
                key={index}
                data-testid={`annotation-rect-${annotation.id}-${index}`}
                data-annotation-id={annotation.id}
                data-selected={selected ? "true" : undefined}
                title={tooltip}
                className={cn(
                  "reader-highlight pointer-events-none absolute rounded-[2px] ring-inset",
                  selected && ["ring-2", COLOR_RING_CLASS[annotation.color]],
                  flashed && "reader-flash",
                )}
                style={{ ...rectToPixels(rect, page), backgroundColor: COLOR_OVERLAY_BG[annotation.color] }}
              />
            ))}
            {firstRect != null && (
              <button
                type="button"
                data-testid={`annotation-handle-${annotation.id}`}
                data-selected={selected ? "true" : undefined}
                aria-label={`Select annotation by ${annotation.author.name}`}
                aria-pressed={selected}
                title={tooltip}
                className="pointer-events-auto absolute z-[5] rounded-l-[2px] outline-none focus-visible:ring-2 focus-visible:ring-ring"
                style={{
                  left: firstRect.x0 * page.width,
                  top: firstRect.y0 * page.height,
                  width: HANDLE_WIDTH_PX,
                  height: Math.max(HANDLE_MIN_HEIGHT_PX, (firstRect.y1 - firstRect.y0) * page.height),
                }}
                onClick={() => onSelect(annotation.id)}
              />
            )}
            {peek != null && (
              <div
                className="pointer-events-auto absolute z-[6] motion-safe:animate-in motion-safe:fade-in-0 motion-safe:zoom-in-[0.97] motion-safe:duration-(--duration-base)"
                style={{ width: PEEK_WIDTH_PX, ...peekPosition(annotation, page) }}
                data-annotation-ui=""
              >
                {peek}
              </div>
            )}
          </div>
        );
      })}
    </>
  );
}
