/**
 * The 56 px icon rail (A1 folded, slides 08 and 13): expand, search (a popover with the search
 * field; `/` opens it), All, Needs PDF, Labels, Graph, Activity (a small live ring while
 * the queue works), then Settings and the user menu at the foot. Each icon is named for
 * assistive technology and has a tooltip.
 */

import { Link } from "@tanstack/react-router";
import {
  Activity,
  FileExclamationPoint,
  Hash,
  Library,
  MessagesSquare,
  PanelLeft,
  Search,
  Settings,
  Waypoints,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode, Ref } from "react";

import { useChatPanel } from "@/components/chat/chat-panel";
import { LiveRing } from "@/components/layout/live-ring";
import type { NavTarget } from "@/components/layout/nav-item";
import { useShellLocation, type ShellPlace } from "@/components/layout/shell-place";
import { SessionUserMenu } from "@/components/layout/UserMenu";
import { useQueueActivity } from "@/components/queue/api";
import { SearchBox } from "@/components/search/search-box";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { SIDEBAR_KEYSHORTCUTS } from "@/components/layout/shortcuts";
import { preloadCytoscapeAdapter } from "@/graph/load-adapter";
import { cn } from "@/lib/utils";

const RAIL_ITEM_CLASS = cn(
  "relative grid size-9 shrink-0 place-items-center rounded-sm text-ink-2 outline-none",
  "transition-colors duration-(--duration-fast) hover:bg-ink/[0.045] hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50",
);
const RAIL_ITEM_ACTIVE_CLASS = "bg-surface text-accent-text shadow-xs hover:bg-surface hover:text-accent-text";

function RailLink({
  to,
  icon: Icon,
  label,
  active,
  badge,
  onIntent,
}: {
  to: NavTarget;
  icon: LucideIcon;
  label: string;
  active: boolean;
  badge?: ReactNode;
  /** Hover or keyboard focus (preload the page's code). */
  onIntent?: () => void;
}) {
  return (
    <Link
      to={to}
      activeOptions={{ exact: true }}
      aria-label={label}
      title={label}
      aria-current={active ? "page" : undefined}
      onPointerEnter={onIntent}
      onFocus={onIntent}
      className={cn(RAIL_ITEM_CLASS, active && RAIL_ITEM_ACTIVE_CLASS)}
    >
      <Icon aria-hidden className="size-[18px]" strokeWidth={1.6} />
      {badge}
    </Link>
  );
}

function isLibraryPlace(place: ShellPlace): boolean {
  return place === "library" || place === "label";
}

export interface SidebarRailProps {
  onExpand: () => void;
  searchOpen: boolean;
  onSearchOpenChange: (open: boolean) => void;
  searchInputRef?: Ref<HTMLInputElement>;
}

export function SidebarRail({ onExpand, searchOpen, onSearchOpenChange, searchInputRef }: SidebarRailProps) {
  const { place } = useShellLocation();
  const chat = useChatPanel();
  const activity = useQueueActivity();
  const busy = activity.data?.busy ?? false;

  return (
    <div className="flex h-full flex-col items-center gap-1 bg-sidebar py-3">
      <button
        type="button"
        onClick={onExpand}
        aria-label="Expand sidebar"
        aria-keyshortcuts={SIDEBAR_KEYSHORTCUTS}
        title="Expand sidebar"
        className={RAIL_ITEM_CLASS}
      >
        <PanelLeft aria-hidden className="size-[18px]" strokeWidth={1.6} />
      </button>
      <span aria-hidden className="my-1.5 h-px w-6 bg-line" />
      <nav aria-label="Main" className="flex flex-col items-center gap-1">
        <Popover open={searchOpen} onOpenChange={onSearchOpenChange}>
          <PopoverTrigger
            aria-label="Search"
            title="Search (/)"
            aria-keyshortcuts="/"
            className={cn(RAIL_ITEM_CLASS, (place === "search" || searchOpen) && RAIL_ITEM_ACTIVE_CLASS)}
          >
            <Search aria-hidden className="size-[18px]" strokeWidth={1.6} />
          </PopoverTrigger>
          <PopoverContent side="right" align="start" sideOffset={10} className="w-72 rounded-lg p-2">
            <div role="search">
              <SearchBox inputRef={searchInputRef} autoFocus onSubmitted={() => onSearchOpenChange(false)} />
            </div>
          </PopoverContent>
        </Popover>
        <RailLink to="/library" icon={Library} label="All" active={isLibraryPlace(place)} />
        <RailLink to="/needs-pdf" icon={FileExclamationPoint} label="Needs PDF" active={place === "needs-pdf"} />
        <RailLink to="/labels" icon={Hash} label="Labels" active={place === "labels"} />
        <RailLink to="/graph" icon={Waypoints} label="Graph" active={place === "graph"} onIntent={preloadCytoscapeAdapter} />
        <RailLink
          to="/queue"
          icon={Activity}
          label="Activity"
          active={place === "activity"}
          badge={busy ? <LiveRing size={10} className="absolute top-1 right-1" /> : undefined}
        />
        <button
          type="button"
          onClick={() => chat.openPanel()}
          aria-label="Chat"
          title="Chat"
          aria-current={chat.open || place === "chat" ? "page" : undefined}
          className={cn(RAIL_ITEM_CLASS, (chat.open || place === "chat") && RAIL_ITEM_ACTIVE_CLASS)}
          data-testid="rail-chat"
        >
          <MessagesSquare aria-hidden className="size-[18px]" strokeWidth={1.6} />
        </button>
      </nav>
      <span className="flex-1" />
      <RailLink to="/settings" icon={Settings} label="Settings" active={place === "settings"} />
      <div className="mt-1.5">
        <SessionUserMenu compact />
      </div>
    </div>
  );
}
