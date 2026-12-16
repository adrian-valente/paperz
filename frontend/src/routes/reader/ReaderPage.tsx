/**
 * Reader page (`/papers/$paperId/read`, design §9.3, slide 08):
 * the paper's stored PDF, full-bleed beside the sidebar's rail, under one thin toolbar whose
 * title is the way back to the paper (in the narrow window the toolbar is the window's one bar,
 * starting with the sidebar button; `pageOwnsTopBar`). The viewer is loaded lazily (pdf.js stays out of the main bundle), with deep links
 * `?page=N` (scroll there), `?page=N&q=…` (flash the passage on that page) and
 * `?annotation=<id>`; the URL follows the current page as the user scrolls (replace, debounced),
 * so a reload returns to the same page. The PDF is picked by `readerArtifact`
 * (`components/reader/pdf-source.ts`, which prefers `PaperDetail.reader`).
 *
 * The annotations ride on the viewer's extension points (`useReaderAnnotations`): highlights on
 * the pages, notes in the margin from 1100 px, the per-page list one click away below that, the
 * selection popover. States: loading (skeleton pages where the real ones will be), no PDF (why,
 * with upload / search again / the Needs-PDF list), paper not found, load errors.
 */

import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { ExternalLinkIcon } from "lucide-react";

import { AnnotationPopover } from "@/components/annotations/annotation-popover";
import { useReaderAnnotations } from "@/components/annotations/reader-annotations";
import { AskChatButton } from "@/components/chat/chat-panel";
import { externalIdLinks } from "@/components/papers/meta";
import { ApiRequestError, usePaper, type PaperDetail } from "@/components/papers/use-papers";
import { readerArtifact, readerFileUrl } from "@/components/reader/pdf-source";
import { BackToPaper, ReaderMoreMenu, ReaderToolbar } from "@/components/reader/reader-toolbar";
import type { PdfViewerHandle } from "@/components/reader/reader-types";
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from "@/components/ui/dropdown-menu";
import {
  NoPdfState,
  PaperLoadError,
  PaperNotFound,
  ReaderFrame,
  ReaderLoading,
} from "@/routes/reader/reader-states";

/** Debounce for syncing the current page into the URL, in ms. */
const URL_SYNC_DEBOUNCE_MS = 300;

const PdfViewer = lazy(() => import("@/components/reader/PdfViewer"));

/** The paper's external pages, for the toolbar's More menu. */
function ExternalPagesItems({ paper }: { paper: PaperDetail }) {
  const links = externalIdLinks(paper.ids);
  if (links.length === 0) return null;
  return (
    <>
      <DropdownMenuSeparator />
      <DropdownMenuLabel className="text-[0.6875rem] font-semibold tracking-caps text-ink-2 uppercase">
        External pages
      </DropdownMenuLabel>
      {links.map((link) => (
        <DropdownMenuItem key={link.url} asChild>
          <a href={link.url} target="_blank" rel="noreferrer">
            <ExternalLinkIcon aria-hidden />
            {link.label}
          </a>
        </DropdownMenuItem>
      ))}
    </>
  );
}

export function ReaderPage() {
  const { paperId } = useParams({ from: "/papers/$paperId/read" });
  const search = useSearch({ from: "/papers/$paperId/read" });
  const navigate = useNavigate();
  const paper = usePaper(paperId);
  const viewerRef = useRef<PdfViewerHandle>(null);
  const [currentPage, setCurrentPage] = useState<number | null>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  // The last loaded paper detail: navigating reader → reader (same route, new `$paperId`) keeps
  // this component mounted, and while the next paper's query is pending the viewer stays mounted
  // with the previous PDF — it then receives the new `file` prop and resets its per-document state.
  const [lastDetail, setLastDetail] = useState<PaperDetail | null>(null);
  if (paper.data != null && paper.data.id !== lastDetail?.id) setLastDetail(paper.data);
  const detail = paper.data ?? lastDetail;
  const artifact = detail != null ? readerArtifact(detail) : null;

  const annotations = useReaderAnnotations({
    paperId,
    artifactId: artifact?.id ?? null,
    viewerRef,
    annotationParam: search.annotation,
  });

  // Keep the URL in sync with the current page (replace, debounced): a reload returns to the same
  // page. `q` / `annotation` are preserved.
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

  // The way back, at the start of the toolbar, with the chat entry point (paper scope).
  const back =
    detail != null ? (
      <div className="flex min-w-0 items-center gap-1">
        <BackToPaper paperId={paperId} title={detail.title} />
        <AskChatButton paperId={paperId} className="h-7 px-2 text-[0.78125rem] shadow-none" />
      </div>
    ) : null;

  let body;
  if (paper.isError && detail == null) {
    const notFound = paper.error instanceof ApiRequestError && paper.error.status === 404;
    body = (
      <ReaderFrame toolbar={null}>
        {notFound ? (
          <PaperNotFound paperId={paperId} />
        ) : (
          <PaperLoadError message={`Could not load the paper: ${paper.error.message}`} onRetry={() => void paper.refetch()} />
        )}
      </ReaderFrame>
    );
  } else if (detail == null) {
    // Still loading the first paper (no previous detail to keep the viewer mounted with).
    body = <ReaderLoading />;
  } else if (artifact == null) {
    body = (
      <ReaderFrame
        toolbar={
          <ReaderToolbar
            start={back}
            end={<ReaderMoreMenu file={null} items={<ExternalPagesItems paper={detail} />} open={moreOpen} onOpenChange={setMoreOpen} />}
          />
        }
      >
        <NoPdfState paperId={paperId} needsPdf={detail.status === "needs_pdf"} />
      </ReaderFrame>
    );
  } else {
    body = (
      <Suspense fallback={<ReaderLoading backLink={back} />}>
        <PdfViewer
          ref={viewerRef}
          file={readerFileUrl(artifact)}
          initialPage={search.page}
          passageQuery={search.q}
          onPageChange={setCurrentPage}
          renderPageOverlay={annotations.renderPageOverlay}
          renderPageMargin={annotations.renderPageMargin}
          onTextSelection={annotations.onTextSelection}
          onPagePointer={annotations.onPagePointer}
          onLayoutChange={annotations.onLayoutChange}
          backLink={back}
          renderAnnotationControls={annotations.renderControls}
          moreMenuItems={<ExternalPagesItems paper={detail} />}
          toolbarPinned={annotations.pinned}
        />
      </Suspense>
    );
  }

  return (
    <section className="relative flex min-h-0 flex-1 flex-col" aria-labelledby="reader-heading">
      <h1 id="reader-heading" className="sr-only">
        Reader
      </h1>
      {body}
      {artifact != null && annotations.sheet}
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
