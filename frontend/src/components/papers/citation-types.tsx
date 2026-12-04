/**
 * Citation-type chips, the human override popover and the context hover card for the paper
 * page's references / cited-by lists (design §4.3, §6.5(d), §11; planning T23).
 *
 * - Chips: one per effective classification (`edge.types`), colored by type key through
 *   `citation-type-colors.ts` — the same palette the graph view (T24) uses for edge colors.
 * - Override: a popover with the citation-type keys (the defaults of design §6.5(d) plus any
 *   key the API carries on this edge); saving calls `PATCH /citations/{id}` with `types`.
 *   While a human override is in effect, the stored LLM answer renders as muted
 *   "LLM suggests …" chips.
 * - Contexts: the in-text sentences (`edge.context_details`, with section kind and page) in a
 *   hover card, falling back to the plain `edge.contexts` sentences. Sprint 4 (T43): a context
 *   with a page renders "p. N" as a link to the reader of the **citing** paper — the paper whose
 *   text contains the sentence (`edge.citing`: this paper for its references, the other paper for
 *   cited-by) — at `?page=N&q=<sentence>`, so the passage is flashed in the reader.
 */

import { useMemo, useState } from "react";

import { Link } from "@tanstack/react-router";

import {
  citationTypeColor,
  citationTypeLabel,
} from "@/components/papers/citation-type-colors";
import { citationTypeOptions, sectionKindLabel } from "@/components/papers/citation-type-meta";
import {
  usePatchCitation,
  type CitationEdge,
  type CitationTypeAssignment,
} from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { PencilIcon } from "lucide-react";

function Chip({
  assignment,
  muted = false,
}: {
  assignment: CitationTypeAssignment;
  muted?: boolean;
}) {
  const color = citationTypeColor(assignment.key);
  const title = [
    `${citationTypeLabel(assignment.key)} (${assignment.key})`,
    `confidence ${Math.round(assignment.confidence * 100)}%`,
    assignment.source === "human" ? "set by a human" : "LLM classification",
    assignment.rationale ?? undefined,
  ]
    .filter((part): part is string => part != null)
    .join(" — ");
  return (
    <Badge
      variant="outline"
      className={muted ? "opacity-70" : undefined}
      style={{ borderColor: color, color: muted ? undefined : color }}
      title={title}
      data-citation-type={assignment.key}
    >
      <span className="size-2 rounded-full" style={{ backgroundColor: color }} aria-hidden />
      {citationTypeLabel(assignment.key)}
    </Badge>
  );
}

/** The edge's effective types as chips, plus the LLM suggestion while overridden. */
export function CitationTypeChips({ edge }: { edge: CitationEdge }) {
  const types = edge.types ?? [];
  const suggestion = edge.llm_suggestion ?? [];
  const showSuggestion = edge.human_override === true && suggestion.length > 0;
  if (types.length === 0 && !showSuggestion) return null;
  return (
    <span className="flex flex-wrap items-center gap-1">
      {types.map((assignment) => (
        <Chip key={`${assignment.key}:${assignment.source}`} assignment={assignment} />
      ))}
      {showSuggestion && (
        <span className="flex flex-wrap items-center gap-1" title="LLM suggestion (not overridden)">
          <span className="text-xs text-muted-foreground">LLM suggests</span>
          {suggestion.map((assignment) => (
            <Chip key={`llm:${assignment.key}`} assignment={assignment} muted />
          ))}
        </span>
      )}
    </span>
  );
}

