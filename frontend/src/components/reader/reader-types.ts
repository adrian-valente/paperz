/**
 * Extension points of the reader viewer for T47 (annotations UI, sprint-4 wave 2;
 * planning/2026-12-04-sprint-4.md, task T43). The viewer (`PdfViewer.tsx`) exposes:
 *
 * - `renderPageOverlay`: a per-page overlay slot drawn above the text layer, in page
 *   coordinates (absolute positioning inside the page box). T47 draws normalized annotation
 *   rects there as `x * width`, `y * height`, …; the slot container is `pointer-events-none`,
 *   interactive children re-enable with `pointer-events-auto`.
 * - `onTextSelection`: fired on mouseup/keyup when the selection lies within one page's text
 *   layer. Multi-page selections are reported for the page of the range's start (anchor).
 * - an imperative handle (`PdfViewerHandle.scrollToPage`) for the annotation sidebar.
 * - `sidebar`: a right-side panel slot in the reader layout.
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
 * Selection callback: `null` when the selection collapses or lies outside the pages (e.g. in the
 * toolbar). A multi-page selection is reported for the page of the range's start.
 */
export type OnTextSelection = (selection: TextSelectionInfo | null) => void;

/** Imperative handle of the viewer, for the annotation sidebar (T47). */
export interface PdfViewerHandle {
  /** Scroll so that `page` (1-based) is at the top, or at `offsetFraction` within it. */
  scrollToPage: (page: number, offsetFraction?: number) => void;
  /** The page currently at the top of the viewport (1-based). */
  getCurrentPage: () => number;
}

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
}

/** One item of `pdf.getOutline()`: `dest` is a named destination, an explicit destination array
 * (`[{ num, gen }, …]`, page ref first) or `null`; `url` items are external links. */
export interface PdfOutlineItem {
  title: string;
  dest: string | unknown[] | null;
  url?: string | null;
  items?: PdfOutlineItem[];
}
