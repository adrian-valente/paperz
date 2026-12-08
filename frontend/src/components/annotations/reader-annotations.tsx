/**
 * The reader's annotation wiring (planning T47; sprint 5 U5, slide 08). `useReaderAnnotations`
 * produces what the viewer and the reader page need:
 *
 * - `renderPageOverlay`: the highlights on each page (and, in the narrow reader, the selected
 *   one's note under it);
 * - `renderPageMargin`: from 1100 px of viewer width, the A6 margin notes beside each page
 *   (`margin-notes.tsx`), unless they are switched off or the list is open (the list replaces
 *   the margin, never stacks on it);
 * - `onPagePointer`: hovering a highlight lights its note and the other way round
 *   (`hover-sync.ts`); clicking a highlight or its note selects both; a click elsewhere on the
 *   page or Esc clears the selection;
 * - `renderControls`: the toolbar's "Margin notes" switch and "All N" beside the margin, one
 *   "Annotations N" toggle below 1100 px;
 * - `sheet`: the per-page list (`annotation-list-sheet.tsx`); clicking an entry scrolls to it and
 *   flashes it;
 * - `onTextSelection` and `selection` for the creation popover, and the `?annotation=<id>` deep
 *   link.
 *
 * The deep link uses the viewer's imperative handle with its own one-shot logic: the viewer's
 * `?page=` scroll fires once per document, not when `initialPage` changes, so scrolling to an
 * annotation must not ride on that (the URL follows the scroll and would retrigger it).
 */

import { HighlighterIcon, ListIcon } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import { AnnotationCard } from "@/components/annotations/annotation-card";
import { AnnotationListSheet, LIST_TOGGLE_ATTRIBUTE } from "@/components/annotations/annotation-list-sheet";
import { AnnotationOverlay } from "@/components/annotations/annotation-overlay";
import type { SelectionState } from "@/components/annotations/annotation-popover";
import { AnnotationSidebar } from "@/components/annotations/annotation-sidebar";
import { COLOR_VAR } from "@/components/annotations/colors";
import { useHoverSync } from "@/components/annotations/hover-sync";
import { MarginNotes } from "@/components/annotations/margin-notes";
import { firstRectY0 } from "@/components/annotations/rects";
import { allAnnotations, NO_ANNOTATIONS, usePaperAnnotations, type AnnotationOut } from "@/components/annotations/use-annotations";
import { ToolButton } from "@/components/reader/reader-toolbar";
import type {
  OnPagePointer,
  OnTextSelection,
  PageMarginInfo,
  PageRenderInfo,
  PdfViewerHandle,
  ReaderLayout,
  RenderPageMargin,
  RenderPageOverlay,
} from "@/components/reader/reader-types";

/** How long a revealed (clicked / deep-linked) annotation pulses in the overlay. */
export const REVEAL_FLASH_MS = 2_000;

/** Whether the margin notes are shown (the toolbar switch), remembered per browser. */
export const MARGIN_NOTES_KEY = "paperz.reader.margin-notes";

/** Tolerance around a highlight's rects for the pointer, as a fraction of the page height. */
const HIT_SLOP_Y = 0.003;

function readMarginNotesPreference(): boolean {
  try {
    return window.localStorage.getItem(MARGIN_NOTES_KEY) !== "off";
  } catch {
    return true;
  }
}

/** Whether the current selection's range ends on a page other than its start page. */
function selectionSpansPages(pageNumber: number): boolean {
  const selection = window.getSelection();
  if (selection == null || selection.rangeCount === 0) return false;
  const end = selection.getRangeAt(0).endContainer;
  const element = end instanceof Element ? end : end.parentElement;
  const pageElement = element?.closest("[data-reader-page]");
  if (pageElement == null) return false;
  return Number(pageElement.getAttribute("data-reader-page")) !== pageNumber;
}

export interface ReaderAnnotationsState {
  renderPageOverlay: RenderPageOverlay;
  renderPageMargin: RenderPageMargin;
  onTextSelection: OnTextSelection;
  onPagePointer: OnPagePointer;
  onLayoutChange: (layout: ReaderLayout) => void;
  /** The toolbar's annotation controls for the current layout. */
  renderControls: (layout: ReaderLayout) => ReactNode;
  /** The per-page list, in its sheet. */
  sheet: ReactNode;
  /** Something of the annotations is open over the reader: the toolbar stays. */
  pinned: boolean;
  /** The active text selection (render as the popover), or `null`. */
  selection: SelectionState | null;
  closeSelection: () => void;
}