export function CitationTypeOverridePopover({ edge }: { edge: CitationEdge }) {
  const patch = usePatchCitation();
  const [open, setOpen] = useState(false);
  const options = useMemo(() => citationTypeOptions(edge), [edge]);
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set((edge.types ?? []).map((assignment) => assignment.key)),
  );

  const toggle = (key: string): void => {
    setSelected((previous) => {
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const save = async (): Promise<void> => {
    try {
      await patch.mutateAsync({
        citationId: edge.id,
        body: { types: [...selected].sort() },
      });
      setOpen(false);
    } catch {
      // the error is rendered below
    }
  };

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) setSelected(new Set((edge.types ?? []).map((a) => a.key)));
      }}
    >
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className="h-6 px-1.5 text-xs"
          title={edge.human_override === true ? "Edit the human citation-type override" : "Set citation types (human override)"}
          aria-label={`Edit citation types for this reference`}
        >
          <PencilIcon className="size-3.5" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72">
        <div className="flex flex-col gap-3">
          <p className="text-sm font-medium">Citation types</p>
          <p className="text-xs text-muted-foreground">
            Human override — reprocessing never overwrites it.
            {edge.human_override === true && (edge.llm_suggestion ?? []).length > 0
              ? ` LLM suggested: ${(edge.llm_suggestion ?? []).map((a) => citationTypeLabel(a.key)).join(", ")}`
              : null}
          </p>
          <ul className="flex flex-col gap-2">
            {options.map((key) => (
              <li key={key} className="flex items-center gap-2">
                <input
                  id={`citation-type-${edge.id}-${key}`}
                  type="checkbox"
                  checked={selected.has(key)}
                  onChange={() => toggle(key)}
                  className="size-4 accent-primary"
                />
                <label
                  htmlFor={`citation-type-${edge.id}-${key}`}
                  className="flex cursor-pointer items-center gap-1.5 text-sm"
                >
                  <span
                    className="size-2 rounded-full"
                    style={{ backgroundColor: citationTypeColor(key) }}
                    aria-hidden
                  />
                  {citationTypeLabel(key)}
                </label>
              </li>
            ))}
          </ul>
          <div className="flex items-center gap-2">
            <Button size="sm" disabled={patch.isPending || selected.size === 0} onClick={() => void save()}>
              Save
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            {patch.isError && (
              <span className="text-xs text-destructive" role="alert">
                {patch.error.message}
              </span>
            )}
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}

/** The edge's in-text citation contexts in a hover card (sentence, section, page). */
export function CitationContexts({ edge }: { edge: CitationEdge }) {
  const details = edge.context_details ?? [];
  const plain = edge.contexts ?? [];
  const count = Math.max(details.length, plain.length);
  if (count === 0) return null;
  return (
    <HoverCard openDelay={0} closeDelay={0}>
      <HoverCardTrigger asChild>
        <button
          type="button"
          className="text-xs text-muted-foreground underline-offset-2 hover:underline"
        >
          {count} citation context{count === 1 ? "" : "s"}
        </button>
      </HoverCardTrigger>
      <HoverCardContent className="w-96">
        <ul className="flex flex-col gap-3">
          {details.map((context, index) => (
            <li key={index} className="flex flex-col gap-1">
              <blockquote className="border-l-2 pl-2 text-xs leading-relaxed italic">
                {context.sentence}
              </blockquote>
              <span className="pl-2 text-[11px] text-muted-foreground">
                {sectionKindLabel(context.section_kind)}
                {context.page != null && (
                  <>
                    {" · "}
                    <Link
                      to="/papers/$paperId/read"
                      params={{ paperId: edge.citing.id }}
                      search={{ page: context.page, q: context.sentence }}
                      className="underline-offset-2 hover:underline"
                      title={`Read the passage on page ${context.page} in ${edge.citing.title ?? "the citing paper"}`}
                    >
                      p. {context.page}
                    </Link>
                  </>
                )}
              </span>
            </li>
          ))}
          {details.length === 0 &&
            plain.map((sentence, index) => (
              <li key={index}>
                <blockquote className="border-l-2 pl-2 text-xs leading-relaxed italic">
                  {sentence}
                </blockquote>
              </li>
            ))}
        </ul>
      </HoverCardContent>
    </HoverCard>
  );
}
