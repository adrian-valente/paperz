/**
 * Paper page (`/papers/$paperId`; sprint 5 "Reading Room", slides 04, 05, 13): one column that
 * unfolds only where you ask.
 *
 * - The essentials header (A2, `PaperHeader`): type, title, authors, year · venue, the action row
 *   (Read, Graph, Note, More), the quiet status line (A4), the TL;DR and the labels.
 * - The disclosure stack (A3, `PaperStack`): Reading, Yours and Record rows with live previews,
 *   remembered open per paper.
 * - J / K step through the list the user came from (`paper-list-context.ts`); there is no
 *   on-screen previous / next control. The back link returns to that list (default: the library).
 * - Live: one SSE subscription (`usePaperLive`) refreshes the detail on queue events and gives the
 *   running analyze sub-step; refetches update the rows in place, never collapsing an open row.
 *
 * The page is a container (`@container/paper`): from 860 px of content width the column is the
 * deck's 700 px with the TL;DR label in the margin and the 31 px title; below, the column fills
 * the window (32 px sides in the narrow window, the shell's padding) and a 28 px title (slide 13). In the narrow window the back link
 * sits in the shell's top bar, next to the sidebar button (`useShell().topBarSlot`).
 */

import { useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Link, useParams, useRouter } from "@tanstack/react-router";
import { ChevronLeftIcon } from "lucide-react";

import { useShell } from "@/components/layout/shell-context";
import { PaperHeader } from "@/components/papers/paper-header";
import { readPaperListContext, usePaperListKeys } from "@/components/papers/paper-list-context";
import { LINK, setDisclosureRowOpen } from "@/components/papers/paper-ui";
import { PaperStack } from "@/components/papers/paper-stack";
import { usePaperLive } from "@/components/papers/use-paper-live";
import { ApiRequestError, usePaper, type PaperDetail } from "@/components/papers/use-papers";
import { SkeletonDisclosureGroup, SkeletonPaperHeader } from "@/components/primitives/skeletons";

/** "‹ All papers": back to the list the paper was opened from. */
function BackLink({ paperId }: { paperId: string }) {
  const router = useRouter();
  const context = readPaperListContext();
  // The recorded list, unless it is this paper's own references (opened from here).
  const fromList =
    context !== null && context.ids.includes(paperId) && context.href !== `/papers/${paperId}` ? context : null;
  const className =
    "inline-flex h-[30px] max-w-80 items-center gap-1 rounded-sm pr-2 pl-1 text-[0.84375rem] text-ink-2 outline-none hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60";
  if (fromList === null) {
    return (
      <Link to="/library" className={className}>
        <ChevronLeftIcon aria-hidden className="size-4 shrink-0" />
        All papers
      </Link>
    );
  }
  return (
    <a
      href={fromList.href}
      className={className}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
        event.preventDefault();
        void router.navigate({ href: fromList.href });
      }}
    >
      <ChevronLeftIcon aria-hidden className="size-4 shrink-0" />
      <span className="truncate">{fromList.label}</span>
    </a>
  );
}

function PaperContent({ paper }: { paper: PaperDetail }) {
  const live = usePaperLive(paper.id, paper.queue ?? null);
  const [noteRequest, setNoteRequest] = useState(0);
  return (
    <>
      <PaperHeader
        paper={paper}
        substep={live.substep}
        onNote={() => {
          setDisclosureRowOpen("notes", true, { scroll: true });
          setNoteRequest((value) => value + 1);
        }}
      />
      <PaperStack paper={paper} substep={live.substep} noteRequest={noteRequest} />
    </>
  );
}

function Column({ paperId, children }: { paperId: string; children: ReactNode }) {
  const { topBarSlot } = useShell();
  return (
    <section className="@container/paper flex flex-col" aria-label="Paper">
      {topBarSlot !== null ? (
        createPortal(<BackLink paperId={paperId} />, topBarSlot)
      ) : (
        <div className="flex h-13 items-center px-5">
          <BackLink paperId={paperId} />
        </div>
      )}
      <div data-flip-scope className="mx-auto w-full max-w-(--width-column) pt-3 pb-16">
        {children}
      </div>
    </section>
  );
}

export function PaperPage() {
  const { paperId } = useParams({ from: "/papers/$paperId" });
  const query = usePaper(paperId);
  usePaperListKeys(paperId);

  if (query.isPending) {
    return (
      <Column paperId={paperId}>
        <h1 className="sr-only">Paper</h1>
        <SkeletonPaperHeader />
        <div className="mt-7">
          <SkeletonDisclosureGroup rows={4} />
        </div>
      </Column>
    );
  }
  if (query.isError) {
    const notFound = query.error instanceof ApiRequestError && query.error.status === 404;
    return (
      <Column paperId={paperId}>
        <h1 className="font-serif text-page font-semibold text-ink">{notFound ? "Paper not found" : "Could not load the paper"}</h1>
        <p role="alert" className="mt-3 text-[0.90625rem] text-ink-2">
          {notFound ? (
            <>
              No paper with id <code className="font-mono text-[0.8125rem]">{paperId}</code> exists in this library.
            </>
          ) : (
            query.error.message
          )}
        </p>
        <p className="mt-4 text-[0.90625rem]">
          <Link to="/library" className={LINK}>
            Back to the library
          </Link>
        </p>
      </Column>
    );
  }

  return (
    <Column paperId={paperId}>
      <PaperContent key={query.data.id} paper={query.data} />
    </Column>
  );
}
