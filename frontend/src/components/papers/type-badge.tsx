/**
 * The paper-type badge and its override control on the paper page (design §3, §11, §6.5(a);
 * planning T23). The badge's dot takes the type's theme token (`--color-type-<key>`, sprint 5;
 * custom keys fall back to `paper-type-colors.ts`, shared with the graph view). The override is a select over the paper-type keys known from the API — the six
 * defaults of design §6.5(a) plus any key present in the paper's classification — because the
 * endpoint listing active types (`GET /admin/taxonomy/paper-types`) is admin-only. Saving calls
 * `PATCH /papers/{id}` with `primary_type`; a human value is never overwritten by reprocessing,
 * and the stored LLM answer is shown as "LLM suggests X" while they differ.
 *
 * When the classification was made from the title + abstract only (`basis === "abstract"`, a
 * paper parked as `needs_pdf` with no PDF), a small "from abstract" hint with a tooltip shows
 * next to the badge.
 */

import { useMemo } from "react";

import { DEFAULT_PAPER_TYPES, paperTypeLabel } from "@/components/papers/paper-type-colors";
import { paperTypeTokenColor } from "@/components/primitives/paper-type-tokens";
import { AnalysisOutputBadge } from "@/components/papers/output-staleness";
import {
  usePatchPaper,
  type AnalysisOutputOut,
  type PaperClassificationOut,
  type PaperDetail,
  type TypeRef,
} from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

/**
 * The paper's type as the deck shows it (sprint 5): a dot in the type's token colour (light and
 * dark) and the full type name in ink; renders nothing when the paper has no type yet. Lists use
 * the shorter `TypeTag` (components/primitives/type-tag.tsx).
 */
export function PaperTypeBadge({ type }: { type: TypeRef | null | undefined }) {
  if (type == null) return null;
  return (
    <span
      className="inline-flex items-center gap-1.5 text-sm font-[560] whitespace-nowrap text-ink"
      title={`Paper type: ${type.key}`}
      data-type-key={type.key}
    >
      <span
        className="size-[7px] shrink-0 rounded-full"
        style={{ backgroundColor: paperTypeTokenColor(type.key) }}
        data-slot="type-dot"
        aria-hidden
      />
      {paperTypeLabel(type.key, type.name)}
    </span>
  );
}

/**
 * The type options of the override select: the default types plus every key the API carries
 * for this paper (effective primary/secondary and the LLM suggestion), so admin-defined custom
 * keys appear as soon as the paper references them.
 */
function paperTypeOptions(classification: PaperClassificationOut | null | undefined): TypeRef[] {
  const byKey = new Map<string, TypeRef>();
  for (const def of DEFAULT_PAPER_TYPES) byKey.set(def.key, { key: def.key, name: def.name });
  const add = (ref: TypeRef | null | undefined): void => {
    if (ref == null || byKey.has(ref.key)) return;
    byKey.set(ref.key, ref);
  };
  add(classification?.primary);
  for (const ref of classification?.secondary ?? []) add(ref);
  add(classification?.llm_suggestion?.primary);
  for (const ref of classification?.llm_suggestion?.secondary ?? []) add(ref);
  return [...byKey.values()].sort((a, b) => paperTypeLabel(a.key, a.name).localeCompare(paperTypeLabel(b.key, b.name)));
}

/** True when a human override is in effect and the LLM's stored answer differs from it. */
function llmSuggestionDiffers(classification: PaperClassificationOut | null | undefined): boolean {
  if (classification?.source !== "human") return false;
  const suggestion = classification.llm_suggestion;
  return suggestion != null && suggestion.primary.key !== classification.primary.key;
}

export function PaperTypeOverride({
  paper,
  staleOutput,
}: {
  paper: Pick<PaperDetail, "id" | "classification">;
  /** The per-output staleness entry of the type classification (`analysis_outputs`), when the
   * detail carries it; its `reason` explains which input changed. */
  staleOutput?: AnalysisOutputOut | null;
}) {
  const patch = usePatchPaper(paper.id);
  const classification = paper.classification;
  const options = useMemo(() => paperTypeOptions(classification), [classification]);
  const currentKey = classification?.primary.key;
  const isHuman = classification?.source === "human";
  const suggestion = classification?.llm_suggestion;

  return (
    <div className="flex flex-wrap items-center gap-2">
      <PaperTypeBadge type={classification?.primary} />
      {(classification?.secondary ?? []).map((ref) => (
        <Badge key={ref.key} variant="secondary" title={`Secondary type: ${ref.key}`}>
          {paperTypeLabel(ref.key, ref.name)}
        </Badge>
      ))}
      {classification?.basis === "abstract" && (
        <span
          className="text-xs text-muted-foreground"
          data-testid="abstract-basis-hint"
          title="Type classified from the title and abstract only (no PDF available). Once a PDF is parsed, reprocessing re-classifies from the full text."
        >
          from abstract
        </span>
      )}
      <AnalysisOutputBadge output={staleOutput} stale={classification?.stale} />
      <Select
        value={currentKey}
        onValueChange={(key) => patch.mutate({ primary_type: key })}
        disabled={patch.isPending}
      >
        <SelectTrigger
          className="h-7 w-auto gap-1 px-2 text-xs"
          aria-label="Override paper type"
          title="Set the paper type (human override; reprocessing never overwrites it)"
        >
          <SelectValue placeholder="Set type…" />
        </SelectTrigger>
        <SelectContent>
          {options.map((option) => (
            <SelectItem key={option.key} value={option.key}>
              {paperTypeLabel(option.key, option.name)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {isHuman && (
        <Button
          variant="ghost"
          size="sm"
          className="h-7 px-2 text-xs"
          disabled={patch.isPending}
          title="Clear the human override — the LLM classification becomes effective again"
          onClick={() => patch.mutate({ primary_type: null })}
        >
          Clear
        </Button>
      )}
      {llmSuggestionDiffers(classification) && suggestion != null && (
        <span className="text-xs text-muted-foreground" data-testid="llm-suggestion">
          LLM suggests {paperTypeLabel(suggestion.primary.key, suggestion.primary.name)}
          {(suggestion.secondary ?? []).length > 0 && (
            <> + {(suggestion.secondary ?? []).map((ref) => paperTypeLabel(ref.key, ref.name)).join(", ")}</>
          )}
        </span>
      )}
      {patch.isError && (
        <span className="text-xs text-destructive" role="alert">
          {patch.error.message}
        </span>
      )}
    </div>
  );
}
