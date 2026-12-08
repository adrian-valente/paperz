/**
 * Up next (A10, slide 10): the next items (up to 50, in claim order) as a calm list of fixed
 * 52 px rows, windowed (`useWindowedList`). Each row: serif title, kind and state, depth, who
 * enqueued it and when (position and priority in its tooltip and description). "Run next"
 * (the queue's bump: `PATCH {priority}` above everything else) and "Drop" (`PATCH {state:
 * cancelled}`) appear on hover or keyboard focus; a failed row shows its error and "Retry"
 * (`PATCH {}`, re-enqueue at the original priority) in place. The error is one ellipsized line
 * (the row keeps its height); the full text is in its tooltip, the row's description and a small
 * card the line opens. ↑/↓ move between rows, Enter
 * opens the paper. When nothing is waiting, a line says so: the queue usually drains in a
 * minute or two, so that is the common case, not an error.
 */

import { Link, useNavigate } from "@tanstack/react-router";
import { RotateCcw } from "lucide-react";
import { useId } from "react";

import { useWindowedList } from "@/components/primitives/use-windowed-list";
import {
  bumpPriority,
  usePatchQueueItem,
  type ExplorationRunView,
  type QueueItemPatch,
  type QueueItemView,
  type QueueOverview,
} from "@/components/queue/api";
import { enqueuedByLabel, formatFullTime, formatQueueTime, kindLabel } from "@/components/queue/queue-labels";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useCurrentUser } from "@/lib/auth";
import { cn } from "@/lib/utils";

export const UP_NEXT_ROW_HEIGHT = 52;

const ROW_GRID = "grid grid-cols-[minmax(0,1fr)_7.25rem_3.5rem_8.5rem] items-center gap-x-3";

function isWaiting(item: QueueItemView): boolean {
  return item.state === "queued" || item.state === "parked";
}

function rowDetails(item: QueueItemView, by: string): string {
  return [
    item.position != null ? `#${item.position} in claim order` : null,
    `priority ${item.priority}`,
    `depth ${item.depth}`,
    `enqueued by ${by}, ${formatFullTime(item.enqueued_at)}`,
    item.attempts > 0 ? `attempt ${item.attempts}` : null,
    item.state === "failed" ? `error: ${item.last_error ?? "failed"}` : null,
  ]
    .filter((part): part is string => part !== null)
    .join(" · ");
}

/** A failed row's error: one line, cut with an ellipsis at the row's fixed height; the full error
 * in its tooltip and in a card it opens. */
function FailedLine({ item }: { item: QueueItemView }) {
  const error = item.last_error ?? "Failed";
  const attempt = item.attempts > 0 ? ` · attempt ${item.attempts}` : "";
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          title={`${error}${attempt}`}
          aria-label={`Error: ${error}${attempt}. Show the full error`}
          className="block w-full truncate rounded-xs text-left text-[0.78125rem] leading-4 text-danger outline-none hover:underline hover:decoration-danger/40 hover:underline-offset-2 focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          {error}
          {attempt}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" sideOffset={6} className="w-[min(28rem,calc(100vw-2rem))] p-4">
        <p className="caps">Last error{attempt}</p>
        <p className="mt-1.5 text-[0.8125rem] leading-5 break-words whitespace-pre-wrap text-danger">{error}</p>
      </PopoverContent>
    </Popover>
  );
}

