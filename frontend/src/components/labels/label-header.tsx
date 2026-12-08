/**
 * The label page's header (A7, slide 09):
 *
 *   [Topics] manual · created by LLM on 5 Dec      eyebrow: the pool, the creator
 *   Explicit Dynamics                              the serif title
 *   Also called explicit time integration, …      aliases; the description below, two lines
 *   5 papers · review updated 3 days ago · model   one quiet meta line
 *   [Update now · 2 pending] […]                   one action row: the build action, then More
 *   ◔ Updating the review · writing, step 2 of 3   the live status line (slot always reserved)
 *
 * The build action follows the review: "Write review" (primary) when there is none — reviews are
 * written only on request (R2) — "Rebuild review" when the label changed too much for an update,
 * "Update now · N pending" when papers were labelled since the last build, nothing ("Up to date")
 * otherwise, and nothing while a build runs. Every other tool is in the More menu: update / full
 * rebuild, edit the review, revision history, rename / describe, merge into…, the papers in the
 * library. Each build asks for confirmation with its cost estimate first.
 */

import { Link, useNavigate } from "@tanstack/react-router";
import {
  CheckIcon,
  EllipsisIcon,
  GitMergeIcon,
  HistoryIcon,
  LibraryIcon,
  PencilLineIcon,
  RefreshCwIcon,
  SquarePenIcon,
  TagIcon,
} from "lucide-react";
import { Fragment, useRef, useState } from "react";

import { MergeLabelDialog, RenameLabelDialog } from "@/components/labels/label-dialogs";
import { SOFT_BUTTON, TAG } from "@/components/labels/label-ui";
import type { LabelOut, LabelPoolOut } from "@/components/labels/use-labels";
import { ACTION_BUTTON, LINK, PRIMARY_BUTTON } from "@/components/papers/paper-ui";
import { StaleDot } from "@/components/primitives/status-dot";
import { isBuildActive, useReviewBuildLive } from "@/components/reviews/review-build-store";
import { RebuildReviewDialog, type RebuildDialogOptions } from "@/components/reviews/rebuild-dialog";
import { REVIEW_EDITOR_TEXT_ID } from "@/components/reviews/review-editor";
import { ReviewStatusLine } from "@/components/reviews/review-status-line";
import { formatAgo, formatDay } from "@/components/reviews/review-time";
import { useLabelReviewBuild, useReviewPage, type ReviewPageOut } from "@/components/reviews/use-reviews";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

type BuildDialog = Omit<RebuildDialogOptions, "labelId">;

const UPDATE_NOW: BuildDialog = { mode: "incremental", title: "Update now" };
const FULL_REBUILD: BuildDialog = { mode: "full", title: "Full rebuild" };
const WRITE_REVIEW: BuildDialog = {
  mode: "full",
  title: "Write review",
  description:
    "Write the review from all of the label's papers (clustered for large labels). Nothing is written automatically — reviews exist only when you ask for them.",
};

function papersPhrase(count: number): string {
  return `${count} paper${count === 1 ? "" : "s"}`;
}

/** "5 papers · review updated 3 days ago · mistral-large-4". */
function MetaLine({ label, page }: { label: LabelOut; page: ReviewPageOut | undefined }) {
  const parts: React.ReactNode[] = [<span key="papers">{papersPhrase(label.paper_count)}</span>];
  if (page !== undefined) {
    if (!page.has_page) {
      parts.push(<span key="review">no review yet</span>);
    } else {
      parts.push(
        <span key="review" title={new Date(page.updated_at).toLocaleString()}>
          {page.updated_by === "llm" ? "review updated" : "review edited by hand"} {formatAgo(page.updated_at)}
        </span>,
      );
      if (page.updated_by === "llm" && page.updated_by_model) {
        parts.push(<span key="model">{page.updated_by_model}</span>);
      }
    }
  }
  return (
    <p className="mt-3 text-[0.8125rem] leading-[18px] text-ink-2" data-testid="label-meta">
      {parts.map((part, index) => (
        <Fragment key={index}>
          {index > 0 && <span className="text-ink-3"> · </span>}
          {part}
        </Fragment>
      ))}
    </p>
  );
}

