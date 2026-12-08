/**
 * The PDF viewer of the reader (`/papers/$paperId/read`, design §9.3; planning T43, sprint 5 U5,
 * slide 08). Lazily loaded by `ReaderPage` so pdf.js stays out of the main bundle. Features:
 *
 * - the thin toolbar (`reader-toolbar.tsx`) floating over the document: the way back, the
 *   outline (a popover), the page n / N with a jump input, the search in the PDF (a popover,
 *   `/` or ⌘F), zoom − / value / + / fit width, the annotation controls and More. It slides away
 *   while the user scrolls (`use-auto-hide.ts`) and stays while something it opened is showing;
 * - continuous vertical scroll on a sunk background; only pages within ±2 of the viewport are
 *   rendered (blank pages of the right size for the others, so the scrollbar is stable and far
 *   pages release their canvases), visibility tracked with one IntersectionObserver;
 * - the layout of `reader-geometry.ts`: from 1100 px of viewer width the page column shares the
 *   row with the margin (A6 margin notes, `renderPageMargin`), below it the page takes the full
 *   width;
 * - zoom: fit width (100 %), steps and keys `+`/`-` anchored on the centre of the view, ⌘/Ctrl +
 *   wheel (a trackpad pinch) anchored on the pointer, previewed with a transform and applied when
 *   the gesture rests; a change of the fit (window resize) keeps the place too;
 * - text layer on (selection works) and annotation layer on (links in the PDF work);
 * - deep links: `initialPage` scrolls to the page once its size is known, `passageQuery` flashes
 *   the passage on that page (`?page=N&q=…`) — both applied once per document: when the `file`
 *   changes (reader→reader navigation keeps this component mounted) the one-shot state resets and
 *   the new document's deep link applies; later `initialPage` changes (URL sync) never re-scroll;
 * - the flash retries while the text layer is still filling (react-pdf fills it after the canvas
 *   render), so the passage is highlighted, not the page edge;
 * - a PDF without a text layer (a scan) is said once, quietly;
 * - extension points (`reader-types.ts`): the per-page overlay and margin slots, the selection
 *   and page-pointer callbacks, the imperative `scrollToPage` handle.
 */

import "@/components/reader/reader.css";

import { DownloadIcon, FileX2Icon, XIcon } from "lucide-react";
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";

import { Document, pdfDocumentOptions } from "@/lib/pdfjs";
import { OutlinePopover } from "@/components/reader/outline-panel";
import { PageSlot } from "@/components/reader/page-slot";
import { usePdfTextIndex, type SearchHit } from "@/components/reader/pdf-search";
import { SearchPopover } from "@/components/reader/pdf-search-panel";
import {
  MARGIN_GAP,
  MARGIN_MIN_WIDTH,
  readerGeometry,
  STACK_BOTTOM,
  STACK_TOP,
} from "@/components/reader/reader-geometry";
import { ReaderPagesSkeleton, ToolbarSkeleton } from "@/components/reader/reader-skeleton";
import {
  PageIndicator,
  ReaderMoreMenu,
  ReaderToolbar,
  ToolSeparator,
  ZoomControls,
} from "@/components/reader/reader-toolbar";
import type {
  OnPagePointer,
  OnTextSelection,
  PdfDocumentLike,
  PdfOutlineItem,
  PdfViewerHandle,
  ReaderLayout,
  RenderPageMargin,
  RenderPageOverlay,
} from "@/components/reader/reader-types";
import { useToolbarAutoHide } from "@/components/reader/use-auto-hide";
import { EmptyState, SURFACE } from "@/routes/reader/reader-states";
import {
  clampZoom,
  computePageLayout,
  pageIndexAt,
  zoomAnchoredScrollTop,
  zoomIn,
  zoomOut,
  type PageSize,
} from "@/components/reader/zoom";

