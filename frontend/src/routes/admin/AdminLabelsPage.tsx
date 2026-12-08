/**
 * Admin: label pools and the review build status (`/admin/labels`, design §4.5/§6.5c/§6.8, §9.5;
 * sprint 5: the page frame and tokens, slide 10's quiet lists and numbers).
 *
 * The pools as one quiet table in the admin pages' card (name and description, labels, max per
 * paper, version, status), each with Edit and a More menu: "Label existing papers…" (the backfill, estimate before
 * enqueueing; not for manual pools, R3) and "Archive…". Create pool; edit (stale warning);
 * archive. Then the review builds as four numbers (labels pending, last run, built · failed, last
 * run cost). Since R2 there is no review schedule form: reviews are built only on request.
 * The page uses the admin pages' frame (`AdminPageFrame`: back link to Settings › Administration,
 * serif title, description) and its 700 px column at every width (no horizontal overflow at 760 px).
 * Admin-only: the API answers 403 to members and `AdminGate` hides the editors client-side too.
 */

import { useState } from "react";
import { EllipsisIcon, Plus } from "lucide-react";

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { AdminCard, AdminPageFrame, AdminSection } from "@/components/admin/AdminPage";
import { TAG } from "@/components/labels/label-ui";
import { ArchivePoolDialog, BackfillDialog, PoolDialog } from "@/components/labels/pool-admin";
import { useLabelPools, type LabelPoolOut } from "@/components/labels/use-labels";
import { QUIET_BUTTON } from "@/components/papers/paper-ui";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { ReviewStatusAdmin } from "@/components/reviews/review-status-admin";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

export function AdminLabelsPage() {
  return (
    <AdminPageFrame
      title="Label pools"
      description={
        <>
          Pools drive labelling and own the labels. Editing a pool&apos;s description or guidance marks
          its labellings stale; the backfill re-runs only the labelling sub-step. A <em>manual</em>{" "}
          pool (automatic labelling off, e.g. “My labels”) is never labelled by the LLM: you put its
          labels on papers yourself.
        </>
      }
    >
      <div className="@container/admin flex flex-col gap-8">
        <AdminGate>
          <PoolsAdmin />
          <ReviewStatusAdmin />
        </AdminGate>
      </div>
    </AdminPageFrame>
  );
}

const TH = "h-9 text-left text-xs font-[560] whitespace-nowrap text-ink-2 first:pl-5 last:pr-4";
const TD = "py-2.5 align-middle first:pl-5 last:pr-4";

