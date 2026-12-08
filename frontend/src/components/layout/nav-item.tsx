/**
 * One row of the source list (A1, slide 02): icon, label and an optional count on the right.
 * The active row is a raised surface with a green icon. The link is named by its label alone
 * (so "Needs PDF" stays "Needs PDF" while its count changes); the count is its description.
 * While counts load, a small skeleton holds the number's place (never a zero).
 */

import { Link } from "@tanstack/react-router";
import type { LucideIcon } from "lucide-react";
import { useId, type ReactNode } from "react";

import { NAV_ROW_ACTIVE_CLASS, NAV_ROW_CLASS } from "@/components/layout/nav-styles";
import { cn } from "@/lib/utils";

/** The app routes the sidebar links to. */
export type NavTarget = "/library" | "/needs-pdf" | "/labels" | "/graph" | "/queue" | "/settings";

/** `loading` shows the skeleton, `null` shows nothing (e.g. the counts failed to load). */
export type NavCount = number | "loading" | null;

export interface NavItemProps {
  to: NavTarget;
  search?: Record<string, string>;
  icon: LucideIcon;
  label: string;
  active: boolean;
  count?: NavCount;
  countTone?: "default" | "amber";
  /** What the count counts, for its description: default papers. */
  countUnit?: readonly [singular: string, plural: string];
  /** Shown at the right instead of a count (the Activity ring). */
  trailing?: ReactNode;
  /** Extra description for assistive technology (e.g. "The queue is processing"). */
  description?: string;
  onNavigate?: () => void;
  /** Hover or keyboard focus: the user is likely to follow the link (preload its page's code). */
  onIntent?: () => void;
}

const PAPERS = ["paper", "papers"] as const;

/** The router marks a link current only on an exact match; the shell decides the rest. */
const EXACT = { exact: true } as const;

export function NavCountText({ count, tone = "default" }: { count: NavCount; tone?: "default" | "amber" }) {
  if (count === null) return null;
  if (count === "loading") {
    return <span aria-hidden className="ml-auto h-2.5 w-5 rounded-[4px] bg-surface-sunk motion-safe:animate-pulse" />;
  }
  return (
    <span
      aria-hidden
      className={cn(
        "ml-auto text-xs tabular-nums",
        tone === "amber" && count > 0 ? "text-amber-ink" : "text-ink-2",
      )}
    >
      {count}
    </span>
  );
}

export function NavItem({
  to,
  search,
  icon: Icon,
  label,
  active,
  count,
  countTone = "default",
  countUnit = PAPERS,
  trailing,
  description,
  onNavigate,
  onIntent,
}: NavItemProps) {
  const descriptionId = useId();
  const parts = [typeof count === "number" ? `${count} ${count === 1 ? countUnit[0] : countUnit[1]}` : null, description]
    .filter((part): part is string => part != null && part !== "");
  return (
    <>
      <Link
        to={to}
        search={search ?? {}}
        activeOptions={EXACT}
        aria-label={label}
        aria-current={active ? "page" : undefined}
        aria-describedby={parts.length > 0 ? descriptionId : undefined}
        onClick={onNavigate}
        onPointerEnter={onIntent}
        onFocus={onIntent}
        className={cn(NAV_ROW_CLASS, active && NAV_ROW_ACTIVE_CLASS)}
      >
        <Icon aria-hidden className={cn("size-4 shrink-0", active ? "text-accent-text" : "text-ink-2")} strokeWidth={1.6} />
        <span className="min-w-0 truncate">{label}</span>
        {trailing ?? (count !== undefined && <NavCountText count={count} tone={countTone} />)}
      </Link>
      {parts.length > 0 && (
        <span id={descriptionId} hidden>
          {parts.join(", ")}
        </span>
      )}
    </>
  );
}
