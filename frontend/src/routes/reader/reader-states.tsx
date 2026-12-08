/**
 * The reader's states around the viewer (sprint 5, U5): the loading frame (the toolbar's place
 * and skeleton pages, exactly where the real ones will be), the paper without a PDF (a serif
 * empty state with the paper page's actions: upload a PDF, search again for an open-access one,
 * the Needs-PDF list), a paper that does not exist, and a paper that could not be loaded.
 */

import { Link } from "@tanstack/react-router";
import { FileSearchIcon, FileX2Icon, RotateCwIcon, UploadIcon } from "lucide-react";
import { useRef, type ReactNode } from "react";

import { useShell } from "@/components/layout/shell-context";
import { useUploadPdf } from "@/components/papers/use-papers";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { ReaderPagesSkeleton, ToolbarSkeleton } from "@/components/reader/reader-skeleton";
import { ReaderToolbar } from "@/components/reader/reader-toolbar";
import { usePdfResearchOne } from "@/routes/needs-pdf/use-pdf-research";
import { cn } from "@/lib/utils";

const PRIMARY =
  "inline-flex h-(--height-control) items-center gap-[7px] rounded-sm bg-primary px-[13px] text-[0.84375rem] font-[560] text-primary-foreground outline-none hover:bg-accent-hover focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50 [&_svg]:size-4";
export const SURFACE =
  "inline-flex h-(--height-control) items-center gap-[7px] rounded-sm bg-surface px-[13px] text-[0.84375rem] font-[560] text-ink shadow-sm outline-none hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50 [&_svg]:size-4 [&_svg]:text-ink-2";
const LINK = "text-sm font-[540] text-accent-text underline-offset-2 outline-none hover:underline focus-visible:underline";

/** The reader's frame: the sunk background under the toolbar, filling the content area. Without
 * a toolbar (a paper that could not be loaded), the narrow window still gets a bare one: it is
 * the window's only bar, with the sidebar button. */
export function ReaderFrame({ toolbar, children }: { toolbar: ReactNode; children?: ReactNode }) {
  const { mode } = useShell();
  return (
    <div className="@container/reader relative min-h-0 flex-1 overflow-hidden bg-surface-sunk">
      {toolbar ?? (mode === "drawer" ? <ReaderToolbar /> : null)}
      <div className="absolute inset-0 overflow-auto">{children}</div>
    </div>
  );
}

/** While the paper (or the viewer's code) loads: the toolbar's place and two skeleton pages. */
export function ReaderLoading({ backLink }: { backLink?: ReactNode }) {
  return (
    <ReaderFrame
      toolbar={
        <ReaderToolbar
          start={backLink ?? <SkeletonBlock className="ml-2 h-3 w-48" />}
          center={<ToolbarSkeleton part="center" />}
          end={<ToolbarSkeleton part="end" />}
        />
      }
    >
      <ReaderPagesSkeleton />
    </ReaderFrame>
  );
}

/** A centred serif message in the sunk area, with its actions (every reader state that has no
 * page to show: no PDF, not found, load errors). */
export function EmptyState({
  icon,
  title,
  children,
  actions,
  className,
}: {
  icon: ReactNode;
  title: string;
  children: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("mx-auto flex max-w-[460px] flex-col items-center px-6 pt-[18vh] pb-12 text-center", className)}>
      <span className="mb-4 grid size-11 place-items-center rounded-full bg-surface text-ink-2 shadow-sm [&_svg]:size-5">
        {icon}
      </span>
      <h2 className="font-serif text-[1.5rem] leading-[1.875rem] font-semibold tracking-[-0.005em] text-ink">{title}</h2>
      <div className="mt-2 font-serif text-reading text-ink-2">{children}</div>
      {actions != null && <div className="mt-6 flex flex-col items-center gap-3">{actions}</div>}
    </div>
  );
}

/** Why the paper has no PDF to read, with the paper page's ways to get one. */
export function NoPdfState({ paperId, needsPdf }: { paperId: string; needsPdf: boolean }) {
  const upload = useUploadPdf(paperId);
  const research = usePdfResearchOne(paperId);
  const inputRef = useRef<HTMLInputElement>(null);
  const queued = research.data?.enqueued === true;
  return (
    <EmptyState
      icon={needsPdf ? <FileSearchIcon aria-hidden /> : <FileX2Icon aria-hidden />}
      title={needsPdf ? "This paper needs a PDF" : "No PDF stored"}
      actions={
        <>
          <div className="flex flex-wrap items-center justify-center gap-2">
            <input
              ref={inputRef}
              type="file"
              accept="application/pdf,.pdf"
              className="sr-only"
              tabIndex={-1}
              aria-label="Choose a PDF file"
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file != null) upload.mutate(file);
                event.target.value = "";
              }}
            />
            <button
              type="button"
              className={PRIMARY}
              disabled={upload.isPending || upload.isSuccess}
              onClick={() => inputRef.current?.click()}
            >
              <UploadIcon aria-hidden />
              {upload.isPending ? "Uploading…" : upload.isSuccess ? "Uploaded" : "Upload a PDF"}
            </button>
            {needsPdf && (
              <button
                type="button"
                className={SURFACE}
                disabled={research.isPending || queued}
                onClick={() => research.mutate()}
                title="Search again for an open-access PDF (queued at the lowest priority)"
              >
                <RotateCwIcon aria-hidden className={cn(research.isPending && "motion-safe:animate-spin")} />
                {research.isPending ? "Queuing…" : queued ? "Search queued" : "Search again"}
              </button>
            )}
          </div>
          {upload.isSuccess && (
            <p role="status" className="text-sm text-ink-2">
              The PDF is being processed; it opens here as soon as it is stored.
            </p>
          )}
          {upload.isError && (
            <p role="alert" className="text-sm text-danger">
              Could not upload the PDF: {upload.error.message}
            </p>
          )}
          <div className="flex flex-wrap items-center justify-center gap-x-4 gap-y-1">
            {needsPdf && (
              <Link to="/needs-pdf" className={LINK}>
                Go to the Needs-PDF page
              </Link>
            )}
            <Link to="/papers/$paperId" params={{ paperId }} className={LINK}>
              Back to the paper page
            </Link>
          </div>
        </>
      }
    >
      {needsPdf
        ? "No open-access PDF was found, so the paper waits on the Needs-PDF list. Upload one, or search again."
        : "No PDF is stored for this paper yet, so there is nothing to read here. Upload one to read and annotate it."}
    </EmptyState>
  );
}

/** The paper does not exist. */
export function PaperNotFound({ paperId }: { paperId: string }) {
  return (
    <EmptyState
      icon={<FileX2Icon aria-hidden />}
      title="Paper not found"
      actions={
        <Link to="/library" className={LINK}>
          Back to the library
        </Link>
      }
    >
      No paper with id <code className="font-mono text-[0.875em]">{paperId}</code> exists in this library.
    </EmptyState>
  );
}

/** The paper could not be loaded. */
export function PaperLoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <EmptyState
      icon={<FileX2Icon aria-hidden />}
      title="Could not load the paper"
      actions={
        <button type="button" className={SURFACE} onClick={onRetry}>
          <RotateCwIcon aria-hidden />
          Try again
        </button>
      }
      className="[&_[role=alert]]:text-danger"
    >
      <span role="alert">{message}</span>
    </EmptyState>
  );
}
