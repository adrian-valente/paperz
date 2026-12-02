/**
 * Admin: label pools and the review build status (`/admin/labels`, design §4.5/§6.5c/§6.8, §9.5).
 * The pools table with create / edit (stale warning) / archive / "label existing papers"
 * (estimate before enqueueing), and the review status card (last run with cost, labels pending).
 * Since R2 there is no review schedule form: pages are built only on the label page's button.
 * Admin-only: the API answers 403 to members and `AdminGate` hides the editors client-side too.
 */

import { useState } from "react";
import { Plus } from "lucide-react";

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { ArchivePoolDialog, BackfillDialog, PoolDialog } from "@/components/labels/pool-admin";
import { useLabelPools, type LabelPoolOut } from "@/components/labels/use-labels";
import { ReviewStatusAdmin } from "@/components/reviews/review-status-admin";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

export function AdminLabelsPage() {
  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Label pools</h1>
        <p className="text-sm text-muted-foreground">
          Pools drive labelling and own the labels. Editing a pool&apos;s description or guidance
          marks its labellings stale; the backfill re-runs only the labelling sub-step. A{" "}
          <em>manual</em> pool (automatic labelling off, e.g. “My labels”) is never labelled by the
          LLM — you put its labels on papers yourself.
        </p>
      </header>
      <AdminGate>
        <PoolsAdmin />
        <ReviewStatusAdmin />
      </AdminGate>
    </section>
  );
}

function PoolsAdmin() {
  const pools = useLabelPools(true);
  const [createOpen, setCreateOpen] = useState(false);
  const [editFor, setEditFor] = useState<LabelPoolOut | null>(null);
  const [archiveFor, setArchiveFor] = useState<LabelPoolOut | null>(null);
  const [backfillFor, setBackfillFor] = useState<LabelPoolOut | null>(null);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">Pools</h2>
        <Button type="button" size="sm" onClick={() => setCreateOpen(true)}>
          <Plus aria-hidden /> Create pool
        </Button>
      </div>
      {pools.isPending ? (
        <p className="text-sm text-muted-foreground">Loading pools…</p>
      ) : pools.isError ? (
        <AdminQueryError error={pools.error} />
      ) : (pools.data ?? []).length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No pools yet — create the first one; labelling starts with the next analyzed paper.
        </p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>Version</TableHead>
              <TableHead>Labels</TableHead>
              <TableHead>Max / paper</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Actions</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {(pools.data ?? []).map((pool) => (
              <TableRow key={pool.id}>
                <TableCell>
                  <div className="flex flex-col">
                    <span className="font-medium">{pool.name}</span>
                    {pool.description && (
                      <span className="max-w-72 truncate text-xs text-muted-foreground">
                        {pool.description}
                      </span>
                    )}
                  </div>
                </TableCell>
                <TableCell>v{pool.version}</TableCell>
                <TableCell>{pool.label_count}</TableCell>
                <TableCell>{pool.max_labels_per_paper}</TableCell>
                <TableCell>
                  {pool.archived_at != null ? (
                    <Badge variant="outline">archived</Badge>
                  ) : pool.auto_label ? (
                    <Badge variant="secondary">active</Badge>
                  ) : (
                    <Badge variant="outline" title="The LLM never labels this pool; only you put its labels on papers">
                      manual
                    </Badge>
                  )}
                </TableCell>
                <TableCell className="text-right">
                  <div className="flex justify-end gap-1.5">
                    <Button type="button" variant="outline" size="xs" onClick={() => setEditFor(pool)}>
                      Edit
                    </Button>
                    {/* R3: a manual pool is never labelled by the LLM, so there is no backfill. */}
                    {pool.auto_label && (
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={() => setBackfillFor(pool)}
                        disabled={pool.archived_at != null}
                      >
                        Label existing papers…
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => setArchiveFor(pool)}
                      disabled={pool.archived_at != null}
                    >
                      Archive
                    </Button>
                  </div>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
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
    </div>
  );
}
