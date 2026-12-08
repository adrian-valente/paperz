/**
 * The essentials header of the paper page (A2, slides 04, 13, with the 2026-12-07 decisions):
 *
 *   ● Method · Seed                       eyebrow: the type (and the Seed mark) only
 *   BERT: Pre-training of Deep …          the serif title
 *   J. Devlin, Ming-Wei Chang, Kenton Lee +3      three authors, "+N" unfolds the full list inline
 *   2019 · North American Chapter …       year · venue on their own line, below the authors
 *   [Read] [Graph] [Note] […]             one action row
 *   ◔ Analyzing · summary, step 2 of 7    the status line, only while something runs or failed
 *   TL;DR  The paper introduces …          the TL;DR in the 19 px serif
 *   TOPICS chip chip  + Add               the labels
 *
 * Nothing else on arrival; everything else is the disclosure stack below. No previous / next
 * control: J / K are keyboard shortcuts (see `paper-list-context.ts`).
 */

import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { SproutIcon } from "lucide-react";

import { staleRowLabel } from "@/components/papers/analysis";
import { PaperLabelsRow } from "@/components/papers/labels-section";
import { PaperActions } from "@/components/papers/paper-actions";
import { PaperStatusLine, type PaperLocalActivity } from "@/components/papers/paper-status-line";
import { LINK } from "@/components/papers/paper-ui";
import type { ReprocessSteps } from "@/components/papers/reprocess-menu";
import { useMakeSeed, useReprocessPaper, useUploadPdf, type PaperDetail } from "@/components/papers/use-papers";
import { TypeTag } from "@/components/primitives/type-tag";
import { cn } from "@/lib/utils";

/** How many authors show before "+N". */
export const SHOWN_AUTHORS = 3;
const TOAST_MS = 2400;
/** A toast with a link stays longer (time to reach it). */
const LINK_TOAST_MS = 6000;

interface ToastState {
  content: ReactNode;
  ms: number;
}

/** The toast after "Make seed": "Now a seed · N references queued · Follow on Activity". */
function seededToast(referencesQueued: number): ReactNode {
  const queued =
    referencesQueued > 0 ? `${referencesQueued} ${referencesQueued === 1 ? "reference" : "references"} queued` : null;
  return (
    <>
      Now a seed
      {queued !== null && <> · {queued}</>}
      {" · "}
      <Link to="/queue" className={LINK}>
        Follow on Activity
      </Link>
    </>
  );
}

function Sep() {
  return (
    <span aria-hidden className="text-ink-3">
      ·
    </span>
  );
}

/** Three authors, then "+N" that unfolds the full list inline (and "Show less"). */
function AuthorList({ authors }: { authors: PaperDetail["authors"] }) {
  const [expanded, setExpanded] = useState(false);
  if (authors.length === 0) {
    return <p className="mt-2.5 text-[0.90625rem] leading-[21px] text-ink-2">No authors recorded</p>;
  }
  const hidden = authors.length - SHOWN_AUTHORS;
  const shown = expanded || hidden <= 0 ? authors : authors.slice(0, SHOWN_AUTHORS);
  return (
    <p className="mt-2.5 text-[0.90625rem] leading-[21px] text-ink-2" data-testid="paper-authors">
      {shown.map((author) => author.name).join(", ")}
      {hidden > 0 && (
        <>
          {" "}
          <button
            type="button"
            className={cn(LINK, "font-[560]")}
            aria-expanded={expanded}
            aria-label={expanded ? "Show fewer authors" : `Show all ${authors.length} authors`}
            onClick={() => setExpanded((value) => !value)}
          >
            {expanded ? "Show less" : `+${hidden}`}
          </button>
        </>
      )}
    </p>
  );
}

/** A short confirmation at the bottom of the window (fixed: it never moves the page). While the
 * pointer or the focus is in it, `onHold(true)` keeps it up (a link inside stays reachable). */
function Toast({ message, onHold }: { message: ReactNode; onHold: (held: boolean) => void }) {
  return (
    <div
      role="status"
      onPointerEnter={() => onHold(true)}
      onPointerLeave={() => onHold(false)}
      onFocus={() => onHold(true)}
      onBlur={() => onHold(false)}
      className="fixed right-4 bottom-4 z-50 rounded-md bg-surface px-3 py-2 text-sm text-ink shadow-md"
    >
      {message}
    </div>
  );
}

export function PaperHeader({
  paper,
  substep,
  onNote,
}: {
  paper: PaperDetail;
  /** The running analyze sub-step (live, `usePaperLive`). */
  substep: string | null;
  onNote: () => void;
}) {
  const reprocess = useReprocessPaper(paper.id);
  const upload = useUploadPdf(paper.id);
  const makeSeed = useMakeSeed(paper.id);
  const fileInput = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);
  const [toastHeld, setToastHeld] = useState(false);
  const showToast = (content: ReactNode, ms = TOAST_MS) => setToast({ content, ms });

  useEffect(() => {
    if (toast === null || toastHeld) return;
    const timer = setTimeout(() => setToast(null), toast.ms);
    return () => clearTimeout(timer);
  }, [toast, toastHeld]);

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
        <TypeTag type={paper.classification?.primary ?? null} className="text-[0.8125rem] font-[540] text-ink" />
        {paper.is_seed && (
          <>
            <Sep />
            <span className="inline-flex items-center gap-1 text-accent-text" title="A seed: added to the library by hand">
              <SproutIcon aria-hidden className="size-3.5" />
              Seed
            </span>
          </>
        )}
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
          const done = () => showToast(`Copied ${key}`);
          const failed = () => showToast("Could not copy the citation key");
          if (navigator.clipboard === undefined) failed();
          else navigator.clipboard.writeText(key).then(done, failed);
        }}
        seed={{
          onConfirm: () =>
            makeSeed.mutateAsync().then(({ references_queued }) => {
              showToast(seededToast(references_queued), LINK_TOAST_MS);
            }),
          pending: makeSeed.isPending,
          error: makeSeed.isError ? makeSeed.error.message : null,
          reset: () => makeSeed.reset(),
        }}
      />
      <PaperStatusLine paper={paper} substep={substep} local={local} onPickPdf={pickPdf} />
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
      {toast !== null && <Toast message={toast.content} onHold={setToastHeld} />}
    </header>
  );
}
