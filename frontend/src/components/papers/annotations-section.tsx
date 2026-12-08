/**
 * The Annotations row of the paper page (A3 Yours group; planning T47): the preview ("5
 * highlights, 2 notes · pages 1, 2 and 6") and the panel listing the paper's annotations by page,
 * each linking into the reader at `/papers/$paperId/read?annotation=<id>`. Uses the reader's query
 * (`queryKeys.annotations.paper`), so the `annotation.changed` SSE event refreshes it live here
 * too. The preview only loads the list when the detail's `annotation_count` says there is one.
 */

import { useMemo } from "react";
import { Link } from "@tanstack/react-router";
import { BookOpenTextIcon } from "lucide-react";

import { COLOR_DOT_CLASS } from "@/components/annotations/colors";
import { formatRelativeTime } from "@/components/annotations/format";
import { firstRectY0 } from "@/components/annotations/rects";
import { allAnnotations, usePaperAnnotations } from "@/components/annotations/use-annotations";
import { hasStoredPdf } from "@/components/reader/pdf-source";
import { annotationsPreview, plural } from "@/components/papers/paper-previews";
import { LINK, PANEL_FOOT } from "@/components/papers/paper-ui";
import type { PaperDetail } from "@/components/papers/use-papers";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { cn } from "@/lib/utils";

function useSortedAnnotations(paperId: string) {
  const query = usePaperAnnotations(paperId);
  const annotations = useMemo(
    () =>
      allAnnotations(query.data).sort(
        (a, b) => a.page - b.page || firstRectY0(a.rects) - firstRectY0(b.rects),
      ),
    [query.data],
  );
  return { query, annotations };
}

/** The row's preview; mounted only when the paper has annotations (it loads the list). */
export function AnnotationsPreview({ paperId, count }: { paperId: string; count: number }) {
  const { query, annotations } = useSortedAnnotations(paperId);
  if (query.isPending || query.isError) return <>{plural(count, "annotation")}</>;
  return <>{annotationsPreview(annotations)}</>;
}

export function PaperAnnotationsPanel({ paper }: { paper: PaperDetail }) {
  const { query, annotations } = useSortedAnnotations(paper.id);
  const canRead = hasStoredPdf(paper);

  return (
    <div data-testid="annotations-panel">
      {query.isPending ? (
        <div role="status" aria-label="Loading annotations" className="flex flex-col gap-2 py-1 motion-safe:animate-pulse">
          <SkeletonBlock className="h-4 w-[88%]" />
          <SkeletonBlock className="h-4 w-[62%]" />
        </div>
      ) : annotations.length === 0 ? (
        <p className="text-[0.84375rem] text-ink-2">
          {canRead
            ? "No annotations yet. Open the reader and select text to highlight it."
            : "No annotations. Upload a PDF to read and annotate this paper."}
        </p>
      ) : (
        <ul className="flex flex-col">
          {annotations.map((annotation) => (
            <li key={annotation.id} data-testid={`paper-annotation-${annotation.id}`} className="border-t border-line first:border-t-0">
              <Link
                to="/papers/$paperId/read"
                params={{ paperId: paper.id }}
                search={{ annotation: annotation.id }}
                className="group grid grid-cols-[auto_2.75rem_minmax(0,1fr)_auto] items-baseline gap-x-3 py-2 text-[0.84375rem] outline-none focus-visible:bg-surface-2"
              >
                <span
                  aria-hidden
                  className={cn("inline-block size-2.5 self-center rounded-full", COLOR_DOT_CLASS[annotation.color])}
                />
                <span className="text-xs text-ink-2 tabular-nums">p. {annotation.page}</span>
                <span className="min-w-0">
                  <span className="block truncate font-serif text-[0.9375rem] text-ink group-hover:underline" title={annotation.quote}>
                    “{annotation.quote}”
                  </span>
                  {annotation.note_md != null && annotation.note_md.trim() !== "" && (
                    <span className="block truncate text-xs text-ink-2">{annotation.note_md}</span>
                  )}
                </span>
                <span className="text-xs whitespace-nowrap text-ink-2">
                  {annotation.author.name} · {formatRelativeTime(annotation.updated_at)}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {canRead && (
        <div className={PANEL_FOOT}>
          <BookOpenTextIcon aria-hidden className="size-3.5" />
          <Link to="/papers/$paperId/read" params={{ paperId: paper.id }} className={LINK}>
            Open the reader
          </Link>
          <span className="flex-1" />
          <span>Highlights and notes live in the reader&apos;s margin</span>
        </div>
      )}
    </div>
  );
}
