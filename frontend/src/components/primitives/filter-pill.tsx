/**
 * A filter pill of the library bar (slides 02, 03). Inactive: "Type ⌄", opening its picker in a
 * popover (`children`). Active (`value` set): a green pill "Label: name ×" whose label reopens
 * the picker and whose × (`onClear`) removes the filter. Without `children` the pill is a plain
 * button (`onClick`).
 */

import { ChevronDown, X } from "lucide-react";
import type { ReactNode } from "react";

import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

export interface FilterPillProps {
  /** The filter's name: "Type", "Label", "Origin", "Year". */
  label: string;
  /** The active value (e.g. a label name); the pill is active when set. */
  value?: ReactNode;
  /** Removes the filter (the × of an active pill). */
  onClear?: () => void;
  /** The picker shown in a popover under the pill. */
  children?: ReactNode;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** For a pill without a popover. */
  onClick?: () => void;
  icon?: ReactNode;
  align?: "start" | "center" | "end";
  popoverClassName?: string;
  className?: string;
}

const PILL =
  "inline-flex h-[30px] items-center gap-1.5 rounded-full text-sm whitespace-nowrap outline-none transition-colors duration-(--duration-fast) focus-visible:ring-2 focus-visible:ring-ring/60 [&_svg]:size-3.5 [&_svg]:shrink-0";

export function FilterPill({
  label,
  value,
  onClear,
  children,
  open,
  onOpenChange,
  onClick,
  icon,
  align = "start",
  popoverClassName,
  className,
}: FilterPillProps) {
  const active = value !== undefined && value !== null && value !== false;
  const hasPopover = children !== undefined && children !== null;

  const trigger = active ? (
    <button
      type="button"
      onClick={hasPopover ? undefined : onClick}
      className={cn(PILL, "rounded-l-full rounded-r-none pr-1 pl-3 font-[540] text-accent-ink")}
    >
      {icon}
      <span>
        {label}: {value}
      </span>
    </button>
  ) : (
    <button
      type="button"
      onClick={hasPopover ? undefined : onClick}
      className={cn(
        PILL,
        "bg-surface pr-2.5 pl-3 text-ink shadow-xs hover:bg-surface-2 data-[state=open]:bg-surface-2 [&_svg]:text-ink-3",
        className,
      )}
    >
      {icon}
      {label}
      {hasPopover && <ChevronDown aria-hidden />}
    </button>
  );

  const withPopover = hasPopover ? (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>{trigger}</PopoverTrigger>
      <PopoverContent
        align={align}
        sideOffset={6}
        className={cn("w-auto min-w-56 rounded-lg border-0 p-1.5 shadow-md", popoverClassName)}
      >
        {children}
      </PopoverContent>
    </Popover>
  ) : (
    trigger
  );

  if (!active) return withPopover;
  return (
    <span
      role="group"
      aria-label={`${label} filter`}
      data-active=""
      className={cn("inline-flex h-[30px] items-center rounded-full bg-accent-soft", className)}
    >
      {withPopover}
      {onClear !== undefined && (
        <button
          type="button"
          onClick={onClear}
          aria-label={`Remove ${label} filter`}
          className="mr-1 grid size-5 place-items-center rounded-full text-accent-ink outline-none transition-colors duration-(--duration-fast) hover:bg-accent-ink/10 focus-visible:ring-2 focus-visible:ring-ring/60 [&_svg]:size-3"
        >
          <X aria-hidden strokeWidth={2.25} />
        </button>
      )}
    </span>
  );
}
