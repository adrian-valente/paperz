/**
 * The paper page's labels section (sprint 3 / T36, design §4.5, §9.5): the paper's labels
 * grouped by pool, one row per pool with an "Add label" picker (existing labels, searched by
 * name or alias, or create a new one) — pools without labels on this paper still offer the
 * picker. Each chip shows its source (LLM / you), a tooltip with confidence and rationale, a
 * "from abstract" hint when the labelling was abstract-based, and a × to remove; removing
 * shows an undo toast. Labels a human removed stay visible, collapsed as "removed (LLM
 * suggested)", with a re-add button. With no pools at all, a hint links to the Labels view.
 *
 * Mutations are `POST/DELETE /papers/{id}/labels` (T30 contract): a human add/remove is never
 * undone by reprocessing, and the backend keeps the LLM suggestion on a removal.
 *
 * R3 manual pools (``auto_label = false``, e.g. "My labels"): the picker with "create new label"
 * works as for any pool, but no LLM markers are shown (no source suffix, no "from abstract" hint)
 * — the LLM never labels a manual pool, only the user does.
 */

import { useEffect, useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import { XIcon } from "lucide-react";

import type { AnalysisOutputOut } from "@/components/papers/analysis";
import { poolColor } from "@/components/papers/label-colors";
import { PoolLabelPicker } from "@/components/papers/label-picker";
import { labelTooltip, UNDO_TOAST_MS } from "@/components/papers/label-utils";
import { AnalysisOutputBadge } from "@/components/papers/output-staleness";
import {
  useAddPaperLabel,
  useLabelPools,
  useRemovePaperLabel,
  type LabelPoolOut,
  type PaperLabelAddRequest,
  type PaperLabelOut,
} from "@/components/papers/use-paper-labels";
import type { PaperDetail } from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";

/** One label chip: pool-colored, source marker, tooltip, optional remove (×) button.
 * `manual` (R3, the chip's pool is a manual pool) hides the LLM markers: no source suffix, no
 * "from abstract" hint — the LLM never labels a manual pool. */
export function LabelChip({
  label,
  onRemove,
  manual = false,
}: {
  label: PaperLabelOut;
  onRemove?: () => void;
  manual?: boolean;
}) {
  const color = poolColor(label.pool_id);
  const tooltip = labelTooltip(label);
  return (
    <span className="inline-flex items-center gap-1">
      <HoverCard openDelay={200} closeDelay={100}>
        <HoverCardTrigger asChild>
          <Badge
            variant="outline"
            style={{ borderColor: color, color }}
            title={tooltip}
            data-label-id={label.label_id}
            data-source={label.source}
          >
            <span className="size-2 rounded-full" style={{ backgroundColor: color }} aria-hidden />
            {label.name}
            {!manual && (
              <span className="font-normal text-muted-foreground">
                {label.source === "llm" ? "LLM" : "you"}
              </span>
            )}
          </Badge>
        </HoverCardTrigger>
        <HoverCardContent className="w-80 whitespace-pre-line text-xs">{tooltip}</HoverCardContent>
      </HoverCard>
      {!manual && label.basis === "abstract" && (
        <span
          className="text-xs text-muted-foreground"
          title="Labelled from the title and abstract only (no PDF available). Once a PDF is parsed, reprocessing re-labels from the full text."
        >
          from abstract
        </span>
      )}
      {onRemove != null && (
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={`Remove label ${label.name}`}
          title={`Remove ${label.name} (the LLM will not re-add it)`}
          onClick={onRemove}
        >
          <XIcon aria-hidden />
        </Button>
      )}
    </span>
  );
}

/** The collapsed list of labels a human removed (the stored LLM suggestion), with re-add. */
function RemovedLabels({
  labels,
  onReAdd,
  manual = false,
}: {
  labels: PaperLabelOut[];
  onReAdd: (label: PaperLabelOut) => void;
  manual?: boolean;
}) {
  if (labels.length === 0) return null;
  return (
    <details className="text-xs text-muted-foreground" data-testid="removed-labels">
      <summary className="cursor-pointer select-none">
        {manual ? "removed: " : "removed (LLM suggested): "}
        {labels.map((label) => label.name).join(", ")}
      </summary>
      <div className="mt-1 flex flex-wrap items-center gap-1.5">
        {labels.map((label) => (
          <span key={label.label_id} className="inline-flex items-center gap-1">
            <LabelChip label={label} manual={manual} />
            <Button
              type="button"
              variant="outline"
              size="xs"
              onClick={() => onReAdd(label)}
            >
              Re-add
            </Button>
          </span>
        ))}
      </div>
    </details>
  );
}

/** One pool row: name, the paper's active chips, the removed ones collapsed, and the picker. */
function PoolRow({
  pool,
  labels,
  onRemove,
  onReAdd,
  onAdd,
  disabled,
}: {
  pool: LabelPoolOut;
  labels: PaperLabelOut[];
  onRemove: (label: PaperLabelOut) => void;
  onReAdd: (label: PaperLabelOut) => void;
  onAdd: (request: PaperLabelAddRequest) => void;
  disabled?: boolean;
}) {
  const active = labels.filter((label) => !label.rejected);
  const removed = labels.filter((label) => label.rejected);
  // R3: a manual pool (auto_label = false) shows the same picker, but no LLM markers on chips.
  const manual = !pool.auto_label;
  return (
    <div className="flex flex-col gap-1.5" data-testid={`pool-row-${pool.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex items-center gap-1.5 text-sm font-medium">
          <span
            className="size-2.5 rounded-full border border-black/20"
            style={{ backgroundColor: poolColor(pool.id) }}
            aria-hidden
          />
          {pool.name}
        </span>
        {manual && (
          <Badge variant="outline" title="Manual pool: the LLM never labels it — only you do">
            manual
          </Badge>
        )}
        <PoolLabelPicker
          pool={pool}
          excludeLabelIds={new Set(labels.map((label) => label.label_id))}
          onAdd={onAdd}
          disabled={disabled}
        />
      </div>
      {active.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {active.map((label) => (
            <LabelChip key={label.label_id} label={label} manual={manual} onRemove={() => onRemove(label)} />
          ))}
        </div>
      )}
      <RemovedLabels labels={removed} onReAdd={onReAdd} manual={manual} />
    </div>
  );
}

export function PaperLabelsSection({
  paper,
  staleOutput,
}: {
  paper: PaperDetail;
  /** The `labels` entry of `paper.analysis_outputs` (stale marker next to the title). */
  staleOutput?: AnalysisOutputOut | null;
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
  const groups = useMemo(() => paper.labels ?? [], [paper.labels]);

  // Rows are driven by the pools list (so a pool with no labels on this paper still offers the
  // picker); label groups whose pool is not listed (e.g. archived) are appended.
  const rows: { pool: LabelPoolOut; labels: PaperLabelOut[] }[] = pools.map((pool) => ({
    pool,
    labels: groups.find((group) => group.pool_id === pool.id)?.labels ?? [],
  }));
  for (const group of groups) {
    if (!pools.some((pool) => pool.id === group.pool_id)) {
      rows.push({
        pool: {
          id: group.pool_id,
          name: group.pool_name ?? "Pool",
          auto_label: true,
          max_labels_per_paper: 5,
          version: 1,
          label_count: 0,
          created_at: paper.created_at,
          updated_at: paper.updated_at,
        },
        labels: group.labels ?? [],
      });
    }
  }

  const handleRemove = (label: PaperLabelOut) => {
    remove.mutate(label.label_id, {
      onSuccess: () => setUndo({ labelId: label.label_id, name: label.name }),
    });
  };
  const handleAdd = (request: PaperLabelAddRequest) => {
    add.mutate(request);
  };

  const mutationError = add.isError ? add.error : remove.isError ? remove.error : null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          Labels
          <AnalysisOutputBadge output={staleOutput} />
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {poolsQuery.isPending ? (
          <p className="text-sm text-muted-foreground">Loading pools…</p>
        ) : rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No label pools yet —{" "}
            <Link to="/labels" className="underline underline-offset-2">
              create a pool in the Labels view
            </Link>{" "}
            to organize papers with labels.
          </p>
        ) : (
          rows.map(({ pool, labels }) => (
            <PoolRow
              key={pool.id}
              pool={pool}
              labels={labels}
              onRemove={handleRemove}
              onReAdd={(label) => add.mutate({ label_id: label.label_id })}
              onAdd={handleAdd}
              disabled={add.isPending || remove.isPending}
            />
          ))
        )}
        {mutationError != null && (
          <span className="text-xs text-destructive" role="alert">
            {mutationError.message}
          </span>
        )}
      </CardContent>
      {undo != null && (
        <div
          role="status"
          className="fixed right-4 bottom-4 z-50 flex items-center gap-3 rounded-md border bg-background px-3 py-2 text-sm shadow-md"
        >
          <span>
            Removed label <strong>{undo.name}</strong>
          </span>
          <Button
            type="button"
            variant="outline"
            size="xs"
            onClick={() => {
              add.mutate({ label_id: undo.labelId });
              setUndo(null);
            }}
          >
            Undo
          </Button>
        </div>
      )}
    </Card>
  );
}