export function useReaderAnnotations({
  paperId,
  artifactId,
  viewerRef,
  annotationParam,
}: {
  paperId: string;
  /** The artifact of the PDF the reader shows (`null` when the paper has no PDF). */
  artifactId: string | null;
  viewerRef: RefObject<PdfViewerHandle | null>;
  /** The `?annotation=<id>` search param. */
  annotationParam?: string;
}): ReaderAnnotationsState {
  const query = usePaperAnnotations(paperId);
  const [selection, setSelection] = useState<SelectionState | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [flashId, setFlashId] = useState<string | null>(null);
  const [wide, setWide] = useState(false);
  const [marginNotesOn, setMarginNotesOn] = useState(readMarginNotesPreference);
  const [listOpen, setListOpen] = useState(false);
  const [listFocusPage, setListFocusPage] = useState<number | null>(null);
  const flashTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const setHovered = useHoverSync();

  const current = query.data?.current ?? NO_ANNOTATIONS;
  const currentArtifactId = query.data?.current_artifact_id ?? artifactId;
  const total = current.length + (query.data?.other_pdfs?.length ?? 0);

  // This PDF's annotations by page (the margin and the pointer's hit test).
  const byPage = useMemo(() => {
    const pages = new Map<number, AnnotationOut[]>();
    for (const annotation of current) {
      if (annotation.artifact_id !== currentArtifactId) continue;
      const list = pages.get(annotation.page) ?? [];
      list.push(annotation);
      pages.set(annotation.page, list);
    }
    return pages;
  }, [current, currentArtifactId]);

  const flash = useCallback((id: string) => {
    if (flashTimerRef.current != null) clearTimeout(flashTimerRef.current);
    setFlashId(id);
    flashTimerRef.current = setTimeout(() => setFlashId(null), REVEAL_FLASH_MS);
  }, []);
  useEffect(
    () => () => {
      if (flashTimerRef.current != null) clearTimeout(flashTimerRef.current);
    },
    [],
  );

  // Select + flash; scroll only when the annotation is on the current PDF (others are only
  // listed, there is nothing to scroll to).
  const reveal = useCallback(
    (annotation: AnnotationOut) => {
      setSelectedId(annotation.id);
      flash(annotation.id);
      if (annotation.artifact_id === currentArtifactId) {
        viewerRef.current?.scrollToPage(annotation.page, firstRectY0(annotation.rects));
      }
    },
    [currentArtifactId, viewerRef, flash],
  );

  // A list entry: reveal it; in the narrow reader the list then gets out of the way of the page.
  const revealFromList = useCallback(
    (annotation: AnnotationOut) => {
      reveal(annotation);
      if (!wide && annotation.artifact_id === currentArtifactId) setListOpen(false);
    },
    [reveal, wide, currentArtifactId],
  );

  // A note or its tick in the margin: select both and flash the passage beside it.
  const selectFromMargin = useCallback(
    (annotation: AnnotationOut) => {
      setSelectedId(annotation.id);
      flash(annotation.id);
    },
    [flash],
  );

  // The `?annotation=<id>` deep link: once per paper+annotation, when the annotations have
  // loaded AND the viewer has laid out its pages (a `[data-reader-page]` slot exists) — until
  // then `scrollToPage` is a no-op, so the scroll is retried briefly (like the passage flash in
  // `page-slot.tsx`). An annotation on another PDF has no place on these pages: the list opens
  // on it.
  const appliedDeepLinkRef = useRef<string | null>(null);
  useEffect(() => {
    if (annotationParam == null || query.data == null) return;
    const key = `${paperId}:${annotationParam}`;
    if (appliedDeepLinkRef.current === key) return;
    const found = allAnnotations(query.data).find((annotation) => annotation.id === annotationParam);
    if (found == null) {
      appliedDeepLinkRef.current = key;
      return;
    }
    let tries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = (): void => {
      if (appliedDeepLinkRef.current === key) return;
      const onCurrentPdf = found.artifact_id === currentArtifactId;
      const layoutReady = document.querySelector("[data-reader-page]") != null;
      if (!onCurrentPdf || layoutReady) {
        appliedDeepLinkRef.current = key;
        reveal(found);
        if (!onCurrentPdf) setListOpen(true);
        return;
      }
      tries += 1;
      if (tries < 100) timer = setTimeout(attempt, 50);
    };
    attempt();
    return () => {
      if (timer != null) clearTimeout(timer);
    };
  }, [annotationParam, query.data, paperId, currentArtifactId, reveal]);

  // Esc clears the selection (after any open popover or editor had its turn).
  useEffect(() => {
    if (selectedId == null) return;
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape" && !event.defaultPrevented) setSelectedId(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedId]);

  const handleTextSelection = useCallback<OnTextSelection>((info) => {
    if (info == null) {
      setSelection(null);
      return;
    }
    setSelection({ ...info, multiPage: selectionSpansPages(info.pageNumber) });
  }, []);

  // The pointer over a page: hover and select the highlight under it (the highlights never
  // capture the pointer, so the text under them stays selectable).
  const pageHoverRef = useRef<string | null>(null);
  const onPagePointer = useCallback<OnPagePointer>(
    (event) => {
      const items = event.type === "leave" ? undefined : byPage.get(event.pageNumber);
      let hit: AnnotationOut | null = null;
      for (let index = (items?.length ?? 0) - 1; index >= 0 && hit == null; index -= 1) {
        const annotation = items![index]!;
        const inside = annotation.rects.some(
          (rect) =>
            event.x >= rect.x0 && event.x <= rect.x1 && event.y >= rect.y0 - HIT_SLOP_Y && event.y <= rect.y1 + HIT_SLOP_Y,
        );
        if (inside) hit = annotation;
      }
      if (event.type === "click") {
        setSelectedId(hit?.id ?? null);
        return;
      }
      if (hit != null) {
        pageHoverRef.current = hit.id;
        setHovered(hit.id, event.pageNumber);
      } else if (pageHoverRef.current != null) {
        pageHoverRef.current = null;
        setHovered(null);
      }
    },
    [byPage, setHovered],
  );

  const hoverFromNote = useCallback((id: string | null) => setHovered(id), [setHovered]);

  const renderPeek = useCallback(
    (annotation: AnnotationOut) => (
      <div
        className="relative rounded-lg bg-popover py-2.5 pr-2.5 pl-3.5 shadow-lg"
        data-testid={`annotation-peek-${annotation.id}`}
      >
        <span
          aria-hidden
          className="absolute top-2.5 bottom-2.5 left-0 w-[3px] rounded-full"
          style={{ background: COLOR_VAR[annotation.color] }}
        />
        <AnnotationCard paperId={paperId} annotation={annotation} testIdPrefix="peek" expanded />
      </div>
    ),
    [paperId],
  );

  const renderPageOverlay = useCallback<RenderPageOverlay>(
    (page: PageRenderInfo) => (
      <AnnotationOverlay
        page={page}
        annotations={current}
        artifactId={currentArtifactId}
        selectedId={selectedId}
        flashId={flashId}
        onSelect={setSelectedId}
        renderPeek={!wide && !listOpen ? renderPeek : undefined}
      />
    ),
    [current, currentArtifactId, selectedId, flashId, wide, listOpen, renderPeek],
  );

  const openListAt = useCallback((page: number | null) => {
    setListFocusPage(page);
    setListOpen(true);
  }, []);

  const marginShown = marginNotesOn && !listOpen;
  const noAnnotations = query.isSuccess && current.length === 0;
  const renderPageMargin = useCallback<RenderPageMargin>(
    (page: PageMarginInfo) =>
      marginShown ? (
        <MarginNotes
          paperId={paperId}
          page={page}
          annotations={byPage.get(page.pageNumber) ?? NO_ANNOTATIONS}
          selectedId={selectedId}
          flashId={flashId}
          totalCount={total}
          showHint={noAnnotations && page.pageNumber === 1}
          onSelect={selectFromMargin}
          onHover={hoverFromNote}
          onOpenList={openListAt}
        />
      ) : null,
    [marginShown, paperId, byPage, selectedId, flashId, total, noAnnotations, selectFromMargin, hoverFromNote, openListAt],
  );

  const toggleMarginNotes = useCallback(() => {
    const next = !marginNotesOn || listOpen;
    setMarginNotesOn(next);
    setListOpen(false);
    try {
      window.localStorage.setItem(MARGIN_NOTES_KEY, next ? "on" : "off");
    } catch {
      // Storage unavailable (private mode): the switch still works for this visit.
    }
  }, [marginNotesOn, listOpen]);

  const toggleList = useCallback(() => {
    setListFocusPage(null);
    setListOpen((open) => !open);
  }, []);

  const renderControls = useCallback(
    (layout: ReaderLayout) => {
      const listToggle = {
        [LIST_TOGGLE_ATTRIBUTE]: "",
        "aria-expanded": listOpen,
        "aria-pressed": listOpen,
        onClick: toggleList,
        "data-testid": "annotations-toggle",
      };
      return layout.wide ? (
        <>
          <ToolButton
            aria-pressed={marginShown}
            onClick={toggleMarginNotes}
            title="Show or hide the notes in the margin"
            data-testid="margin-notes-toggle"
          >
            <HighlighterIcon aria-hidden />
            Margin notes
          </ToolButton>
          <ToolButton {...listToggle} aria-label={`All annotations, by page (${total})`} title="All annotations, by page">
            <ListIcon aria-hidden />
            All {total}
          </ToolButton>
        </>
      ) : (
        <ToolButton {...listToggle} aria-label={`Annotations (${total})`} title="Annotations, by page">
          <ListIcon aria-hidden />
          <span className="max-[520px]:sr-only">Annotations</span>
          <span className="tabular-nums">{total}</span>
        </ToolButton>
      );
    },
    [listOpen, toggleList, marginShown, toggleMarginNotes, total],
  );

  const onLayoutChange = useCallback((layout: ReaderLayout) => setWide(layout.wide), []);

  const sheet = (
    <AnnotationListSheet open={listOpen} onOpenChange={setListOpen} count={total}>
      <AnnotationSidebar
        paperId={paperId}
        data={query.data}
        isLoading={query.isPending}
        isError={query.isError}
        error={query.error}
        selectedId={selectedId}
        flashId={flashId}
        onReveal={revealFromList}
        onHover={hoverFromNote}
        focusPage={listFocusPage}
      />
    </AnnotationListSheet>
  );

  const closeSelection = useCallback(() => setSelection(null), []);

  return {
    renderPageOverlay,
    renderPageMargin,
    onTextSelection: handleTextSelection,
    onPagePointer,
    onLayoutChange,
    renderControls,
    sheet,
    pinned: listOpen || selection != null,
    selection,
    closeSelection,
  };
}
