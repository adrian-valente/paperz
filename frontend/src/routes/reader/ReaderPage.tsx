/**
 * Reader page (`/papers/$paperId/read`, design §9.3; planning T43, objective 1): opens the
 * paper's stored PDF in the viewer (lazily loaded, so pdf.js stays out of the main bundle) with
 * deep links `?page=N` (scroll there) and `?page=N&q=…` (flash the passage on that page); the URL
 * is kept in sync with the current page as the user scrolls (replace, debounced), so a reload
 * returns to the same page. A paper without a stored PDF shows why (status `needs_pdf` → links
 * to the Needs-PDF page and the upload on the paper page; otherwise "no PDF stored") and links
 * back to the paper page; a PDF that fails to load shows the error and a download link (in the
 * viewer). The PDF is picked by `readerArtifact` (`components/reader/pdf-source.ts`, which
 * prefers `PaperDetail.reader`).
 *
 * Sprint 4 / T47: the annotation layer rides on the viewer's extension points — the per-page
 * overlay (`renderPageOverlay`), the selection popover (`onTextSelection` + `AnnotationPopover`)
 * and the sidebar slot — with the `?annotation=<id>` deep link handled by `useReaderAnnotations`
 * through the viewer's imperative handle.
 */

import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";

import { ApiRequestError, usePaper, type PaperDetail } from "@/components/papers/use-papers";
import { AnnotationPopover } from "@/components/annotations/annotation-popover";
import { useReaderAnnotations } from "@/components/annotations/reader-annotations";
import { readerArtifact, readerFileUrl } from "@/components/reader/pdf-source";
import type { PdfViewerHandle } from "@/components/reader/reader-types";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** Debounce for syncing the current page into the URL, in ms. */
const URL_SYNC_DEBOUNCE_MS = 300;

const PdfViewer = lazy(() => import("@/components/reader/PdfViewer"));

/** Why the paper has no PDF to read, with the links that help. */
function NoPdfState({ paperId, needsPdf }: { paperId: string; needsPdf: boolean }) {
  return (
    <div className="flex flex-col items-start gap-3">
      <Alert>
        <AlertTitle>{needsPdf ? "This paper needs a PDF" : "No PDF stored"}</AlertTitle>
        <AlertDescription>
          {needsPdf
            ? "The paper is parked as needs-PDF: no open-access PDF was found. It is on the Needs-PDF list, and you can upload one from the paper page."
            : "No PDF is stored for this paper yet, so there is nothing to read here."}
        </AlertDescription>
      </Alert>
      <div className="flex flex-wrap items-center gap-2">
        {needsPdf && (
          <Button asChild variant="outline" size="sm">
            <Link to="/needs-pdf">Go to the Needs-PDF page</Link>
          </Button>
        )}
        <Button asChild variant={needsPdf ? "ghost" : "outline"} size="sm">
          <Link to="/papers/$paperId" params={{ paperId }}>
            Back to the paper page{needsPdf ? " (upload a PDF)" : ""}
          </Link>
        </Button>
      </div>
    </div>
  );
}

export function ReaderPage() {
  const { paperId } = useParams({ from: "/papers/$paperId/read" });
  const search = useSearch({ from: "/papers/$paperId/read" });
  const navigate = useNavigate();
  const paper = usePaper(paperId);
  const viewerRef = useRef<PdfViewerHandle>(null);
  const [currentPage, setCurrentPage] = useState<number | null>(null);
  // The last loaded paper detail: navigating reader → reader (same route, new `$paperId`) keeps
  // this component mounted, and while the next paper's query is pending the viewer stays mounted
  // with the previous PDF — it then receives the new `file` prop and resets its per-document state.
  const [lastDetail, setLastDetail] = useState<PaperDetail | null>(null);
  if (paper.data != null && paper.data.id !== lastDetail?.id) setLastDetail(paper.data);
  const detail = paper.data ?? lastDetail;
  const artifact = detail != null ? readerArtifact(detail) : null;

  // T47: annotations wiring — the viewer's overlay / selection / sidebar slots, the selection
  // popover and the `?annotation=<id>` deep link.
  const annotations = useReaderAnnotations({
    paperId,
    artifactId: artifact?.id ?? null,
    viewerRef,
    annotationParam: search.annotation,
  });

  // Keep the URL in sync with the current page (replace, debounced): a reload returns to the same
  // page. `q` / `annotation` (T47) are preserved.
  useEffect(() => {
    if (currentPage == null) return;
    const timer = setTimeout(() => {
      void navigate({
        to: "/papers/$paperId/read",
        params: { paperId },
        search: (previous: Record<string, unknown>) => ({ ...previous, page: currentPage }),
        replace: true,
      });
    }, URL_SYNC_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [currentPage, paperId, navigate]);

  if (paper.isError && detail == null) {
    if (paper.error instanceof ApiRequestError && paper.error.status === 404) {
      return (
        <section className="flex flex-col gap-3">
          <h1 className="text-2xl font-semibold tracking-tight">Reader</h1>
          <Alert variant="destructive">
            <AlertTitle>Paper not found</AlertTitle>
            <AlertDescription>
              No paper with id <code>{paperId}</code> exists in this library.
            </AlertDescription>
          </Alert>
          <div>
            <Link to="/library" className="underline underline-offset-2">
              Back to the library
            </Link>
          </div>
        </section>
      );
    }
    return (
      <section className="flex flex-col gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">Reader</h1>
        <Alert variant="destructive">
          <AlertDescription>Could not load the paper: {paper.error.message}</AlertDescription>
        </Alert>
      </section>
    );
  }

  if (detail == null) {
    // Still loading the first paper (no previous detail to keep the viewer mounted with).
    return (
      <section className="flex flex-col gap-4">
        <h1 className="text-2xl font-semibold tracking-tight">Reader</h1>
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-[60vh] w-full" />
      </section>
    );
  }

  return (
    <section className="flex h-[calc(100dvh-3rem)] flex-col gap-2">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight">Reader</h1>
          <p className="truncate text-sm text-muted-foreground" title={detail.title ?? undefined}>
            {detail.title ?? "(untitled)"}
          </p>
        </div>
        <Button asChild variant="ghost" size="sm">
          <Link to="/papers/$paperId" params={{ paperId }}>
            Back to the paper
          </Link>
        </Button>
      </header>
      {artifact == null ? (
        <NoPdfState paperId={paperId} needsPdf={detail.status === "needs_pdf"} />
      ) : (
        <Suspense fallback={<p className="text-sm text-muted-foreground">Loading PDF…</p>}>
          <PdfViewer
            ref={viewerRef}
            file={readerFileUrl(artifact)}
            initialPage={search.page}
            passageQuery={search.q}
            onPageChange={setCurrentPage}
            renderPageOverlay={annotations.renderPageOverlay}
            onTextSelection={annotations.onTextSelection}
            sidebar={annotations.sidebar}
          />
        </Suspense>
      )}
      {artifact != null && annotations.selection != null && (
        <AnnotationPopover
          paperId={paperId}
          artifactId={artifact.id}
          selection={annotations.selection}
          onClose={annotations.closeSelection}
        />
      )}
    </section>
  );
}
