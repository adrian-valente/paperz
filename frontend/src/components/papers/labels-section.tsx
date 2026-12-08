/**
 * The labels line of the paper header (A2, slides 04, 13; sprint 3 / T36, design §4.5, §9.5):
 * the paper's labels grouped by pool ("TOPICS Agent Harness ✦ METHODS …") as round chips, then
 * "+ Add". With no labels the line says "LABELS None yet".
 *
 * - A chip marks an LLM suggestion with a small spark (a human label has no marker; manual pools,
 *   R3, never show LLM markers). Its hover card and tooltip give the source, the confidence, the
 *   rationale and the "from abstract" hint. Hover or keyboard focus reveals its remove badge (×);
 *   a removal shows an undo toast.
 * - Labels a human removed stay reachable as a quiet "removed (LLM suggested): …" button per
 *   pool, which lists them with Re-add.
 * - "+ Add" opens one popover: the pool (segmented) and the search over
 *   that pool's labels by name or alias, with "Create …" for a new label.
 * - An out-of-date labelling (the `labels` analysis output) is one amber dot at the end (A4).
 *
 * Mutations are `POST/DELETE /papers/{id}/labels` (T30 contract): a human add/remove is never
 * undone by reprocessing, and the backend keeps the LLM suggestion on a removal.
 */

