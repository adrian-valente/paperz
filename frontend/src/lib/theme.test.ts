/**
 * Theme tests (sprint 5, U0a): Light / Dark / Auto resolve, persist in localStorage, follow
 * `prefers-color-scheme` live under Auto and other tabs through `storage` events; the pre-paint
 * script of index.html applies the same rules before React loads (no flash).
 */
import { act, renderHook } from "@testing-library/react";

import indexHtml from "../../index.html?raw";
import {
  THEME_STORAGE_KEY,
  THEME_SWITCHING_CLASS,
  applyResolvedTheme,
  createThemeStore,
  getThemeStore,
  parseThemePreference,
  resolveTheme,
  useTheme,
  type ThemeEnvironment,
  type ThemePreference,
} from "@/lib/theme";

// The app-wide store starts when lib/theme loads: give it a controllable system scheme first.
const systemScheme = vi.hoisted(() => {
  const listeners = new Set<(event: { matches: boolean }) => void>();
  const media = {
    matches: false,
    addEventListener: (_type: string, listener: (event: { matches: boolean }) => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: (event: { matches: boolean }) => void) =>
      listeners.delete(listener),
    emit: (matches: boolean) => {
      media.matches = matches;
      for (const listener of listeners) listener({ matches });
    },
  };
  window.matchMedia = (() => media) as unknown as typeof window.matchMedia;
  return media;
});

interface FakeMedia {
  matches: boolean;
  addEventListener: (type: string, listener: (event: MediaQueryListEvent) => void) => void;
  removeEventListener: (type: string, listener: (event: MediaQueryListEvent) => void) => void;
  emit: (matches: boolean) => void;
  listenerCount: () => number;
}

function fakeMedia(matches: boolean): FakeMedia {
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const media: FakeMedia = {
    matches,
    addEventListener: (_type, listener) => listeners.add(listener),
    removeEventListener: (_type, listener) => listeners.delete(listener),
    emit: (next) => {
      media.matches = next;
      for (const listener of listeners) listener({ matches: next } as MediaQueryListEvent);
    },
    listenerCount: () => listeners.size,
  };
  return media;
}

function memoryStorage(initial: Record<string, string> = {}) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => void values.set(key, value),
    values,
  };
}

function setup({ stored, systemDark = false }: { stored?: string; systemDark?: boolean } = {}) {
  const media = fakeMedia(systemDark);
  const storage = memoryStorage(stored === undefined ? {} : { [THEME_STORAGE_KEY]: stored });
  const root = document.createElement("html");
  const events = new EventTarget();
  const deferred: Array<() => void> = [];
  const env: ThemeEnvironment = {
    storage,
    media: media as unknown as ThemeEnvironment["media"],
    root,
    events: events as unknown as ThemeEnvironment["events"],
    defer: (callback) => void deferred.push(callback),
  };
  const store = createThemeStore(env);
  const flush = () => deferred.splice(0).forEach((callback) => callback());
  return { store, media, storage, root, events, flush };
}

describe("theme resolution", () => {
  it("parses stored values, anything unknown meaning Auto", () => {
    expect(parseThemePreference("light")).toBe("light");
    expect(parseThemePreference("dark")).toBe("dark");
    expect(parseThemePreference("auto")).toBe("auto");
    expect(parseThemePreference(null)).toBe("auto");
    expect(parseThemePreference("sepia")).toBe("auto");
  });

  it("resolves Auto from the system scheme and keeps explicit choices", () => {
    expect(resolveTheme("auto", true)).toBe("dark");
    expect(resolveTheme("auto", false)).toBe("light");
    expect(resolveTheme("light", true)).toBe("light");
    expect(resolveTheme("dark", false)).toBe("dark");
  });
});

