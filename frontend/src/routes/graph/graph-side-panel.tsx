/**
 * The selected paper's sheet (A9, slide 06; inventory GR7): a floating card at the top right of
 * the canvas (a bottom sheet under 900 px), not modal, so the canvas stays interactive and
 * tapping another node just changes the paper.
 *
 * A library paper shows the type tag, the serif title, the authors (first 3, then "et al. (N)",
 * from `GET /papers/{id}`), year · venue and the in-library citation count, the TL;DR, Open
 * paper / Read / Center here, and — next to the ego centre — how the centre and the paper cite
 * each other (types from the graph edge, the first context from the centre's citations,
 * "Read at p. N").
 *
 * A reference node (a paper not in the library) gets the quiet sheet: the "Reference" eyebrow,
 * the serif title, three authors + "et al.", the year, "Not in your library", and **Open** (its
 * reference page) with **Add to library** — no TL;DR, no type, no citation relation. Adding it
 * flips the sheet to the library form in place (the detail cache is updated from the
 * response).
 *
 * Built on the `SideSheet` primitive (floating; docked to the bottom under 900 px), with outside
 * interactions left to the canvas and the focus left where it is.
 *
 * Opening the paper (its title, Open, Enter) records the graph's papers for the paper page's
 * J / K and back link (`onOpenPaper`).
 *
 * Keys while it is open: Esc closes; Enter opens the paper and C centres the graph on it, unless
 * the focus is in a control.
 */

import { useCallback, useEffect } from "react";
import { Link, useNavigate } from "@tanstack/react-router";
import { BookOpenText, Crosshair, ExternalLink } from "lucide-react";

import { AddToLibraryButton } from "@/components/papers/add-to-library";
import { SideSheet } from "@/components/primitives/side-sheet";
import { TypeTag } from "@/components/primitives/type-tag";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { isPaperLinkTarget } from "@/components/papers/paper-list-context";
import { useCachedPaperDetail, usePaper } from "@/components/papers/use-papers";
import { hasStoredPdf } from "@/components/reader/pdf-source";
import { Button } from "@/components/ui/button";
import { formatAuthorsShort } from "@/graph/authors";
import { citationTypeLabel } from "@/graph/citation-type-colors";
import { citationTypeCssColor } from "@/graph/graph-palette";
import { shortTitle, type GraphNode } from "@/graph/mapping";
import { useRelationContext, type CenterRelation } from "@/routes/graph/use-center-relation";
import { useMediaQuery } from "@/components/layout/use-media-query";

/** Below this width the sheet docks to the bottom of the window (slide 13). */
const BOTTOM_SHEET_QUERY = "(max-width: 899px)";

function isEditableTarget(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    target.closest("input, textarea, select, button, a, [contenteditable=true], [role=combobox], [role=option]") != null
  );
}

function RelationBlock({
  centerId,
  centerTitle,
  node,
  relation,
}: {
  centerId: string;
  centerTitle: string | null;
  node: GraphNode;
  relation: CenterRelation;
}) {
  const { context, isPending } = useRelationContext(centerId, node.id, relation);
  const centerName = shortTitle(centerTitle);
  return (
    <section aria-label="Citation" className="flex flex-col gap-2.5 border-t border-line px-[22px] pt-4 pb-1">
      <h3 className="caps">{relation.kind === "reference" ? `How ${centerName} cites it` : `How it cites ${centerName}`}</h3>
      <ul className="flex flex-wrap gap-1.5">
        {relation.types.length === 0 ? (
          <li className="text-xs text-ink-2">Not classified yet</li>
        ) : (
          relation.types.map((key) => (
            <li
              key={key}
              className="inline-flex h-[22px] items-center gap-1.5 rounded-full bg-surface-2 px-2 text-xs font-[560] text-ink"
            >
              <span aria-hidden className="h-[2.5px] w-2.5 rounded-full" style={{ backgroundColor: citationTypeCssColor(key) }} />
              {citationTypeLabel(key)}
            </li>
          ))
        )}
      </ul>
      {isPending ? (
        <SkeletonBlock className="h-16 w-full" />
      ) : context != null ? (
        <>
          <p className="line-clamp-4 font-serif text-[0.90625rem] leading-[1.4375rem] text-ink-2">{context.sentence}</p>
          {context.page != null && (
            <Link
              to="/papers/$paperId/read"
              params={{ paperId: context.paperId }}
              search={{ page: context.page, q: context.sentence.slice(0, 200) }}
              className="self-start text-sm font-[560] text-accent-text underline-offset-2 hover:underline"
            >
              Read at p. {context.page}
            </Link>
          )}
        </>
      ) : null}
    </section>
  );
}

/** The quiet sheet of a reference node: title, authors, year, "Not in your library", Open and
 * Add to library — no TL;DR, no type, no citation relation. */
function ReferenceSheetBody({ node }: { node: GraphNode }) {
  return (
    <>
      <div className="flex flex-wrap gap-2 px-[22px] pt-4 pb-4">
        <Button size="sm" variant="outline" asChild>
          <Link to="/papers/$paperId" params={{ paperId: node.id }}>
            <ExternalLink aria-hidden />
            Open
          </Link>
        </Button>
        <AddToLibraryButton paperId={node.id} size="sm" />
      </div>
      <p className="mx-[22px] mt-3 border-t border-line pt-3 text-xs text-ink-2">Esc closes · ↵ opens</p>
    </>
  );
}

