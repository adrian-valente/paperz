/**
 * The authenticated app shell (sprint 5, A1; slides 02, 12 and 13): the source-list sidebar
 * (232 px), folded to a 56 px rail by its collapse button (remembered) or by default between 900
 * and 1200 px and in the reader; under 900 px a drawer opened from the top bar (Esc or a click
 * outside closes it, so does picking a place). The content area turns pages with a short fade
 * and rise; the sidebar never moves. Global shortcuts: `/` search, `?` keyboard help, ⌘\ the
 * sidebar. The window scrolls and the sidebar is sticky, except on full-bleed pages (the graph,
 * `shell-layout.ts`), which fill the window under the top bar without padding or page scroll.
 */

import { useRouterState } from "@tanstack/react-router";
import { PanelLeft } from "lucide-react";
import { Suspense, useCallback, useId, useMemo, useRef, useState, type ReactNode } from "react";

import { AppFooter } from "@/components/layout/AppFooter";
import { KeyboardHelp } from "@/components/layout/KeyboardHelp";
import { LiveRing } from "@/components/layout/live-ring";
import { PageTransition } from "@/components/layout/PageTransition";
import { ShellContext, type ShellContextValue } from "@/components/layout/shell-context";
import { shellLayoutFor } from "@/components/layout/shell-layout";
import {
  DRAWER_QUERY,
  RAIL_DEFAULT_QUERY,
  resolveShellMode,
  setSidebarPreference,
  useSidebarPreference,
} from "@/components/layout/sidebar-state";
import { SidebarNav } from "@/components/layout/SidebarNav";
import { SidebarRail } from "@/components/layout/SidebarRail";
import { useMediaQuery } from "@/components/layout/use-media-query";
import { useShellShortcuts } from "@/components/layout/use-shell-shortcuts";
import { SideSheet } from "@/components/primitives/side-sheet";
import { useQueueActivity } from "@/components/queue/api";
import { SkeletonBlock, SkeletonList } from "@/components/primitives/skeletons";
import { useFlip } from "@/components/primitives/use-flip";
import { SearchBox } from "@/components/search/search-box";
import { DURATION } from "@/lib/motion";
import { SIDEBAR_KEYSHORTCUTS } from "@/components/layout/shortcuts";
import { cn } from "@/lib/utils";

const READER_PATH = /^\/papers\/[^/]+\/read$/;

/** Holds the page's place while a lazily loaded route arrives. */
function RouteSkeleton() {
  return (
    <div className="mx-auto w-full max-w-[860px] pt-4">
      <SkeletonBlock className="mb-6 h-7 w-48" />
      <SkeletonList rows={8} label="Loading page" />
    </div>
  );
}

/** The narrow window's sidebar button; a small live ring on it while the queue works (the
 * sidebar's Activity ring is out of sight while the drawer is closed). */
