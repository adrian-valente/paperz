/**
 * A6 margin notes (slide 08): beside each rendered page, from 1100 px of viewer width, every
 * highlight has a colour tick level with its first line, and every note a card in the margin with
 * its first line level with the highlight's (in page coordinates, so it follows zoom and scroll
 * with the page). Cards never overlap: they stack downward with an 8 px gap
 * (`margin-layout.ts`) and a card pushed away from its highlight is tied to its tick by a thin
 * leader; a highlight without a note shows its tick only, unless it is selected. Hovering a card
 * lights its passage and the other way round (`hover-sync.ts`); clicking either selects both,
 * and the selected card shows its actions (edit colour and note, delete). Cards that do not fit
 * beside the page are summed up in one line that opens the list.
 *
 * Cards are positioned with `transform` from their measured heights; this layer exists only
 * while its page is rendered (±2 pages around the view), like the page.
 */

import { HighlighterIcon } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { AnnotationCard } from "@/components/annotations/annotation-card";
import { COLOR_VAR } from "@/components/annotations/colors";
import { layoutMarginNotes } from "@/components/annotations/margin-layout";
import type { AnnotationOut } from "@/components/annotations/use-annotations";
import type { PageMarginInfo } from "@/components/reader/reader-types";
import { cn } from "@/lib/utils";

/** The card's padding top plus half its 19 px line: where its first line's centre is. */
const FIRST_LINE_CENTER = 10 + 19 / 2;
const CARD_GAP = 8;
const SUMMARY_HEIGHT = 20;
const TICK_HEIGHT = 14;
const TICK_WIDTH = 3;
/** The tick's distance from the page's right edge. */
const TICK_INSET = 6;
/** Height assumed for a card until it is measured (the layout effect measures before paint). */
const ESTIMATED_CARD_HEIGHT = 64;

export interface MarginNotesProps {
  paperId: string;
  page: PageMarginInfo;
  /** The annotations of this page on the current PDF. */
  annotations: readonly AnnotationOut[];
  selectedId: string | null;
  flashId: string | null;
  /** Every annotation of the paper, for "All N". */
  totalCount: number;
  /** No annotation on this PDF yet: say how to make one (first page only). */
  showHint: boolean;
  onSelect: (annotation: AnnotationOut) => void;
  onHover: (id: string | null) => void;
  onOpenList: (page: number) => void;
}

/** Centre of the highlight's first line, px from the page top. */
function firstLineCenter(annotation: AnnotationOut, pageHeight: number): number {
  const first = annotation.rects.reduce<AnnotationOut["rects"][number] | null>(
    (top, rect) => (top == null || rect.y0 < top.y0 ? rect : top),
    null,
  );
  return first == null ? 0 : ((first.y0 + first.y1) / 2) * pageHeight;
}