export function LabelHeader({
  label,
  pool,
  mergedInto,
  onEditReview,
  onShowHistory,
}: {
  label: LabelOut;
  pool: LabelPoolOut | undefined;
  /** The label this one was merged into, when known. */
  mergedInto: LabelOut | null;
  onEditReview: () => void;
  onShowHistory: () => void;
}) {
  useReviewBuildLive();
  const page = useReviewPage(label.id);
  const build = useLabelReviewBuild(label.id, page.data);
  const navigate = useNavigate();
  const [dialog, setDialog] = useState<BuildDialog | null>(null);
  const [renameOpen, setRenameOpen] = useState(false);
  const [mergeOpen, setMergeOpen] = useState(false);
  // A menu item that moves the focus elsewhere (the editor, the history row) does it once the menu
  // has closed (instead of the focus returning to the More button).
  const afterMenuClose = useRef<(() => void) | null>(null);

  const data = page.data;
  const hasPage = data?.has_page === true;
  const building = isBuildActive(build);
  const merged = label.merged_into != null;
  const pending = data?.pending_papers ?? 0;

  const needsFull = hasPage && data?.needs_full_rebuild === true;
  const canBuild = data !== undefined && !building && !merged;

  let primary: React.ReactNode = null;
  if (canBuild && !hasPage) {
    primary = (
      <Button
        type="button"
        className={PRIMARY_BUTTON}
        disabled={label.paper_count === 0}
        title={label.paper_count === 0 ? "No paper carries this label yet" : undefined}
        onClick={() => setDialog(WRITE_REVIEW)}
      >
        <SquarePenIcon aria-hidden />
        Write review
      </Button>
    );
  } else if (canBuild && needsFull) {
    primary = (
      <Button type="button" className={SOFT_BUTTON} onClick={() => setDialog(FULL_REBUILD)}>
        <RefreshCwIcon aria-hidden />
        Rebuild review
        <StaleDot label="The label changed a lot since its last full build" />
      </Button>
    );
  } else if (canBuild && hasPage && pending > 0) {
    primary = (
      <Button type="button" className={SOFT_BUTTON} onClick={() => setDialog(UPDATE_NOW)}>
        <RefreshCwIcon aria-hidden />
        Update now{" "}
        <span className="font-medium opacity-80">· {pending} pending</span>
      </Button>
    );
  }
  const upToDate = data !== undefined && hasPage && primary === null && !building && !merged;

  return (
    <header className="flex flex-col">
      <div className="flex min-h-5 flex-wrap items-center gap-x-2 gap-y-1 text-[0.8125rem] leading-[18px] text-ink-2">
        {pool !== undefined && (
          <Link
            to="/labels"
            className={cn(TAG, "outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60")}
            title={`Pool ${pool.name}`}
          >
            {pool.name}
          </Link>
        )}
        {pool !== undefined && !pool.auto_label && <span className={TAG}>manual</span>}
        {pool?.archived_at != null && <span className={TAG}>archived pool</span>}
        <span>
          created by {label.created_by === "llm" ? "LLM" : "you"} on {formatDay(label.created_at)}
        </span>
      </div>
      <h1 className="mt-3 font-serif text-page font-semibold tracking-[-0.012em] text-balance text-ink @min-[52rem]/label:text-title">
        {label.name}
      </h1>
      {(label.aliases ?? []).length > 0 && (
        <p className="mt-1.5 text-[0.90625rem] leading-[21px] text-ink-2">
          Also called {(label.aliases ?? []).join(", ")}
        </p>
      )}
      {label.description != null && label.description !== "" && (
        <p className="mt-1.5 line-clamp-2 max-w-[62ch] text-[0.84375rem] leading-[20px] text-ink-2" title={label.description}>
          {label.description}
        </p>
      )}
      {merged && (
        <p role="status" className="mt-3 flex items-center gap-2 rounded-md bg-surface-2 px-3 py-2 text-[0.8125rem] text-ink">
          <GitMergeIcon aria-hidden className="size-3.5 text-ink-2" />
          <span>
            Merged into{" "}
            {mergedInto !== null ? (
              <Link to="/labels/$labelId" params={{ labelId: mergedInto.id }} className={LINK}>
                {mergedInto.name}
              </Link>
            ) : (
              <Link to="/labels/$labelId" params={{ labelId: label.merged_into ?? "" }} className={LINK}>
                another label
              </Link>
            )}
            : its papers and review now live there.
          </span>
        </p>
      )}
      <MetaLine label={label} page={data} />
      <div className="mt-[18px] flex flex-wrap items-center gap-2" data-testid="label-actions">
        {primary}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="outline"
              className={`${ACTION_BUTTON} w-(--height-control) px-0`}
              aria-label="More actions"
              title="More: update or rebuild, edit the review, history, rename, merge"
            >
              <EllipsisIcon aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            align="start"
            className="min-w-60"
            onCloseAutoFocus={(event) => {
              const next = afterMenuClose.current;
              afterMenuClose.current = null;
              if (next === null) return;
              event.preventDefault();
              next();
            }}
          >
            {hasPage && (
              <>
                <DropdownMenuItem
                  disabled={building || merged}
                  onSelect={() => setDialog(UPDATE_NOW)}
                >
                  <RefreshCwIcon aria-hidden />
                  Update now…
                  {pending > 0 && <span className="ml-auto pl-3 text-xs text-ink-2">{pending} pending</span>}
                </DropdownMenuItem>
                <DropdownMenuItem disabled={building || merged} onSelect={() => setDialog(FULL_REBUILD)}>
                  <RefreshCwIcon aria-hidden />
                  Full rebuild…
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={() => {
                    onEditReview();
                    afterMenuClose.current = () => document.getElementById(REVIEW_EDITOR_TEXT_ID)?.focus();
                  }}
                >
                  <PencilLineIcon aria-hidden />
                  Edit review
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={() => {
                    afterMenuClose.current = onShowHistory;
                  }}
                >
                  <HistoryIcon aria-hidden />
                  Revision history
                </DropdownMenuItem>
                <DropdownMenuSeparator />
              </>
            )}
            {!hasPage && data !== undefined && (
              <>
                <DropdownMenuItem
                  disabled={building || merged || label.paper_count === 0}
                  onSelect={() => setDialog(WRITE_REVIEW)}
                >
                  <SquarePenIcon aria-hidden />
                  Write review…
                </DropdownMenuItem>
                <DropdownMenuSeparator />
              </>
            )}
            <DropdownMenuItem onSelect={() => setRenameOpen(true)}>
              <TagIcon aria-hidden />
              Rename / describe…
            </DropdownMenuItem>
            <DropdownMenuItem disabled={merged} onSelect={() => setMergeOpen(true)}>
              <GitMergeIcon aria-hidden />
              Merge into…
            </DropdownMenuItem>
            <DropdownMenuItem asChild>
              <Link to="/library" search={{ label_id: label.id }}>
                <LibraryIcon aria-hidden />
                Show in the library
              </Link>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        {upToDate && (
          <span className="inline-flex items-center gap-1.5 pl-1 text-[0.8125rem] text-ink-2">
            <CheckIcon aria-hidden className="size-3.5" />
            Up to date
          </span>
        )}
      </div>
      <ReviewStatusLine
        build={build}
        onRetry={() =>
          setDialog(build?.kind === "update" ? UPDATE_NOW : build?.kind === "write" ? WRITE_REVIEW : FULL_REBUILD)
        }
      />

      {dialog !== null && (
        <RebuildReviewDialog
          labelId={label.id}
          {...dialog}
          open
          onOpenChange={(open) => {
            if (!open) setDialog(null);
          }}
        />
      )}
      <RenameLabelDialog label={label} open={renameOpen} onOpenChange={setRenameOpen} />
      <MergeLabelDialog
        label={label}
        open={mergeOpen}
        onOpenChange={setMergeOpen}
        onMerged={(target) => void navigate({ to: "/labels/$labelId", params: { labelId: target.id } })}
      />
    </header>
  );
}
