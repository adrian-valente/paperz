/**
 * The PDF viewer of the reader (`/papers/$paperId/read`, design §9.3; planning T43, objective 1).
 * Lazily loaded by `ReaderPage` so pdf.js stays out of the main bundle. Features:
 *
 * - continuous vertical scroll; only pages within ±2 of the viewport are rendered (placeholders
 *   with the right size for the others, so the scrollbar is stable and far pages release their
 *   canvases), visibility tracked with an IntersectionObserver;
 * - zoom: fit width (default), in/out steps and keyboard `+`/`-`; zooming keeps the current page
 *   and the relative offset within it anchored (`zoomAnchoredScrollTop`);
 * - current page / page count with a jump input; the PDF outline in a collapsible side panel;
 * - text layer on (selection works) and annotation layer on (links in the PDF work);
 * - deep links: `initialPage` scrolls to the page once its size is known, `passageQuery` flashes
 *   the passage on that page (`?page=N&q=…`) — both applied once per document: when the `file`
 *   changes (reader→reader navigation keeps this component mounted) the one-shot state resets and
 *   the new document's deep link applies; later `initialPage` changes (URL sync) never re-scroll;
 * - the passage flash retries while the text layer is still filling (react-pdf fills it after the
 *   canvas render), so the passage is highlighted, not the page edge;
 * - extension points for T47 (annotations UI), see `reader-types.ts`: `renderPageOverlay` (per-page
 *   overlay slot above the text layer, in page coordinates), `onTextSelection` (selection within
 *   one page's text layer; multi-page selections report the page of the range's start), the
 *   imperative `scrollToPage` handle and the `sidebar` right-side panel slot.
 */

import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { Document, pdfDocumentOptions } from "@/lib/pdfjs";
import { OutlinePanel } from "@/components/reader/outline-panel";
import { PageSlot } from "@/components/reader/page-slot";
import {
  clampZoom,
  computePageLayout,
  fitScale,
  pageIndexAt,
  zoomAnchoredScrollTop,
  zoomIn,
  zoomOut,
  type PageSize,
} from "@/components/reader/zoom";
import type {
  OnTextSelection,
  PdfDocumentLike,
  PdfOutlineItem,
  PdfViewerHandle,
  RenderPageOverlay,
} from "@/components/reader/reader-types";
import { ViewerToolbar } from "@/components/reader/viewer-toolbar";

/** Pages rendered around each visible page (±). */
export const VISIBLE_MARGIN = 2;
/** Gap between pages at fit-width scale; it scales with the zoom like the pages. */
export const GAP_BASE = 16;

export interface PdfViewerProps {
  /** File URL of the PDF (`/api/v1/files/{artifact_id}`). */
  file: string;
  /** Deep link: scroll to this 1-based page once its size is known. */
  initialPage?: number;
  /** Deep link: flash this passage on `initialPage`. */
  passageQuery?: string;
  /** Called when the page at the top of the viewport changes (URL sync). */
  onPageChange?: (page: number) => void;
  /** Per-page overlay slot above the text layer (T47 annotations). */
  renderPageOverlay?: RenderPageOverlay;
  /** Selection callback (T47). */
  onTextSelection?: OnTextSelection;
  /** Right-side panel slot (T47 annotation sidebar). */
  sidebar?: ReactNode;
}

/** Shown when the PDF fails to load: the error plus a download link. */
function PdfLoadError({ file }: { file: string }) {
  return (
    <div className="flex flex-col items-start gap-2 rounded-md border border-destructive/40 p-4" role="alert">
      <p className="text-sm font-medium text-destructive">Could not load the PDF.</p>
      <a href={file} className="text-sm underline underline-offset-2" download>
        Download the PDF instead
      </a>
    </div>
  );
}

