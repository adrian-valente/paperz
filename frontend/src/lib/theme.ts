/**
 * Appearance: Light / Dark / Auto (sprint 5, idea A11).
 *
 * - The preference is stored per browser in `localStorage` under `THEME_STORAGE_KEY`
 *   ("light" | "dark" | "auto"; anything else reads as "auto").
 * - The resolved theme is the class `dark` on <html> (Tailwind's `dark:` variant and the token
 *   overrides in `index.css`) plus `color-scheme` for native controls and scrollbars.
 * - Before first paint, the inline script in `index.html` applies the stored preference, so a
 *   reload never flashes the wrong theme. This module takes over once the app loads: it follows
 *   `prefers-color-scheme` live while the preference is Auto, and follows other tabs through the
 *   `storage` event.
 * - Switching adds `theme-switching` to <html> for one task so every colour changes at once
 *   instead of each element running its own colour transition.
 *
 * No provider: `useTheme()` reads a module-level store through `useSyncExternalStore`, so any
 * component can show or change the theme. `createThemeStore()` takes its environment as a
 * parameter for tests.
 */

import { useSyncExternalStore } from "react";

export type ThemePreference = "light" | "dark" | "auto";
export type ResolvedTheme = "light" | "dark";

/** Keep in sync with the pre-paint script in `index.html` (a unit test checks both agree). */
export const THEME_STORAGE_KEY = "paperz.theme";
export const THEME_PREFERENCES: readonly ThemePreference[] = ["light", "dark", "auto"];
export const DARK_SCHEME_QUERY = "(prefers-color-scheme: dark)";
export const THEME_SWITCHING_CLASS = "theme-switching";

export interface ThemeState {
  /** What the user chose. */
  preference: ThemePreference;
  /** What is on screen: the preference, or the system scheme under Auto. */
  resolved: ResolvedTheme;
}

/** The browser APIs the store needs; injected so tests can drive them. */
export interface ThemeEnvironment {
  storage: Pick<Storage, "getItem" | "setItem"> | null;
  media: Pick<MediaQueryList, "matches" | "addEventListener" | "removeEventListener"> | null;
  root: HTMLElement | null;
  /** Receives `storage` events from other tabs. */
  events: Pick<Window, "addEventListener" | "removeEventListener"> | null;
  /** Runs a callback once the switched styles have been computed (re-enables transitions). */
  defer: (callback: () => void) => void;
}

export interface ThemeStore {
  getState: () => ThemeState;
  subscribe: (listener: () => void) => () => void;
  setPreference: (preference: ThemePreference) => void;
  /** Starts following the system scheme and other tabs; idempotent; returns a stop function. */
  start: () => () => void;
}

export function parseThemePreference(value: unknown): ThemePreference {
  return value === "light" || value === "dark" ? value : "auto";
}

export function resolveTheme(preference: ThemePreference, systemDark: boolean): ResolvedTheme {
  if (preference === "auto") return systemDark ? "dark" : "light";
  return preference;
}

/**
 * Puts `resolved` on `root` (the `dark` class and `color-scheme`). No-op when already applied.
 * Transitions are suspended until `defer` fires so the whole page switches in one frame.
 */
export function applyResolvedTheme(
  root: HTMLElement,
  resolved: ResolvedTheme,
  defer: (callback: () => void) => void = (callback) => setTimeout(callback, 0),
): void {
  const dark = resolved === "dark";
  if (root.classList.contains("dark") === dark && root.style.colorScheme === resolved) return;
  root.classList.add(THEME_SWITCHING_CLASS);
  root.classList.toggle("dark", dark);
  root.style.colorScheme = resolved;
  // Reading a computed style forces the new colours to be resolved while transitions are off.
  void root.ownerDocument.defaultView?.getComputedStyle(root).color;
  defer(() => root.classList.remove(THEME_SWITCHING_CLASS));
}

export function createThemeStore(env: ThemeEnvironment): ThemeStore {
  const readStored = (): ThemePreference => {
    try {
      return parseThemePreference(env.storage?.getItem(THEME_STORAGE_KEY) ?? null);
    } catch {
      return "auto"; // storage disabled (privacy mode, sandboxed iframe)
    }
  };

  let preference = readStored();
  let systemDark = env.media?.matches ?? false;
  let state: ThemeState = { preference, resolved: resolveTheme(preference, systemDark) };
  const listeners = new Set<() => void>();
  let stop: (() => void) | null = null;

  const update = (): void => {
    const resolved = resolveTheme(preference, systemDark);
    if (state.preference !== preference || state.resolved !== resolved) {
      state = { preference, resolved };
      for (const listener of listeners) listener();
    }
    if (env.root !== null) applyResolvedTheme(env.root, resolved, env.defer);
  };

  const onSystemChange = (event: MediaQueryListEvent): void => {
    systemDark = event.matches;
    update();
  };

  const onStorage = (event: StorageEvent): void => {
    // `key === null` means another tab cleared the storage.
    if (event.key !== null && event.key !== THEME_STORAGE_KEY) return;
    preference = readStored();
    update();
  };

  return {
    getState: () => state,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setPreference: (next) => {
      preference = next;
      try {
        env.storage?.setItem(THEME_STORAGE_KEY, next);
      } catch {
        // Not persisted (storage disabled); still applied for this page.
      }
      update();
    },
    start: () => {
      if (stop !== null) return stop;
      preference = readStored();
      systemDark = env.media?.matches ?? false;
      update();
      env.media?.addEventListener("change", onSystemChange);
      env.events?.addEventListener("storage", onStorage);
      const stopFollowing = (): void => {
        env.media?.removeEventListener("change", onSystemChange);
        env.events?.removeEventListener("storage", onStorage);
        stop = null;
      };
      stop = stopFollowing;
      return stopFollowing;
    },
  };
}

function browserStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null; // access denied (sandboxed iframe, privacy settings)
  }
}

function browserEnvironment(): ThemeEnvironment {
  return {
    storage: browserStorage(),
    media: typeof window.matchMedia === "function" ? window.matchMedia(DARK_SCHEME_QUERY) : null,
    root: document.documentElement,
    events: window,
    defer: (callback) => setTimeout(callback, 0),
  };
}

let browserStore: ThemeStore | null = null;

/** The app-wide store (created on first use, following the system from then on). */
export function getThemeStore(): ThemeStore {
  if (browserStore === null) {
    browserStore = createThemeStore(browserEnvironment());
    const stop = browserStore.start();
    import.meta.hot?.dispose(stop);
  }
  return browserStore;
}

/** The current appearance and a setter; re-renders when the preference or system scheme change. */
export function useTheme(): ThemeState & { setPreference: (preference: ThemePreference) => void } {
  const store = getThemeStore();
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
  return { ...state, setPreference: store.setPreference };
}

// Follow the system (Auto) and other tabs from app start, on every page (login included), not
// only once a component reads the theme.
if (typeof window !== "undefined" && typeof document !== "undefined") getThemeStore();
