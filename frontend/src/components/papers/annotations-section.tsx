/**
 * The paper page's annotations section (planning T47, objective 2): "Annotations (N)" from the
 * paper detail's `annotation_count`, listing the paper's annotations compactly, by page, each
 * linking into the reader at `/papers/$paperId/read?annotation=<id>`. Hidden when the paper has
 * no PDF and no annotations. Uses the same query as the reader (`queryKeys.annotations.paper`),
 * so the `annotation.changed` SSE event refreshes it live here too.
 */

import { useMemo } from "react";
import { Link } from "@tanstack/react-router";

import { COLOR_DOT_CLASS } from "@/components/annotations/colors";
import { formatRelativeTime } from "@/components/annotations/format";
import { firstRectY0 } from "@/components/annotations/rects";
import { allAnnotations, usePaperAnnotations } from "@/components/annotations/use-annotations";
import { hasStoredPdf } from "@/components/reader/pdf-source";
import type { PaperDetail } from "@/components/papers/use-papers";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

export function PaperAnnotationsSection({ paper }: { paper: PaperDetail }) {
  const query = usePaperAnnotations(paper.id);
  const count = paper.annotation_count ?? 0;
  const annotations = useMemo(
    () =>
      allAnnotations(query.data).sort(
        (a, b) => a.page - b.page || firstRectY0(a.rects) - firstRectY0(b.rects),
      ),
    [query.data],
  );
  // Hidden when the paper has no PDF and no annotations.
  if (!hasStoredPdf(paper) && count === 0) return null;

  return (
    <Card data-testid="annotations-section">
      <CardHeader>
        <CardTitle>Annotations ({count})</CardTitle>
      </CardHeader>
      <CardContent>
        {query.isPending ? (
          <div className="flex flex-col gap-2">
            <Skeleton className="h-6 w-full" />
            <Skeleton className="h-6 w-2/3" />
          </div>
        ) : annotations.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No annotations yet — open the reader and select text to highlight it.
          </p>
        ) : (
          <ul className="flex flex-col divide-y">
            {annotations.map((annotation) => (
              <li key={annotation.id} data-testid={`paper-annotation-${annotation.id}`}>
                <Link
                  to="/papers/$paperId/read"
                  params={{ paperId: paper.id }}
                  search={{ annotation: annotation.id }}
                  className="flex items-baseline gap-2 py-1.5 text-sm hover:underline"
                >
                  <span
                    aria-hidden
                    className={cn(
                      "inline-block size-2.5 shrink-0 self-center rounded-full",
                      COLOR_DOT_CLASS[annotation.color],
                    )}
                  />
                  <span className="shrink-0 text-xs text-muted-foreground">p. {annotation.page}</span>
                  <span className="min-w-0 flex-1 truncate" title={annotation.quote}>
                    {annotation.quote}
                  </span>
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {annotation.author.name} · {formatRelativeTime(annotation.updated_at)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
