/**
 * The per-page annotation overlay (planning T47): drawn through the viewer's
 * `renderPageOverlay` slot (`components/reader/reader-types.ts`), above the text layer, in page
 * coordinates. Each annotation of the page whose artifact is the current PDF is drawn as
 * absolutely positioned semi-transparent boxes at `x0 * width`, `y0 * height`, … (the rects are
 * normalized, so this is correct at any zoom).
 *
 * The boxes are `pointer-events-none` on purpose: they sit above the text layer, and a
 * pointer-capturing box (especially a `<button>` — form controls are not drag-selectable in any
 * major browser) would swallow the mousedown and make the highlighted text unselectable. Clicking
 * an annotation therefore goes through a narrow handle at the left edge of its first rect (a real
 * `<button`, so keyboard accessible), which leaves the text layer selectable. The handle carries
 * the hover tooltip (author + note preview, truncated); the selected annotation's boxes get a
 * ring, the flashed one pulses.
 */

import { COLOR_OVERLAY_BG, COLOR_RING_CLASS, COLOR_SWATCH_CLASS } from "@/components/annotations/colors";
import { annotationTooltip } from "@/components/annotations/format";
import { rectToPixels } from "@/components/annotations/rects";
import type { AnnotationOut } from "@/components/annotations/use-annotations";
import type { PageRenderInfo } from "@/components/reader/reader-types";
import { cn } from "@/lib/utils";

/** Width of the click handle at the left edge of the first rect, in px. */
const HANDLE_WIDTH_PX = 8;
/** Minimum handle height, in px. */
const HANDLE_MIN_HEIGHT_PX = 14;

export interface AnnotationOverlayProps {
  page: PageRenderInfo;
  /** All annotations of the current PDF (`PaperAnnotationsResponse.current`). */
  annotations: readonly AnnotationOut[];
  /** The artifact of the PDF the reader currently shows; other artifacts' annotations are not drawn. */
  artifactId: string | null;
  selectedId: string | null;
  flashId: string | null;
  onSelect: (annotationId: string) => void;
}

export function AnnotationOverlay({
  page,
  annotations,
  artifactId,
  selectedId,
  flashId,
  onSelect,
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
                data-selected={selected ? "true" : undefined}
                title={tooltip}
                className={cn(
                  "pointer-events-none absolute rounded-[2px] ring-inset",
                  selected && ["ring-2", COLOR_RING_CLASS[annotation.color]],
                  flashed && "animate-pulse",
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
                title={tooltip}
                className={cn(
                  "pointer-events-auto absolute rounded-l-[2px] ring-inset",
                  COLOR_SWATCH_CLASS[annotation.color],
                  selected && ["ring-2", COLOR_RING_CLASS[annotation.color]],
                  flashed && "animate-pulse",
                )}
                style={{
                  left: firstRect.x0 * page.width,
                  top: firstRect.y0 * page.height,
                  width: HANDLE_WIDTH_PX,
                  height: Math.max(HANDLE_MIN_HEIGHT_PX, (firstRect.y1 - firstRect.y0) * page.height),
                }}
                onClick={() => onSelect(annotation.id)}
              />
            )}
          </div>
        );
      })}
    </>
  );
}
