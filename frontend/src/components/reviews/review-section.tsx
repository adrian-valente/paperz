/**
 * The review area of the label page (design §6.8; R2: pages are opt-in — built/updated only when
 * the user presses the button). Without a page the card offers "Create review page" (with the
 * cost estimate in the confirm dialog, then a build); with a page it offers "Update now"
 * (incremental) and "Full rebuild" plus the pending-papers count, the rendered Markdown page with
 * citation hover cards, the Markdown editor and the revision history.
 */

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatDateTime } from "@/lib/format";
import type { PaperListItem } from "@/components/reviews/citations";
import { RebuildReviewButton } from "@/components/reviews/rebuild-dialog";
import { ReviewEditor } from "@/components/reviews/review-editor";
import { ReviewMarkdown } from "@/components/reviews/review-markdown";
import { RevisionsPanel } from "@/components/reviews/revisions-panel";
import { useReviewPage } from "@/components/reviews/use-reviews";

export function ReviewSection({
  labelId,
  papers,
}: {
  labelId: string;
  papers: ReadonlyMap<string, PaperListItem>;
}) {
  const page = useReviewPage(labelId);

  if (page.isPending) return <Skeleton className="h-64 w-full" />;
  if (page.isError) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Could not load the review page</AlertTitle>
        <AlertDescription>
          {page.error instanceof Error ? page.error.message : "Unexpected error."}
        </AlertDescription>
      </Alert>
    );
  }

  const data = page.data;
  const hasPage = data.has_page;

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <CardTitle>Review page</CardTitle>
          <p className="text-xs text-muted-foreground">
            Updated by {data.updated_by === "llm" ? "LLM" : "a user"}
            {data.updated_by_model && ` (${data.updated_by_model})`} · {formatDateTime(data.updated_at)}
            {data.last_built_at != null && <> · last built {formatDateTime(data.last_built_at)}</>}
            {data.built_through != null && <> · built through {formatDateTime(data.built_through)}</>}
          </p>
          <p className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <Badge variant={data.pending_papers > 0 ? "default" : "secondary"}>
              {data.pending_papers} paper{data.pending_papers === 1 ? "" : "s"} pending since the last build
            </Badge>
            {data.needs_full_rebuild && (
              <Badge variant="destructive">needs a full rebuild</Badge>
            )}
            {data.last_full_build_at != null && (
              <span>
                last full build {formatDateTime(data.last_full_build_at)}
                {data.papers_at_full_build != null && ` (${data.papers_at_full_build} papers)`}
              </span>
            )}
          </p>
        </div>
        <div className="flex gap-2">
          {hasPage ? (
            <>
              <RebuildReviewButton labelId={labelId} mode="incremental">
                Update now
              </RebuildReviewButton>
              <RebuildReviewButton labelId={labelId} mode="full" variant="secondary">
                Full rebuild
              </RebuildReviewButton>
            </>
          ) : (
            <RebuildReviewButton
              labelId={labelId}
              mode="full"
              variant="default"
              title="Create review page"
              description="Build the review page from all of the label's papers (clustered for large labels). Nothing is built automatically — pages exist only when you ask for them."
            >
              Create review page
            </RebuildReviewButton>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {!hasPage ? (
          <Alert>
            <AlertTitle>No review page yet</AlertTitle>
            <AlertDescription>
              This label has no review page — pages are only built when you ask. Press{" "}
              <strong>Create review page</strong> to write one from the label&apos;s papers (the cost
              estimate is shown first).
            </AlertDescription>
          </Alert>
        ) : (
          <Tabs defaultValue="view">
            <TabsList>
              <TabsTrigger value="view">View</TabsTrigger>
              <TabsTrigger value="edit">Edit</TabsTrigger>
              <TabsTrigger value="history">History</TabsTrigger>
            </TabsList>
            <TabsContent value="view" className="mt-4">
              <ReviewMarkdown content={data.content_md} papers={papers} />
            </TabsContent>
            <TabsContent value="edit" className="mt-4">
              <ReviewEditor labelId={labelId} page={data} papers={papers} />
            </TabsContent>
            <TabsContent value="history" className="mt-4">
              <RevisionsPanel labelId={labelId} currentPage={data} />
            </TabsContent>
          </Tabs>
        )}
      </CardContent>
    </Card>
  );
}
