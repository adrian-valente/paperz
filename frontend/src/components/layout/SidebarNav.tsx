/**
 * The source list (A1, slide 02): places, not features. Top: the app name and the collapse
 * button, then the search field (`/` focuses it). LIBRARY: All papers, Seeds, Explored and Needs
 * PDF with their counts (`GET /papers/counts`). LABELS: one disclosure group per active pool,
 * then All labels. EXPLORE: Graph, and Activity with a live ring while the queue works. Foot:
 * Settings, the user menu and the attribution. The active place follows the URL. The route
 * table itself (`src/router.tsx`) is frozen; this only links to it.
 *
 * The admin pages moved into Settings (its Administration list, admins only).
 */

import { useNavigate } from "@tanstack/react-router";
import {
  Activity,
  BookOpen,
  Compass,
  FileExclamationPoint,
  Library,
  PanelLeft,
  Settings,
  Sprout,
  Waypoints,
} from "lucide-react";
import { useId, type ReactNode, type Ref } from "react";

import { Attribution } from "@/components/layout/AppFooter";
import { LiveRing } from "@/components/layout/live-ring";
import { NavItem, type NavCount } from "@/components/layout/nav-item";
import { NAV_SECTION_CLASS } from "@/components/layout/nav-styles";
import { useShellLocation } from "@/components/layout/shell-place";
import { SidebarLabels } from "@/components/layout/sidebar-labels";
import { SessionUserMenu } from "@/components/layout/UserMenu";
import { useQueueActivity } from "@/components/queue/api";
import { SearchBox } from "@/components/search/search-box";
import { useLibraryCounts } from "@/lib/use-library-counts";
import { SIDEBAR_KEYSHORTCUTS } from "@/components/layout/shortcuts";
import { preloadCytoscapeAdapter } from "@/graph/load-adapter";
import { cn } from "@/lib/utils";

function NavSection({ label, children }: { label: string; children: ReactNode }) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={id} className="flex flex-col gap-0.5">
      <p id={id} className={NAV_SECTION_CLASS}>
        {label}
      </p>
      {children}
    </div>
  );
}

/**
 * The app name with its mark, linking to the library. A plain anchor (not the router's `Link`)
 * so it is never marked as the current page next to "All papers".
 */
export function Brand({ onNavigate }: { onNavigate?: () => void }) {
  const navigate = useNavigate();
  return (
    <a
      href="/library"
      onClick={(event) => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
          return;
        }
        event.preventDefault();
        onNavigate?.();
        void navigate({ to: "/library" });
      }}
      className="flex min-w-0 items-center gap-2 rounded-sm text-[0.9375rem] font-[650] tracking-[-0.01em] text-ink outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
    >
      <span aria-hidden className="grid size-[22px] shrink-0 place-items-center rounded-[7px] bg-primary text-primary-foreground">
        <BookOpen className="size-[13px]" strokeWidth={2} />
      </span>
      paperz
    </a>
  );
}

export interface SidebarNavProps {
  /** `drawer`: inside the narrow window's drawer (the toggle closes it). */
  variant?: "sidebar" | "drawer";
  onToggle: () => void;
  /** After following a link (the drawer closes). */
  onNavigate?: () => void;
  searchInputRef?: Ref<HTMLInputElement>;
  className?: string;
}

export function SidebarNav({ variant = "sidebar", onToggle, onNavigate, searchInputRef, className }: SidebarNavProps) {
  const { place, labelId } = useShellLocation();
  const counts = useLibraryCounts();
  const activity = useQueueActivity();
  const busy = activity.data?.busy ?? false;

  const count = (pick: (data: NonNullable<typeof counts.data>) => number): NavCount =>
    counts.data !== undefined ? pick(counts.data) : counts.isPending ? "loading" : null;

  return (
    <div
      className={cn(
        "flex h-full min-h-0 flex-col bg-sidebar px-2.5 pt-3 pb-2.5 text-[0.84375rem] leading-[18px]",
        className,
      )}
    >
      <div className="mb-2 flex h-8 shrink-0 items-center pr-1.5 pl-2">
        <Brand onNavigate={onNavigate} />
        <button
          type="button"
          onClick={onToggle}
          aria-label={variant === "drawer" ? "Close sidebar" : "Collapse sidebar"}
          aria-keyshortcuts={SIDEBAR_KEYSHORTCUTS}
          title={variant === "drawer" ? "Close sidebar" : "Collapse sidebar"}
          className="ml-auto grid size-7 place-items-center rounded-sm text-ink-2 outline-none transition-colors duration-(--duration-fast) hover:bg-ink/[0.045] hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <PanelLeft aria-hidden className="size-4" strokeWidth={1.6} />
        </button>
      </div>
      <div role="search" className="mb-1.5 shrink-0">
        <SearchBox inputRef={searchInputRef} />
      </div>

      <nav
        aria-label="Main"
        data-flip-scope=""
        className="-mx-2.5 flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto overscroll-contain px-2.5 pb-2 [scrollbar-width:thin]"
      >
        <NavSection label="Library">
          <NavItem
            to="/library"
            icon={Library}
            label="All papers"
            active={place === "all"}
            count={count((data) => data.all ?? 0)}
            onNavigate={onNavigate}
          />
          <NavItem
            to="/library"
            search={{ seed: "seed" }}
            icon={Sprout}
            label="Seeds"
            active={place === "seeds"}
            count={count((data) => data.seeds ?? 0)}
            onNavigate={onNavigate}
          />
          <NavItem
            to="/library"
            search={{ seed: "explored" }}
            icon={Compass}
            label="Explored"
            active={place === "explored"}
            count={count((data) => data.explored ?? 0)}
            onNavigate={onNavigate}
          />
          <NavItem
            to="/needs-pdf"
            icon={FileExclamationPoint}
            label="Needs PDF"
            active={place === "needs-pdf"}
            count={count((data) => data.needs_pdf ?? 0)}
            countTone="amber"
            onNavigate={onNavigate}
          />
        </NavSection>

        <SidebarLabels
          activeLabelId={labelId}
          labelsPageActive={place === "labels" && labelId === null}
          counts={{ counts: counts.data, pending: counts.isPending }}
          onNavigate={onNavigate}
        />

        <NavSection label="Explore">
          <NavItem
            to="/graph"
            icon={Waypoints}
            label="Graph"
            active={place === "graph"}
            onNavigate={onNavigate}
            onIntent={preloadCytoscapeAdapter}
          />
          <NavItem
            to="/queue"
            icon={Activity}
            label="Activity"
            active={place === "activity"}
            description={busy ? "The queue is processing" : activity.data?.paused ? "The queue is paused" : undefined}
            trailing={busy ? <LiveRing className="ml-auto" /> : undefined}
            onNavigate={onNavigate}
          />
        </NavSection>
      </nav>

      <div className="-mx-2.5 flex shrink-0 flex-col gap-0.5 border-t border-line px-2.5 pt-2">
        <NavItem to="/settings" icon={Settings} label="Settings" active={place === "settings"} onNavigate={onNavigate} />
        <SessionUserMenu />
        <Attribution className="px-2.5 pt-1.5 pb-0.5" />
      </div>
    </div>
  );
}