export function GraphSidePanel({
  node,
  centerId,
  centerTitle,
  relation,
  onClose,
  onOpenPaper,
  onSheetElement,
}: {
  node: GraphNode;
  /** The ego centre (null in library scope). */
  centerId: string | null;
  centerTitle: string | null;
  /** How the centre and this paper cite each other (null: no direct edge, or it is the centre). */
  relation: CenterRelation | null;
  onClose: () => void;
  /** Called before a paper (or its reader) is opened from the sheet. */
  onOpenPaper: () => void;
  /** Receives the sheet's element while it is open (the canvas keeps the graph clear of it). */
  onSheetElement?: (element: HTMLElement | null) => void;
}) {
  const paper = usePaper(node.id);
  // After "Add to library" the detail cache says the paper is in the library: the sheet flips to
  // the library form in place.
  const cachedInLibrary = useCachedPaperDetail(node.id).data?.in_library;
  const inLibrary = cachedInLibrary ?? node.in_library;
  const navigate = useNavigate();
  const bottom = useMediaQuery(BOTTOM_SHEET_QUERY);
  const tldr = paper.data?.summary?.tldr ?? null;
  const authorsText = formatAuthorsShort(paper.data?.authors ?? []);
  const venue = paper.data?.venue ?? null;
  const metaParts = [node.year != null ? String(node.year) : null, venue].filter((part) => part != null);
  const canRead = paper.data != null && hasStoredPdf(paper.data);
  const bodyRef = useCallback(
    (element: HTMLDivElement | null) => onSheetElement?.(element?.closest<HTMLElement>("[role='dialog']") ?? null),
    [onSheetElement],
  );

  // Enter opens the paper, C centres the graph on it (not while a control has the focus).
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || isEditableTarget(event.target)) return;
      if (event.key === "Enter") {
        event.preventDefault();
        onOpenPaper();
        void navigate({ to: "/papers/$paperId", params: { paperId: node.id } });
      } else if ((event.key === "c" || event.key === "C") && inLibrary) {
        if (node.id === centerId) return;
        event.preventDefault();
        void navigate({ to: "/graph", search: { center: node.id, hops: 1 } });
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [navigate, node.id, centerId, onOpenPaper, inLibrary]);

  return (
    <SideSheet
      open
      onOpenChange={(open) => !open && onClose()}
      side={bottom ? "bottom" : "right"}
      // The canvas decides: a tap on another node changes the paper, on the background closes.
      onInteractOutside={(event) => event.preventDefault()}
      // Keep the focus where it is (the canvas walk, a capsule control).
      onOpenAutoFocus={(event) => event.preventDefault()}
      onClickCapture={(event) => {
        if (isPaperLinkTarget(event.target)) onOpenPaper();
      }}
      closeLabel="Close panel"
      testId="graph-sheet"
      className="pb-4"
      eyebrow={
        inLibrary ? (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <TypeTag type={node.primary_type} full />
            {node.status === "needs_pdf" && <span className="text-xs text-amber-ink">Needs PDF</span>}
          </div>
        ) : (
          <span className="caps">Reference</span>
        )
      }
      title={
        <Link
          to="/papers/$paperId"
          params={{ paperId: node.id }}
          className="underline-offset-[3px] outline-none hover:underline focus-visible:underline"
        >
          {node.title ?? "(untitled)"}
        </Link>
      }
      description={
        <div className="flex flex-col gap-0.5">
          <span className="sr-only">Authors</span>
          {paper.isPending ? (
            <SkeletonBlock className="my-0.5 h-4 w-3/4" />
          ) : (
            <p className="line-clamp-2">{authorsText ?? "No authors listed."}</p>
          )}
          {inLibrary ? (
            <p>
              {metaParts.join(" · ")}
              {metaParts.length > 0 && " · "}
              cited by {node.in_library_citations} in library
            </p>
          ) : (
            <>
              {node.year != null && <p>{node.year}</p>}
              <p className="text-ink-2">Not in your library</p>
            </>
          )}
        </div>
      }
    >
      {inLibrary ? (
        <>
          <div ref={bodyRef} className="px-[22px] pt-4">
            <span className="sr-only">TL;DR</span>
            {paper.isPending ? (
              <div className="flex flex-col gap-2" role="status" aria-label="Loading the summary">
                <SkeletonBlock className="h-4 w-full" />
                <SkeletonBlock className="h-4 w-full" />
                <SkeletonBlock className="h-4 w-2/3" />
              </div>
            ) : tldr != null ? (
              <p className="font-serif text-reading text-ink">{tldr}</p>
            ) : (
              <p className="text-sm text-ink-2">No summary yet.</p>
            )}
          </div>

          <div className="flex flex-wrap gap-2 px-[22px] pt-4 pb-4">
            <Button size="sm" asChild>
              <Link to="/papers/$paperId" params={{ paperId: node.id }}>
                <ExternalLink aria-hidden />
                Open paper
              </Link>
            </Button>
            {canRead && (
              <Button size="sm" variant="outline" asChild>
                <Link to="/papers/$paperId/read" params={{ paperId: node.id }}>
                  <BookOpenText aria-hidden />
                  Read
                </Link>
              </Button>
            )}
            {node.id !== centerId && (
              <Button size="sm" variant="outline" asChild>
                <Link to="/graph" search={{ center: node.id, hops: 1 }}>
                  <Crosshair aria-hidden />
                  Center here
                </Link>
              </Button>
            )}
          </div>

          {relation != null && centerId != null && (
            <RelationBlock centerId={centerId} centerTitle={centerTitle} node={node} relation={relation} />
          )}

          <p className="mx-[22px] mt-3 border-t border-line pt-3 text-xs text-ink-2">
            Esc closes · ↵ opens{node.id !== centerId ? " · C centers here" : ""}
          </p>
        </>
      ) : (
        <div ref={bodyRef}>
          <ReferenceSheetBody node={node} />
        </div>
      )}
    </SideSheet>
  );
}