/** Pages rendered around each visible page (±). */
export const VISIBLE_MARGIN = 2;
/** Gap between pages at fit-width scale; it scales with the zoom like the pages. */
export const GAP_BASE = 16;
/** A pinch / ⌘-wheel gesture is applied once it rests this long. */
const PINCH_SETTLE_MS = 160;
/** How long the "no text layer" note stays. */
const NO_TEXT_NOTICE_MS = 10_000;
/** The browser snaps `scrollTop` to whole pixels (at 1x): a jump to a page's fractional top may
 * land just short of it, which must still read as that page. */
const PAGE_TOP_SLOP_PX = 0.99;
/** Where a search hit lands, as a fraction of the view's height (below the search popover). */
const HIT_VIEW_FRACTION = 0.6;

export interface PdfViewerProps {
  /** File URL of the PDF (`/api/v1/files/{artifact_id}`). */
  file: string;
  /** Deep link: scroll to this 1-based page once its size is known. */
  initialPage?: number;
  /** Deep link: flash this passage on `initialPage`. */
  passageQuery?: string;
  /** Called when the page at the top of the viewport changes (URL sync). */
  onPageChange?: (page: number) => void;
  /** Per-page overlay slot above the text layer (annotation highlights). */
  renderPageOverlay?: RenderPageOverlay;
  /** Per-page margin slot from 1100 px (A6 margin notes); without it there is no margin. */
  renderPageMargin?: RenderPageMargin;
  /** Selection callback (the annotation popover). */
  onTextSelection?: OnTextSelection;
  /** The pointer over the pages (hovering and clicking highlights). */
  onPagePointer?: OnPagePointer;
  /** Called when the layout switches between margin notes and the list. */
  onLayoutChange?: (layout: ReaderLayout) => void;
  /** Toolbar, left: the way back to the paper. */
  backLink?: ReactNode;
  /** Toolbar, right: the annotation controls for the current layout. */
  renderAnnotationControls?: (layout: ReaderLayout) => ReactNode;
  /** Extra items of the toolbar's More menu (the paper's external pages). */
  moreMenuItems?: ReactNode;
  /** Keep the toolbar shown (something it opened is showing elsewhere). */
  toolbarPinned?: boolean;
}

/** Shown when the PDF fails to load: the reader's empty-state frame (as for a paper without a
 * PDF) with a download of the file; the way back is the toolbar's. */
function PdfLoadError({ file }: { file: string }) {
  return (
    <div role="alert">
      <EmptyState
        icon={<FileX2Icon aria-hidden />}
        title="Could not load the PDF"
        actions={
          <a href={file} className={SURFACE} download>
            <DownloadIcon aria-hidden />
            Download the PDF instead
          </a>
        }
      >
        The file could not be opened here. It may be damaged or not a PDF; your browser may still open it.
      </EmptyState>
    </div>
  );
}

/** A quiet, one-time note that the PDF has no text layer (a scan). */
function NoTextNotice({ onDismiss }: { onDismiss: () => void }) {
  return (
    <div
      role="status"
      className="pointer-events-auto absolute bottom-4 left-1/2 z-20 flex max-w-[calc(100%-32px)] -translate-x-1/2 items-center gap-2 rounded-full bg-surface py-1.5 pr-1.5 pl-4 text-xs text-ink-2 shadow-md motion-safe:animate-in motion-safe:fade-in-0"
      data-testid="reader-no-text"
    >
      <span>This PDF has no text layer (a scan): highlighting and search are not available.</span>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="grid size-6 shrink-0 place-items-center rounded-full text-ink-2 outline-none hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        <XIcon aria-hidden className="size-3.5" />
      </button>
    </div>
  );
}

function isTypingTarget(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)
  );
}

interface PendingZoom {
  /** Scroll top to apply once the new layout is in place. */
  scrollTop: number;
  /** The horizontal anchor: a client x and its fraction of the page column's width. */
  clientX: number | null;
  fraction: number;
}

interface FlashRequest {
  page: number;
  q: string;
  occurrence: number;
  key: number;
}

