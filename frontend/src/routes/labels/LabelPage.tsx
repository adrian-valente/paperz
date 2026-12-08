/**
 * Label page (`/labels/$labelId`; sprint 5 A7, slide 09): a page you read.
 *
 * - The header (`LabelHeader`): pool and creator, the serif title, aliases and description, one
 *   quiet meta line, one action row (the build action and the More menu with every other tool),
 *   the live status line of a build.
 * - The review as an article (`ReviewSection`): the essay with author–year citations and their
 *   cards; the Markdown editor in its place while editing; the states without a review.
 * - Below, one disclosure row away: the label's papers (the library's rows, J/K list context) and
 *   the revision history (diff, restore), both remembered open per label.
 *
 * Live: the shared stream refreshes the page, its revisions and papers (`lib/events.ts`); a build
 * in progress shows in the header's status line; a new revision is swapped in place.
 *
 * The column is the deck's 640 px reading measure (`rr-col` of slide 09); the page is a container
 * (`@container/label`) so the title and the table of contents follow the room the page has. The
 * back link sits where every page has it (`PageBackBar`), in the narrow window in the top bar.
 */

import { useMemo, useState, type ReactNode } from "react";
import { Link, useParams } from "@tanstack/react-router";
import { HistoryIcon, ListIcon } from "lucide-react";

import { BACK_LINK_CLASS, BackLinkLabel, PageBackBar } from "@/components/layout/back-link";
import { LabelHeader } from "@/components/labels/label-header";
import { LabelPapersList } from "@/components/labels/label-papers";
import { papersPreview, sortLabelPapers } from "@/components/labels/label-papers-model";
import {
  labelPaperEntries,
  useLabelDetail,
  useLabelDetailPapers,
  useLabelPools,
  useLoadAllLabelPapers,
  usePoolLabels,
  type LabelOut,
} from "@/components/labels/use-labels";
import { ApiRequestError } from "@/components/papers/use-papers";
import { LINK, setDisclosureRowOpen, SMALL_BUTTON } from "@/components/papers/paper-ui";
import { DisclosureRow } from "@/components/primitives/disclosure-row";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { papersByCitationKey } from "@/components/reviews/citations";
import { ReviewArticleSkeleton } from "@/components/reviews/review-article";
import { ReviewSection } from "@/components/reviews/review-section";
import { RevisionsPanel } from "@/components/reviews/revisions-panel";
import { revisionPreview } from "@/components/reviews/revision-format";
import { useReviewPage, useReviewRevisions } from "@/components/reviews/use-reviews";
import { Button } from "@/components/ui/button";
import { prefersReducedMotion } from "@/lib/motion";

/** "‹ All labels". */
function BackLink() {
  return (
    <Link to="/labels" className={BACK_LINK_CLASS}>
      <BackLinkLabel>All labels</BackLinkLabel>
    </Link>
  );
}

function Column({ children }: { children: ReactNode }) {
  return (
    <section className="@container/label flex flex-col" aria-label="Label">
      <PageBackBar>
        <BackLink />
      </PageBackBar>
      <div data-flip-scope className="mx-auto w-full max-w-[40rem] pt-3 pb-16">
        {children}
      </div>
    </section>
  );
}

/** The header's shape while the label loads. */
function LabelSkeleton() {
  return (
    <div className="flex flex-col">
      <div role="status" aria-label="Loading the label" aria-busy className="flex flex-col motion-safe:animate-pulse">
        <SkeletonBlock className="h-5 w-40" />
        <SkeletonBlock className="mt-4 h-8 w-80 max-w-full" />
        <SkeletonBlock className="mt-3 h-3.5 w-64 max-w-full" />
        <SkeletonBlock className="mt-4 h-3 w-56" />
        <SkeletonBlock className="mt-[18px] h-8 w-44" />
      </div>
      <div className="mt-[54px]">
        <ReviewArticleSkeleton />
      </div>
    </div>
  );
}

