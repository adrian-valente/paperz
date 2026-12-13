/**
 * The reference page (`/papers/$paperId` of a paper that is not in the library): a distinct,
 * quiet layout in the Reading Room style. Strictly —
 *
 *   REFERENCE                             the eyebrow (the place of the paper)
 *   Deep Residual Learning …              the serif title
 *   K. He, X. Zhang, S. Ren +2           three authors, "+N" unfolds the full list inline
 *   2015 · CVPR                           year · venue on their own line
 *   [Add to library] [DOI] [arXiv] [… ]    one action row: Add to library (primary), the external
 *                                         links (DOI, arXiv, Semantic Scholar, the open-access
 *                                         PDF URL when known)
 *   Abstract …  [More]                   the abstract in the 19 px serif, clamped with "More";
 *                                         muted "No abstract available" when missing
 *   CITED BY IN YOUR LIBRARY             the library papers that cite it (citation-type chips,
 *                                         the context card with its reader link), reusing the
 *                                         paper page's `CitationsPanel`
 *
 * Nothing else is rendered and no other endpoint is requested (only the detail and
 * `citations?direction=in`): no TL;DR, summary, type, labels, notes, annotations, references,
 * analysis, processing or reader. Adding the paper switches the page to the library paper view
 * in place (`PaperPage`), with a short cross-fade and no layout jump: the header keeps the same
 * rows, so the eyebrow, title, authors, year · venue and action row do not move.
 */

import { useState } from "react";
import { ExternalLinkIcon } from "lucide-react";

import { AddToLibraryButton } from "@/components/papers/add-to-library";
import { AuthorList } from "@/components/papers/author-list";
import { CitationsPanel } from "@/components/papers/citations";
import { referenceLinks } from "@/components/papers/meta";
import { ACTION_BUTTON, LINK } from "@/components/papers/paper-ui";
import type { PaperDetail } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** The abstract in the 19 px serif, clamped to five lines with a "More" that unfolds it. */
function AbstractBlock({ abstract }: { abstract: string | null }) {
  const [expanded, setExpanded] = useState(false);
  const missing = abstract === null || abstract === "";
  return (
    <div className="relative mt-6">
      <span
        aria-hidden
        className="caps absolute top-[7px] -left-[76px] hidden w-14 text-right @min-[860px]/paper:block"
      >
        Abstract
      </span>
      {missing ? (
        <p className="font-serif text-lead text-pretty text-ink-2" data-testid="reference-abstract">
          No abstract available
        </p>
      ) : (
        <>
          <p
            className={cn("font-serif text-lead text-pretty text-ink-2", !expanded && "line-clamp-5")}
            data-testid="reference-abstract"
          >
            {abstract}
          </p>
          <button
            type="button"
            className={cn(LINK, "mt-1 text-[0.8125rem] font-[540]")}
            aria-expanded={expanded}
            onClick={() => setExpanded((value) => !value)}
          >
            {expanded ? "Show less" : "More"}
          </button>
        </>
      )}
    </div>
  );
}

export function ReferencePageContent({
  paper,
  onAdded,
}: {
  paper: PaperDetail;
  /** Called once the paper is in the library (the page switches to the library view). */
  onAdded?: () => void;
}) {
  const yearVenue = [paper.year, paper.venue].filter((part) => part != null && part !== "").join(" · ");
  const links = referenceLinks(paper);
  return (
    <>
      <header className="flex flex-col">
        <p className="flex h-[18px] items-center text-[0.8125rem] leading-[18px] text-ink-2">
          <span className="caps">Reference</span>
        </p>
        <h1 className="mt-3 font-serif text-page font-semibold tracking-[-0.012em] text-balance text-ink @min-[860px]/paper:text-title">
          {paper.title ?? "(untitled)"}
        </h1>
        <AuthorList authors={paper.authors} />
        {yearVenue !== "" && (
          <p className="mt-1 text-[0.8125rem] leading-[18px] text-ink-2" data-testid="paper-year-venue">
            {yearVenue}
          </p>
        )}
        <div className="mt-5 flex flex-wrap items-center gap-2" data-testid="reference-actions">
          <AddToLibraryButton paperId={paper.id} onAdded={onAdded} />
          {links.map((link) => (
            <Button key={link.url} asChild variant="outline" className={ACTION_BUTTON}>
              <a href={link.url} target="_blank" rel="noreferrer">
                <ExternalLinkIcon aria-hidden />
                {link.label}
              </a>
            </Button>
          ))}
        </div>
      </header>
      <AbstractBlock abstract={paper.abstract ?? null} />
      <section aria-labelledby="reference-cited-by" className="mt-10">
        <h2 id="reference-cited-by" className="caps">
          Cited by in your library
        </h2>
        <div className="mt-2">
          <CitationsPanel paper={paper} direction="in" />
        </div>
      </section>
    </>
  );
}
