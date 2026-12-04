/**
 * The reader's annotation wiring (planning T47): `useReaderAnnotations` produces the three
 * viewer extension points — `renderPageOverlay` (the highlight boxes), `onTextSelection` (the
 * popover source) and `sidebar` (the annotation list) — plus the current selection (rendered as
 * an `AnnotationPopover` by the reader page) and the `?annotation=<id>` deep link.
 *
 * The deep link uses the viewer's imperative handle with its own one-shot logic: the viewer's
 * `?page=` scroll fires once per document, not when `initialPage` changes, so scrolling to an
 * annotation must not ride on that (the URL follows the scroll and would retrigger it).
 */

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import { AnnotationOverlay } from "@/components/annotations/annotation-overlay";
import type { SelectionState } from "@/components/annotations/annotation-popover";
import { AnnotationSidebar } from "@/components/annotations/annotation-sidebar";
import { firstRectY0 } from "@/components/annotations/rects";
import { allAnnotations, NO_ANNOTATIONS, usePaperAnnotations, type AnnotationOut } from "@/components/annotations/use-annotations";
import type {
  OnTextSelection,
  PageRenderInfo,
  PdfViewerHandle,
  RenderPageOverlay,
} from "@/components/reader/reader-types";

/** How long a revealed (clicked / deep-linked) annotation pulses in the overlay. */
export const REVEAL_FLASH_MS = 2_000;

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
  onTextSelection: OnTextSelection;
  sidebar: ReactNode;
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
  const flashTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const current = query.data?.current ?? NO_ANNOTATIONS;
  const currentArtifactId = query.data?.current_artifact_id ?? artifactId;

  // Select + flash; scroll only when the annotation is on the current PDF (others are only
  // listed, there is nothing to scroll to).
  const reveal = useCallback(
    (annotation: AnnotationOut) => {
      setSelectedId(annotation.id);
      if (flashTimerRef.current != null) clearTimeout(flashTimerRef.current);
      setFlashId(annotation.id);
      flashTimerRef.current = setTimeout(() => setFlashId(null), REVEAL_FLASH_MS);
      if (annotation.artifact_id === currentArtifactId) {
        viewerRef.current?.scrollToPage(annotation.page, firstRectY0(annotation.rects));
      }
    },
    [currentArtifactId, viewerRef],
  );
  useEffect(() => () => {
    if (flashTimerRef.current != null) clearTimeout(flashTimerRef.current);
  }, []);

  // The `?annotation=<id>` deep link: once per paper+annotation, when the annotations have
  // loaded AND the viewer has laid out its pages (a `[data-reader-page]` slot exists) — until
  // then `scrollToPage` is a no-op, so the scroll is retried briefly (like the passage flash in
  // `page-slot.tsx`).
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

  const handleTextSelection = useCallback<OnTextSelection>((info) => {
    if (info == null) {
      setSelection(null);
      return;
    }
    setSelection({ ...info, multiPage: selectionSpansPages(info.pageNumber) });
  }, []);

  const renderPageOverlay = useCallback<RenderPageOverlay>(
    (page: PageRenderInfo) => (
      <AnnotationOverlay
        page={page}
        annotations={current}
        artifactId={currentArtifactId}
        selectedId={selectedId}
        flashId={flashId}
        onSelect={setSelectedId}
      />
    ),
    [current, currentArtifactId, selectedId, flashId],
  );

  const sidebar = useMemo(
    () => (
      <AnnotationSidebar
        paperId={paperId}
        data={query.data}
        isLoading={query.isPending}
        isError={query.isError}
        error={query.error}
        selectedId={selectedId}
        flashId={flashId}
        onReveal={reveal}
      />
    ),
    [paperId, query.data, query.isPending, query.isError, query.error, selectedId, flashId, reveal],
  );

  const closeSelection = useCallback(() => setSelection(null), []);

  return { renderPageOverlay, onTextSelection: handleTextSelection, sidebar, selection, closeSelection };
}
