/**
 * A Needs PDF row (slide 13): the library's reading-list row with this page's own meta (authors,
 * year, in-library citations, last searched, added) and its two actions at the right: Upload PDF
 * (multipart `POST /papers/{id}/pdf`; the paper resumes) and Search again (re-queues the
 * open-access search at the lowest priority). The upload's progress, success note and error
 * replace the meta line, so the row keeps its fixed 60 px.
 */

import { Check, RotateCw, Upload } from "lucide-react";
import { useRef, useState } from "react";

import { useUploadPdf, type PaperListItem } from "@/components/papers/use-papers";
import { formatDateTime } from "@/lib/format";
import { PaperRow, PaperRowException } from "@/routes/library/paper-row";
import { formatRelativeTime } from "@/routes/needs-pdf/format-relative";
import { usePdfResearchOne } from "@/routes/needs-pdf/use-pdf-research";
import { cn } from "@/lib/utils";

const ROW_BUTTON =
  "inline-flex h-7 items-center gap-1.5 rounded-sm bg-surface px-2.5 text-[12.5px] font-[560] whitespace-nowrap text-ink shadow-sm outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/60 disabled:pointer-events-none disabled:opacity-60 [&_svg]:size-3.5 [&_svg]:text-ink-2";

export function NeedsPdfRow({ item, tabbable }: { item: PaperListItem; tabbable: boolean }) {
  const upload = useUploadPdf(item.id);
  const [fileName, setFileName] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const name = fileName ?? "PDF";
  const tabIndex = tabbable ? 0 : -1;

  const onFileChosen = (file: File | undefined) => {
    if (file === undefined) return;
    setFileName(file.name);
    upload.reset();
    upload.mutate(file);
  };

  const citing = item.citing_count ?? 0;
  const searched = item.pdf_searched_at == null ? "never searched" : `searched ${formatRelativeTime(item.pdf_searched_at)}`;
  const meta = [
    <span key="cited" title="In-library papers citing this one">
      cited by {citing} in library
    </span>,
    <span key="searched" title={item.pdf_searched_at == null ? undefined : formatDateTime(item.pdf_searched_at)}>
      {searched}
    </span>,
    <span key="added" title={formatDateTime(item.created_at)}>
      added {formatRelativeTime(item.created_at)}
    </span>,
  ];

  let status = null;
  if (upload.isPending) {
    status = (
      <span className="inline-flex items-center gap-2">
        <span
          role="progressbar"
          aria-label="PDF upload progress"
          className="relative inline-block h-1 w-20 overflow-hidden rounded-full bg-surface-sunk align-middle"
        >
          <span className="absolute inset-y-0 left-0 w-1/2 rounded-full bg-accent-text motion-safe:animate-pulse" />
        </span>
        Uploading {name}…
      </span>
    );
  } else if (upload.isSuccess) {
    status = <span className="text-accent-text">{name} uploaded — the paper resumes processing.</span>;
  } else if (upload.isError) {
    status = (
      <span role="alert" className="text-danger">
        Upload failed for {name}: {upload.error.message}
      </span>
    );
  }

  return (
    <PaperRow
      item={item}
      tabbable={tabbable}
      showVenue={false}
      showLabels={false}
      metaExtra={meta}
      metaOverride={status ?? undefined}
      trailing={
        <>
          <PaperRowException item={item} hide={(exception) => exception.tone === "amber"} />
          <input
            ref={inputRef}
            type="file"
            accept="application/pdf,.pdf"
            aria-label="Choose a PDF file"
            tabIndex={-1}
            className="sr-only"
            disabled={upload.isPending}
            onChange={(event) => {
              onFileChosen(event.target.files?.[0]);
              // Allow choosing the same file again after a failure.
              event.target.value = "";
            }}
          />
          <button
            type="button"
            tabIndex={tabIndex}
            className={ROW_BUTTON}
            disabled={upload.isPending}
            onClick={() => inputRef.current?.click()}
          >
            <Upload aria-hidden />
            {upload.isPending ? "Uploading…" : upload.isError ? "Try again" : "Upload PDF"}
          </button>
          <SearchAgainButton paperId={item.id} tabIndex={tabIndex} />
        </>
      }
    />
  );
}

/** The per-row "Search again": `POST /api/v1/papers/{id}/pdf-research` (any user). */
function SearchAgainButton({ paperId, tabIndex }: { paperId: string; tabIndex: number }) {
  const research = usePdfResearchOne(paperId);
  const done = research.data?.enqueued === true;
  const label = research.isPending ? "Queuing…" : done ? "Queued" : "Search again";
  return (
    <button
      type="button"
      tabIndex={tabIndex}
      onClick={() => research.mutate()}
      disabled={research.isPending || done}
      aria-label={label}
      title={
        done
          ? "Queued: the open-access search runs again at the lowest priority"
          : "Search again for an open-access PDF (queued at the lowest priority)"
      }
      className={cn(ROW_BUTTON, "w-7 justify-center px-0")}
    >
      {done ? (
        <Check aria-hidden className="size-3.5" />
      ) : (
        <RotateCw aria-hidden className={cn("size-3.5", research.isPending && "motion-safe:animate-spin")} />
      )}
    </button>
  );
}
