/**
 * The shell's layout state (A1, slides 02 and 13):
 *
 * - `expanded`: the 232 px source list;
 * - `rail`: the 56 px icon rail;
 * - `drawer`: under 900 px the sidebar leaves the layout and opens as a drawer over a scrim.
 *
 * At 900 px and wider, the collapse button's choice is remembered per browser
 * (`localStorage["paperz.sidebar"]`); without a choice, the sidebar is expanded from 1200 px and a
 * rail between 900 and 1200 px (slide 13). The reader folds it to the rail too (slide 08), without
 * touching the remembered choice. The Labels group's open state is remembered here as well.
 */

import { useSyncExternalStore } from "react";

export const SIDEBAR_STORAGE_KEY = "paperz.sidebar";
export const LABELS_STORAGE_KEY = "paperz.sidebar.labels";

/** Under this width the sidebar is a drawer. */
export const DRAWER_QUERY = "(max-width: 899.98px)";
/** Under this width (and above the drawer's) the default is the rail. */
export const RAIL_DEFAULT_QUERY = "(max-width: 1199.98px)";

export type SidebarPreference = "expanded" | "rail";
export type ShellMode = "expanded" | "rail" | "drawer";

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

function readJson(key: string): unknown {
  try {
    const raw = storage()?.getItem(key);
    return raw == null ? null : (JSON.parse(raw) as unknown);
  } catch {
    return null;
  }
}

function write(key: string, value: string): void {
  try {
    storage()?.setItem(key, value);
  } catch {
    // Private mode or a full quota: the choice simply is not remembered.
  }
}

// --- the remembered rail / expanded choice ------------------------------------------------------

const preferenceListeners = new Set<() => void>();
let preferenceCache: SidebarPreference | null | undefined;

function readPreference(): SidebarPreference | null {
  if (preferenceCache === undefined) {
    const raw = storage()?.getItem(SIDEBAR_STORAGE_KEY) ?? null;
    preferenceCache = raw === "rail" || raw === "expanded" ? raw : null;
  }
  return preferenceCache;
}

export function setSidebarPreference(preference: SidebarPreference): void {
  preferenceCache = preference;
  write(SIDEBAR_STORAGE_KEY, preference);
  for (const listener of [...preferenceListeners]) listener();
}

/** Forget the cached values (tests that clear `localStorage`). */
export function resetSidebarStateCache(): void {
  preferenceCache = undefined;
  labelsOpenCache = undefined;
}

function subscribePreference(listener: () => void): () => void {
  preferenceListeners.add(listener);
  return () => preferenceListeners.delete(listener);
}

/** The remembered choice, or null when the user never toggled the sidebar. */
export function useSidebarPreference(): SidebarPreference | null {
  return useSyncExternalStore(subscribePreference, readPreference, () => null);
}

export interface ShellModeInput {
  /** The window is under 900 px. */
  narrow: boolean;
  /** The window is under 1200 px. */
  medium: boolean;
  preference: SidebarPreference | null;
  /** The current screen's own form (the reader folds to the rail), over the remembered one. */
  screenOverride: SidebarPreference | null;
}

export function resolveShellMode({ narrow, medium, preference, screenOverride }: ShellModeInput): ShellMode {
  if (narrow) return "drawer";
  if (screenOverride !== null) return screenOverride;
  if (preference !== null) return preference;
  return medium ? "rail" : "expanded";
}

// --- the Labels group's open state ------------------------------------------------------------

const labelsListeners = new Set<() => void>();
let labelsOpenCache: boolean | undefined;

function readLabelsOpen(): boolean {
  if (labelsOpenCache === undefined) {
    const raw = readJson(LABELS_STORAGE_KEY);
    labelsOpenCache = typeof raw === "boolean" ? raw : true;
  }
  return labelsOpenCache;
}

function subscribeLabels(listener: () => void): () => void {
  labelsListeners.add(listener);
  return () => labelsListeners.delete(listener);
}

/** Whether the sidebar's Labels group is open (open by default; remembered per browser). */
export function useRememberedLabelsOpen(): boolean {
  return useSyncExternalStore(subscribeLabels, readLabelsOpen, () => true);
}

export function rememberLabelsOpen(open: boolean): void {
  labelsOpenCache = open;
  write(LABELS_STORAGE_KEY, JSON.stringify(open));
  for (const listener of [...labelsListeners]) listener();
}
