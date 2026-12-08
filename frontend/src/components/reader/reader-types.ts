/**
 * Extension points of the reader viewer (sprint 4 T43/T47; sprint 5 U5 adds the margin and the
 * page pointer). The viewer (`PdfViewer.tsx`) exposes:
 *
 * - `renderPageOverlay`: a per-page overlay slot drawn above the text layer, in page
 *   coordinates (absolute positioning inside the page box). The annotations draw normalized
 *   rects there as `x * width`, `y * height`, …; the slot container is `pointer-events-none`,
 *   interactive children re-enable with `pointer-events-auto`.
 * - `renderPageMargin`: from 1100 px of viewer width, a per-page slot in the margin right of the
 *   page column, level with the page (its top is the page's top), as wide as a note card; it is
 *   rendered only for the rendered pages (±2 around the view), like the pages.
 * - `onTextSelection`: fired on mouseup/keyup when the selection lies within one page's text
 *   layer. Multi-page selections are reported for the page of the range's start (anchor).
 * - `onPagePointer`: the pointer over a page (moves, at most once per frame; leaving; a plain
 *   click without a text selection), in normalized page coordinates, so the annotations can
 *   hover and select highlights that never capture the pointer themselves.
 * - an imperative handle (`PdfViewerHandle.scrollToPage`) for the annotation list.
 */

import type { ReactNode } from "react";

/** Geometry of one rendered page, passed to {@link RenderPageOverlay}. */
export interface PageRenderInfo {
  /** 1-based page number. */
  pageNumber: number;
  /** Rendered width in px at the current scale. */
  width: number;
  /** Rendered height in px at the current scale. */
  height: number;
  /** The scale the page is rendered at (`viewport(scale)` of pdf.js). */
  scale: number;
}

/** Per-page overlay slot: return the nodes to draw above the page's text layer. */
export type RenderPageOverlay = (page: PageRenderInfo) => ReactNode;

/** Geometry of a page's margin slot ({@link RenderPageMargin}). */
export interface PageMarginInfo extends PageRenderInfo {
  /** Distance from the margin slot's left edge back to the page's right edge, in px (the gap
   * where the colour ticks and leaders go). */
  pageGap: number;
  /** Space below the page before the next one, in px (a card may run into it, never further). */
  gapBelow: number;
}

/** Per-page margin slot (A6 margin notes): the nodes to place in the margin beside the page. */
export type RenderPageMargin = (page: PageMarginInfo) => ReactNode;

/** A text selection inside one page's text layer. */
export interface TextSelectionInfo {
  /** 1-based page number of the page the selection starts in (the range's start container). */
  pageNumber: number;
  /** The selected text. */
  text: string;
  /**
   * Client rects of the selection, limited to the rects inside the start page (a multi-page
   * selection is reported for its start page only, so its rects are too).
   */
  clientRects: DOMRect[];
  /** Bounding rect of the whole page element. */
  pageRect: DOMRect;
}

/**
 * Selection callback: `null` when the selection collapses or lies outside the pages' text (e.g.
 * in the toolbar or a note). A multi-page selection is reported for the page of the range's start.
 */
export type OnTextSelection = (selection: TextSelectionInfo | null) => void;

/** The pointer over a page, in normalized page coordinates (`[0, 1]`, origin top-left). */
export interface PagePointerEvent {
  type: "move" | "leave" | "click";
  pageNumber: number;
  x: number;
  y: number;
}

export type OnPagePointer = (event: PagePointerEvent) => void;

/** Imperative handle of the viewer, for the annotation list and the search. */
export interface PdfViewerHandle {
  /** Scroll so that `page` (1-based) is at the top, or at `offsetFraction` within it. */
  scrollToPage: (page: number, offsetFraction?: number) => void;
  /** The page currently at the top of the viewport (1-based). */
  getCurrentPage: () => number;
}

/** The reader's layout, reported by the viewer as its width changes. */
export interface ReaderLayout {
  /** Notes in the margin (viewer at least 1100 px wide); otherwise the list one click away. */
  wide: boolean;
}

/** One item of `getTextContent().items` (text items carry `str`; marked content does not). */
export type PdfTextContentItem = { str: string; transform?: number[]; height?: number } | { type: string };

/**
 * The slice of the pdf.js document API the viewer uses. The `Document` component's
 * `onLoadSuccess` hands over a `PDFDocumentProxy`; it is narrowed to this structural type so the
 * viewer (and its tests, with a fake document) does not depend on pdf.js types directly — pdf.js
 * is imported only through `@/lib/pdfjs`.
 */
export interface PdfDocumentLike {
  numPages: number;
  getPage(pageNumber: number): Promise<PdfPageLike>;
  getOutline(): Promise<PdfOutlineItem[] | null>;
  getDestination(dest: string): Promise<unknown[]>;
  getPageIndex(ref: unknown): Promise<number>;
}

export interface PdfPageLike {
  getViewport(options: { scale: number }): { width: number; height: number };
  /** The page's text (search in the PDF, text-layer detection). */
  getTextContent(): Promise<{ items: PdfTextContentItem[] }>;
}

/** One item of `pdf.getOutline()`: `dest` is a named destination, an explicit destination array
 * (`[{ num, gen }, …]`, page ref first) or `null`; `url` items are external links. */
export interface PdfOutlineItem {
  title: string;
  dest: string | unknown[] | null;
  url?: string | null;
  items?: PdfOutlineItem[];
}
