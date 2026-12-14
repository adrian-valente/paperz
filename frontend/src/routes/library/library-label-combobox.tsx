/**
 * The Label filter's picker (slide 03, note 2): one searchable combobox over the whole label
 * vocabulary, each label with its count of library papers. Typing matches names **and aliases**
 * (design §9.5, the shared `labelMatches`); a match found through an alias shows it. ↑/↓ move,
 * Enter filters the list by the label, ⌘/Ctrl+Enter opens the label's page. The chosen label is
 * sent as `label_id` (the URL keeps `label_id=<id>`; a legacy `pool`/`pool_id` param is ignored).
 */

import { useNavigate } from "@tanstack/react-router";
import { Search } from "lucide-react";
import { useId, useMemo, useState, type KeyboardEvent } from "react";

import { labelMatches } from "@/components/papers/label-utils";
import { useVocabulary, type LabelOut } from "@/components/labels/use-labels";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { useLibraryCounts } from "@/lib/use-library-counts";
import { presetCountValue } from "@/routes/library/library-filter-state";
import { cn } from "@/lib/utils";

function aliasMatch(label: LabelOut, query: string): string | null {
  const q = query.trim().toLowerCase();
  if (q === "" || label.name.toLowerCase().includes(q)) return null;
  return (label.aliases ?? []).find((alias) => alias.toLowerCase().includes(q)) ?? null;
}

export function LabelFilterPicker({
  value,
  onSelect,
}: {
  /** The filtered label id, or null. */
  value: string | null;
  onSelect: (labelId: string) => void;
}) {
  const id = useId();
  const navigate = useNavigate();
  const labelsQuery = useVocabulary();
  const counts = useLibraryCounts().data;
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);

  const entries = useMemo(() => labelsQuery.data?.items ?? [], [labelsQuery.data?.items]);
  const matches = useMemo(
    () => entries.filter((label) => labelMatches(label, query)),
    [entries, query],
  );

  const activeIndex = Math.min(active, Math.max(0, matches.length - 1));
  const optionId = (index: number) => `${id}-label-${index}`;
  const listboxId = `${id}-labels`;

  const move = (index: number) => {
    const next = Math.max(0, Math.min(matches.length - 1, index));
    setActive(next);
    document.getElementById(optionId(next))?.scrollIntoView({ block: "nearest" });
  };

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      move(activeIndex + (event.key === "ArrowDown" ? 1 : -1));
      return;
    }
    if (event.key !== "Enter") return;
    const label = matches[activeIndex];
    if (label === undefined) return;
    event.preventDefault();
    if (event.metaKey || event.ctrlKey) {
      void navigate({ to: "/labels/$labelId", params: { labelId: label.id } });
      return;
    }
    onSelect(label.id);
  };

  const total = entries.length;

  return (
    <div className="flex w-[300px] flex-col">
      <div className="flex h-9 items-center gap-2 rounded-sm bg-surface-2 px-2.5 text-ink-2">
        <Search aria-hidden className="size-3.5 shrink-0" />
        <input
          role="combobox"
          aria-expanded
          aria-controls={listboxId}
          aria-autocomplete="list"
          aria-activedescendant={matches.length > 0 ? optionId(activeIndex) : undefined}
          aria-label="Search labels"
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setActive(0);
          }}
          onKeyDown={onKeyDown}
          placeholder={total > 0 ? `Search ${total} labels and aliases` : "Search labels and aliases"}
          className="h-full min-w-0 flex-1 bg-transparent text-[13.5px] text-ink outline-none placeholder:text-ink-2"
        />
      </div>
      <div
        id={listboxId}
        role="listbox"
        aria-label="Labels"
        className="mt-1.5 flex max-h-80 flex-col overflow-y-auto"
      >
        {labelsQuery.isPending ? (
          <div role="status" aria-label="Loading labels" className="flex flex-col gap-3 px-2.5 py-2">
            {[70, 54, 62, 48].map((width) => (
              <SkeletonBlock key={width} className="h-3" style={{ width: `${width}%` }} />
            ))}
          </div>
        ) : labelsQuery.isError ? (
          <p className="px-2.5 py-2 text-sm text-danger">Could not load the labels.</p>
        ) : matches.length === 0 ? (
          <p className="px-2.5 py-2 text-sm text-ink-2">
            {query.trim() === "" ? "No labels yet." : "No label matches."}
          </p>
        ) : (
          matches.map((label, index) => {
            const selected = label.id === value;
            const alias = aliasMatch(label, query);
            const count =
              counts === undefined
                ? null
                : presetCountValue(counts, { kind: "label", labelId: label.id });
            return (
              <div
                key={label.id}
                id={optionId(index)}
                role="option"
                aria-selected={selected}
                data-active={index === activeIndex || undefined}
                onClick={() => onSelect(label.id)}
                onPointerMove={() => setActive(index)}
                className={cn(
                  "flex h-8 shrink-0 cursor-default items-center gap-2.5 rounded-sm px-2.5 text-[13.5px] text-ink select-none data-[active]:bg-surface-2",
                  selected && "font-[540] text-accent-ink data-[active]:bg-accent-soft",
                )}
              >
                <span aria-hidden className="size-[5px] shrink-0 rounded-full bg-ink-3" />
                <span className="min-w-0 truncate">{label.name}</span>
                {alias !== null && (
                  <span className="min-w-0 truncate text-xs text-ink-2">aka {alias}</span>
                )}
                {count !== null && (
                  <span className="ml-auto pl-2 text-xs text-ink-2 tabular-nums">{count}</span>
                )}
              </div>
            );
          })
        )}
      </div>
      <p className="mt-1.5 border-t border-line px-2.5 pt-2 pb-0.5 text-xs text-ink-2">
        ↑↓ to move, ↵ to filter, ⌘↵ to open the label
      </p>
    </div>
  );
}
