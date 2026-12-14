/**
 * Admin: labelling settings and the review build status (`/admin/labels`, design §4.5/§6.5c/§6.8,
 * §9.5). Retitled "Labelling": the label vocabulary is one flat list (managed on `/labels`), and
 * what lives here is how papers get labelled.
 *
 * - **Settings** (`GET/PATCH /api/v1/labelling`): the guidance rendered into the labelling
 *   prompt for every paper, and the per-paper label budget (1–20). Saving a real change bumps
 *   `version` and marks every paper's labelling out of date — the UI says so before saving.
 *   The coverage line shows `current_papers` of `library_papers`.
 * - **Label existing papers**: the backfill (`POST /labelling/label-papers`) with the cost
 *   estimate before anything is enqueued, then the enqueued count.
 * - A link to `/labels` for label management (rename, aliases, merge, review pages).
 * - Then the review builds as four numbers (labels pending, last run, built · failed, last run
 *   cost); there is no review schedule: reviews are built only on request.
 *
 * The page keeps the admin frame's 700 px column at every width (no horizontal overflow at
 * 760 px). Admin-only: the API answers 403 to members and `AdminGate` hides the editors
 * client-side too.
 */

import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { Tag } from "lucide-react";

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { AdminCard, AdminPageFrame, AdminSection } from "@/components/admin/AdminPage";
import { Field, TextArea } from "@/components/admin/fields";
import { BackfillDialog } from "@/components/labels/labelling-admin";
import { useLabelling, useUpdateLabelling } from "@/components/labels/use-labels";
import { LINK, QUIET_BUTTON } from "@/components/papers/paper-ui";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { ReviewStatusAdmin } from "@/components/reviews/review-status-admin";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

/** The label budget's range (the API's `max_labels_per_paper`, 1–20). */
const BUDGET_MIN = 1;
const BUDGET_MAX = 20;

export function AdminLabelsPage() {
  return (
    <AdminPageFrame
      title="Labelling"
      description={
        <>
          One label vocabulary, labelled by one LLM call per paper. The guidance below is rendered
          into that call; the budget caps how many labels a paper gets. Saving a change marks every
          paper&apos;s labelling out of date — relabel them with “Label existing papers”.
        </>
      }
    >
      <div className="@container/admin flex flex-col gap-8">
        <AdminGate>
          <LabellingSettings />
          <ReviewStatusAdmin />
        </AdminGate>
      </div>
    </AdminPageFrame>
  );
}

function LabellingSettings() {
  const status = useLabelling();
  const update = useUpdateLabelling();
  const [backfillOpen, setBackfillOpen] = useState(false);
  const [guidance, setGuidance] = useState<string | null>(null);
  const [budget, setBudget] = useState<string | null>(null);

  // The form follows the loaded settings once they arrive (adjusted during render, like the
  // library page's draft).
  const data = status.data;
  if (data !== undefined && guidance === null) setGuidance(data.guidance);
  if (data !== undefined && budget === null) setBudget(String(data.max_labels_per_paper));

  const guidanceValue = guidance ?? data?.guidance ?? "";
  const budgetValue = budget ?? (data !== undefined ? String(data.max_labels_per_paper) : "");
  const budgetNumber = Number(budgetValue);
  const budgetValid =
    budgetValue.trim() !== "" &&
    Number.isInteger(budgetNumber) &&
    budgetNumber >= BUDGET_MIN &&
    budgetNumber <= BUDGET_MAX;
  const guidanceChanged = data !== undefined && guidanceValue !== data.guidance;
  const budgetChanged = data !== undefined && budgetValid && budgetNumber !== data.max_labels_per_paper;
  const dirty = guidanceChanged || budgetChanged;

  const onSave = () => {
    if (data === undefined || !dirty) return;
    update.mutate(
      {
        guidance: guidanceChanged ? guidanceValue : undefined,
        max_labels_per_paper: budgetChanged ? budgetNumber : undefined,
      },
      {
        onSuccess: () => {
          setGuidance(null);
          setBudget(null);
        },
      },
    );
  };

  return (
    <>
      <AdminSection
        label="Settings"
        aside={
          <span className="flex items-center gap-3">
            {data !== undefined && (
              <span className="tabular-nums" data-testid="labelling-coverage">
                {data.current_papers} of {data.library_papers} paper{data.library_papers === 1 ? "" : "s"} current · v
                {data.version}
              </span>
            )}
            <Button
              type="button"
              variant="outline"
              size="sm"
              className={QUIET_BUTTON}
              onClick={() => setBackfillOpen(true)}
              disabled={data === undefined}
            >
              Label existing papers…
            </Button>
          </span>
        }
      >
        {status.isPending ? (
          <AdminCard>
            <div role="status" aria-label="Loading the labelling settings" className="flex flex-col gap-3 px-5 py-4 motion-safe:animate-pulse">
              <SkeletonBlock className="h-3.5 w-40" />
              <SkeletonBlock className="h-16 w-full" />
              <SkeletonBlock className="h-3.5 w-24" />
            </div>
          </AdminCard>
        ) : status.isError ? (
          <AdminQueryError error={status.error} />
        ) : (
          <AdminCard className="flex flex-col gap-4 px-5 py-4">
            {update.isError && (
              <p role="alert" className="text-sm text-destructive">
                {update.error instanceof Error ? update.error.message : "Could not save the labelling settings."}
              </p>
            )}
            {dirty && (
              <Alert>
                <AlertTitle>Saving marks every paper&apos;s labelling out of date</AlertTitle>
                <AlertDescription>
                  The version bumps (v{data?.version} → v{(data?.version ?? 0) + 1}) and every labelling
                  becomes stale — relabel the library with “Label existing papers”.
                </AlertDescription>
              </Alert>
            )}
            <Field
              label="Guidance for the LLM"
              htmlFor="labelling-guidance"
              hint="Rendered into the labelling prompt of every paper."
            >
              <TextArea
                id="labelling-guidance"
                value={guidanceValue}
                onChange={(event) => setGuidance(event.target.value)}
              />
            </Field>
            <Field
              label={`Label budget (${BUDGET_MIN}–${BUDGET_MAX} per paper)`}
              htmlFor="labelling-budget"
              hint="At most this many labels per paper; the prompt suggests usually 3 to 6."
            >
              <Input
                id="labelling-budget"
                type="number"
                min={BUDGET_MIN}
                max={BUDGET_MAX}
                step={1}
                value={budgetValue}
                onChange={(event) => setBudget(event.target.value)}
                className="w-24"
              />
            </Field>
            <div className="flex flex-wrap items-center gap-3">
              <Button type="button" onClick={onSave} disabled={!dirty || !budgetValid || update.isPending}>
                {update.isPending ? "Saving…" : "Save"}
              </Button>
              {update.isSuccess && !dirty && (
                <span className="text-xs text-ink-2" role="status">
                  Saved — v{update.data?.version}
                </span>
              )}
              <Link to="/labels" className={cn(LINK, "ml-auto inline-flex items-center gap-1.5 text-[0.8125rem]")}>
                <Tag aria-hidden className="size-3.5" />
                Manage labels on the Labels page
              </Link>
            </div>
          </AdminCard>
        )}
      </AdminSection>
      <BackfillDialog open={backfillOpen} onOpenChange={setBackfillOpen} />
    </>
  );
}