export function MarginNotes({
  paperId,
  page,
  annotations,
  selectedId,
  flashId,
  totalCount,
  showHint,
  onSelect,
  onHover,
  onOpenList,
}: MarginNotesProps) {
  const centers = useMemo(
    () => new Map(annotations.map((annotation) => [annotation.id, firstLineCenter(annotation, page.height)])),
    [annotations, page.height],
  );
  const cards = useMemo(
    () =>
      annotations.filter(
        (annotation) => (annotation.note_md != null && annotation.note_md !== "") || annotation.id === selectedId,
      ),
    [annotations, selectedId],
  );

  // Measured card heights; measured before paint (layout effect) and whenever a card resizes
  // (editing, fonts), so the placement below always uses real heights.
  const [heights, setHeights] = useState<ReadonlyMap<string, number>>(new Map());
  const elements = useRef(new Map<string, HTMLElement>());
  const measure = (): void => {
    setHeights((previous) => {
      let changed = false;
      const next = new Map<string, number>();
      for (const [id, element] of elements.current) {
        const height = element.offsetHeight;
        next.set(id, height);
        if (previous.get(id) !== height) changed = true;
      }
      if (next.size !== previous.size) changed = true;
      return changed ? next : previous;
    });
  };
  const measureRef = useRef(measure);
  useLayoutEffect(() => {
    measureRef.current = measure;
  });
  useLayoutEffect(() => {
    measureRef.current();
  });
  const observerRef = useRef<ResizeObserver | null>(null);
  useLayoutEffect(() => {
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => measureRef.current());
    observerRef.current = observer;
    for (const element of elements.current.values()) observer.observe(element);
    return () => {
      observer.disconnect();
      observerRef.current = null;
    };
  }, []);
  const cardRef = (id: string) => (element: HTMLElement | null) => {
    const previous = elements.current.get(id);
    if (previous != null && previous !== element) observerRef.current?.unobserve(previous);
    if (element == null) {
      elements.current.delete(id);
      return;
    }
    elements.current.set(id, element);
    observerRef.current?.observe(element);
  };

  const placement = useMemo(
    () =>
      layoutMarginNotes(
        cards.map((annotation) => ({
          id: annotation.id,
          desired: (centers.get(annotation.id) ?? 0) - FIRST_LINE_CENTER,
          height: heights.get(annotation.id) ?? ESTIMATED_CARD_HEIGHT,
        })),
        { limit: page.height + page.gapBelow - 4, gap: CARD_GAP, selectedId, summaryHeight: SUMMARY_HEIGHT },
      ),
    [cards, centers, heights, page.height, page.gapBelow, selectedId],
  );

  const tickLeft = -page.pageGap + TICK_INSET;
  const leaderStart = tickLeft + TICK_WIDTH + 4;

  const selectOnKey = (event: KeyboardEvent<HTMLElement>, annotation: AnnotationOut): void => {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelect(annotation);
    }
  };

  return (
    <div className="relative h-full" data-annotation-ui="" data-testid={`margin-notes-${page.pageNumber}`}>
      <svg aria-hidden className="pointer-events-none absolute top-0 left-0 overflow-visible" width={1} height={1}>
        {cards.map((annotation) => {
          const top = placement.tops.get(annotation.id);
          const center = centers.get(annotation.id);
          if (top == null || center == null) return null;
          const tickY = Math.round(center) + 0.5;
          const cardY = Math.round(top + FIRST_LINE_CENTER) + 0.5;
          const d =
            Math.abs(cardY - tickY) < 1
              ? `M ${leaderStart} ${tickY} H -1`
              : `M ${leaderStart} ${tickY} H -12 V ${cardY} H -1`;
          return (
            <path
              key={annotation.id}
              d={d}
              data-annotation-id={annotation.id}
              className="fill-none stroke-line-strong data-hovered:stroke-ink-3"
              strokeWidth={1}
            />
          );
        })}
      </svg>
      {annotations.map((annotation) => (
        <span
          key={annotation.id}
          aria-hidden
          data-annotation-id={annotation.id}
          data-testid={`margin-tick-${annotation.id}`}
          className="absolute cursor-pointer rounded-full opacity-90 data-hovered:opacity-100"
          style={{
            left: tickLeft,
            top: Math.round((centers.get(annotation.id) ?? 0) - TICK_HEIGHT / 2),
            width: TICK_WIDTH,
            height: TICK_HEIGHT,
            background: COLOR_VAR[annotation.color],
          }}
          onClick={() => onSelect(annotation)}
          onMouseEnter={() => onHover(annotation.id)}
          onMouseLeave={() => onHover(null)}
        />
      ))}
      {cards.map((annotation) => {
        const top = placement.tops.get(annotation.id);
        const selected = annotation.id === selectedId;
        const placed = top != null;
        return (
          <article
            key={annotation.id}
            ref={cardRef(annotation.id)}
            data-annotation-id={annotation.id}
            data-testid={`margin-note-${annotation.id}`}
            data-selected={selected ? "true" : undefined}
            aria-label={`Note by ${annotation.author.name} on “${annotation.quote.slice(0, 80)}”`}
            aria-hidden={placed ? undefined : true}
            tabIndex={placed ? 0 : -1}
            onClick={() => onSelect(annotation)}
            onKeyDown={(event) => selectOnKey(event, annotation)}
            onMouseEnter={() => onHover(annotation.id)}
            onMouseLeave={() => onHover(null)}
            className={cn(
              "absolute top-0 left-0 w-full cursor-default rounded-md bg-surface py-2.5 pr-2.5 pl-3.5 shadow-sm outline-none",
              "transition-colors duration-(--duration-fast) data-hovered:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/50",
              selected && "bg-surface shadow-md ring-1 ring-line-strong data-hovered:bg-surface",
              !placed && "invisible",
              annotation.id === flashId && "reader-flash",
            )}
            style={{ transform: `translateY(${top ?? -10_000}px)` }}
          >
            <span
              aria-hidden
              className="absolute top-2.5 bottom-2.5 left-0 w-[3px] rounded-full"
              style={{ background: COLOR_VAR[annotation.color] }}
            />
            <AnnotationCard
              paperId={paperId}
              annotation={annotation}
              testIdPrefix="margin"
              expanded={selected}
              clampNote={!selected}
            />
          </article>
        );
      })}
      {placement.summaryTop != null && (
        <button
          type="button"
          onClick={() => onOpenList(page.pageNumber)}
          className="absolute top-0 left-0 flex h-5 w-full items-center gap-1.5 rounded-sm text-xs text-ink-2 outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50"
          style={{ transform: `translateY(${placement.summaryTop}px)` }}
          data-testid={`margin-more-${page.pageNumber}`}
        >
          <HighlighterIcon aria-hidden className="size-3.5 shrink-0" />
          {placement.overflow.length} more on this page
          <span className="ml-auto font-[560] text-accent-text">All {totalCount} ›</span>
        </button>
      )}
      {showHint && (
        <p className="flex items-start gap-2 pt-1 text-xs leading-[18px] text-ink-2" data-testid="margin-hint">
          <HighlighterIcon aria-hidden className="mt-px size-3.5 shrink-0" />
          Select text on the page to highlight it or add a note; your notes appear here, level with their
          passage.
        </p>
      )}
    </div>
  );
}
