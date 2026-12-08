/**
 * A segmented control (slide 05: "All 30 · Background 14 · Uses data 4 · Unresolved 9"; the
 * Appearance switch). Single choice on a sunken track; the chosen segment is a raised surface.
 * Radix ToggleGroup (a `radiogroup` of `radio`s): arrow keys move between segments, the choice can
 * never be cleared.
 */

import { ToggleGroup } from "radix-ui";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface SegmentedOption<V extends string> {
  value: V;
  label: ReactNode;
  /** A count shown after the label in tabular figures. */
  count?: ReactNode;
  icon?: ReactNode;
  disabled?: boolean;
}

export interface SegmentedControlProps<V extends string> {
  options: readonly SegmentedOption<V>[];
  value: V;
  onValueChange: (value: V) => void;
  /** Accessible name of the group ("Citation type"). */
  "aria-label": string;
  /** Segments share the full width. */
  fill?: boolean;
  className?: string;
}

export function SegmentedControl<V extends string>({
  options,
  value,
  onValueChange,
  "aria-label": ariaLabel,
  fill = false,
  className,
}: SegmentedControlProps<V>) {
  return (
    <ToggleGroup.Root
      type="single"
      value={value}
      onValueChange={(next) => {
        const option = options.find((candidate) => candidate.value === next);
        if (option !== undefined) onValueChange(option.value);
      }}
      aria-label={ariaLabel}
      className={cn(
        "gap-0.5 rounded-sm bg-surface-sunk p-0.5",
        fill ? "flex w-full" : "inline-flex",
        className,
      )}
    >
      {options.map((option) => (
        <ToggleGroup.Item
          key={option.value}
          value={option.value}
          disabled={option.disabled}
          className={cn(
            "inline-flex h-[26px] items-center justify-center gap-1.5 rounded-[6px] px-2.5 text-[0.78125rem] whitespace-nowrap text-ink-2 outline-none",
            "transition-colors duration-(--duration-fast) hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60 disabled:pointer-events-none disabled:opacity-50",
            "data-[state=on]:bg-surface data-[state=on]:font-[560] data-[state=on]:text-ink data-[state=on]:shadow-sm",
            "[&_svg]:size-3 [&_svg]:shrink-0",
            fill && "flex-1",
          )}
        >
          {option.icon}
          {option.label}
          {option.count !== undefined && option.count !== null && (
            <>
              {/* A space for the accessible name ("Background 14"); flex drops it from layout. */}{" "}
              <span className="text-[0.71875rem] font-normal text-ink-2 tabular-nums">{option.count}</span>
            </>
          )}
        </ToggleGroup.Item>
      ))}
    </ToggleGroup.Root>
  );
}
