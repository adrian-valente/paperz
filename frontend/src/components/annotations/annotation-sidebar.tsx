/**
 * The reader's per-page annotation list (planning T47, objective 2; sprint 5 U5, R9): the
 * paper's annotations on the current PDF, grouped by page, each with its colour, the passage
 * (serif, clamped), its note (Markdown, no raw HTML), author and relative time. Clicking one
 * scrolls to it (`scrollToPage(page, y0)`) and flashes it. The author can edit colour/note and
 * delete (with a confirm); other users read only. Annotations on a replaced PDF are listed in an
 * "On another PDF" group (passage + page, not scrollable). Shown in the list sheet
 * (`annotation-list-sheet.tsx`): one click away below 1100 px, "All N" beside the margin notes.
 */

import { useEffect, useMemo, useRef } from "react";

import { AnnotationCard } from "@/components/annotations/annotation-card";
import { COLOR_VAR } from "@/components/annotations/colors";
import {
  NO_ANNOTATIONS,
  groupByPage,
  type AnnotationOut,
  type PaperAnnotationsResponse,
} from "@/components/annotations/use-annotations";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { cn } from "@/lib/utils";

export interface AnnotationSidebarProps {
  paperId: string;
  data: PaperAnnotationsResponse | undefined;
  isLoading: boolean;
  isError: boolean;
  error?: unknown;
  selectedId: string | null;
  flashId: string | null;
  /**
   * Select + flash an annotation, scrolling to it when it is on the current PDF
   * (annotations on a replaced PDF are only selected).
   */
  onReveal: (annotation: AnnotationOut) => void;
  /** Hovering an entry lights its passage on the page. */
  onHover?: (id: string | null) => void;
  /** Scroll the list to this page's group when it opens ("N more on this page"). */
  focusPage?: number | null;
}

export function AnnotationSidebar({
  paperId,
  data,
  isLoading,
  isError,
  error,
  selectedId,
  flashId,
  onReveal,
  onHover,
  focusPage = null,
}: AnnotationSidebarProps) {
  const current = data?.current ?? NO_ANNOTATIONS;
  const otherPdfs = data?.other_pdfs ?? NO_ANNOTATIONS;
  const pageGroups = useMemo(() => groupByPage(current), [current]);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (focusPage == null) return;
    rootRef.current
      ?.querySelector(`[data-testid="sidebar-page-${focusPage}"]`)
      ?.scrollIntoView?.({ block: "start" });
  }, [focusPage]);

  return (
    <div ref={rootRef} className="flex flex-col gap-4" data-testid="annotation-sidebar">
      {isLoading && (
        <div role="status" aria-label="Loading annotations" className="flex flex-col gap-3 motion-safe:animate-pulse">
          <SkeletonBlock className="h-2.5 w-14" />
          <SkeletonBlock className="h-14 w-full rounded-md" />
          <SkeletonBlock className="h-14 w-full rounded-md" />
        </div>
      )}
      {isError && (
        <p role="alert" className="text-sm text-danger">
          Could not load annotations{error instanceof Error ? `: ${error.message}` : ""}.
        </p>
      )}
      {!isLoading && !isError && current.length === 0 && otherPdfs.length === 0 && (
        <p className="py-2 text-sm text-ink-2">No annotations yet — select text in the PDF to highlight it.</p>
      )}
      {pageGroups.map(([page, items]) => (
        <section key={page} data-testid={`sidebar-page-${page}`} className="flex scroll-mt-2 flex-col gap-1">
          <h3 className="caps px-2">Page {page}</h3>
          <ul className="flex flex-col gap-0.5">
            {items.map((annotation) => (
              <SidebarItem
                key={annotation.id}
                paperId={paperId}
                annotation={annotation}
                selectedId={selectedId}
                flashId={flashId}
                onReveal={onReveal}
                onHover={onHover}
              />
            ))}
          </ul>
        </section>
      ))}
      {otherPdfs.length > 0 && (
        <section data-testid="sidebar-other-pdfs" className="flex flex-col gap-1">
          <h3 className="caps px-2">On another PDF</h3>
          <p className="px-2 text-xs text-ink-2">Made on an earlier PDF of this paper; not shown on these pages.</p>
          <ul className="flex flex-col gap-0.5">
            {otherPdfs.map((annotation) => (
              <SidebarItem
                key={annotation.id}
                paperId={paperId}
                annotation={annotation}
                selectedId={selectedId}
                flashId={flashId}
                onReveal={onReveal}
                otherPdf
              />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

interface SidebarItemProps {
  paperId: string;
  annotation: AnnotationOut;
  selectedId: string | null;
  flashId: string | null;
  onReveal: (annotation: AnnotationOut) => void;
  onHover?: (id: string | null) => void;
  otherPdf?: boolean;
}

function SidebarItem({ paperId, annotation, selectedId, flashId, onReveal, onHover, otherPdf = false }: SidebarItemProps) {
  const selected = annotation.id === selectedId;
  return (
    <li
      data-testid={`sidebar-annotation-${annotation.id}`}
      data-annotation-id={otherPdf ? undefined : annotation.id}
      data-selected={selected ? "true" : undefined}
      onMouseEnter={onHover != null ? () => onHover(annotation.id) : undefined}
      onMouseLeave={onHover != null ? () => onHover(null) : undefined}
      className={cn(
        "rounded-md px-2 py-2 transition-colors duration-(--duration-fast) data-hovered:bg-surface-2",
        selected && "bg-surface-2",
        annotation.id === flashId && "reader-flash",
      )}
    >
      <button
        type="button"
        className="flex w-full items-stretch gap-2.5 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        data-testid={`sidebar-annotation-button-${annotation.id}`}
        onClick={() => onReveal(annotation)}
        title={otherPdf ? "On an earlier PDF of this paper" : `Go to page ${annotation.page}`}
      >
        <span aria-hidden className="w-[3px] shrink-0 rounded-full" style={{ background: COLOR_VAR[annotation.color] }} />
        <span className="flex min-w-0 flex-col gap-0.5">
          {otherPdf && <span className="text-xs text-ink-2">p. {annotation.page}</span>}
          <span className="line-clamp-3 font-serif text-[0.9375rem] leading-[21px] text-ink">{annotation.quote}</span>
        </span>
      </button>
      <AnnotationCard
        paperId={paperId}
        annotation={annotation}
        testIdPrefix="sidebar"
        expanded
        className="mt-1.5 pl-[13px]"
      />
    </li>
  );
}
