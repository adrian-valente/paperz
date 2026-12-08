/**
 * The Label filter's picker (slide 03, note 2): one combobox over the labels of every active
 * pool, grouped under the pool's name (manual pools marked "manual"), each label with its
 * count in the current origin (F1: its seeds by default, as the list it opens). Typing matches
 * names **and aliases** (design §9.5, the shared `labelMatches`);
 * a match found through an alias shows it. ↑/↓ move, Enter filters the list by the label,
 * ⌘/Ctrl+Enter opens the label's page. The chosen label is sent as `label_id` (R4).
 */

import { useNavigate } from "@tanstack/react-router";
import { Search } from "lucide-react";
import { useId, useMemo, useState, type KeyboardEvent } from "react";

import { labelMatches } from "@/components/papers/label-utils";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { useLibraryCounts } from "@/lib/use-library-counts";
import { presetCountValue, type SeedFilter } from "@/routes/library/library-filter-state";
import { useAllPoolLabels, type PoolLabelEntry } from "@/routes/library/use-all-pool-labels";
import { cn } from "@/lib/utils";

interface PoolGroup {
  poolId: string;
  name: string;
  manual: boolean;
  entries: { entry: PoolLabelEntry; index: number }[];
}

function aliasMatch(entry: PoolLabelEntry, query: string): string | null {
  const q = query.trim().toLowerCase();
  if (q === "" || entry.label.name.toLowerCase().includes(q)) return null;
  return (entry.label.aliases ?? []).find((alias) => alias.toLowerCase().includes(q)) ?? null;
}

export function LabelFilterPicker({
  value,
  origin,
  onSelect,
}: {
  /** The filtered label id, or null. */
  value: string | null;
  /** The list's origin: each label's count is the one picking it would show. */
  origin: SeedFilter;
  onSelect: (labelId: string) => void;
}) {
  const id = useId();
  const navigate = useNavigate();
  const labelsQuery = useAllPoolLabels();
  const counts = useLibraryCounts().data;
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);

  const entries = useMemo(() => labelsQuery.data ?? [], [labelsQuery.data]);
  const matches = useMemo(
    () => entries.filter((entry) => labelMatches(entry.label, query)),
    [entries, query],
  );
  // Pools by name (the API's order), the manual ones ("My labels") last, as in slide 03; the
  // options are indexed in that visual order so ↑/↓ follow the screen.
  const { groups, ordered } = useMemo(() => {
    const byPool = new Map<string, PoolGroup>();
    for (const entry of matches) {
      let group = byPool.get(entry.pool.id);
      if (group === undefined) {
        group = { poolId: entry.pool.id, name: entry.pool.name, manual: !entry.pool.auto_label, entries: [] };
        byPool.set(entry.pool.id, group);
      }
      group.entries.push({ entry, index: 0 });
    }
    const sorted = [...byPool.values()].sort((a, b) => Number(a.manual) - Number(b.manual));
    const flat: PoolLabelEntry[] = [];
    for (const group of sorted) {
      for (const option of group.entries) {
        option.index = flat.length;
        flat.push(option.entry);
      }
    }
    return { groups: sorted, ordered: flat };
  }, [matches]);

  const activeIndex = Math.min(active, Math.max(0, ordered.length - 1));
  const optionId = (index: number) => `${id}-label-${index}`;
  const listboxId = `${id}-labels`;

  const move = (index: number) => {
    const next = Math.max(0, Math.min(ordered.length - 1, index));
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
    const entry = ordered[activeIndex];
    if (entry === undefined) return;
    event.preventDefault();
    if (event.metaKey || event.ctrlKey) {
      void navigate({ to: "/labels/$labelId", params: { labelId: entry.label.id } });
      return;
    }
    onSelect(entry.label.id);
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
          groups.map((group) => (
            <div key={group.poolId} role="group" aria-labelledby={`${id}-pool-${group.poolId}`} className="flex flex-col">
              <div className="flex h-7 shrink-0 items-end gap-2 px-2.5 pb-1">
                <span id={`${id}-pool-${group.poolId}`} className="caps">
                  {group.name}
                </span>
                {group.manual && (
                  <span className="inline-flex h-4 items-center rounded-xs px-1.5 text-[10px] font-semibold tracking-[0.02em] text-ink-2 shadow-[inset_0_0_0_1px_var(--color-line-strong)]">
                    manual
                  </span>
                )}
              </div>
              {group.entries.map(({ entry, index }) => {
                const selected = entry.label.id === value;
                const alias = aliasMatch(entry, query);
                const count =
                  counts === undefined
                    ? null
                    : presetCountValue(counts, { kind: "label", labelId: entry.label.id, origin });
                return (
                  <div
                    key={entry.label.id}
                    id={optionId(index)}
                    role="option"
                    aria-selected={selected}
                    data-active={index === activeIndex || undefined}
                    onClick={() => onSelect(entry.label.id)}
                    onPointerMove={() => setActive(index)}
                    className={cn(
                      "flex h-8 shrink-0 cursor-default items-center gap-2.5 rounded-sm px-2.5 text-[13.5px] text-ink select-none data-[active]:bg-surface-2",
                      selected && "font-[540] text-accent-ink data-[active]:bg-accent-soft",
                    )}
                  >
                    <span aria-hidden className="size-[5px] shrink-0 rounded-full bg-ink-3" />
                    <span className="min-w-0 truncate">{entry.label.name}</span>
                    {alias !== null && (
                      <span className="min-w-0 truncate text-xs text-ink-2">aka {alias}</span>
                    )}
                    {count !== null && (
                      <span className="ml-auto pl-2 text-xs text-ink-2 tabular-nums">{count}</span>
                    )}
                  </div>
                );
              })}
            </div>
          ))
        )}
      </div>
      <p className="mt-1.5 border-t border-line px-2.5 pt-2 pb-0.5 text-xs text-ink-2">
        ↑↓ to move, ↵ to filter, ⌘↵ to open the label
      </p>
    </div>
  );
}
