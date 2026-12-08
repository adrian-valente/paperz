/**
 * The narrow window's sidebar button (slide 13): opens the drawer; a small live ring on it while
 * the queue works (the sidebar's Activity ring is out of sight while the drawer is closed). The
 * shell's top bar starts with it, and so does the toolbar of a page that takes the top bar's place
 * (`pageOwnsTopBar`, the reader).
 */

import { PanelLeft } from "lucide-react";
import { useId } from "react";

import { LiveRing } from "@/components/layout/live-ring";
import { useShell } from "@/components/layout/shell-context";
import { SIDEBAR_KEYSHORTCUTS } from "@/components/layout/shortcuts";
import { useQueueActivity } from "@/components/queue/api";

export function SidebarButton() {
  const { drawerOpen, toggleSidebar } = useShell();
  const activity = useQueueActivity();
  const busy = activity.data?.busy ?? false;
  const busyId = useId();
  return (
    <button
      type="button"
      onClick={toggleSidebar}
      aria-label="Open sidebar"
      aria-expanded={drawerOpen}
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
