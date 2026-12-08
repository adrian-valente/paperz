/**
 * What the shell offers the components inside it: the sidebar's current form, toggling it (the
 * collapse button, ⌘\), whether the narrow window's drawer is open, opening the keyboard help
 * (`?`), and the narrow window's top bar as a place for the page's back link (slide 13: "‹ All
 * papers" next to the sidebar button). Outside the shell (a component rendered alone in a test)
 * every action is a no-op and there is no slot.
 */

import { createContext, useContext } from "react";

import type { ShellMode } from "@/components/layout/sidebar-state";

export interface ShellContextValue {
  mode: ShellMode;
  /** Expanded ↔ rail at 900 px and wider; opens or closes the drawer below. */
  toggleSidebar: () => void;
  /** The drawer (narrow window) is open. */
  drawerOpen: boolean;
  openShortcuts: () => void;
  /** In the drawer layout, the top bar's free space next to the sidebar button (portal a back
   * link into it); null in the other layouts, where the page shows its own back link, and on a
   * page whose own toolbar replaces the top bar (`pageOwnsTopBar`, the reader). */
  topBarSlot: HTMLElement | null;
}

const NOOP = () => {};

const OUTSIDE_SHELL: ShellContextValue = {
  mode: "expanded",
  toggleSidebar: NOOP,
  drawerOpen: false,
  openShortcuts: NOOP,
  topBarSlot: null,
};

export const ShellContext = createContext<ShellContextValue>(OUTSIDE_SHELL);

export function useShell(): ShellContextValue {
  return useContext(ShellContext);
}
