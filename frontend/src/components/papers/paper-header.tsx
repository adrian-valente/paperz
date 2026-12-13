/**
 * The essentials header of the library paper page (A2, slides 04, 13, with the 2026-12-07
 * decisions):
 *
 *   ● Method      ◔ Analyzing · step 2/7  eyebrow: the type, and at the right the status line
 *                                         (only while something runs or failed); the eyebrow row
 *                                         has a fixed height, so the line never shifts the page
 *   BERT: Pre-training of Deep …        the serif title
 *   J. Devlin, Ming-Wei Chang, Kenton Lee +3      three authors, "+N" unfolds the full list inline
 *   2019 · North American Chapter …       year · venue on their own line, below the authors
 *   [Read] [Graph] [Note] […]             one action row
 *   TL;DR  The paper introduces …          the TL;DR in the 19 px serif
 *   TOPICS chip chip  + Add               the labels
 *
 * Nothing else on arrival; everything else is the disclosure stack below. No previous / next
 * control: J / K are keyboard shortcuts (see `paper-list-context.ts`). A paper that is not in
 * the library never renders this header: it gets the strict reference page instead.
 */

import { useRef, useState } from "react";

import { staleRowLabel } from "@/components/papers/analysis";
import { AuthorList } from "@/components/papers/author-list";
import { DeletePaperDialog } from "@/components/papers/delete-paper-dialog";
import { PaperLabelsRow } from "@/components/papers/labels-section";
import { PaperActions } from "@/components/papers/paper-actions";
import { PaperStatusLine, type PaperLocalActivity } from "@/components/papers/paper-status-line";
import type { PaperToast } from "@/components/papers/use-paper-toast";
import type { ReprocessSteps } from "@/components/papers/reprocess-menu";
import { useReprocessPaper, useUploadPdf, type PaperDetail } from "@/components/papers/use-papers";
import { TypeTag } from "@/components/primitives/type-tag";

export function PaperHeader({
  paper,
  substep,
  toast,
  onNote,
}: {
  paper: PaperDetail;
  /** The running analyze sub-step (live, `usePaperLive`). */
  substep: string | null;
  /** The page's toast (copy feedback); rendered by the page so it survives view switches. */
  toast: PaperToast;
  onNote: () => void;
}) {
  const reprocess = useReprocessPaper(paper.id);
  const upload = useUploadPdf(paper.id);
  const fileInput = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const openDelete = () => setDeleteOpen(true);

  const runReprocess = (steps: ReprocessSteps) => {
    reprocess.reset();
    reprocess.mutate({ steps });
  };
  const pickPdf = () => fileInput.current?.click();
  const local: PaperLocalActivity = {
    upload: {
      pending: upload.isPending,
      fileName,
      error: upload.isError ? upload.error.message : null,
      dismiss: () => upload.reset(),
    },
    reprocess: {
      error: reprocess.isError ? reprocess.error.message : null,
      dismiss: () => reprocess.reset(),
      retryAnalysis: () => runReprocess(["analyze"]),
    },
  };

  const tldr = paper.summary?.tldr ?? null;
  const abstract = paper.abstract ?? null;
  const lead = tldr !== null && tldr !== "" ? tldr : null;
  const yearVenue = [paper.year, paper.venue].filter((part) => part != null && part !== "").join(" · ");

  return (
    <header className="flex flex-col">
      <div className="flex h-[18px] items-center gap-2 text-[0.8125rem] leading-[18px] text-ink-2">
        <TypeTag
          type={paper.classification?.primary ?? null}
          className="shrink-0 text-[0.8125rem] font-[540] text-ink"
        />
        <PaperStatusLine
          paper={paper}
          substep={substep}
          local={local}
          onPickPdf={pickPdf}
          onDelete={openDelete}
          className="ml-auto"
        />
      </div>
      <h1 className="mt-3 font-serif text-page font-semibold tracking-[-0.012em] text-balance text-ink @min-[860px]/paper:text-title">
        {paper.title ?? "(untitled)"}
      </h1>
      <AuthorList authors={paper.authors} />
      {yearVenue !== "" && (
        <p className="mt-1 text-[0.8125rem] leading-[18px] text-ink-2" data-testid="paper-year-venue">
          {yearVenue}
        </p>
      )}
      <PaperActions
        paper={paper}
        onNote={onNote}
        onReprocess={(steps) => runReprocess(steps)}
        reprocessing={reprocess.isPending}
        onPickPdf={pickPdf}
        uploading={upload.isPending}
        onCopyCitationKey={(key) => {
          const done = () => toast.show(`Copied ${key}`);
          const failed = () => toast.show("Could not copy the citation key");
          if (navigator.clipboard === undefined) failed();
          else navigator.clipboard.writeText(key).then(done, failed);
        }}
        onDelete={openDelete}
      />
      <DeletePaperDialog paper={paper} open={deleteOpen} onOpenChange={setDeleteOpen} toast={toast} />
      {lead !== null ? (
        <div className="relative mt-6">
          <span aria-hidden className="caps absolute top-[7px] -left-[76px] hidden w-14 text-right @min-[860px]/paper:block">
            TL;DR
          </span>
          <p className="font-serif text-lead text-pretty text-ink" data-testid="summary-tldr">
            <span className="sr-only">TL;DR: </span>
            {lead}
          </p>
        </div>
      ) : abstract !== null && abstract !== "" ? (
        <div className="relative mt-6">
          <span aria-hidden className="caps absolute top-[7px] -left-[76px] hidden w-14 text-right @min-[860px]/paper:block">
            Abstract
          </span>
          <p className="line-clamp-5 font-serif text-lead text-pretty text-ink-2" title="Not summarized yet: the abstract">
            {abstract}
          </p>
        </div>
      ) : null}
      <PaperLabelsRow paper={paper} stale={staleRowLabel(paper.analysis_outputs, ["labels"])} />
      <input
        ref={fileInput}
        type="file"
        accept="application/pdf,.pdf"
        className="hidden"
        aria-label="Choose a PDF file to upload"
        tabIndex={-1}
        onChange={(event) => {
          const file = event.target.files?.[0];
          // Allow choosing the same file again after a failure.
          event.target.value = "";
          if (file === undefined) return;
          setFileName(file.name);
          upload.reset();
          upload.mutate(file);
        }}
      />
    </header>
  );
}