const PdfViewer = forwardRef<PdfViewerHandle, PdfViewerProps>(function PdfViewer(
  { file, initialPage, passageQuery, onPageChange, renderPageOverlay, onTextSelection, sidebar },
  ref,
) {
  const scrollRef = useRef<HTMLDivElement>(null);
  // State twin of scrollRef, so the observer effects re-run once the container mounts.
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const setScrollRef = useCallback((el: HTMLDivElement | null) => {
    scrollRef.current = el;
    setScrollEl(el);
  }, []);
  const [doc, setDoc] = useState<PdfDocumentLike | null>(null);
  const [sizes, setSizes] = useState<PageSize[] | null>(null);
  const [outline, setOutline] = useState<PdfOutlineItem[] | null>(null);
  const [outlineOpen, setOutlineOpen] = useState(false);
  const [containerWidth, setContainerWidth] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [visiblePages, setVisiblePages] = useState<Set<number>>(new Set());
  const [currentPage, setCurrentPage] = useState(1);
  // The deep-link passage flash target, captured once when a document loads (so later URL-sync
  // changes of `initialPage` cannot retarget it), and the file it was already shown for.
  const [flashTarget, setFlashTarget] = useState<{ file: string; page: number; q: string } | null>(null);
  const [flashConsumedFor, setFlashConsumedFor] = useState<string | null>(null);

  const currentPageRef = useRef(1);
  const zoomRef = useRef(1);
  const pendingScrollRef = useRef<number | null>(null);
  // The file the deep link was last applied for (`null` = not yet / new document loading): the
  // deep link applies once per document, so URL-sync changes of `initialPage` never re-scroll.
  const appliedFileRef = useRef<string | null>(null);
  const onPageChangeRef = useRef(onPageChange);
  useEffect(() => {
    onPageChangeRef.current = onPageChange;
  }, [onPageChange]);

  // Page sizes at scale 1, read lazily from the document (`getPage(n).getViewport({scale: 1})`).
  useEffect(() => {
    if (doc == null) return;
    let cancelled = false;
    void (async () => {
      const loaded: PageSize[] = [];
      for (let n = 1; n <= doc.numPages; n += 1) {
        const page = await doc.getPage(n);
        const viewport = page.getViewport({ scale: 1 });
        loaded.push({ width: viewport.width, height: viewport.height });
      }
      if (!cancelled) setSizes(loaded);
    })();
    return () => {
      cancelled = true;
    };
  }, [doc]);

  // The document's outline, when it has one.
  useEffect(() => {
    if (doc == null) return;
    let cancelled = false;
    void doc.getOutline().then((items) => {
      if (!cancelled) setOutline(items ?? []);
    });
    return () => {
      cancelled = true;
    };
  }, [doc]);

  // Track the width of the scroll container (fit-width zoom depends on it). The observer fires
  // once on observe, so the initial width arrives through the callback.
  useEffect(() => {
    const el = scrollEl;
    if (el == null || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect?.width ?? el.clientWidth;
      if (width > 0) setContainerWidth(width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [scrollEl]);

  // One IntersectionObserver for all page slots (root = the scroll container), recreated when the
  // container (re)mounts. Page slots observe their element; visibility updates come through the
  // callback.
  const observer = useMemo(() => {
    if (scrollEl == null || typeof IntersectionObserver === "undefined") return null;
    return new IntersectionObserver(
      (entries) => {
        setVisiblePages((previous) => {
          const next = new Set(previous);
          for (const entry of entries) {
            const page = Number((entry.target as HTMLElement).dataset.readerPage);
            if (Number.isInteger(page)) {
              if (entry.isIntersecting) next.add(page);
              else next.delete(page);
            }
          }
          return next;
        });
      },
      { root: scrollEl, rootMargin: "100% 0px" },
    );
  }, [scrollEl]);
  useEffect(() => () => observer?.disconnect(), [observer]);

  const handleLoadSuccess = useCallback(
    (loaded: unknown) => {
      const nextDoc = loaded as PdfDocumentLike;
      // A new document loaded (e.g. another paper's PDF while the viewer stays mounted): reset
      // the one-shot viewer state so the new document's deep link and flash apply.
      appliedFileRef.current = null;
      currentPageRef.current = 1;
      pendingScrollRef.current = null;
      setDoc(nextDoc);
      setSizes(null);
      setOutline(null);
      setCurrentPage(1);
      setVisiblePages(new Set());
      // Capture the deep-link flash target once per document (clamped when used, see below).
      setFlashTarget(
        initialPage != null && passageQuery != null ? { file, page: initialPage, q: passageQuery } : null,
      );
    },
    [file, initialPage, passageQuery],
  );

  const fit = useMemo(
    () => (sizes != null && containerWidth > 0 ? fitScale(containerWidth, sizes) : 1),
    [sizes, containerWidth],
  );
  const effectiveScale = fit * zoom;
  const gap = GAP_BASE * effectiveScale;
  // The layout needs the container width (fit width); until it is known there is nothing to lay
  // out yet.
  const layout = useMemo(
    () => (sizes != null && containerWidth > 0 ? computePageLayout(sizes, effectiveScale, gap) : null),
    [sizes, containerWidth, effectiveScale, gap],
  );

  const updateCurrentPage = useCallback(
    (page: number) => {
      if (page === currentPageRef.current) return;
      currentPageRef.current = page;
      setCurrentPage(page);
      onPageChangeRef.current?.(page);
    },
    [],
  );

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (el == null || layout == null) return;
    updateCurrentPage(pageIndexAt(el.scrollTop, layout.entries) + 1);
  }, [layout, updateCurrentPage]);

  const scrollToPage = useCallback(
    (page: number, offsetFraction = 0) => {
      const el = scrollRef.current;
      if (el == null || layout == null || layout.entries.length === 0) return;
      const index = Math.min(Math.max(page, 1), layout.entries.length) - 1;
      const entry = layout.entries.at(index);
      if (entry == null) return;
      el.scrollTop = entry.top + offsetFraction * entry.height;
      updateCurrentPage(index + 1);
    },
    [layout, updateCurrentPage],
  );

  useImperativeHandle(
    ref,
    () => ({
      scrollToPage,
      getCurrentPage: () => currentPageRef.current,
    }),
    [scrollToPage],
  );

  // Deep link: once every page size is known, scroll to `initialPage` — once per document. Later
  // `initialPage` changes (the ReaderPage URL sync writes the current page there) must not
  // re-scroll, or scrolling would loop.
  useEffect(() => {
    if (sizes == null || layout == null || appliedFileRef.current === file) return;
    appliedFileRef.current = file;
    if (initialPage != null) scrollToPage(initialPage);
  }, [sizes, layout, initialPage, scrollToPage, file]);

  const numPages = doc?.numPages ?? null;

  // The passage to flash on the deep-linked page (`?page=N&q=…`): the target captured when the
  // document loaded, withdrawn when it was shown once or when the deep link moved on (URL sync
  // changed `initialPage` while `q` is still present). The page is clamped to the document.
  const flash = useMemo(() => {
    if (flashTarget == null || flashConsumedFor === flashTarget.file) return null;
    if (initialPage !== flashTarget.page) return null;
    return flashTarget;
  }, [flashTarget, flashConsumedFor, initialPage]);
  const flashPage =
    flash != null && numPages != null ? Math.min(Math.max(Math.round(flash.page), 1), numPages) : null;

  // Zoom: anchor the page at the top of the viewport, then apply the anchored scroll position once
  // the new layout is in place.
  const applyZoom = useCallback(
    (nextZoom: number) => {
      const el = scrollRef.current;
      const clamped = clampZoom(nextZoom);
      if (el != null && layout != null && clamped !== zoomRef.current) {
        pendingScrollRef.current = zoomAnchoredScrollTop(
          el.scrollTop,
          layout.entries,
          layout.totalHeight,
          clamped / zoomRef.current,
          el.clientHeight,
        );
      }
      zoomRef.current = clamped;
      setZoom(clamped);
    },
    [layout],
  );

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (el != null && pendingScrollRef.current != null) {
      el.scrollTop = pendingScrollRef.current;
      pendingScrollRef.current = null;
      handleScroll();
    }
  }, [effectiveScale, handleScroll]);

  // Keyboard zoom: `+`/`=` in, `-`/`_` out, unless the event targets a text field.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      const target = event.target as HTMLElement | null;
      if (target != null && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) {
        return;
      }
      if (event.key === "+" || event.key === "=") {
        event.preventDefault();
        applyZoom(zoomIn(zoomRef.current));
      } else if (event.key === "-" || event.key === "_") {
        event.preventDefault();
        applyZoom(zoomOut(zoomRef.current));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [applyZoom]);

  // Outline navigation: resolve the destination to a page index and scroll there. pdf.js outline
  // nodes carry `dest: string | array | null` — named destinations go through `getDestination`,
  // explicit (array) destinations through `getPageIndex` (the array first, then its first
  // element, which is the page ref), and a bare numeric ref is a 0-based page index.
  const goToDestination = useCallback(
    (dest: string | unknown[] | null) => {
      if (doc == null || dest == null) return;
      if (typeof dest === "number") {
        scrollToPage(dest + 1);
        return;
      }
      if (Array.isArray(dest)) {
        if (typeof dest[0] === "number") {
          scrollToPage((dest[0] as number) + 1);
          return;
        }
        void Promise.resolve(doc.getPageIndex(dest as unknown))
          .catch(() => doc.getPageIndex(dest[0]))
          .then((index) => scrollToPage(index + 1))
          .catch(() => {
            // A malformed destination is ignored; the outline entry just does nothing.
          });
        return;
      }
      void doc
        .getDestination(dest)
        .then((resolved) => (resolved.length > 0 ? doc.getPageIndex(resolved[0]) : null))
        .then((index) => {
          if (index != null) scrollToPage(index + 1);
        })
        .catch(() => {
          // A malformed destination is ignored; the outline entry just does nothing.
        });
    },
    [doc, scrollToPage],
  );

  // Selection reporting for T47: on mouseup/keyup. The page is resolved from the range's start
  // container (fallback: the common ancestor); multi-page selections are reported for the page of
  // the range's start, with `clientRects` limited to the rects inside that page. A selection that
  // collapses or lies outside the pages reports `null`.
  const reportSelection = useCallback(() => {
    if (onTextSelection == null) return;
    const selection = window.getSelection();
    if (selection == null || selection.isCollapsed || selection.rangeCount === 0) {
      onTextSelection(null);
      return;
    }
    const range = selection.getRangeAt(0);
    const startContainer = range.startContainer;
    const startElement =
      startContainer instanceof Element ? startContainer : startContainer.parentElement;
    const ancestor = range.commonAncestorContainer;
    const ancestorElement = ancestor instanceof Element ? ancestor : ancestor.parentElement;
    const pageElement =
      startElement?.closest("[data-reader-page]") ?? ancestorElement?.closest("[data-reader-page]");
    if (pageElement == null || scrollRef.current == null || !scrollRef.current.contains(pageElement)) {
      onTextSelection(null);
      return;
    }
    const pageNumber = Number(pageElement.getAttribute("data-reader-page"));
    if (!Number.isInteger(pageNumber)) {
      onTextSelection(null);
      return;
    }
    const pageRect = pageElement.getBoundingClientRect();
    // For a multi-page selection, only the rects inside the start page are reported.
    const clientRects = Array.from(range.getClientRects()).filter(
      (rect) => rect.bottom >= pageRect.top && rect.top <= pageRect.bottom,
    );
    onTextSelection({
      pageNumber,
      text: selection.toString(),
      clientRects,
      pageRect,
    });
  }, [onTextSelection]);

  // Pages within ±2 of a visible page (or of the current page before the observer fires).
  const renderSet = useMemo(() => {
    const anchors = visiblePages.size > 0 ? visiblePages : new Set([currentPage]);
    const pages = new Set<number>();
    if (sizes == null) return pages;
    for (const anchor of anchors) {
      for (let n = anchor - VISIBLE_MARGIN; n <= anchor + VISIBLE_MARGIN; n += 1) {
        if (n >= 1 && n <= sizes.length) pages.add(n);
      }
    }
    return pages;
  }, [visiblePages, sizes, currentPage]);

  const consumeFlash = useCallback(
    () => setFlashConsumedFor(flashTarget?.file ?? null),
    [flashTarget],
  );

  return (
    <div
      className="flex min-h-0 flex-1 flex-col gap-2"
      data-testid="pdf-viewer"
      data-page-count={numPages ?? undefined}
    >
      <Document
        file={file}
        options={pdfDocumentOptions}
        onLoadSuccess={handleLoadSuccess}
        loading={<p className="text-sm text-muted-foreground">Loading PDF…</p>}
        error={<PdfLoadError file={file} />}
      >
        {numPages != null ? (
          <>
            <ViewerToolbar
              page={currentPage}
              numPages={numPages}
              zoom={zoom}
              onZoomIn={() => applyZoom(zoomIn(zoomRef.current))}
              onZoomOut={() => applyZoom(zoomOut(zoomRef.current))}
              onZoomFit={() => applyZoom(1)}
              onJump={scrollToPage}
              outlineAvailable={(outline ?? []).length > 0}
              outlineOpen={outlineOpen}
              onToggleOutline={() => setOutlineOpen((open) => !open)}
            />
            <div className="flex min-h-0 flex-1">
              {outlineOpen && outline != null && outline.length > 0 && (
                <OutlinePanel items={outline} onNavigate={goToDestination} onClose={() => setOutlineOpen(false)} />
              )}
              <div
                ref={setScrollRef}
                className="min-h-0 min-w-0 flex-1 overflow-y-auto rounded-md border bg-muted/20"
                onScroll={handleScroll}
                onMouseUp={reportSelection}
                onKeyUp={reportSelection}
                data-testid="reader-scroll"
              >
                {layout != null ? (
                  // No vertical padding: layout tops are scroll offsets exactly, so
                  // `scrollToPage(p, 0)` lands on the page top and the indicator switches at the
                  // page boundary (the gap between pages comes from the slots' margin-bottom).
                  <div style={{ width: "fit-content", margin: "0 auto" }}>
                    {layout.entries.map((entry, index) => {
                      const pageNumber = index + 1;
                      return (
                        <PageSlot
                          key={pageNumber}
                          pageNumber={pageNumber}
                          entry={entry}
                          scale={effectiveScale}
                          gap={gap}
                          render={renderSet.has(pageNumber)}
                          observer={observer}
                          renderPageOverlay={renderPageOverlay}
                          flashQuery={flashPage === pageNumber ? flash?.q ?? null : null}
                          onFlashConsumed={consumeFlash}
                        />
                      );
                    })}
                  </div>
                ) : (
                  <p className="p-4 text-sm text-muted-foreground">Loading PDF…</p>
                )}
              </div>
              {sidebar != null && (
                <aside className="w-80 shrink-0 overflow-y-auto border-l p-3" data-testid="reader-sidebar">
                  {sidebar}
                </aside>
              )}
            </div>
          </>
        ) : (
          <p className="text-sm text-muted-foreground">Loading PDF…</p>
        )}
      </Document>
    </div>
  );
});

export default PdfViewer;
