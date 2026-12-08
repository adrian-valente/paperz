/**
 * The disclosure stack of the paper page (A3, slides 04, 05, 12).
 *
 * `DisclosureGroup` is a section label (READING, YOURS, RECORD) over a rounded card of rows.
 * `DisclosureRow` is one row: icon, title, a one-line live preview, a count, an optional amber
 * stale dot and a chevron. It unfolds in place:
 *
 * - Open: the panel fades in and rises 6 px while the rows below slide down from where they were
 *   (FLIP, 240 ms, transform and opacity only; never height).
 * - Close: the panel leaves the flow and fades out while the rows below slide up (180 ms). When
 *   its header was pinned (scrolled into the panel), the page is re-anchored so the header stays
 *   where it is and nothing jumps.
 * - While open, the header sticks to the top of the scroll container (offset:
 *   `--disclosure-sticky-top`, default 0) and shows "Collapse"; Esc inside an open row collapses
 *   it and returns focus to its header (inner widgets that use Esc should call
 *   `event.preventDefault()`, as Radix popovers and menus do).
 * - Reduced motion: no travel; the panel cross-fades in 120 ms.
 * - The panel renders on first open and then stays mounted (hidden while closed), so reopening
 *   is instant and its state (scroll, inputs) survives.
 * - `rememberScope` (e.g. `paper:<id>`) remembers the open state per scope and row id in
 *   `localStorage` (see `disclosure-memory.ts`).
 *
 * Built on Radix Collapsible: the header is a button with `aria-expanded`/`aria-controls`,
 * inside a heading; its accessible name is the title (plus the stale label), the preview and
 * count are its description.
 */

import { ChevronRight } from "lucide-react";
import { Collapsible } from "radix-ui";
import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import { readRememberedOpen, rememberOpen } from "@/components/primitives/disclosure-memory";
import {
  flipScopeOf,
  followingElements,
  scrollByInstant,
  scrollContainerOf,
} from "@/components/primitives/dom";
import { StaleDot } from "@/components/primitives/status-dot";
import { useFlip } from "@/components/primitives/use-flip";
import { DISTANCE, DURATION, EASING, prefersReducedMotion } from "@/lib/motion";
import { cn } from "@/lib/utils";

type HeadingLevel = 2 | 3 | 4;

export interface DisclosureRowProps {
  /** Stable row id ("references"): DOM ids and the remembered state. */
  id: string;
  /** Remember the open state under this scope (e.g. `paper:${paperId}`); omit to not remember. */
  rememberScope?: string;
  icon?: ReactNode;
  title: ReactNode;
  /** One-line live preview shown while closed (truncated with an ellipsis). */
  preview?: ReactNode;
  /** Set the preview in the reading serif (abstract, summary). */
  serifPreview?: boolean;
  /** Count or short meta on the right ("63", "8 fields · 3 contributions"). */
  count?: ReactNode;
  /** Amber stale dot after the title; a string is its accessible label. */
  stale?: boolean | string;
  defaultOpen?: boolean;
  /** Controlled open state (with `onOpenChange`). */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** The panel: rendered on first open, then kept mounted. */
  children: ReactNode;
  /** `wide` drops the icon-column indent (lists, tables). */
  panelVariant?: "indented" | "wide";
  className?: string;
  panelClassName?: string;
  headingLevel?: HeadingLevel;
}

type PendingMotion = "open" | "close" | { pinnedHeaderTop: number } | null;

function rememberedOrDefault(scope: string | undefined, id: string, fallback: boolean): boolean {
  return (scope === undefined ? undefined : readRememberedOpen(scope, id)) ?? fallback;
}

