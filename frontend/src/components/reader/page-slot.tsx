/**
 * One page of the reader's scroll stack (planning T43; sprint 5 U5). Memoized so scrolling does
 * not re-render every page: only pages within ±2 of the viewport are rendered at all (`render`),
 * the others are blank pages of the right size so the scrollbar is stable. A rendered page
 * carries pdf.js's text and annotation layers (selectable text, working links), the per-page
 * overlay slot, the flash (a deep-linked passage or a search hit, `flash.ts`) and, from 1100 px,
 * its margin slot beside it (A6 margin notes), rendered only while the page is.
 *
 * Stacking: the overlay slot has no z-index of its own, so the highlights drawn in it can blend
 * (multiply) with the page under them; its interactive children (handles, the selected note)
 * lift themselves above pdf.js's link layer with their own z-index.
 */

import { memo, useEffect, useRef, useState } from "react";

import { Page } from "@/lib/pdfjs";
import {
  clearPassageFlash,
  fadeFlash,
  FLASH_FADE_MS,
  FLASH_MS,
  flashClass,
  highlightPassage,
  PAGE_FLASH_CLASS,
} from "@/components/reader/flash";
import { NOTE_CARD_WIDTH } from "@/components/reader/reader-geometry";
import type { RenderPageMargin, RenderPageOverlay } from "@/components/reader/reader-types";
import type { PageLayoutEntry } from "@/components/reader/zoom";

/** How often the passage flash retries while the text layer is still empty, and the delay. */
export const FLASH_RETRY_MS = 50;
export const FLASH_MAX_RETRIES = 40;

export interface PageSlotProps {
  /** 1-based page number. */
  pageNumber: number;
  entry: PageLayoutEntry;
  /** Left offset of the page in the stack (a narrower page is centred in the page column). */
  offsetX: number;
  /** The scale the page is rendered at. */
  scale: number;
  /** Gap below the page, in px at the current scale. */
  gap: number;
  /** Whether the pdf.js `Page` is rendered (within ±2 of the viewport) or a placeholder. */
  render: boolean;
  observer: IntersectionObserver | null;
  renderPageOverlay?: RenderPageOverlay;
  /** Left edge of the margin column in the stack; `null` without a margin (narrow reader). */
  marginLeft: number | null;
  renderPageMargin?: RenderPageMargin;
  /** Text to flash on this page once it is rendered (deep link or search hit). */
  flashQuery?: string | null;
  /** Which match of `flashQuery` on the page (0-based). */
  flashOccurrence?: number;
  /** Changes for every new flash request, so the same hit can flash again. */
  flashKey?: number;
  onFlashConsumed?: () => void;
}

export const PageSlot = memo(function PageSlot({
  pageNumber,
  entry,
  offsetX,
  scale,
  gap,
  render,
  observer,
  renderPageOverlay,
  marginLeft,
  renderPageMargin,
  flashQuery,
  flashOccurrence = 0,
  flashKey = 0,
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

  // Flash the requested passage once this page is rendered. react-pdf's `onRenderSuccess` fires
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
    let fadeTimer: ReturnType<typeof setTimeout> | undefined;
    const schedule = (): void => {
      fadeTimer = setTimeout(() => fadeFlash(el), FLASH_MS - FLASH_FADE_MS);
      clearTimer = setTimeout(finish, FLASH_MS);
    };
    const finish = (): void => {
      clearPassageFlash(el);
      cancelEdge();
      onFlashConsumed?.();
    };
    const attempt = (tries: number): void => {
      if (cancelled) return;
      const layer = el.querySelector(".textLayer");
      const layerHasText = layer != null && (layer.textContent ?? "").trim() !== "";
      if (highlightPassage(el, flashQuery, flashOccurrence)) {
        schedule();
        return;
      }
      if (!layerHasText && tries < FLASH_MAX_RETRIES) {
        retryTimer = setTimeout(() => attempt(tries + 1), FLASH_RETRY_MS);
        return;
      }
      // The text layer is populated but the passage is not on this page: flash the page edge.
      cancelEdge = flashClass(el, PAGE_FLASH_CLASS, FLASH_MS);
      schedule();
    };
    attempt(0);
    return () => {
      cancelled = true;
      if (retryTimer != null) clearTimeout(retryTimer);
      if (clearTimer != null) clearTimeout(clearTimer);
      if (fadeTimer != null) clearTimeout(fadeTimer);
      clearPassageFlash(el);
      cancelEdge();
    };
  }, [flashQuery, flashOccurrence, flashKey, render, rendered, onFlashConsumed]);

  const info = { pageNumber, width: entry.width, height: entry.height, scale };

  return (
    <>
      <div
        ref={ref}
        data-reader-page={pageNumber}
        data-page-number={pageNumber}
        className="reader-page relative"
        style={{ width: entry.width, height: entry.height, marginBottom: gap, marginLeft: offsetX }}
      >
        {render ? (
          <>
            <Page
              pageNumber={pageNumber}
              scale={scale}
              renderTextLayer
              renderAnnotationLayer
              loading={null}
              error={<p className="p-6 text-center text-xs text-[#625b51]">This page could not be rendered.</p>}
              onRenderSuccess={() => setRendered(true)}
            />
            {renderPageOverlay != null && (
              // Above the text layer, in page coordinates. pointer-events-none keeps text
              // selection working; interactive children opt back in.
              <div className="pointer-events-none absolute inset-0" data-testid={`page-overlay-${pageNumber}`}>
                {renderPageOverlay(info)}
              </div>
            )}
          </>
        ) : (
          <div className="h-full w-full" data-testid={`page-placeholder-${pageNumber}`} aria-hidden />
        )}
      </div>
      {render && marginLeft != null && renderPageMargin != null && (
        <div
          className="absolute"
          style={{ top: entry.top, left: marginLeft, width: NOTE_CARD_WIDTH, height: entry.height }}
          data-testid={`page-margin-${pageNumber}`}
        >
          {renderPageMargin({ ...info, pageGap: marginLeft - offsetX - entry.width, gapBelow: gap })}
        </div>
      )}
    </>
  );
});
