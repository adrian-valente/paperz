/**
 * The review area of the label page (A7, slide 09; R2: reviews are written only when the user
 * asks — "Write review" in the label's action row). One of:
 *
 * - the review as an article (`ReviewArticle`): the essay with author–year citations and their
 *   cards, swapped in place when a new revision lands;
 * - the Markdown editor in place of the article (`editing`, "Edit review" in the More menu);
 * - no review yet: a short explanation (and, for a label without papers, why there is nothing to
 *   write about);
 * - the first build in progress: the article's shape, quietly pulsing, until it lands;
 * - loading (the same shape) or an error with "Try again".
 *
 * The build buttons, the meta line and the live status line sit in the label header.
 */

import type { PaperListItem } from "@/components/reviews/citations";
import { SMALL_BUTTON } from "@/components/papers/paper-ui";
import { isBuildActive } from "@/components/reviews/review-build-store";
import { ReviewArticle, ReviewArticleSkeleton } from "@/components/reviews/review-article";
import { ReviewEditor } from "@/components/reviews/review-editor";
import { useLabelReviewBuild, useReviewPage } from "@/components/reviews/use-reviews";
import { Button } from "@/components/ui/button";

function papersPhrase(count: number): string {
  return `${count} paper${count === 1 ? "" : "s"}`;
}

export function ReviewSection({
  labelId,
  papers,
  paperCount,
  editing = false,
  onEditingChange,
}: {
  labelId: string;
  papers: ReadonlyMap<string, PaperListItem>;
  /** The label's papers, for the empty state's sentence. */
  paperCount?: number;
  /** The editor in place of the article. */
  editing?: boolean;
  onEditingChange?: (editing: boolean) => void;
}) {
  const page = useReviewPage(labelId);
  const build = useLabelReviewBuild(labelId, page.data);

  let body;
  if (page.isPending) {
    body = <ReviewArticleSkeleton />;
  } else if (page.isError) {
    body = (
      <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg bg-danger-soft px-4 py-3 text-[0.8125rem] text-danger">
        <span>
          <span className="font-semibold">Could not load the review.</span>{" "}
          {page.error instanceof Error ? page.error.message : "Unexpected error."}
        </span>
        <Button type="button" variant="outline" className={`${SMALL_BUTTON} ml-auto`} onClick={() => void page.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else if (!page.data.has_page) {
    body = isBuildActive(build) ? (
      <div className="flex flex-col gap-5">
        <p className="max-w-[60ch] text-[0.84375rem] text-ink-2">
          The first review is being written
          {paperCount !== undefined ? ` from the ${papersPhrase(paperCount)} of this label` : ""}. It appears here
          when it is ready; you can leave this page meanwhile.
        </p>
        <ReviewArticleSkeleton label="Writing the review" lines={12} />
      </div>
    ) : (
      <div className="flex max-w-[60ch] flex-col gap-2 py-2">
        <h2 className="font-serif text-lead text-ink">No review yet</h2>
        {paperCount === 0 ? (
          <p className="text-[0.84375rem] text-ink-2">
            No paper carries this label yet, so there is nothing to review. Papers appear below once they are labelled;
            then a review can be written from them.
          </p>
        ) : (
          <p className="text-[0.84375rem] text-ink-2">
            Reviews are only written when you ask. <span className="font-[560] text-ink">Write review</span> reads{" "}
            {paperCount !== undefined ? `the ${papersPhrase(paperCount)}` : "the papers"} of this label and writes an
            essay that cites them; the cost estimate is shown first.
          </p>
        )}
      </div>
    );
  } else if (editing) {
    body = (
      <ReviewEditor labelId={labelId} page={page.data} papers={papers} onClose={() => onEditingChange?.(false)} />
    );
  } else {
    body = <ReviewArticle content={page.data.content_md} papers={papers} />;
  }

  return (
    <article id="review" aria-label="Review" className="scroll-mt-6">
      {body}
    </article>
  );
}