export function DisclosureRow({
  id,
  rememberScope,
  icon,
  title,
  preview,
  serifPreview = false,
  count,
  stale = false,
  defaultOpen = false,
  open: openProp,
  onOpenChange,
  children,
  panelVariant = "indented",
  className,
  panelClassName,
  headingLevel = 3,
}: DisclosureRowProps) {
  const [ownOpen, setOwnOpen] = useState(() => rememberedOrDefault(rememberScope, id, defaultOpen));
  const open = openProp ?? ownOpen;
  const [mounted, setMounted] = useState(open);
  const [closing, setClosing] = useState(false);

  // Same component, new scope (e.g. J/K to the next paper): take that scope's remembered state.
  const memoryKey = `${rememberScope ?? ""}\u0000${id}`;
  const [shownKey, setShownKey] = useState(memoryKey);
  if (shownKey !== memoryKey) {
    setShownKey(memoryKey);
    setOwnOpen(rememberedOrDefault(rememberScope, id, defaultOpen));
    setClosing(false);
  }
  if (open && !mounted) setMounted(true);

  const sectionRef = useRef<HTMLElement>(null);
  const headerRef = useRef<HTMLHeadingElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const pendingMotion = useRef<PendingMotion>(null);
  const openRef = useRef(open);
  useLayoutEffect(() => {
    openRef.current = open;
  });
  const panelAnimation = useRef<Animation | null>(null);
  const flip = useFlip();

  const commit = (next: boolean): void => {
    if (openProp === undefined) setOwnOpen(next);
    onOpenChange?.(next);
    if (rememberScope !== undefined) rememberOpen(rememberScope, id, next);
  };

  const setOpen = (next: boolean): void => {
    if (next === open) return;
    const section = sectionRef.current;
    const header = headerRef.current;
    const reduced = prefersReducedMotion();
    panelAnimation.current?.cancel();
    panelAnimation.current = null;

    if (next) {
      if (section !== null && !reduced) {
        flip.capture(followingElements(section, flipScopeOf(section)), { duration: DURATION.unfold });
      }
      pendingMotion.current = "open";
      setClosing(false);
      setMounted(true);
      commit(true);
      return;
    }

    const panel = panelRef.current;
    if (panel === null || typeof panel.animate !== "function") {
      // No Web Animations API: close at once.
      setClosing(false);
      commit(false);
      return;
    }
    if (section !== null && header !== null) {
      const headerTop = header.getBoundingClientRect().top;
      if (headerTop - section.getBoundingClientRect().top > 1) {
        // Pinned: close at once and keep the header where the reader sees it.
        pendingMotion.current = { pinnedHeaderTop: headerTop };
        setClosing(false);
        commit(false);
        return;
      }
      if (!reduced) {
        flip.capture(followingElements(section, flipScopeOf(section)), { duration: DURATION.base });
      }
    }
    pendingMotion.current = "close";
    setClosing(true);
    commit(false);
  };

  // After the DOM reflects the change, before paint (FLIP of the rows below runs in useFlip).
  useLayoutEffect(() => {
    const motion = pendingMotion.current;
    if (motion === null) return;
    pendingMotion.current = null;
    const panel = panelRef.current;
    const reduced = prefersReducedMotion();

    if (typeof motion === "object") {
      const header = headerRef.current;
      const section = sectionRef.current;
      if (header !== null && section !== null) {
        scrollByInstant(scrollContainerOf(section), header.getBoundingClientRect().top - motion.pinnedHeaderTop);
      }
      return;
    }

    const canAnimate = panel !== null && typeof panel.animate === "function";
    if (motion === "open") {
      if (!canAnimate) return;
      panelAnimation.current = panel.animate(
        reduced
          ? [{ opacity: 0 }, { opacity: 1 }]
          : [
              { opacity: 0, transform: `translateY(${DISTANCE.unfoldRise}px)` },
              { opacity: 1, transform: "translateY(0)" },
            ],
        { duration: reduced ? DURATION.fast : DURATION.unfold, easing: reduced ? EASING.linear : EASING.out },
      );
      return;
    }

    // Close: the panel is out of the flow and fades while the rows below slide up over it.
    if (!canAnimate) return;
    const animation = panel.animate([{ opacity: 1 }, { opacity: 0 }], {
      duration: reduced ? DURATION.fast : DURATION.base,
      easing: reduced ? EASING.linear : EASING.out,
      fill: "forwards",
    });
    panelAnimation.current = animation;
    // The animation holds opacity 0 (fill: forwards) until the next toggle cancels it, so the
    // panel never flashes back between this callback and the re-render that hides it.
    animation.addEventListener("finish", () => {
      if (panelAnimation.current !== animation) return;
      if (openRef.current) {
        animation.cancel(); // the parent kept it open (controlled): show it again
        panelAnimation.current = null;
      }
      setClosing(false);
    });
  });

  const onKeyDown = (event: KeyboardEvent<HTMLElement>): void => {
    if (event.key !== "Escape" || !open || event.defaultPrevented) return;
    // Portaled content (menus, popovers) bubbles through React but is not inside the row.
    if (!(event.target instanceof Node) || !event.currentTarget.contains(event.target)) return;
    event.preventDefault();
    buttonRef.current?.focus();
    setOpen(false);
  };

  const reactId = useId();
  const titleId = `${reactId}-title`;
  const staleId = `${reactId}-stale`;
  const describedById = `${reactId}-description`;
  const staleLabel = typeof stale === "string" ? stale : "Out of date";
  const Heading = `h${headingLevel}` as const;

  return (
    <Collapsible.Root open={open || closing} onOpenChange={setOpen} asChild>
      <section
        ref={sectionRef}
        id={`disclosure-${id}`}
        data-disclosure-row={id}
        data-state={open ? "open" : "closed"}
        className={cn("relative", className)}
        onKeyDown={onKeyDown}
      >
        <Heading
          ref={headerRef}
          className={cn(
            "m-0",
            open &&
              "sticky top-[var(--disclosure-sticky-top,0px)] z-10 shadow-[0_1px_0_var(--color-line)]",
          )}
        >
          <Collapsible.Trigger asChild>
            <button
              ref={buttonRef}
              type="button"
              aria-labelledby={stale === false ? titleId : `${titleId} ${staleId}`}
              aria-describedby={describedById}
              onClick={(event) => {
                // Toggle from our own state: during the closing fade Radix still sees "open".
                event.preventDefault();
                setOpen(!open);
              }}
              className={cn(
                "grid h-(--height-row) w-full grid-cols-[1.25rem_minmax(0,8.25rem)_minmax(0,1fr)_auto_0.875rem] items-center gap-x-3 bg-surface px-4 text-left text-ink outline-none",
                "transition-colors duration-(--duration-fast) hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:ring-inset",
              )}
            >
              <span aria-hidden className="flex text-ink-2 [&_svg]:size-4">
                {icon}
              </span>
              <span className="flex min-w-0 items-center gap-2 text-[0.90625rem] font-[560]">
                <span id={titleId} className="truncate">
                  {title}
                </span>
                {stale !== false && (
                  <span id={staleId} className="flex">
                    <StaleDot label={staleLabel} />
                  </span>
                )}
              </span>
              <span
                className={cn(
                  "min-w-0 truncate text-ink-2",
                  serifPreview ? "font-serif text-[0.90625rem]" : "text-[0.84375rem]",
                )}
              >
                {open ? null : preview}
              </span>
              <span className="flex items-center gap-2 text-[0.78125rem] whitespace-nowrap text-ink-2 tabular-nums">
                {open && (
                  <span aria-hidden className="font-[560] text-accent-text">
                    Collapse
                  </span>
                )}
                {count}
              </span>
              <ChevronRight
                aria-hidden
                strokeWidth={2}
                className={cn(
                  "size-3.5 text-ink-3 transition-transform duration-(--duration-base) ease-out motion-reduce:transition-none",
                  open && "rotate-90",
                )}
              />
              <span id={describedById} hidden>
                {preview}
                {count === undefined || count === null ? null : <> · {count}</>}
              </span>
            </button>
          </Collapsible.Trigger>
        </Heading>
        <Collapsible.Content
          ref={panelRef}
          forceMount
          hidden={!(open || closing)}
          aria-hidden={closing || undefined}
          data-closing={closing || undefined}
          className={cn(
            panelVariant === "indented" ? "pt-1 pr-5 pb-5 pl-12" : "px-5 pt-1 pb-5",
            closing && "pointer-events-none absolute inset-x-0",
            panelClassName,
          )}
        >
          {mounted ? children : null}
        </Collapsible.Content>
      </section>
    </Collapsible.Root>
  );
}

export interface DisclosureGroupProps {
  /** The small-caps section label: "Reading", "Yours", "Record". */
  label: ReactNode;
  children: ReactNode;
  className?: string;
  headingLevel?: HeadingLevel;
}

export function DisclosureGroup({ label, children, className, headingLevel = 2 }: DisclosureGroupProps) {
  const labelId = useId();
  const Heading = `h${headingLevel}` as const;
  return (
    <section aria-labelledby={labelId} className={cn("mt-7 first:mt-0", className)}>
      <Heading id={labelId} className="caps m-0 px-4 pb-2">
        {label}
      </Heading>
      {/* overflow-clip (not hidden) rounds the corners without creating a scroll container, so
          an open row's header can still stick to the page's scroller. */}
      <div className="overflow-clip rounded-lg bg-surface shadow-sm [&>*+*]:border-t [&>*+*]:border-line">
        {children}
      </div>
    </section>
  );
}
