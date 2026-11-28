/**
 * The next items (up to 50, in claim order) with priority, depth, enqueued-by, state and the
 * run-next/drop actions. Failed items show their error and a retry button; retry re-enqueues at
 * the original priority via `PATCH` with an empty body (T8a contract).
 *
 * "Run next" is the queue's bump: `PATCH` with a priority above everything else, so the item is
 * claimed next. When nothing is waiting (no queued/parked items), an explanatory line says so —
 * the queue usually drains in a minute or two, so an empty table is the common case, not an error.
 */

import { Link } from "@tanstack/react-router";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  bumpPriority,
  usePatchQueueItem,
  type QueueItemPatch,
  type QueueItemView,
  type QueueOverview,
} from "@/components/queue/api";
import { QueueStateBadge } from "@/components/queue/QueueStateBadge";
import { formatDateTime } from "@/lib/format";

function kindLabel(kind: QueueItemView["kind"]): string {
  switch (kind) {
    case "process":
      return "process";
    case "reprocess":
      return "reprocess";
    case "resume_after_pdf":
      return "resume after PDF";
  }
}

/** Audit trail: which user enqueued the item, or which exploration run did (design §6.7). */
function enqueuedByLabel(item: QueueItemView): string {
  if (item.exploration_run_id != null) return "exploration";
  if (item.enqueued_by != null) return `user ${item.enqueued_by.slice(0, 8)}`;
  return "system";
}

function firstAuthorLine(item: QueueItemView): string {
  const first = item.paper.authors[0]?.name;
  const year = item.paper.year != null ? ` · ${item.paper.year}` : "";
  return first != null ? `${first}${year}` : (item.paper.venue ?? "");
}

export function QueueItemsTable({ overview }: { overview: QueueOverview }) {
  const patchItem = usePatchQueueItem();
  const items = overview.next_items ?? [];
  const waiting = items.filter((item) => item.state === "queued" || item.state === "parked");

  const patch = (item: QueueItemView, body: QueueItemPatch) =>
    patchItem.mutateAsync({ itemId: item.id, patch: body });

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Up next</CardTitle>
        <CardDescription>
          The next {items.length} item{items.length === 1 ? "" : "s"} in claim order — priority
          descending, then depth ascending, then FIFO.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {patchItem.isError && (
          <Alert variant="destructive">
            <AlertDescription>{patchItem.error.message}</AlertDescription>
          </Alert>
        )}
        {waiting.length === 0 && (
          <p className="text-sm text-muted-foreground">
            Nothing is waiting. Only waiting items can be moved to the front.
          </p>
        )}
        {items.length > 0 && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>#</TableHead>
                <TableHead>Paper</TableHead>
                <TableHead>Kind</TableHead>
                <TableHead>Priority</TableHead>
                <TableHead>Depth</TableHead>
                <TableHead>Enqueued by</TableHead>
                <TableHead>Enqueued at</TableHead>
                <TableHead>State</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((item) => (
                <TableRow key={item.id}>
                  <TableCell>{item.position ?? "—"}</TableCell>
                  <TableCell>
                    <Link
                      to="/papers/$paperId"
                      params={{ paperId: item.paper.id }}
                      className="font-medium hover:underline"
                    >
                      {item.paper.title ?? "Untitled paper"}
                    </Link>
                    <div className="text-xs text-muted-foreground">{firstAuthorLine(item)}</div>
                    {item.state === "failed" && item.last_error != null && (
                      <div className="max-w-md text-xs text-destructive">{item.last_error}</div>
                    )}
                  </TableCell>
                  <TableCell>{kindLabel(item.kind)}</TableCell>
                  <TableCell>{item.priority}</TableCell>
                  <TableCell>{item.depth}</TableCell>
                  <TableCell>{enqueuedByLabel(item)}</TableCell>
                  <TableCell>{formatDateTime(item.enqueued_at)}</TableCell>
                  <TableCell>
                    <QueueStateBadge state={item.state} />
                    {item.attempts > 0 && (
                      <div className="mt-1 text-xs text-muted-foreground">
                        attempt {item.attempts}
                      </div>
                    )}
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-2">
                      {item.state === "failed" && (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={patchItem.isPending}
                          onClick={() => void patch(item, {})}
                        >
                          Retry
                        </Button>
                      )}
                      {(item.state === "queued" || item.state === "parked") && (
                        <>
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={patchItem.isPending}
                            title="Move to the front of the queue"
                            onClick={() =>
                              void patch(item, { priority: bumpPriority(overview) })
                            }
                          >
                            Run next
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={patchItem.isPending}
                            onClick={() => void patch(item, { state: "cancelled" })}
                          >
                            Drop
                          </Button>
                        </>
                      )}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
