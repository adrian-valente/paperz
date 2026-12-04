/**
 * One page of the reader's scroll stack (planning T43). Memoized so scrolling does not re-render
 * every page: only pages within ±2 of the viewport are rendered at all (`render`), the others are
 * placeholders with the right size so the scrollbar is stable. A rendered page carries pdf.js's
 * text and annotation layers (selectable text, working links), the per-page overlay slot for T47
 * and the deep-link passage flash (`?page=N&q=…`).
 */

import { memo, useEffect, useRef, useState, type ReactNode } from "react";

import { Page } from "@/lib/pdfjs";
import {
  clearPassageFlash,
  FLASH_MS,
  flashClass,
  highlightPassage,
  PAGE_FLASH_CLASS,
} from "@/components/reader/flash";

/** How often the passage flash retries while the text layer is still empty, and the delay. */
export const FLASH_RETRY_MS = 50;
export const FLASH_MAX_RETRIES = 40;
import type { PageLayoutEntry } from "@/components/reader/zoom";
import type { RenderPageOverlay } from "@/components/reader/reader-types";

export interface PageSlotProps {
  /** 1-based page number. */
  pageNumber: number;
  entry: PageLayoutEntry;
  /** The scale the page is rendered at. */
  scale: number;
  /** Gap below the page, in px at the current scale. */
  gap: number;
  /** Whether the pdf.js `Page` is rendered (within ±2 of the viewport) or a placeholder. */
  render: boolean;
  observer: IntersectionObserver | null;
  renderPageOverlay?: RenderPageOverlay;
  /** Passage to flash on this page once it is rendered (deep link), if it targets this page. */
  flashQuery?: string | null;
  onFlashConsumed?: () => void;
  children?: ReactNode;
}

export const PageSlot = memo(function PageSlot({
  pageNumber,
  entry,
  scale,
  gap,
  render,
  observer,
  renderPageOverlay,
  flashQuery,
  onFlashConsumed,
}: PageSlotProps) {
  const ref = useRef<HTMLDivElement>(null);
  const [rendered, setRendered] = useState(false);

  useEffect(() => {
    const el = ref.current;
    if (el == null || observer == null) return;
    observer.observe(el);
    return () => observer.unobserve(el);
  }, [observer]);

  // Flash the deep-linked passage once this page is rendered. react-pdf's `onRenderSuccess` fires
  // when the CANVAS is done; the text layer fills later and independently, so the flash retries
  // while the text layer is still empty (up to FLASH_MAX_RETRIES × FLASH_RETRY_MS) and only then
  // falls back to flashing the page edge when the passage is not on the page. The marks are
  // cleared after FLASH_MS, and in the effect cleanup so a withdrawn flash leaves no stale marks.
  useEffect(() => {
    if (flashQuery == null || !render || !rendered) return;
    const el = ref.current;
    if (el == null) return;
    let cancelled = false;
    let cancelEdge: () => void = () => {};
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let clearTimer: ReturnType<typeof setTimeout> | undefined;
    const finish = (): void => {
      clearPassageFlash(el);
      cancelEdge();
      onFlashConsumed?.();
    };
    const attempt = (tries: number): void => {
      if (cancelled) return;
      const layer = el.querySelector(".textLayer");
      const layerHasText = layer != null && (layer.textContent ?? "").trim() !== "";
      if (highlightPassage(el, flashQuery)) {
        clearTimer = setTimeout(finish, FLASH_MS);
        return;
      }
      if (!layerHasText && tries < FLASH_MAX_RETRIES) {
        retryTimer = setTimeout(() => attempt(tries + 1), FLASH_RETRY_MS);
        return;
      }
      // The text layer is populated but the passage is not on this page: flash the page edge.
      cancelEdge = flashClass(el, PAGE_FLASH_CLASS, FLASH_MS);
      clearTimer = setTimeout(finish, FLASH_MS);
    };
    attempt(0);
    return () => {
      cancelled = true;
      if (retryTimer != null) clearTimeout(retryTimer);
      if (clearTimer != null) clearTimeout(clearTimer);
      clearPassageFlash(el);
      cancelEdge();
    };
  }, [flashQuery, render, rendered, onFlashConsumed]);

  return (
    <div
      ref={ref}
      data-reader-page={pageNumber}
      data-page-number={pageNumber}
      className="relative mx-auto"
      style={{ width: entry.width, height: entry.height, marginBottom: gap }}
    >
      {render ? (
        <>
          <Page
            pageNumber={pageNumber}
            scale={scale}
            renderTextLayer
            renderAnnotationLayer
            onRenderSuccess={() => setRendered(true)}
          />
          {renderPageOverlay != null && (
            // Above the text layer, in page coordinates; T47 draws normalized rects here.
            // pointer-events-none keeps text selection working; interactive children opt back in.
            <div className="pointer-events-none absolute inset-0 z-10" data-testid={`page-overlay-${pageNumber}`}>
              {renderPageOverlay({ pageNumber, width: entry.width, height: entry.height, scale })}
            </div>
          )}
        </>
      ) : (
        <div
          className="h-full w-full bg-muted/40"
          data-testid={`page-placeholder-${pageNumber}`}
          aria-hidden
        />
      )}
    </div>
  );
});
