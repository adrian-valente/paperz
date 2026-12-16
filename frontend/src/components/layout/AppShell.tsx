/**
 * The authenticated app shell (A1; slides 02, 12 and 13): the source-list sidebar
 * (232 px), folded to a 56 px rail by its collapse button (remembered) or by default between 900
 * and 1200 px and in the reader; under 900 px a drawer opened from the top bar (Esc or a click
 * outside closes it, so does picking a place). The content area turns pages with a short fade
 * and rise; the sidebar never moves. Global shortcuts: `/` search, `?` keyboard help, ⌘\ the
 * sidebar. The window scrolls and the sidebar is sticky (so is the narrow window's top bar, with
 * the offsets the sticky disclosure headers and the windowed lists need), except on full-bleed
 * pages (the graph, the reader; `shell-layout.ts`), which fill the window under the top bar
 * without padding or page scroll. The reader's toolbar takes the top bar's place (one bar).
 */

import { useRouterState } from "@tanstack/react-router";
import {
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";

import { AppFooter } from "@/components/layout/AppFooter";
import { ChatPanelProvider } from "@/components/chat/chat-panel";
import { KeyboardHelp } from "@/components/layout/KeyboardHelp";
import { PageTransition } from "@/components/layout/PageTransition";
import { ShellContext, type ShellContextValue } from "@/components/layout/shell-context";
import { isReaderPath, pageOwnsTopBar, shellLayoutFor } from "@/components/layout/shell-layout";
import {
  DRAWER_QUERY,
  RAIL_DEFAULT_QUERY,
  resolveShellMode,
  setSidebarPreference,
  useSidebarPreference,
} from "@/components/layout/sidebar-state";
import { SidebarButton } from "@/components/layout/sidebar-button";
import { SidebarNav } from "@/components/layout/SidebarNav";
import { SidebarRail } from "@/components/layout/SidebarRail";
import { useMediaQuery } from "@/components/layout/use-media-query";
import { useShellShortcuts } from "@/components/layout/use-shell-shortcuts";
import { SideSheet } from "@/components/primitives/side-sheet";
import { SkeletonBlock, SkeletonList } from "@/components/primitives/skeletons";
import { useFlip } from "@/components/primitives/use-flip";
import { SearchBox } from "@/components/search/search-box";
import { DURATION } from "@/lib/motion";
import { cn } from "@/lib/utils";

/** Heights of the narrow window's top bar and of the attribution line under a full-bleed page
 * (rail, drawer). */
const TOP_BAR_HEIGHT = 52;
const COMPACT_FOOTER_HEIGHT = 28;

/**
 * Whether the window has scrolled past its top, watched with an IntersectionObserver on a 1 px
 * sentinel at the top of the page (no scroll handler); the sticky top bar then shows its hairline
 * so the page reads as passing under it. Without IntersectionObserver (jsdom), never.
 */
function useScrolledPastTop(enabled: boolean): [(node: HTMLElement | null) => void, boolean] {
  const [sentinel, setSentinel] = useState<HTMLElement | null>(null);
  const [scrolled, setScrolled] = useState(false);
  useEffect(() => {
    if (!enabled || sentinel === null || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(([entry]) => setScrolled(entry !== undefined && !entry.isIntersecting));
    observer.observe(sentinel);
    return () => {
      observer.disconnect();
      setScrolled(false);
    };
  }, [enabled, sentinel]);
  return [setSentinel, enabled && scrolled];
}

/** Holds the page's place while a lazily loaded route arrives. */
function RouteSkeleton() {
  return (
    <div className="mx-auto w-full max-w-[860px] pt-4">
      <SkeletonBlock className="mb-6 h-7 w-48" />
      <SkeletonList rows={8} label="Loading page" />
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const narrow = useMediaQuery(DRAWER_QUERY);
  const medium = useMediaQuery(RAIL_DEFAULT_QUERY);
  const preference = useSidebarPreference();
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const href = useRouterState({ select: (s) => s.location.href });

  // The reader folds the sidebar to the rail; expanding it there lasts until you leave it.
  const inReader = isReaderPath(pathname);
  const [readerExpandedAt, setReaderExpandedAt] = useState<string | null>(null);
  const screenOverride = inReader ? (readerExpandedAt === pathname ? "expanded" : "rail") : null;
  const mode = resolveShellMode({ narrow, medium, preference, screenOverride });
  const layout = shellLayoutFor(pathname);
  const fullBleed = layout === "full-bleed";
  const topBar = mode === "drawer" && !pageOwnsTopBar(pathname);
  // The narrow window's top bar stays at the top of a scrolling page.
  const stickyTopBar = topBar && !fullBleed;
  const footerUnderPage = fullBleed && mode !== "expanded";
  const [topSentinelRef, scrolledPastTop] = useScrolledPastTop(stickyTopBar);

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

  // The drawer is opened by a plain button (the top bar's, the reader's) or ⌘\, not a Radix
  // trigger, so dismissing it (Esc, outside, Close) puts the focus back on what opened it here.
  const drawerOpenerRef = useRef<HTMLElement | null>(null);
  const onDrawerOpenChange = useCallback((open: boolean) => {
    setDrawerOpen(open);
    if (open) return;
    const opener = drawerOpenerRef.current;
    drawerOpenerRef.current = null;
    // After the re-render that releases the drawer's focus trap.
    if (opener !== null) requestAnimationFrame(() => opener.isConnected && opener.focus());
  }, []);

  const toggleSidebar = useCallback(() => {
    if (mode === "drawer") {
      if (!drawerOpen && document.activeElement instanceof HTMLElement) drawerOpenerRef.current = document.activeElement;
      setDrawerOpen(!drawerOpen);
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
  }, [mode, drawerOpen, inReader, pathname, captureFlip]);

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
    () => ({ mode, toggleSidebar, drawerOpen, openShortcuts, topBarSlot: topBar ? topBarSlot : null }),
    [mode, toggleSidebar, drawerOpen, openShortcuts, topBar, topBarSlot],
  );

  // What lies over the window's edges, for what the page does not lay out itself: the sticky top
  // bar (anchors, `scrollIntoView` and the windowed lists keep rows clear of it) and the
  // attribution line under a full-bleed page (sheets, portalled to <body>, end above it).
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.style.scrollPaddingTop = stickyTopBar ? `${TOP_BAR_HEIGHT}px` : "";
    root.style.setProperty("--shell-bottom-inset", footerUnderPage ? `${COMPACT_FOOTER_HEIGHT}px` : "0px");
    return () => {
      root.style.scrollPaddingTop = "";
      root.style.removeProperty("--shell-bottom-inset");
    };
  }, [stickyTopBar, footerUnderPage]);

  const sidebarFade =
    animateSidebar && "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-(--duration-page)";

  return (
    <ShellContext.Provider value={shell}>
      <ChatPanelProvider>
        <div
          className={cn("flex bg-bg text-ink", fullBleed ? "h-dvh overflow-hidden" : "min-h-dvh")}
          data-shell-mode={mode}
          data-shell-layout={layout}
          // An open disclosure row's header sticks under the narrow window's top bar.
          style={stickyTopBar ? ({ "--disclosure-sticky-top": `${TOP_BAR_HEIGHT}px` } as CSSProperties) : undefined}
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
            onOpenChange={onDrawerOpenChange}
            title="Sidebar"
            hideTitle
            className="w-[264px]"
          >
            <SidebarNav
              variant="drawer"
              onToggle={() => onDrawerOpenChange(false)}
              onNavigate={() => setDrawerOpen(false)}
              searchInputRef={drawerOpen ? searchRef : undefined}
            />
          </SideSheet>
        )}

        <div ref={columnRef} className={cn("relative flex min-w-0 flex-1 flex-col", fullBleed && "min-h-0")}>
          {stickyTopBar && <div ref={topSentinelRef} aria-hidden className="pointer-events-none absolute top-0 left-0 h-px w-px" />}
          {topBar && (
            <div
              data-testid="shell-top-bar"
              style={{ height: TOP_BAR_HEIGHT }}
              data-scrolled={scrolledPastTop ? "" : undefined}
              className={cn(
                "flex shrink-0 items-center gap-2 px-5",
                stickyTopBar && "sticky top-0 z-30 bg-bg",
                scrolledPastTop && "shadow-[0_1px_0_var(--color-line)]",
              )}
            >
              <SidebarButton />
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
      </ChatPanelProvider>
      <KeyboardHelp open={helpOpen} onOpenChange={setHelpOpen} />
    </ShellContext.Provider>
  );
}
