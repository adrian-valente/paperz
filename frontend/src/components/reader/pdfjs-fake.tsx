/* eslint-disable react-refresh/only-export-components -- test double for `@/lib/pdfjs`: the
 * vi.mock factory must return the components (Document, Page) and the constants
 * (pdfDocumentOptions, pdfjs) from one module. */
/**
 * Fake `@/lib/pdfjs` for vitest — jsdom has no canvas, so component tests mock the module (the
 * AGENTS.md sprint-4 rule): each test file wires it in with
 *
 *   vi.mock("@/lib/pdfjs", async () => await import("@/components/reader/pdfjs-fake"));
 *
 * and configures the document through the exported `pdfjsFake` state (page count, per-page sizes
 * and text-layer spans, outline, load failure). The fake `Document` calls `onLoadSuccess` with a
 * fake document exposing `numPages`, `getPage().getViewport()` / `.getTextContent()` (the
 * spans), `getOutline()`, `getDestination()`/`getPageIndex()`; the fake `Page` renders a div with a canvas and a
 * controllable text layer and calls `onRenderSuccess`. Real rendering is covered by the
 * Playwright E2E suite.
 */

import { useEffect, type ReactNode } from "react";

import type { PdfDocumentLike, PdfOutlineItem } from "@/components/reader/reader-types";

/** One page of the fake document: size at scale 1 and the text-layer spans. */
export interface FakePageSpec {
  width: number;
  height: number;
  spans: string[];
}

/** Mutable state the fake reads at render time; `reset()` restores the defaults. */
export const pdfjsFake = {
  numPages: 3,
  /** `pages[n-1]` = page n; missing entries default to a 612x792 page with one span. */
  pages: [] as FakePageSpec[],
  outline: null as PdfOutlineItem[] | null,
  /** When true, `Document` renders its `error` node instead of loading. */
  failLoad: false,
  /** Container width reported by the ResizeObserver stub. */
  containerWidth: 800,
  /** Pages the IntersectionObserver stub reports as visible; `null` = all. */
  visiblePages: null as Set<number> | null,
  /** dest name → 1-based page, for outline navigation. */
  destinations: {} as Record<string, number>,
  reset() {
    this.numPages = 3;
    this.pages = [];
    this.outline = null;
    this.failLoad = false;
    this.containerWidth = 800;
    this.visiblePages = null;
    this.destinations = {};
  },
};

function pageSpec(pageNumber: number): FakePageSpec {
  return (
    pdfjsFake.pages[pageNumber - 1] ?? { width: 612, height: 792, spans: [`Text of page ${pageNumber}.`] }
  );
}

function makeDocument(): PdfDocumentLike {
  return {
    numPages: pdfjsFake.numPages,
    async getPage(pageNumber: number) {
      const spec = pageSpec(pageNumber);
      return {
        getViewport: ({ scale }: { scale: number }) => ({
          width: spec.width * scale,
          height: spec.height * scale,
        }),
        // One text item per span, top to bottom (14 pt apart from a 72 pt top margin).
        getTextContent: async () => ({
          items: spec.spans.map((str, index) => ({
            str,
            transform: [1, 0, 0, 1, 72, spec.height - 72 - 12 - index * 14],
            height: 12,
          })),
        }),
      };
    },
    async getOutline() {
      return pdfjsFake.outline;
    },
    async getDestination(dest: string) {
      return [{ dest }];
    },
    async getPageIndex(ref: unknown) {
      const dest = (ref as { dest: string }).dest;
      return (pdfjsFake.destinations[dest] ?? 1) - 1;
    },
  };
}

export const pdfDocumentOptions = Object.freeze({});
export const pdfjs = { GlobalWorkerOptions: { workerSrc: "" } };

interface DocumentProps {
  file?: string;
  options?: unknown;
  onLoadSuccess?: (doc: PdfDocumentLike) => void;
  loading?: ReactNode;
  error?: ReactNode;
  children?: ReactNode;
}

export function Document({ file, onLoadSuccess, loading, error, children }: DocumentProps) {
  useEffect(() => {
    if (pdfjsFake.failLoad) return;
    onLoadSuccess?.(makeDocument());
    // The fake document is rebuilt on every file change only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file]);
  if (pdfjsFake.failLoad) return <div data-testid="pdf-document-error">{error ?? loading}</div>;
  return (
    <div className="react-pdf__Document" data-file={typeof file === "string" ? file : undefined}>
      {children}
    </div>
  );
}

interface PageProps {
  pageNumber: number;
  scale?: number;
  width?: number;
  renderTextLayer?: boolean;
  renderAnnotationLayer?: boolean;
  onRenderSuccess?: (args: { pageNumber: number }) => void;
  className?: string;
  children?: ReactNode;
}

export function Page({
  pageNumber,
  scale = 1,
  renderTextLayer = true,
  renderAnnotationLayer = true,
  onRenderSuccess,
  children,
}: PageProps) {
  const spec = pageSpec(pageNumber);
  const width = spec.width * scale;
  const height = spec.height * scale;
  useEffect(() => {
    onRenderSuccess?.({ pageNumber });
  }, [pageNumber, scale, onRenderSuccess]);
  return (
    <div
      className="react-pdf__Page"
      data-page-number={pageNumber}
      style={{ position: "relative", width, height }}
    >
      <canvas width={width} height={height} data-testid={`page-canvas-${pageNumber}`} />
      {renderTextLayer && (
        <div className="textLayer" style={{ position: "absolute", inset: 0 }}>
          {spec.spans.map((text, index) => (
            <span key={index} style={{ position: "absolute" }}>
              {text}
            </span>
          ))}
        </div>
      )}
      {renderAnnotationLayer && <div className="annotationLayer" />}
      {children}
    </div>
  );
}

export function Outline() {
  return null;
}

export function Thumbnail() {
  return null;
}