function PoolsAdmin() {
  const pools = useLabelPools(true);
  const [createOpen, setCreateOpen] = useState(false);
  const [editFor, setEditFor] = useState<LabelPoolOut | null>(null);
  const [archiveFor, setArchiveFor] = useState<LabelPoolOut | null>(null);
  const [backfillFor, setBackfillFor] = useState<LabelPoolOut | null>(null);
  const items = pools.data ?? [];

  return (
    <AdminSection
      label="Pools"
      aside={
        <span className="flex items-center gap-3">
          {pools.data !== undefined && (
            <span className="tabular-nums">
              {items.length} {items.length === 1 ? "pool" : "pools"}
            </span>
          )}
          <Button type="button" size="sm" className="h-8 rounded-sm" onClick={() => setCreateOpen(true)}>
            <Plus aria-hidden /> Create pool
          </Button>
        </span>
      }
    >
      {pools.isPending ? (
        <AdminCard>
          <div role="status" aria-label="Loading pools" className="flex flex-col motion-safe:animate-pulse">
            {[0, 1, 2].map((row) => (
              <div key={row} className="flex h-14 items-center px-5 [&+&]:border-t [&+&]:border-line">
                <SkeletonBlock className="h-3.5" style={{ width: `${44 - row * 8}%` }} />
              </div>
            ))}
          </div>
        </AdminCard>
      ) : pools.isError ? (
        <AdminQueryError error={pools.error} />
      ) : items.length === 0 ? (
        <AdminCard className="px-5 py-4">
          <p className="text-[0.84375rem] text-ink-2">
            No pools yet — create the first one; labelling starts with the next analyzed paper.
          </p>
        </AdminCard>
      ) : (
        <AdminCard>
          <table className="w-full table-fixed border-collapse text-[0.84375rem]">
            <thead>
              <tr>
                <th className={TH}>Pool</th>
                <th className={cn(TH, "w-16 text-right")}>Labels</th>
                <th className={cn(TH, "hidden w-24 text-right @min-[36rem]/admin:table-cell")}>Max / paper</th>
                <th className={cn(TH, "w-20 pl-4")}>Version</th>
                <th className={cn(TH, "w-[5.5rem]")}>Status</th>
                <th className={cn(TH, "w-[5.5rem]")}>
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((pool) => (
                <tr key={pool.id} className={cn("border-t border-line", pool.archived_at != null && "text-ink-2")}>
                  <td className={cn(TD, "pr-3")}>
                    <div className="flex min-w-0 flex-col">
                      <span className="truncate font-[560]">{pool.name}</span>
                      {pool.description && (
                        <span className="truncate text-xs text-ink-2" title={pool.description}>
                          {pool.description}
                        </span>
                      )}
                      <span className="text-xs text-ink-2 @min-[36rem]/admin:hidden">
                        max {pool.max_labels_per_paper} per paper
                      </span>
                    </div>
                  </td>
                  <td className={cn(TD, "text-right tabular-nums")}>{pool.label_count}</td>
                  <td className={cn(TD, "hidden text-right tabular-nums @min-[36rem]/admin:table-cell")}>
                    {pool.max_labels_per_paper}
                  </td>
                  <td className={cn(TD, "pl-4 text-ink-2 tabular-nums")}>v{pool.version}</td>
                  <td className={TD}>
                    {pool.archived_at != null ? (
                      <span className={TAG}>archived</span>
                    ) : pool.auto_label ? (
                      <span className={cn(TAG, "text-accent-text shadow-none bg-accent-soft")}>active</span>
                    ) : (
                      <span className={TAG} title="The LLM never labels this pool; only you put its labels on papers">
                        manual
                      </span>
                    )}
                  </td>
                  <td className={cn(TD, "text-right")}>
                    <div className="flex justify-end gap-0.5">
                      <Button type="button" variant="ghost" className={QUIET_BUTTON} onClick={() => setEditFor(pool)}>
                        Edit
                      </Button>
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button
                            type="button"
                            variant="ghost"
                            className={cn(QUIET_BUTTON, "w-7 px-0")}
                            aria-label={`More actions for ${pool.name}`}
                          >
                            <EllipsisIcon aria-hidden />
                          </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end" className="min-w-52">
                          {/* R3: a manual pool is never labelled by the LLM, so there is no backfill. */}
                          {pool.auto_label && (
                            <DropdownMenuItem disabled={pool.archived_at != null} onSelect={() => setBackfillFor(pool)}>
                              Label existing papers…
                            </DropdownMenuItem>
                          )}
                          <DropdownMenuItem
                            disabled={pool.archived_at != null}
                            variant="destructive"
                            onSelect={() => setArchiveFor(pool)}
                          >
                            Archive…
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </AdminCard>
      )}

      <PoolDialog open={createOpen} onOpenChange={setCreateOpen} pool={null} />
      {editFor && (
        <PoolDialog pool={editFor} open onOpenChange={(open) => !open && setEditFor(null)} />
      )}
      {archiveFor && (
        <ArchivePoolDialog pool={archiveFor} open onOpenChange={(open) => !open && setArchiveFor(null)} />
      )}
      {backfillFor && (
        <BackfillDialog pool={backfillFor} open onOpenChange={(open) => !open && setBackfillFor(null)} />
      )}
    </AdminSection>
  );
}
