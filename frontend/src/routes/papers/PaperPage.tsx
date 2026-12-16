/**
 * Paper page (`/papers/$paperId`; "Reading Room", slides 04, 05, 13): one column that
 * unfolds only where you ask.
 *
 * - A paper in the library renders the essentials header (A2, `PaperHeader`): type, title,
 *   authors, year · venue, the action row (Read, Graph, Note, More), the quiet status line
 *   (A4), the TL;DR and the labels — and the disclosure stack (A3, `PaperStack`) below.
 * - A paper that is not in the library (a reference) renders the strict reference page
 *   (`ReferencePageContent`): eyebrow "Reference", title, authors, year · venue, the action row
 *   with Add to library and the external links, the abstract, and Cited by in your library.
 *   Adding it switches to the library paper view in place (the detail cache is updated from
 *   the response), with a short cross-fade and no layout jump; the toast lives here so it
 *   survives the switch.
 * - J / K step through the list the user came from (`paper-list-context.ts`); there is no
 *   on-screen previous / next control. The back link returns to that list (default: the library).
 * - Live: one SSE subscription (`usePaperLive`) refreshes the detail on queue events and gives the
 *   running analyze sub-step; refetches update the rows in place, never collapsing an open row.
 *
 * The page is a container (`@container/paper`): from 860 px of content width the column is the
 * deck's 700 px with the TL;DR label in the margin and the 31 px title; below, the column fills
 * the window (32 px sides in the narrow window, the shell's padding) and a 28 px title (slide 13).
 * The back link sits at the content area's top-left corner, in the narrow window in the shell's top
 * bar next to the sidebar button (`PageBackBar`, the same place on every page that has one).
 */

import { useState, type ReactNode } from "react";
import { Link, useParams, useRouter } from "@tanstack/react-router";

import { AskChatButton } from "@/components/chat/chat-panel";
import { BACK_LINK_CLASS, BackLinkLabel, PageBackBar } from "@/components/layout/back-link";
import { useLiveEvent } from "@/components/layout/live-events";
import { PaperHeader } from "@/components/papers/paper-header";
import { readPaperListContext, usePaperListKeys } from "@/components/papers/paper-list-context";
import { LINK, setDisclosureRowOpen } from "@/components/papers/paper-ui";
import { PaperStack } from "@/components/papers/paper-stack";
import { LINK_TOAST_MS, useToast, type PaperToast } from "@/components/papers/use-paper-toast";
import { ReferencePageContent } from "@/components/papers/reference-page";
import { usePaperLive } from "@/components/papers/use-paper-live";
import { ApiRequestError, usePaper, type PaperDetail } from "@/components/papers/use-papers";
import { SkeletonDisclosureGroup, SkeletonPaperHeader } from "@/components/primitives/skeletons";

/** The toast after "Add to library": "Now in your library · Follow on Activity". */
function addedToLibraryToast(): ReactNode {
  return (
    <>
      Now in your library
      {" · "}
      <Link to="/queue" className={LINK}>
        Follow on Activity
      </Link>
    </>
  );
}

/** "‹ Library": back to the list the paper was opened from (the library without one). */
function BackLink({ paperId }: { paperId: string }) {
  const router = useRouter();
  const context = readPaperListContext();
  // The recorded list, unless it is this paper's own references (opened from here).
  const fromList =
    context !== null && context.ids.includes(paperId) && context.href !== `/papers/${paperId}` ? context : null;
  if (fromList === null) {
    return (
      <Link to="/library" className={BACK_LINK_CLASS}>
        <BackLinkLabel>Library</BackLinkLabel>
      </Link>
    );
  }
  return (
    <a
      href={fromList.href}
      className={BACK_LINK_CLASS}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
        event.preventDefault();
        void router.navigate({ href: fromList.href });
      }}
    >
      <BackLinkLabel>{fromList.label}</BackLinkLabel>
    </a>
  );
}

function PaperContent({ paper, toast }: { paper: PaperDetail; toast: PaperToast }) {
  const live = usePaperLive(paper.id, paper.queue ?? null);
  const [noteRequest, setNoteRequest] = useState(0);
  return (
    <>
      <PaperHeader
        paper={paper}
        substep={live.substep}
        toast={toast}
        onNote={() => {
          setDisclosureRowOpen("notes", true, { scroll: true });
          setNoteRequest((value) => value + 1);
        }}
      />
      <PaperStack paper={paper} substep={live.substep} noteRequest={noteRequest} />
    </>
  );
}

function Column({ paperId, toast, children }: { paperId: string; toast: ReactNode; children: ReactNode }) {
  return (
    <section className="@container/paper flex flex-col" aria-label="Paper">
      <PageBackBar>
        <BackLink paperId={paperId} />
        {/* The chat entry point of the paper page: opens the panel in this paper's scope. */}
        <AskChatButton paperId={paperId} className="ml-2" />
      </PageBackBar>
      <div data-flip-scope className="mx-auto w-full max-w-(--width-column) pt-3 pb-16">
        {children}
      </div>
      {toast}
    </section>
  );
}

export function PaperPage() {
  const { paperId } = useParams({ from: "/papers/$paperId" });
  const query = usePaper(paperId);
  usePaperListKeys(paperId);
  // A `paper.deleted` SSE event (or the detail's 404 once it refetches) switches this tab to the
  // calm deleted state — never a crash or an error toast.
  const [deleted, setDeleted] = useState(false);
  useLiveEvent((event) => {
    if (event.type === "paper.deleted" && event.paper_id === paperId) setDeleted(true);
  });
  // The toast lives here, above the library/reference switch, so "Now in your library" survives
  // the reference page becoming the paper page in place.
  const toast = useToast();

  if (query.isPending) {
    return (
      <Column paperId={paperId} toast={toast.element}>
        <h1 className="sr-only">Paper</h1>
        <SkeletonPaperHeader />
        <div className="mt-7">
          <SkeletonDisclosureGroup rows={4} />
        </div>
      </Column>
    );
  }
  if (deleted || (query.isError && query.error instanceof ApiRequestError && query.error.status === 404)) {
    // The paper was deleted (in this tab via SSE, or it is simply gone: the detail answers 404).
    return (
      <Column paperId={paperId} toast={toast.element}>
        <div data-testid="paper-deleted">
          <h1 className="font-serif text-page font-semibold text-ink">This paper was deleted</h1>
          <p className="mt-3 text-[0.90625rem] text-ink-2">
            It was removed from your library, with its PDF, analysis, labels, notes and annotations.
          </p>
          <p className="mt-4 text-[0.90625rem]">
            <Link to="/library" className={LINK}>
              Back to the library
            </Link>
          </p>
        </div>
      </Column>
    );
  }
  if (query.isError) {
    return (
      <Column paperId={paperId} toast={toast.element}>
        <h1 className="font-serif text-page font-semibold text-ink">Could not load the paper</h1>
        <p role="alert" className="mt-3 text-[0.90625rem] text-ink-2">
          {query.error.message}
        </p>
        <p className="mt-4 text-[0.90625rem]">
          <Link to="/library" className={LINK}>
            Back to the library
          </Link>
        </p>
      </Column>
    );
  }

  const paper = query.data;
  return (
    <Column paperId={paperId} toast={toast.element}>
      {paper.in_library ? (
        <div key="library" className="fade-in-once">
          <PaperContent key={paper.id} paper={paper} toast={toast} />
        </div>
      ) : (
        <div key="reference" className="fade-in-once">
          <ReferencePageContent
            paper={paper}
            onAdded={() => toast.show(addedToLibraryToast(), LINK_TOAST_MS)}
          />
        </div>
      )}
    </Column>
  );
}