const PdfViewer = forwardRef<PdfViewerHandle, PdfViewerProps>(function PdfViewer(
  {
    file,
    initialPage,
    passageQuery,
    onPageChange,
    renderPageOverlay,
    renderPageMargin,
    onTextSelection,
    onPagePointer,
    onLayoutChange,
    backLink,
    renderAnnotationControls,
    moreMenuItems,
    toolbarPinned = false,
  },
  ref,
) {
  const scrollRef = useRef<HTMLDivElement>(null);
  // State twin of scrollRef, so the observer effects re-run once the container mounts.
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const setScrollRef = useCallback((el: HTMLDivElement | null) => {
    scrollRef.current = el;
    setScrollEl(el);
  }, []);
  const [frameEl, setFrameEl] = useState<HTMLDivElement | null>(null);
  const stackRef = useRef<HTMLDivElement>(null);
  const [doc, setDoc] = useState<PdfDocumentLike | null>(null);
  const [sizes, setSizes] = useState<PageSize[] | null>(null);
  const [outline, setOutline] = useState<PdfOutlineItem[] | null>(null);
  const [outlineOpen, setOutlineOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchActive, setSearchActive] = useState(-1);
  const [searchFlash, setSearchFlash] = useState<FlashRequest | null>(null);
  const [noTextDismissed, setNoTextDismissed] = useState(false);
  // The file that failed to load (the toolbar then drops its loading blocks).
  const [failedFile, setFailedFile] = useState<string | null>(null);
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
  const pendingZoomRef = useRef<PendingZoom | null>(null);
  const lastScaleRef = useRef<number | null>(null);
  const flashKeyRef = useRef(0);
  const searchInputRef = useRef<HTMLInputElement>(null);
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

  const pageHeights = useMemo(() => sizes?.map((size) => size.height) ?? null, [sizes]);
  const textIndex = usePdfTextIndex(doc, pageHeights);

  // Track the width of the scroll container (fit width and the margin depend on it). The
  // observer fires once on observe, so the initial width arrives through the callback.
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
      pendingZoomRef.current = null;
      lastScaleRef.current = null;
      setDoc(nextDoc);
      setSizes(null);
      setOutline(null);
      setCurrentPage(1);
      setVisiblePages(new Set());
      setSearchFlash(null);
      setSearchActive(-1);
      setNoTextDismissed(false);
      // Capture the deep-link flash target once per document (clamped when used, see below).
      setFlashTarget(
        initialPage != null && passageQuery != null ? { file, page: initialPage, q: passageQuery } : null,
      );
    },
    [file, initialPage, passageQuery],
  );

  const withMargin = renderPageMargin != null;
  const wide = withMargin && containerWidth >= MARGIN_MIN_WIDTH;
  const layoutMode = useMemo<ReaderLayout>(() => ({ wide }), [wide]);
  useEffect(() => {
    onLayoutChange?.(layoutMode);
  }, [layoutMode, onLayoutChange]);

  const geometry = useMemo(
    () => (sizes != null && containerWidth > 0 ? readerGeometry(containerWidth, sizes, { withMargin }) : null),
    [sizes, containerWidth, withMargin],
  );
  const effectiveScale = (geometry?.fit ?? 1) * zoom;
  const gap = GAP_BASE * effectiveScale;
  // The layout needs the container width (fit width); until it is known there is nothing to lay
  // out yet.
  const layout = useMemo(
    () => (sizes != null && geometry != null ? computePageLayout(sizes, effectiveScale, gap) : null),
    [sizes, geometry, effectiveScale, gap],
  );
  const columnWidth = useMemo(
    () => (layout == null ? 0 : layout.entries.reduce((max, entry) => Math.max(max, entry.width), 0)),
    [layout],
  );
  const marginLeft = geometry?.wide === true ? columnWidth + MARGIN_GAP : null;

  const updateCurrentPage = useCallback((page: number) => {
    if (page === currentPageRef.current) return;
    currentPageRef.current = page;
    setCurrentPage(page);
    onPageChangeRef.current?.(page);
  }, []);

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (el == null || layout == null) return;
    updateCurrentPage(pageIndexAt(el.scrollTop + PAGE_TOP_SLOP_PX, layout.entries) + 1);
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
  const loadFailed = failedFile === file;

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

  // Zoom: remember which point of the document is under the anchor (the view's centre, or the
  // pointer for a pinch), then put it back there once the new layout is in place.
  const applyZoom = useCallback(
    (nextZoom: number, anchor?: { clientX: number; clientY: number }) => {
      const el = scrollRef.current;
      const clamped = clampZoom(nextZoom);
      if (el != null && layout != null && clamped !== zoomRef.current) {
        const rect = el.getBoundingClientRect();
        const anchorY = anchor != null ? anchor.clientY - rect.top : el.clientHeight / 2;
        const viewHeight = Math.max(0, el.clientHeight - STACK_TOP - STACK_BOTTOM);
        const scrollTop = zoomAnchoredScrollTop(
          el.scrollTop,
          layout.entries,
          layout.totalHeight,
          clamped / zoomRef.current,
          viewHeight,
          Math.max(0, anchorY - STACK_TOP),
        );
        const stack = stackRef.current;
        const clientX = anchor?.clientX ?? rect.left + el.clientWidth / 2;
        const fraction =
          stack != null && columnWidth > 0 ? (clientX - stack.getBoundingClientRect().left) / columnWidth : 0;
        pendingZoomRef.current = { scrollTop, clientX: stack != null ? clientX : null, fraction };
      }
      zoomRef.current = clamped;
      setZoom(clamped);
    },
    [layout, columnWidth],
  );

  useLayoutEffect(() => {
    const el = scrollRef.current;
    const previousScale = lastScaleRef.current;
    lastScaleRef.current = layout != null ? effectiveScale : null;
    if (el == null || layout == null) return;
    const pending = pendingZoomRef.current;
    if (pending != null) {
      pendingZoomRef.current = null;
      el.scrollTop = pending.scrollTop;
      const stack = stackRef.current;
      if (pending.clientX != null && stack != null) {
        const target = stack.getBoundingClientRect().left + pending.fraction * columnWidth;
        el.scrollLeft += target - pending.clientX;
      }
      handleScroll();
    } else if (previousScale != null && previousScale !== effectiveScale) {
      // The fit changed (the window or the margin): every offset scales linearly, so scaling the
      // scroll position keeps the same place of the same page at the top.
      el.scrollTop = el.scrollTop * (effectiveScale / previousScale);
      handleScroll();
    }
  }, [effectiveScale, layout, columnWidth, handleScroll]);

  // The toolbar slides away while the user scrolls; anything it opened keeps it there.
  const autoHide = useToolbarAutoHide({
    scrollEl,
    frameEl,
    pinned: outlineOpen || searchOpen || moreOpen || toolbarPinned,
  });
  const { reveal } = autoHide;

  const openSearch = useCallback(() => {
    reveal();
    setSearchOpen(true);
    // Already open: focus the field again.
    searchInputRef.current?.focus();
    searchInputRef.current?.select();
  }, [reveal]);

  // Reader keys: `+`/`=` and `-`/`_` zoom on the view's centre (not from a text field); `/`, ⌘F
  // and Ctrl+F open the search in the PDF (before the shell's `/`, which focuses the app's
  // search). Every reader key brings the toolbar back.
  const applyZoomRef = useRef(applyZoom);
  useEffect(() => {
    applyZoomRef.current = applyZoom;
  }, [applyZoom]);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.defaultPrevented || event.isComposing) return;
      const mod = event.metaKey || event.ctrlKey;
      if (mod && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "f") {
        event.preventDefault();
        openSearch();
        return;
      }
      if (mod || event.altKey || isTypingTarget(event.target)) return;
      if (event.key === "/") {
        event.preventDefault();
        openSearch();
      } else if (event.key === "+" || event.key === "=") {
        event.preventDefault();
        reveal();
        applyZoomRef.current(zoomIn(zoomRef.current));
      } else if (event.key === "-" || event.key === "_") {
        event.preventDefault();
        reveal();
        applyZoomRef.current(zoomOut(zoomRef.current));
      }
    };
    // Capture phase: the reader's `/` wins over the shell's (which yields to a prevented event).
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [openSearch, reveal]);

  // ⌘/Ctrl + wheel (a trackpad pinch): preview the zoom with a transform of the page stack around
  // the pointer, apply it when the gesture rests.
  useEffect(() => {
    const el = scrollEl;
    if (el == null) return;
    let factor = 1;
    let anchor: { clientX: number; clientY: number } | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const settle = (): void => {
      const stack = stackRef.current;
      if (stack != null) {
        stack.style.transform = "";
        stack.style.transformOrigin = "";
      }
      const next = zoomRef.current * factor;
      const at = anchor ?? undefined;
      factor = 1;
      anchor = null;
      applyZoomRef.current(next, at);
    };
    const onWheel = (event: WheelEvent): void => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      const stack = stackRef.current;
      if (anchor == null && stack != null) {
        const rect = stack.getBoundingClientRect();
        stack.style.transformOrigin = `${event.clientX - rect.left}px ${event.clientY - rect.top}px`;
      }
      anchor = { clientX: event.clientX, clientY: event.clientY };
      factor = clampZoom(zoomRef.current * factor * Math.exp(-event.deltaY * 0.01)) / zoomRef.current;
      if (stack != null) stack.style.transform = `scale(${factor})`;
      if (timer != null) clearTimeout(timer);
      timer = setTimeout(settle, PINCH_SETTLE_MS);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      el.removeEventListener("wheel", onWheel);
      if (timer != null) clearTimeout(timer);
    };
  }, [scrollEl]);

  // Outline destinations → 1-based pages. pdf.js outline nodes carry `dest: string | array |
  // null` — named destinations go through `getDestination`, explicit (array) destinations through
  // `getPageIndex` (the array first, then its first element, which is the page ref), and a bare
  // numeric ref is a 0-based page index.
  const resolveDestPage = useCallback(
    async (dest: string | unknown[] | null): Promise<number | null> => {
      if (doc == null || dest == null) return null;
      if (typeof dest === "number") return dest + 1;
      if (Array.isArray(dest)) {
        if (typeof dest[0] === "number") return (dest[0] as number) + 1;
        const index = await Promise.resolve(doc.getPageIndex(dest as unknown)).catch(() => doc.getPageIndex(dest[0]));
        return index + 1;
      }
      const resolved = await doc.getDestination(dest);
      return resolved.length > 0 ? (await doc.getPageIndex(resolved[0])) + 1 : null;
    },
    [doc],
  );
  const goToDestination = useCallback(
    (dest: string | unknown[] | null) => {
      void resolveDestPage(dest)
        .then((page) => {
          if (page != null) scrollToPage(page);
        })
        .catch(() => {
          // A malformed destination is ignored; the outline entry just does nothing.
        });
    },
    [resolveDestPage, scrollToPage],
  );

  // A search hit: scroll it into view below the search popover and flash that very match.
  const jumpToHit = useCallback(
    (hit: SearchHit) => {
      const el = scrollRef.current;
      const entry = layout?.entries.at(hit.page - 1);
      if (el == null || entry == null) return;
      const y = entry.top + (hit.top ?? 0) * entry.height;
      el.scrollTop = Math.max(0, y + STACK_TOP - el.clientHeight * HIT_VIEW_FRACTION);
      updateCurrentPage(pageIndexAt(el.scrollTop + PAGE_TOP_SLOP_PX, layout?.entries ?? []) + 1);
      flashKeyRef.current += 1;
      setSearchFlash({ page: hit.page, q: searchQuery, occurrence: hit.occurrence, key: flashKeyRef.current });
    },
    [layout, searchQuery, updateCurrentPage],
  );

  // Selection reporting: on mouseup/keyup. The page is resolved from the range's start container
  // (fallback: the common ancestor); multi-page selections are reported for the page of the
  // range's start, with `clientRects` limited to the rects inside that page. A selection that
  // collapses, lies outside the pages or outside their text (a note, the toolbar) reports `null`.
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
    const inText = startElement?.closest(".textLayer") != null || ancestorElement?.closest(".textLayer") != null;
    if (pageElement == null || !inText || scrollRef.current == null || !scrollRef.current.contains(pageElement)) {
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

  // The pointer over the pages, for the annotations' hover and click (their highlights never
  // capture the pointer, so the text under them stays selectable). Moves are coalesced to one
  // per frame; clicks on controls (handles, notes) and clicks that end a text selection are not
  // reported.
  const pointerRef = useRef<{ x: number; y: number; target: EventTarget | null } | null>(null);
  const pointerFrameRef = useRef<number | null>(null);
  const lastPointerPageRef = useRef<number | null>(null);
  const onPagePointerRef = useRef(onPagePointer);
  useEffect(() => {
    onPagePointerRef.current = onPagePointer;
  }, [onPagePointer]);
  useEffect(
    () => () => {
      if (pointerFrameRef.current != null) cancelAnimationFrame(pointerFrameRef.current);
    },
    [],
  );
  const emitPointer = useCallback((type: "move" | "click", clientX: number, clientY: number, target: EventTarget | null) => {
    const callback = onPagePointerRef.current;
    if (callback == null) return;
    const pageElement = target instanceof Element ? target.closest("[data-reader-page]") : null;
    const page = pageElement != null ? Number(pageElement.getAttribute("data-reader-page")) : null;
    const last = lastPointerPageRef.current;
    if (last != null && last !== page) callback({ type: "leave", pageNumber: last, x: 0, y: 0 });
    lastPointerPageRef.current = page;
    if (pageElement == null || page == null || !Number.isInteger(page)) return;
    const rect = pageElement.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    callback({ type, pageNumber: page, x: (clientX - rect.left) / rect.width, y: (clientY - rect.top) / rect.height });
  }, []);
  const handlePointerMove = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      if (onPagePointerRef.current == null || event.pointerType === "touch") return;
      pointerRef.current = { x: event.clientX, y: event.clientY, target: event.target };
      if (pointerFrameRef.current != null) return;
      pointerFrameRef.current = requestAnimationFrame(() => {
        pointerFrameRef.current = null;
        const pointer = pointerRef.current;
        if (pointer != null) emitPointer("move", pointer.x, pointer.y, pointer.target);
      });
    },
    [emitPointer],
  );
  const handlePointerLeave = useCallback(() => {
    const last = lastPointerPageRef.current;
    lastPointerPageRef.current = null;
    if (last != null) onPagePointerRef.current?.({ type: "leave", pageNumber: last, x: 0, y: 0 });
  }, []);
  const handleClick = useCallback(
    (event: ReactMouseEvent<HTMLDivElement>) => {
      const target = event.target as Element;
      if (target.closest("button, a, input, textarea, [data-annotation-ui]") != null) return;
      const selection = window.getSelection();
      if (selection != null && !selection.isCollapsed) return;
      emitPointer("click", event.clientX, event.clientY, event.target);
    },
    [emitPointer],
  );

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

  const consumeFlash = useCallback(() => setFlashConsumedFor(flashTarget?.file ?? null), [flashTarget]);
  const consumeSearchFlash = useCallback(() => setSearchFlash(null), []);

  const outlineItems = outline ?? [];
  const showNoText = textIndex.noText && !noTextDismissed;
  useEffect(() => {
    if (!showNoText) return;
    const timer = setTimeout(() => setNoTextDismissed(true), NO_TEXT_NOTICE_MS);
    return () => clearTimeout(timer);
  }, [showNoText]);

  return (
    <div
      ref={setFrameEl}
      className="@container/reader relative min-h-0 flex-1 overflow-hidden bg-surface-sunk"
      data-testid="pdf-viewer"
      data-page-count={numPages ?? undefined}
      data-layout={wide ? "margin" : "list"}
    >
      <ReaderToolbar
        hidden={autoHide.hidden}
        onReveal={reveal}
        start={backLink}
        center={
          numPages != null ? (
            <>
              {outlineItems.length > 0 && (
                <OutlinePopover
                  items={outlineItems}
                  open={outlineOpen}
                  onOpenChange={setOutlineOpen}
                  onNavigate={goToDestination}
                  resolvePage={resolveDestPage}
                  currentPage={currentPage}
                />
              )}
              <PageIndicator page={currentPage} numPages={numPages} onJump={scrollToPage} />
              <SearchPopover
                open={searchOpen}
                onOpenChange={setSearchOpen}
                query={searchQuery}
                onQueryChange={setSearchQuery}
                activeIndex={searchActive}
                onActiveIndexChange={setSearchActive}
                index={textIndex}
                onJump={jumpToHit}
                inputRef={searchInputRef}
              />
            </>
          ) : loadFailed ? null : (
            <ToolbarSkeleton part="center" />
          )
        }
        end={
          <>
            {numPages != null ? (
              <>
                <ZoomControls
                  zoom={zoom}
                  onZoomIn={() => applyZoom(zoomIn(zoomRef.current))}
                  onZoomOut={() => applyZoom(zoomOut(zoomRef.current))}
                  onFit={() => applyZoom(1)}
                />
                {renderAnnotationControls != null && (
                  <>
                    <ToolSeparator />
                    {renderAnnotationControls(layoutMode)}
                  </>
                )}
              </>
            ) : loadFailed ? null : (
              <ToolbarSkeleton part="end" />
            )}
            <ReaderMoreMenu file={file} items={moreMenuItems} open={moreOpen} onOpenChange={setMoreOpen} />
          </>
        }
      />
      <div
        ref={setScrollRef}
        className="reader-scroll absolute inset-0 overflow-auto outline-none"
        onScroll={handleScroll}
        onMouseUp={reportSelection}
        onKeyUp={reportSelection}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
        onClick={handleClick}
        tabIndex={0}
        aria-label="Document"
        data-testid="reader-scroll"
      >
        <Document
          file={file}
          options={pdfDocumentOptions}
          onLoadSuccess={handleLoadSuccess}
          onLoadError={() => setFailedFile(file)}
          // Not Suspense: a page still loading must not suspend the whole reader, and a file that
          // is not a PDF shows the error below instead of reaching the route's error boundary.
          suspense={false}
          loading={<ReaderPagesSkeleton />}
          error={<PdfLoadError file={file} />}
        >
          {layout != null && geometry != null ? (
            // Layout tops are scroll offsets exactly (the stack starts STACK_TOP below the top of
            // the content), so `scrollToPage(p, 0)` puts the page right under the toolbar and the
            // indicator switches at the page boundary.
            <div
              style={{
                paddingTop: STACK_TOP,
                paddingBottom: STACK_BOTTOM,
                paddingLeft: geometry.sidePadding,
                paddingRight: geometry.sidePadding,
                width: "max-content",
                minWidth: "100%",
              }}
            >
              <div
                ref={stackRef}
                className="relative"
                style={{ width: columnWidth + geometry.marginWidth, margin: "0 auto" }}
              >
                {layout.entries.map((entry, index) => {
                  const pageNumber = index + 1;
                  const fromSearch = searchFlash?.page === pageNumber ? searchFlash : null;
                  const fromLink = fromSearch == null && flashPage === pageNumber ? flash : null;
                  return (
                    <PageSlot
                      key={pageNumber}
                      pageNumber={pageNumber}
                      entry={entry}
                      offsetX={(columnWidth - entry.width) / 2}
                      scale={effectiveScale}
                      gap={gap}
                      render={renderSet.has(pageNumber)}
                      observer={observer}
                      renderPageOverlay={renderPageOverlay}
                      marginLeft={marginLeft}
                      renderPageMargin={renderPageMargin}
                      flashQuery={fromSearch?.q ?? fromLink?.q ?? null}
                      flashOccurrence={fromSearch?.occurrence ?? 0}
                      flashKey={fromSearch?.key ?? 0}
                      onFlashConsumed={fromSearch != null ? consumeSearchFlash : consumeFlash}
                    />
                  );
                })}
              </div>
            </div>
          ) : (
            <ReaderPagesSkeleton />
          )}
        </Document>
      </div>
      {showNoText && <NoTextNotice onDismiss={() => setNoTextDismissed(true)} />}
    </div>
  );
});

export default PdfViewer;