function UpNextRow({
  item,
  by,
  rowProps,
  disabled,
  onPatch,
  overview,
}: {
  item: QueueItemView;
  by: string;
  rowProps: ReturnType<ReturnType<typeof useWindowedList>["getRowProps"]>;
  disabled: boolean;
  onPatch: (item: QueueItemView, patch: QueueItemPatch) => void;
  overview: QueueOverview;
}) {
  const navigate = useNavigate();
  const detailsId = useId();
  const failed = item.state === "failed";
  const waiting = isWaiting(item);
  const title = item.paper.title ?? "Untitled paper";
  const details = rowDetails(item, by);

  return (
    <div
      role="listitem"
      aria-label={title}
      aria-describedby={detailsId}
      title={details}
      data-queue-item={item.id}
      data-state={item.state}
      {...rowProps}
      onKeyDown={(event) => {
        if (event.key === "Enter" && event.target === event.currentTarget) {
          event.preventDefault();
          void navigate({ to: "/papers/$paperId", params: { paperId: item.paper.id } });
        }
      }}
      className={cn(
        ROW_GRID,
        "group border-t border-line text-[0.8125rem] outline-none focus-visible:bg-accent-soft/40 focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset",
      )}
    >
      <span id={detailsId} hidden>
        {details}
      </span>
      <div className="min-w-0">
        <Link
          to="/papers/$paperId"
          params={{ paperId: item.paper.id }}
          tabIndex={-1}
          className={cn(
            "block truncate font-serif text-[0.9375rem] leading-5 text-ink hover:underline hover:decoration-line-strong hover:underline-offset-4",
            failed && "italic",
          )}
        >
          {title}
        </Link>
        {failed && <FailedLine item={item} />}
      </div>
      <span className="truncate text-[0.78125rem] text-ink-2">
        {kindLabel(item.kind)} · {item.state}
      </span>
      <div className="relative col-span-2 h-full">
        {failed ? (
          <div className="absolute inset-0 flex items-center justify-end">
            <Button
              variant="outline"
              size="sm"
              disabled={disabled}
              onClick={() => onPatch(item, {})}
              className="h-7 gap-1.5 px-2.5 text-xs"
            >
              <RotateCcw aria-hidden className="size-3.5" />
              Retry
            </Button>
          </div>
        ) : (
          <>
            <div
              className={cn(
                "absolute inset-0 grid grid-cols-[3.5rem_8.5rem] items-center gap-x-3 text-[0.78125rem] whitespace-nowrap text-ink-2",
                waiting &&
                  "transition-opacity duration-(--duration-fast) group-focus-within:opacity-0 group-hover:opacity-0",
              )}
            >
              <span data-testid="queue-item-depth">depth {item.depth}</span>
              <span className="truncate text-right">
                {by} · {formatQueueTime(item.enqueued_at)}
              </span>
            </div>
            {waiting && (
              <div className="absolute inset-0 flex items-center justify-end gap-1.5 opacity-0 transition-opacity duration-(--duration-fast) group-focus-within:opacity-100 group-hover:opacity-100">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={disabled}
                  title="Move to the front of the queue"
                  onClick={() => onPatch(item, { priority: bumpPriority(overview) })}
                  className="h-7 px-2.5 text-xs"
                >
                  Run next
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={disabled}
                  title="Remove from the queue"
                  onClick={() => onPatch(item, { state: "cancelled" })}
                  className="h-7 px-2.5 text-xs text-ink-2"
                >
                  Drop
                </Button>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export function UpNextList({
  overview,
  runs,
}: {
  overview: QueueOverview;
  runs: readonly ExplorationRunView[] | undefined;
}) {
  const patchItem = usePatchQueueItem();
  const currentUser = useCurrentUser();
  const items = overview.next_items ?? [];
  const waiting = items.filter(isWaiting);
  const list = useWindowedList({ count: items.length, rowHeight: UP_NEXT_ROW_HEIGHT });
  const headingId = useId();

  const patch = (item: QueueItemView, body: QueueItemPatch) => {
    void patchItem.mutateAsync({ itemId: item.id, patch: body }).catch(() => {
      // Shown above the list via patchItem.error.
    });
  };

  return (
    <section aria-labelledby={headingId} className="flex flex-col">
      <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1 pb-2.5">
        <h2 id={headingId} className="text-[0.9375rem] font-semibold text-ink">
          Up next
        </h2>
        <span className="text-[0.8125rem] text-ink-2">
          {items.length > 0 ? "in claim order · hover a row for Run next, Drop" : "nothing in the queue"}
        </span>
      </div>
      {patchItem.isError && (
        <p role="alert" className="mb-2 rounded-sm bg-danger-soft px-3 py-2 text-[0.8125rem] text-danger">
          {patchItem.error.message}
        </p>
      )}
      {waiting.length === 0 && (
        <p className="border-t border-line py-3 text-[0.8125rem] text-ink-2">
          Nothing is waiting. Only waiting items can be moved to the front.
        </p>
      )}
      {items.length > 0 && (
        <div role="list" aria-labelledby={headingId} className="border-b border-line" {...list.listProps}>
          {list.rows.map(({ index }) => {
            const item = items[index]!;
            return (
              <UpNextRow
                key={item.id}
                item={item}
                by={enqueuedByLabel(item, runs, currentUser?.id)}
                rowProps={list.getRowProps(index)}
                disabled={patchItem.isPending}
                onPatch={patch}
                overview={overview}
              />
            );
          })}
        </div>
      )}
    </section>
  );
}