function OpenSidebarButton({ expanded, onOpen }: { expanded: boolean; onOpen: () => void }) {
  const activity = useQueueActivity();
  const busy = activity.data?.busy ?? false;
  const busyId = useId();
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-label="Open sidebar"
      aria-expanded={expanded}
      aria-keyshortcuts={SIDEBAR_KEYSHORTCUTS}
      aria-describedby={busy ? busyId : undefined}
      title="Open sidebar"
      className="relative grid size-8 shrink-0 place-items-center rounded-sm bg-surface text-ink-2 shadow-xs outline-none transition-colors duration-(--duration-fast) hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50"
    >
      <PanelLeft aria-hidden className="size-4" strokeWidth={1.6} />
      {busy && (
        <>
          <LiveRing size={9} className="absolute -top-0.5 -right-0.5 rounded-full bg-surface" />
          <span id={busyId} hidden>
            The queue is processing
          </span>
        </>
      )}
    </button>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const narrow = useMediaQuery(DRAWER_QUERY);
  const medium = useMediaQuery(RAIL_DEFAULT_QUERY);
  const preference = useSidebarPreference();
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const href = useRouterState({ select: (s) => s.location.href });

  // The reader folds the sidebar to the rail; expanding it there lasts until you leave it.
  const inReader = READER_PATH.test(pathname);
  const [readerExpandedAt, setReaderExpandedAt] = useState<string | null>(null);
  const screenOverride = inReader ? (readerExpandedAt === pathname ? "expanded" : "rail") : null;
  const mode = resolveShellMode({ narrow, medium, preference, screenOverride });
  const layout = shellLayoutFor(pathname);
  const fullBleed = layout === "full-bleed";

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [railSearchOpen, setRailSearchOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [animateSidebar, setAnimateSidebar] = useState(false);

  // Picking a place closes the drawer and the rail's search; so does leaving their layout.
  const [shownHref, setShownHref] = useState(href);
  if (shownHref !== href) {
    setShownHref(href);
    setDrawerOpen(false);
    setRailSearchOpen(false);
  }
  if (mode !== "drawer" && drawerOpen) setDrawerOpen(false);
  if (mode !== "rail" && railSearchOpen) setRailSearchOpen(false);

  const searchRef = useRef<HTMLInputElement>(null);
  const [topBarSlot, setTopBarSlot] = useState<HTMLElement | null>(null);
  const columnRef = useRef<HTMLDivElement>(null);
  const { capture: captureFlip } = useFlip();

  const toggleSidebar = useCallback(() => {
    if (mode === "drawer") {
      setDrawerOpen((open) => !open);
      return;
    }
    // The content column glides to its new place (FLIP, transform only); the sidebar fades in.
    if (columnRef.current !== null) captureFlip([columnRef.current], { duration: DURATION.page });
    setAnimateSidebar(true);
    if (inReader) {
      setReaderExpandedAt(mode === "rail" ? pathname : null);
    } else {
      setSidebarPreference(mode === "expanded" ? "rail" : "expanded");
    }
  }, [mode, inReader, pathname, captureFlip]);

  const openShortcuts = useCallback(() => setHelpOpen(true), []);

  useShellShortcuts({
    onSearch: () => {
      if (mode === "rail") {
        setRailSearchOpen(true);
        return;
      }
      searchRef.current?.focus();
      searchRef.current?.select();
    },
    onHelp: openShortcuts,
    onToggleSidebar: toggleSidebar,
  });

  const shell = useMemo<ShellContextValue>(
    () => ({ mode, toggleSidebar, openShortcuts, topBarSlot: mode === "drawer" ? topBarSlot : null }),
    [mode, toggleSidebar, openShortcuts, topBarSlot],
  );

  const sidebarFade =
    animateSidebar && "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-(--duration-page)";

  return (
    <ShellContext.Provider value={shell}>
      <div
        className={cn("flex bg-bg text-ink", fullBleed ? "h-dvh overflow-hidden" : "min-h-dvh")}
        data-shell-mode={mode}
        data-shell-layout={layout}
      >
        <a
          href="#main-content"
          className="sr-only rounded-sm bg-surface px-3 py-2 text-sm shadow-md focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50"
        >
          Skip to content
        </a>
        {/* The column runs the page's full height in the sidebar colour; the sidebar itself sticks
            to the window. */}
        {mode === "expanded" && (
          <div className="w-(--width-sidebar) shrink-0 border-r border-line bg-sidebar">
            <aside aria-label="Sidebar" className={cn("sticky top-0 z-20 h-dvh", sidebarFade)}>
              <SidebarNav onToggle={toggleSidebar} searchInputRef={searchRef} />
            </aside>
          </div>
        )}
        {mode === "rail" && (
          <div className="w-(--width-rail) shrink-0 border-r border-line bg-sidebar">
            <aside aria-label="Sidebar" className={cn("sticky top-0 z-20 h-dvh", sidebarFade)}>
              <SidebarRail
                onExpand={toggleSidebar}
                searchOpen={railSearchOpen}
                onSearchOpenChange={setRailSearchOpen}
                searchInputRef={searchRef}
              />
            </aside>
          </div>
        )}
        {mode === "drawer" && (
          <SideSheet
            variant="drawer"
            open={drawerOpen}
            onOpenChange={setDrawerOpen}
            title="Sidebar"
            hideTitle
            className="w-[264px]"
          >
            <SidebarNav
              variant="drawer"
              onToggle={() => setDrawerOpen(false)}
              onNavigate={() => setDrawerOpen(false)}
              searchInputRef={drawerOpen ? searchRef : undefined}
            />
          </SideSheet>
        )}

        <div ref={columnRef} className={cn("flex min-w-0 flex-1 flex-col", fullBleed && "min-h-0")}>
          {mode === "drawer" && (
            <div className="flex h-[52px] shrink-0 items-center gap-2 px-5">
              <OpenSidebarButton expanded={drawerOpen} onOpen={() => setDrawerOpen(true)} />
              {/* The page's back link, when it has one (`useShell().topBarSlot`). */}
              <div ref={setTopBarSlot} className="flex min-w-0 flex-1 items-center" />
              <div role="search" className="w-[150px] shrink-0">
                <SearchBox inputRef={drawerOpen ? undefined : searchRef} />
              </div>
            </div>
          )}
          <main
            id="main-content"
            tabIndex={-1}
            className={cn(
              "min-w-0 flex-1 outline-none",
              fullBleed ? "flex min-h-0 flex-col" : mode === "drawer" ? "px-8 pt-1 pb-6" : "p-6",
            )}
          >
            <PageTransition fill={fullBleed}>
              <Suspense fallback={<RouteSkeleton />}>{children}</Suspense>
            </PageTransition>
          </main>
          {mode !== "expanded" && (
            // Aligned with the page: 32 px sides in the narrow window, 24 px beside the rail.
            <AppFooter compact={fullBleed} className={mode === "drawer" ? "px-8" : undefined} />
          )}
        </div>
      </div>
      <KeyboardHelp open={helpOpen} onOpenChange={setHelpOpen} />
    </ShellContext.Provider>
  );
}
