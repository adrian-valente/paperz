/**
 * The single-choice list inside a filter pill's popover (Type, Origin): a `listbox` that takes
 * focus when the popover opens, with the active option followed by `aria-activedescendant`.
 * ↑/↓, Home/End move; Enter or Space picks; a click picks. Styled as the deck's menu items
 * (`.rr-mi`, the chosen one in the soft green).
 */

import { Check } from "lucide-react";
import { useId, useState, type KeyboardEvent, type ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface PillOption {
  value: string;
  label: ReactNode;
  /** Secondary text at the right ("added by you"). */
  hint?: ReactNode;
}

export function PillListbox({
  label,
  options,
  value,
  onSelect,
}: {
  /** The listbox's accessible name ("Type"). */
  label: string;
  options: readonly PillOption[];
  /** The chosen value, or null. */
  value: string | null;
  onSelect: (value: string) => void;
}) {
  const id = useId();
  const selectedIndex = options.findIndex((option) => option.value === value);
  const [active, setActive] = useState(Math.max(0, selectedIndex));
  const optionId = (index: number) => `${id}-option-${index}`;

  const move = (index: number) => {
    const next = Math.max(0, Math.min(options.length - 1, index));
    setActive(next);
    document.getElementById(optionId(next))?.scrollIntoView({ block: "nearest" });
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const keys: Record<string, () => void> = {
      ArrowDown: () => move(active + 1),
      ArrowUp: () => move(active - 1),
      Home: () => move(0),
      End: () => move(options.length - 1),
      Enter: () => {
        const option = options[active];
        if (option !== undefined) onSelect(option.value);
      },
      " ": () => {
        const option = options[active];
        if (option !== undefined) onSelect(option.value);
      },
    };
    const action = keys[event.key];
    if (action === undefined) return;
    event.preventDefault();
    action();
  };

  return (
    <div
      role="listbox"
      aria-label={label}
      tabIndex={0}
      aria-activedescendant={options.length > 0 ? optionId(active) : undefined}
      onKeyDown={onKeyDown}
      className="flex max-h-80 flex-col overflow-y-auto rounded-md outline-none"
    >
      {options.map((option, index) => {
        const selected = option.value === value;
        return (
          <div
            key={option.value}
            id={optionId(index)}
            role="option"
            aria-selected={selected}
            onClick={() => onSelect(option.value)}
            onPointerMove={() => setActive(index)}
            data-active={index === active || undefined}
            className={cn(
              "flex h-8 shrink-0 cursor-default items-center gap-2.5 rounded-sm px-2.5 text-[13.5px] whitespace-nowrap text-ink select-none",
              "data-[active]:bg-surface-2",
              selected && "font-[540] text-accent-ink data-[active]:bg-accent-soft",
            )}
          >
            <span className="flex min-w-0 flex-1 items-center gap-2">{option.label}</span>
            {option.hint !== undefined && <span className="text-xs text-ink-2">{option.hint}</span>}
            <Check aria-hidden className={cn("size-3.5 shrink-0", selected ? "opacity-100" : "opacity-0")} />
          </div>
        );
      })}
    </div>
  );
}
