/**
 * The narrow window's top bar (sprint 5 W2, slide 13): it sticks to the top of a scrolling page,
 * with the offsets the sticky disclosure headers and the windowed lists need; under a full-bleed
 * page the attribution line's height is published for the sheets; and the reader's toolbar takes
 * the top bar's place (one bar), starting with the sidebar button.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installShellBackend,
  installShellDomStubs,
  resetShellState,
  SHELL_ADMIN,
  stubWindowWidth,
} from "@/components/layout/shell-test-api";
import { renderApp } from "@/components/layout/shell-test-render";

vi.mock("@/graph/load-adapter", () => ({
  loadCytoscapeAdapter: () => new Promise<never>(() => {}),
  preloadCytoscapeAdapter: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const { shellApi } = await import("@/components/layout/shell-test-api");
  return { api: shellApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

let width: { restore: () => void } | null = null;

beforeAll(() => {
  installShellDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  resetShellState();
  vi.mocked(authApi.fetchMe).mockResolvedValue(SHELL_ADMIN);
  vi.mocked(authApi.fetchSetupRequired).mockResolvedValue({ setup_required: false });
  installShellBackend({ counts: { all: 3, seeds: 1, explored: 2, needs_pdf: 0, labels: {} } });
  width = stubWindowWidth(760);
});

afterEach(() => {
  width?.restore();
  width = null;
});

function shellRoot(): HTMLElement {
  const root = document.querySelector<HTMLElement>("[data-shell-layout]");
  if (root === null) throw new Error("no shell");
  return root;
}

describe("the narrow window's top bar", () => {
  it("sticks to the top of a scrolling page, and offsets the sticky headers and scrolling under it", async () => {
    renderApp("/library");
    await screen.findByRole("heading", { level: 1, name: "Library" });
    expect(shellRoot()).toHaveAttribute("data-shell-mode", "drawer");
    const bar = screen.getByTestId("shell-top-bar");
    expect(bar).toHaveClass("sticky", "top-0", "bg-bg");
    expect(within(bar).getByRole("button", { name: "Open sidebar" })).toBeInTheDocument();
    // Open disclosure headers stick under the bar; anchors and keyboard scrolling stay clear of it.
    expect(shellRoot().style.getPropertyValue("--disclosure-sticky-top")).toBe("52px");
    expect(document.documentElement.style.scrollPaddingTop).toBe("52px");
    expect(document.documentElement.style.getPropertyValue("--shell-bottom-inset")).toBe("0px");
  });

  it("draws its hairline once the page has scrolled under it", async () => {
    const observed: Array<(entries: Array<{ isIntersecting: boolean }>) => void> = [];
    const original = window.IntersectionObserver;
    window.IntersectionObserver = class {
      constructor(callback: (entries: Array<{ isIntersecting: boolean }>) => void) {
        observed.push(callback);
      }
      observe() {}
      disconnect() {}
      unobserve() {}
      takeRecords() {
        return [];
      }
    } as unknown as typeof IntersectionObserver;
    try {
      renderApp("/library");
      await screen.findByRole("heading", { level: 1, name: "Library" });
      const bar = screen.getByTestId("shell-top-bar");
      expect(bar).not.toHaveAttribute("data-scrolled");
      await waitFor(() => expect(observed.length).toBeGreaterThan(0));
      act(() => observed.at(-1)!([{ isIntersecting: false }]));
      expect(bar).toHaveAttribute("data-scrolled");
      act(() => observed.at(-1)!([{ isIntersecting: true }]));
      expect(bar).not.toHaveAttribute("data-scrolled");
    } finally {
      window.IntersectionObserver = original;
    }
  });

  it("does not scroll on a full-bleed page, whose sheets end above the attribution line", async () => {
    renderApp("/graph");
    await screen.findByRole("heading", { level: 1, name: "Graph" });
    expect(screen.getByTestId("shell-top-bar")).not.toHaveClass("sticky");
    expect(document.documentElement.style.scrollPaddingTop).toBe("");
    expect(document.documentElement.style.getPropertyValue("--shell-bottom-inset")).toBe("28px");
    expect(screen.getByRole("contentinfo")).toHaveClass("h-7");
  });

  it("gives its place to the reader's toolbar, which starts with the sidebar button", async () => {
    const user = userEvent.setup();
    renderApp("/papers/missing/read");
    // Even the paper-not-found state has the bar (bare), so the sidebar stays one click away.
    await screen.findByRole("heading", { name: "Paper not found" });
    expect(screen.queryByTestId("shell-top-bar")).not.toBeInTheDocument();
    const toolbar = screen.getByRole("group", { name: "Reader toolbar" });
    const open = within(toolbar).getByRole("button", { name: "Open sidebar" });
    expect(open).toHaveAttribute("aria-expanded", "false");
    await user.click(open);
    expect(await screen.findByRole("dialog", { name: "Sidebar" })).toBeInTheDocument();
    await waitFor(() => expect(open).toHaveAttribute("aria-expanded", "true"));
  });

  it("is not there at 900 px and wider", async () => {
    width?.restore();
    width = stubWindowWidth(1000);
    renderApp("/library");
    await screen.findByRole("heading", { level: 1, name: "Library" });
    expect(screen.queryByTestId("shell-top-bar")).not.toBeInTheDocument();
    expect(shellRoot().style.getPropertyValue("--disclosure-sticky-top")).toBe("");
    expect(document.documentElement.style.scrollPaddingTop).toBe("");
  });
});