import { useEffect, useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import { PlusIcon, SparkleIcon, XIcon } from "lucide-react";

import { PoolLabelSearch } from "@/components/papers/label-picker";
import { labelTooltip, UNDO_TOAST_MS } from "@/components/papers/label-utils";
import { LINK } from "@/components/papers/paper-ui";
import {
  useAddPaperLabel,
  useLabelPools,
  useRemovePaperLabel,
  type LabelPoolOut,
  type PaperLabelAddRequest,
  type PaperLabelOut,
} from "@/components/papers/use-paper-labels";
import type { PaperDetail } from "@/components/papers/use-papers";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { StaleDot } from "@/components/primitives/status-dot";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

const CHIP =
  "relative inline-flex h-7 max-w-full items-center gap-1.5 rounded-full bg-surface px-[11px] text-[0.8125rem] whitespace-nowrap text-ink shadow-xs";

/** One label chip: name, LLM spark, hover card, and the remove badge revealed on hover / focus.
 * `manual` (R3, the chip's pool is a manual pool) hides the LLM markers. */
export function LabelChip({
  label,
  onRemove,
  removeDisabled = false,
  manual = false,
}: {
  label: PaperLabelOut;
  onRemove?: () => void;
  removeDisabled?: boolean;
  manual?: boolean;
}) {
  const tooltip = labelTooltip(label);
  const llm = !manual && label.source === "llm";
  return (
    <span className={cn(CHIP, "group")} data-label-id={label.label_id} data-source={label.source}>
      <HoverCard openDelay={300} closeDelay={100}>
        <HoverCardTrigger asChild>
          <span className="inline-flex min-w-0 items-center gap-1.5 outline-none" title={tooltip}>
            <span className="truncate">{label.name}</span>
            {llm && (
              <SparkleIcon aria-hidden className="size-3 shrink-0 text-ink-3" />
            )}
            {llm && <span className="sr-only"> (suggested by the LLM)</span>}
          </span>
        </HoverCardTrigger>
        <HoverCardContent className="w-80 text-xs whitespace-pre-line">{tooltip}</HoverCardContent>
      </HoverCard>
      {onRemove !== undefined && (
        <button
          type="button"
          aria-label={`Remove label ${label.name}`}
          title={`Remove ${label.name} (the LLM will not re-add it)`}
          disabled={removeDisabled}
          onClick={onRemove}
          className={cn(
            "absolute -top-1.5 -right-1.5 grid size-[18px] place-items-center rounded-full bg-surface-2 text-ink-2 shadow-xs outline-none",
            "opacity-0 transition-opacity duration-(--duration-fast) group-hover:opacity-100 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring/60",
            "hover:text-ink [@media(hover:none)]:opacity-100",
          )}
        >
          <XIcon aria-hidden className="size-3" />
        </button>
      )}
    </span>
  );
}

/** A pool's labels a human removed (the stored LLM suggestion), behind one quiet button. */
function RemovedLabels({
  labels,
  onReAdd,
  manual,
  disabled,
}: {
  labels: PaperLabelOut[];
  onReAdd: (label: PaperLabelOut) => void;
  manual: boolean;
  disabled: boolean;
}) {
  if (labels.length === 0) return null;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          data-testid="removed-labels"
          className="max-w-64 truncate text-xs text-ink-2 underline-offset-2 hover:underline"
          title="Labels you removed; reprocessing never adds them back"
        >
          {manual ? "removed: " : "removed (LLM suggested): "}
          {labels.map((label) => label.name).join(", ")}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72 p-2">
        <p className="caps px-2 pt-1 pb-2">Removed labels</p>
        <ul className="flex flex-col">
          {labels.map((label) => (
            <li key={label.label_id} className="flex items-center justify-between gap-2 rounded-sm px-2 py-1 text-sm">
              <span className="truncate" title={labelTooltip(label)}>
                {label.name}
              </span>
              <button
                type="button"
                className={cn(LINK, "shrink-0 text-xs")}
                disabled={disabled}
                onClick={() => onReAdd(label)}
              >
                Re-add
              </button>
            </li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

/** "+ Add": the pool, then the label search inside it. */
function AddLabelPopover({
  pools,
  poolsPending,
  carried,
  onAdd,
  disabled,
}: {
  pools: LabelPoolOut[];
  poolsPending: boolean;
  /** Label ids the paper carries, by pool (hidden from the search). */
  carried: Map<string, Set<string>>;
  onAdd: (request: PaperLabelAddRequest) => void;
  disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [poolId, setPoolId] = useState<string | null>(null);
  const pool = pools.find((candidate) => candidate.id === poolId) ?? pools[0];
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="Add label"
          disabled={disabled}
          className={cn(
            CHIP,
            "bg-transparent pl-2.5 text-ink-2 shadow-[inset_0_0_0_1px_var(--color-line-strong)] outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60 disabled:opacity-50",
          )}
        >
          <PlusIcon aria-hidden className="size-3" />
          Add
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-80 p-2">
        {pool === undefined ? (
          <p className="px-2 py-1.5 text-sm text-ink-2">
            {poolsPending ? (
              "Loading label pools…"
            ) : (
              <>
                No label pools yet.{" "}
                <Link to="/labels" className={LINK}>
                  Create a pool in Labels
                </Link>{" "}
                to organize papers with labels.
              </>
            )}
          </p>
        ) : (
          <>
            <div className="mb-2 overflow-x-auto">
              <SegmentedControl
                aria-label="Pool"
                value={pool.id}
                onValueChange={setPoolId}
                fill
                options={pools.map((candidate) => ({ value: candidate.id, label: candidate.name }))}
              />
            </div>
            <PoolLabelSearch
              key={pool.id}
              pool={pool}
              excludeLabelIds={carried.get(pool.id)}
              disabled={disabled}
              onAdd={(request) => {
                onAdd(request);
                setOpen(false);
              }}
            />
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}

export function PaperLabelsRow({
  paper,
  stale = false,
}: {
  paper: PaperDetail;
  /** The amber-dot label when the paper's labelling is out of date, else false. */
  stale?: string | false;
}) {
  const poolsQuery = useLabelPools();
  const add = useAddPaperLabel(paper.id);
  const remove = useRemovePaperLabel(paper.id);
  const [undo, setUndo] = useState<{ labelId: string; name: string } | null>(null);

  useEffect(() => {
    if (undo == null) return;
    const timer = setTimeout(() => setUndo(null), UNDO_TOAST_MS);
    return () => clearTimeout(timer);
  }, [undo]);

  const pools = useMemo(() => poolsQuery.data?.items ?? [], [poolsQuery.data?.items]);
  const groups = useMemo(
    () => (paper.labels ?? []).filter((group) => (group.labels ?? []).length > 0),
    [paper.labels],
  );
  const carried = useMemo(
    () =>
      new Map(
        (paper.labels ?? []).map((group) => [
          group.pool_id,
          new Set((group.labels ?? []).map((label) => label.label_id)),
        ]),
      ),
    [paper.labels],
  );
  // Pools in the pools list's order first; groups of unlisted (e.g. archived) pools after.
  const ordered = useMemo(() => {
    const rank = (poolId: string) => {
      const index = pools.findIndex((pool) => pool.id === poolId);
      return index === -1 ? pools.length : index;
    };
    return [...groups].sort((a, b) => rank(a.pool_id) - rank(b.pool_id));
  }, [groups, pools]);

  const busy = add.isPending || remove.isPending;
  const mutationError = add.isError ? add.error : remove.isError ? remove.error : null;

  const handleRemove = (label: PaperLabelOut) => {
    remove.mutate(label.label_id, {
      onSuccess: () => setUndo({ labelId: label.label_id, name: label.name }),
    });
  };

  return (
    <div className="mt-5 flex flex-wrap items-center gap-2" data-testid="paper-labels">
      {ordered.length === 0 ? (
        <>
          <span className="caps">Labels</span>
          <span className="text-[0.8125rem] text-ink-2">None yet</span>
        </>
      ) : (
        ordered.map((group, index) => {
          const pool = pools.find((candidate) => candidate.id === group.pool_id);
          // R3: a manual pool (auto_label = false) shows no LLM markers.
          const manual = pool !== undefined && !pool.auto_label;
          const labels = group.labels ?? [];
          const active = labels.filter((label) => !label.rejected);
          const removed = labels.filter((label) => label.rejected);
          return (
            <span key={group.pool_id} className="contents" data-testid={`pool-row-${group.pool_id}`}>
              <span className={cn("caps -mr-0.5", index > 0 && "ml-2")}>
                {pool?.name ?? group.pool_name ?? "Pool"}
              </span>
              {active.map((label) => (
                <LabelChip
                  key={label.label_id}
                  label={label}
                  manual={manual}
                  onRemove={() => handleRemove(label)}
                  removeDisabled={busy}
                />
              ))}
              <RemovedLabels
                labels={removed}
                manual={manual}
                disabled={busy}
                onReAdd={(label) => add.mutate({ label_id: label.label_id })}
              />
            </span>
          );
        })
      )}
      <AddLabelPopover
        pools={pools}
        poolsPending={poolsQuery.isPending}
        carried={carried}
        onAdd={(request) => add.mutate(request)}
        disabled={busy}
      />
      {stale !== false && <StaleDot label={stale} className="ml-1" />}
      {mutationError != null && (
        <span className="text-xs text-danger" role="alert">
          {mutationError.message}
        </span>
      )}
      {undo != null && (
        <div
          role="status"
          className="fixed right-4 bottom-4 z-50 flex items-center gap-3 rounded-md bg-surface px-3 py-2 text-sm text-ink shadow-md"
        >
          <span>
            Removed label <strong className="font-[560]">{undo.name}</strong>
          </span>
          <button
            type="button"
            className={LINK}
            onClick={() => {
              add.mutate({ label_id: undo.labelId });
              setUndo(null);
            }}
          >
            Undo
          </button>
        </div>
      )}
    </div>
  );
}
