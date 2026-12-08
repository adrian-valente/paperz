/**
 * Citation types and contexts on the paper page's References and Cited-by rows (slide 05; design
 * §4.3, §6.5(d), §11; planning T23, T43).
 *
 * - `CitationTypeChip(s)`: one quiet tag per effective classification (`edge.types`) with a short
 *   bar in the type's colour (the theme's `--color-cite-*`, the graph's edge colours); while a
 *   human override is in effect the stored LLM answer shows as muted "LLM suggests …" chips.
 * - `CitationContextCard`: the context card the quote mark (or a chip) opens: the citing
 *   sentences with their section and "Read at p. N", a link into the reader of the **citing**
 *   paper (`edge.citing`: this paper for its references, the other paper for cited-by) at
 *   `?page=N&q=<sentence>`, so the passage is flashed; then the types, who set them, and Change
 *   type: the human override (`PATCH /citations/{id}` with `types`), which reprocessing never
 *   overwrites.
 */

import { useMemo, useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { ChevronRightIcon } from "lucide-react";

import { citationTypeLabel } from "@/components/papers/citation-type-colors";
import {
  citationTypeOptions,
  citationTypeTokenColor,
  sectionKindLabel,
  shortCitationTypeLabel,
} from "@/components/papers/citation-type-meta";
import { LINK, SMALL_BUTTON } from "@/components/papers/paper-ui";
import {
  usePatchCitation,
  type CitationEdge,
  type CitationTypeAssignment,
} from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

/** One citation-type tag (`rr-cite`): a coloured bar and the short type word. */
export function CitationTypeChip({
  assignment,
  muted = false,
}: {
  assignment: CitationTypeAssignment;
  muted?: boolean;
}) {
  const title = [
    `${citationTypeLabel(assignment.key)} (${assignment.key})`,
    `confidence ${Math.round(assignment.confidence * 100)}%`,
    assignment.source === "human" ? "set by a human" : "LLM classification",
    assignment.rationale ?? undefined,
  ]
    .filter((part): part is string => part != null)
    .join(" — ");
  return (
    <span
      className={cn(
        "inline-flex h-[22px] shrink-0 items-center gap-1.5 rounded-xs bg-surface-2 pr-2 pl-[7px] text-[0.71875rem] font-[520] whitespace-nowrap text-ink-2",
        muted && "opacity-70",
      )}
      title={title}
      data-citation-type={assignment.key}
    >
      <span
        aria-hidden
        className="h-[3px] w-2 rounded-[2px]"
        style={{ backgroundColor: citationTypeTokenColor(assignment.key) }}
      />
      {shortCitationTypeLabel(assignment.key)}
    </span>
  );
}

/** The edge's effective types, plus the LLM suggestion while a human override is in effect. */
export function CitationTypeChips({ edge, showSuggestion = true }: { edge: CitationEdge; showSuggestion?: boolean }) {
  const types = edge.types ?? [];
  const suggestion = edge.llm_suggestion ?? [];
  const suggest = showSuggestion && edge.human_override === true && suggestion.length > 0;
  if (types.length === 0 && !suggest) return null;
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      {types.map((assignment) => (
        <CitationTypeChip key={`${assignment.key}:${assignment.source}`} assignment={assignment} />
      ))}
      {suggest && (
        <span className="flex flex-wrap items-center gap-1.5" title="LLM suggestion (not overridden)">
          <span className="text-xs text-ink-2">LLM suggests</span>
          {suggestion.map((assignment) => (
            <CitationTypeChip key={`llm:${assignment.key}`} assignment={assignment} muted />
          ))}
        </span>
      )}
    </span>
  );
}