describe("createThemeStore", () => {
  it("applies the stored preference on start", () => {
    const { store, root } = setup({ stored: "dark" });
    store.start();
    expect(store.getState()).toEqual({ preference: "dark", resolved: "dark" });
    expect(root.classList.contains("dark")).toBe(true);
    expect(root.style.colorScheme).toBe("dark");
  });

  it("defaults to Auto following the system", () => {
    const { store, root } = setup({ systemDark: true });
    store.start();
    expect(store.getState()).toEqual({ preference: "auto", resolved: "dark" });
    expect(root.classList.contains("dark")).toBe(true);
  });

  it("persists a new preference, applies it and notifies subscribers", () => {
    const { store, storage, root } = setup();
    store.start();
    const listener = vi.fn();
    store.subscribe(listener);

    store.setPreference("dark");
    expect(storage.values.get(THEME_STORAGE_KEY)).toBe("dark");
    expect(root.classList.contains("dark")).toBe(true);
    expect(listener).toHaveBeenCalledTimes(1);

    store.setPreference("light");
    expect(storage.values.get(THEME_STORAGE_KEY)).toBe("light");
    expect(root.classList.contains("dark")).toBe(false);
    expect(root.style.colorScheme).toBe("light");
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("follows the system live under Auto only", () => {
    const { store, media, root } = setup({ stored: "auto" });
    store.start();
    expect(root.classList.contains("dark")).toBe(false);

    media.emit(true);
    expect(store.getState().resolved).toBe("dark");
    expect(root.classList.contains("dark")).toBe(true);

    store.setPreference("light");
    media.emit(false);
    media.emit(true);
    expect(store.getState()).toEqual({ preference: "light", resolved: "light" });
    expect(root.classList.contains("dark")).toBe(false);
  });

  it("keeps the state object stable while nothing changes (useSyncExternalStore)", () => {
    const { store, media } = setup({ stored: "light" });
    store.start();
    const before = store.getState();
    media.emit(true); // ignored under Light
    expect(store.getState()).toBe(before);
  });

  it("picks up a change made in another tab", () => {
    const { store, storage, events, root } = setup();
    store.start();
    storage.values.set(THEME_STORAGE_KEY, "dark");
    events.dispatchEvent(Object.assign(new Event("storage"), { key: THEME_STORAGE_KEY }));
    expect(store.getState().preference).toBe("dark");
    expect(root.classList.contains("dark")).toBe(true);

    // Unrelated keys are ignored.
    storage.values.set(THEME_STORAGE_KEY, "light");
    events.dispatchEvent(Object.assign(new Event("storage"), { key: "something-else" }));
    expect(store.getState().preference).toBe("dark");
  });

  it("start is idempotent and stop detaches the listeners", () => {
    const { store, media } = setup();
    const stop = store.start();
    expect(store.start()).toBe(stop);
    expect(media.listenerCount()).toBe(1);
    stop();
    expect(media.listenerCount()).toBe(0);
  });

  it("works when storage throws (privacy mode)", () => {
    const env: ThemeEnvironment = {
      storage: {
        getItem: () => {
          throw new Error("denied");
        },
        setItem: () => {
          throw new Error("denied");
        },
      },
      media: null,
      root: document.createElement("html"),
      events: null,
      defer: () => {},
    };
    const store = createThemeStore(env);
    store.start();
    expect(store.getState()).toEqual({ preference: "auto", resolved: "light" });
    store.setPreference("dark");
    expect(store.getState().resolved).toBe("dark");
    expect(env.root?.classList.contains("dark")).toBe(true);
  });
});

describe("applyResolvedTheme", () => {
  it("suspends transitions until the deferred callback runs", () => {
    const root = document.createElement("html");
    const deferred: Array<() => void> = [];
    applyResolvedTheme(root, "dark", (callback) => void deferred.push(callback));
    expect(root.classList.contains(THEME_SWITCHING_CLASS)).toBe(true);
    deferred.forEach((callback) => callback());
    expect(root.classList.contains(THEME_SWITCHING_CLASS)).toBe(false);
    expect(root.classList.contains("dark")).toBe(true);
  });

  it("is a no-op when the theme is already applied", () => {
    const root = document.createElement("html");
    root.classList.add("dark");
    root.style.colorScheme = "dark";
    const defer = vi.fn();
    applyResolvedTheme(root, "dark", defer);
    expect(defer).not.toHaveBeenCalled();
    expect(root.classList.contains(THEME_SWITCHING_CLASS)).toBe(false);
  });
});

describe("useTheme", () => {
  beforeEach(() => {
    act(() => {
      systemScheme.emit(false);
      getThemeStore().setPreference("auto");
    });
    window.localStorage.clear();
  });

  it("reads and changes the theme, persisting it", () => {
    const { result } = renderHook(() => useTheme());
    expect(result.current).toMatchObject({ preference: "auto", resolved: "light" });

    act(() => result.current.setPreference("dark"));
    expect(result.current).toMatchObject({ preference: "dark", resolved: "dark" });
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
  });

  it("re-renders when the system scheme changes under Auto", () => {
    const { result } = renderHook(() => useTheme());
    act(() => systemScheme.emit(true));
    expect(result.current).toMatchObject({ preference: "auto", resolved: "dark" });
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    act(() => systemScheme.emit(false));
    expect(result.current.resolved).toBe("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });
});

describe("index.html pre-paint script", () => {
  const script = /<script data-theme-boot>([\s\S]*?)<\/script>/.exec(indexHtml)?.[1];

  afterEach(() => {
    vi.unstubAllGlobals();
    window.localStorage.clear();
    document.documentElement.className = "";
    document.documentElement.style.colorScheme = "";
  });

  it("is an inline classic script in <head>, before the app bundle", () => {
    expect(script).toBeDefined();
    const head = indexHtml.slice(0, indexHtml.indexOf("</head>"));
    expect(head).toContain("data-theme-boot");
    expect(indexHtml.indexOf("data-theme-boot")).toBeLessThan(indexHtml.indexOf("/src/main.tsx"));
    expect(script).toContain(`"${THEME_STORAGE_KEY}"`);
  });

  const cases: Array<[stored: ThemePreference | null, systemDark: boolean]> = [
    [null, false],
    [null, true],
    ["auto", true],
    ["light", true],
    ["dark", false],
  ];
  it.each(cases)("stored %s, system dark %s: same result as the theme store", (stored, systemDark) => {
    if (stored !== null) window.localStorage.setItem(THEME_STORAGE_KEY, stored);
    vi.stubGlobal("matchMedia", () => ({ matches: systemDark }));
    new Function(script ?? "")();
    const expected = resolveTheme(parseThemePreference(stored), systemDark);
    expect(document.documentElement.classList.contains("dark")).toBe(expected === "dark");
    expect(document.documentElement.style.colorScheme).toBe(expected);
  });

  it("falls back to light without matchMedia or storage", () => {
    vi.stubGlobal("matchMedia", undefined);
    new Function(script ?? "")();
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });
});