/** The rows below the article: the papers and the revision history. */
function LabelStack({ label, detail }: { label: LabelOut; detail: ReturnType<typeof useLabelDetail> }) {
  const rows = useLabelDetailPapers(detail);
  const entries = useMemo(() => sortLabelPapers(labelPaperEntries(rows)), [rows]);
  const page = useReviewPage(label.id);
  const revisions = useReviewRevisions(label.id);
  const revisionItems = revisions.data?.pages.flatMap((p) => p.items) ?? [];
  const latest = revisionItems[0];
  const showHistory = page.data !== undefined && (page.data.has_page || revisionItems.length > 0);
  const scope = `label:${label.id}`;

  return (
    <div className="mt-8 overflow-clip rounded-lg bg-surface shadow-sm [&>*+*]:border-t [&>*+*]:border-line">
      <DisclosureRow
        id="papers"
        rememberScope={scope}
        headingLevel={2}
        icon={<ListIcon />}
        title="Papers"
        preview={entries.length > 0 ? papersPreview(entries) : detail.isPending ? "" : "No papers yet"}
        count={label.paper_count}
        panelVariant="wide"
      >
        <LabelPapersList
          label={label}
          entries={entries}
          hasNextPage={detail.hasNextPage}
          isFetchingNextPage={detail.isFetchingNextPage}
          nextPageError={detail.isFetchNextPageError}
          fetchNextPage={() => void detail.fetchNextPage()}
        />
      </DisclosureRow>
      {showHistory && page.data !== undefined && (
        <DisclosureRow
          id="revisions"
          rememberScope={scope}
          headingLevel={2}
          icon={<HistoryIcon />}
          title="Revision history"
          preview={latest !== undefined ? revisionPreview(latest) : "No revisions yet"}
          count={revisions.hasNextPage ? `${revisionItems.length}+` : revisionItems.length}
        >
          <RevisionsPanel labelId={label.id} currentPage={page.data} />
        </DisclosureRow>
      )}
    </div>
  );
}

function LabelContent({ label, detail }: { label: LabelOut; detail: ReturnType<typeof useLabelDetail> }) {
  const pools = useLabelPools(true);
  const pool = pools.data?.find((candidate) => candidate.id === label.pool_id);
  const poolLabels = usePoolLabels(label.pool_id, { enabled: label.merged_into != null });
  const mergedInto = poolLabels.data?.find((candidate) => candidate.id === label.merged_into) ?? null;
  const [editing, setEditing] = useState(false);
  const rows = useLabelDetailPapers(detail);
  const citationLookup = useMemo(() => papersByCitationKey(rows.map((row) => row.paper)), [rows]);

  return (
    <>
      <LabelHeader
        label={label}
        pool={pool}
        mergedInto={mergedInto}
        onEditReview={() => {
          setEditing(true);
          // Read far down the review: bring its top (the editor) back into view.
          const review = document.getElementById("review");
          if (review !== null && review.getBoundingClientRect().top < 0) {
            review.scrollIntoView({ block: "start", behavior: prefersReducedMotion() ? "auto" : "smooth" });
          }
        }}
        onShowHistory={() => {
          setDisclosureRowOpen("revisions", true, { scroll: true, focusHeader: true });
        }}
      />
      <div className="mt-6">
        <ReviewSection
          labelId={label.id}
          papers={citationLookup}
          paperCount={label.paper_count}
          editing={editing}
          onEditingChange={setEditing}
        />
      </div>
      <LabelStack label={label} detail={detail} />
    </>
  );
}

export function LabelPage() {
  const { labelId } = useParams({ from: "/labels/$labelId" });
  const detail = useLabelDetail(labelId);
  useLoadAllLabelPapers(detail);
  const label: LabelOut | null = detail.data?.pages[0]?.label ?? null;

  if (detail.isPending) {
    return (
      <Column>
        <h1 className="sr-only">Label</h1>
        <LabelSkeleton />
      </Column>
    );
  }
  if (detail.isError || label == null) {
    const notFound = !detail.isError || (detail.error instanceof ApiRequestError && detail.error.status === 404);
    return (
      <Column>
        <h1 className="font-serif text-page font-semibold text-ink">{notFound ? "Label not found" : "Could not load the label"}</h1>
        <p role="alert" className="mt-3 text-[0.90625rem] text-ink-2">
          {notFound
            ? "This label does not exist, or it was removed."
            : detail.error instanceof Error
              ? detail.error.message
              : "Unexpected error."}
        </p>
        <p className="mt-4 flex items-center gap-4 text-[0.90625rem]">
          {!notFound && (
            <Button type="button" variant="outline" className={SMALL_BUTTON} onClick={() => void detail.refetch()}>
              Try again
            </Button>
          )}
          <Link to="/labels" className={LINK}>
            Back to labels
          </Link>
        </p>
      </Column>
    );
  }

  return (
    <Column>
      <LabelContent key={label.id} label={label} detail={detail} />
    </Column>
  );
}