/** The human override of an edge's citation types: one checkbox per type, Save / Cancel. */
export function CitationTypeOverrideForm({ edge, onDone }: { edge: CitationEdge; onDone: () => void }) {
  const patch = usePatchCitation();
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
      await patch.mutateAsync({ citationId: edge.id, body: { types: [...selected].sort() } });
      onDone();
    } catch {
      // the error is rendered below
    }
  };

  return (
    <div className="flex flex-col gap-3" data-testid="citation-type-override">
      <div>
        <p className="caps">Citation types</p>
        <p className="mt-1 text-xs text-ink-2">
          Your choice overrides the LLM; reprocessing never overwrites it.
          {edge.human_override === true && (edge.llm_suggestion ?? []).length > 0
            ? ` LLM suggested: ${(edge.llm_suggestion ?? []).map((a) => citationTypeLabel(a.key)).join(", ")}.`
            : null}
        </p>
      </div>
      <ul className="flex flex-col gap-1.5">
        {options.map((key) => (
          <li key={key} className="flex items-center gap-2">
            <input
              id={`citation-type-${edge.id}-${key}`}
              type="checkbox"
              checked={selected.has(key)}
              onChange={() => toggle(key)}
              className="size-4 accent-primary"
            />
            <label htmlFor={`citation-type-${edge.id}-${key}`} className="flex cursor-pointer items-center gap-2 text-[0.84375rem]">
              <span
                aria-hidden
                className="h-[3px] w-2 rounded-[2px]"
                style={{ backgroundColor: citationTypeTokenColor(key) }}
              />
              {citationTypeLabel(key)}
            </label>
          </li>
        ))}
      </ul>
      <div className="flex items-center gap-2">
        <Button
          type="button"
          className="h-7 rounded-sm px-3 text-[0.78125rem]"
          disabled={patch.isPending || selected.size === 0}
          onClick={() => void save()}
        >
          Save
        </Button>
        <Button type="button" variant="outline" className={SMALL_BUTTON} onClick={onDone}>
          Cancel
        </Button>
        {patch.isError && (
          <span className="text-xs text-danger" role="alert">
            {patch.error.message}
          </span>
        )}
      </div>
    </div>
  );
}

function ContextList({ edge }: { edge: CitationEdge }) {
  const details = edge.context_details ?? [];
  const plain = edge.contexts ?? [];
  if (details.length === 0 && plain.length === 0) {
    return <p className="text-[0.8125rem] text-ink-2">No citing sentence was recorded for this reference.</p>;
  }
  const quote = "font-serif text-[0.90625rem] leading-[22px] text-ink before:content-['\\201C'] after:content-['\\201D']";
  return (
    <ul className="flex max-h-72 flex-col gap-3 overflow-y-auto">
      {details.map((context, index) => (
        <li key={index} className="flex flex-col gap-1.5">
          <div className="flex items-center gap-2">
            <span className="caps">Cited in {sectionKindLabel(context.section_kind)}</span>
            <span className="flex-1" />
            {context.page != null && (
              <Link
                to="/papers/$paperId/read"
                params={{ paperId: edge.citing.id }}
                search={{ page: context.page, q: context.sentence }}
                className={cn(LINK, "inline-flex items-center gap-0.5 text-[0.78125rem]")}
                title={`Read the passage on page ${context.page} in ${edge.citing.title ?? "the citing paper"}`}
              >
                Read at p. {context.page}
                <ChevronRightIcon aria-hidden className="size-3" />
              </Link>
            )}
          </div>
          <blockquote className={quote}>{context.sentence}</blockquote>
        </li>
      ))}
      {details.length === 0 &&
        plain.map((sentence, index) => (
          <li key={index}>
            <blockquote className={quote}>{sentence}</blockquote>
          </li>
        ))}
    </ul>
  );
}

/**
 * The context card of one edge, opened by `children` (the quote mark or the type chips).
 * `startWith="type"` opens straight on Change type.
 */
export function CitationContextCard({
  edge,
  children,
  startWith = "context",
  align = "end",
}: {
  edge: CitationEdge;
  children: ReactNode;
  startWith?: "context" | "type";
  /** Where the card lines up with its trigger. */
  align?: "start" | "end";
}) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const types = edge.types ?? [];
  const human = edge.human_override === true || types.some((type) => type.source === "human");
  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) setEditing(startWith === "type");
      }}
    >
      <PopoverTrigger asChild>{children}</PopoverTrigger>
      <PopoverContent
        align={align}
        className="w-[min(23.25rem,calc(100vw-2rem))] rounded-lg border-0 px-4 py-3.5 text-[0.8125rem] shadow-md"
        data-testid="citation-context-card"
      >
        {editing ? (
          <CitationTypeOverrideForm edge={edge} onDone={() => setEditing(false)} />
        ) : (
          <>
            <ContextList edge={edge} />
            <div className="mt-2.5 flex flex-wrap items-center gap-2 border-t border-line pt-2.5">
              <CitationTypeChips edge={edge} />
              {types.length > 0 && <span className="text-xs text-ink-2">{human ? "by you" : "by LLM"}</span>}
              <span className="flex-1" />
              <button type="button" className={cn(LINK, "text-[0.78125rem]")} onClick={() => setEditing(true)}>
                {types.length === 0 ? "Set type" : "Change type"}
              </button>
            </div>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}
