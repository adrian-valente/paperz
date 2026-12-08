/**
 * The app shell (sprint 5 A1, slides 12 and 13): the collapse button folds the sidebar to the
 * 56 px rail and back (remembered), the default form by window width, the drawer under 900 px
 * (opened from the top bar, closed by Esc and by picking a place), the reader folding to the rail,
 * the global shortcuts (`/`, `?`, ⌘\), the keyboard help, and the page turn on path changes.
 */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installShellBackend,
  installShellDomStubs,
  pool,
  resetShellState,
  SHELL_ADMIN,
  stubWindowWidth,
} from "@/components/layout/shell-test-api";
import { renderApp } from "@/components/layout/shell-test-render";
import { resetSidebarStateCache, resolveShellMode, SIDEBAR_STORAGE_KEY } from "@/components/layout/sidebar-state";

vi.mock("@/lib/api", async () => {
  const { shellApi } = await import("@/components/layout/shell-test-api");
  return { api: shellApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

let width: { restore: () => void } | null = null;

beforeAll(() => {
  installShellDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  resetShellState();
  mockFetchMe.mockResolvedValue(SHELL_ADMIN);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installShellBackend({
    counts: { all: 3, seeds: 1, explored: 2, needs_pdf: 0, labels: {} },
    pools: [pool("pool-topics", "Topics")],
  });
});

afterEach(() => {
  width?.restore();
  width = null;
});

function sidebar(): HTMLElement {
  return screen.getByRole("complementary", { name: "Sidebar" });
}

describe("resolveShellMode", () => {
  it.each([
    [{ narrow: true, medium: true, preference: "expanded", screenOverride: null }, "drawer"],
    [{ narrow: true, medium: true, preference: null, screenOverride: "rail" }, "drawer"],
    [{ narrow: false, medium: false, preference: null, screenOverride: null }, "expanded"],
    [{ narrow: false, medium: true, preference: null, screenOverride: null }, "rail"],
    [{ narrow: false, medium: true, preference: "expanded", screenOverride: null }, "expanded"],
    [{ narrow: false, medium: false, preference: "rail", screenOverride: null }, "rail"],
    [{ narrow: false, medium: false, preference: "expanded", screenOverride: "rail" }, "rail"],
    [{ narrow: false, medium: false, preference: "rail", screenOverride: "expanded" }, "expanded"],
  ] as const)("%o → %s", (input, mode) => {
    expect(resolveShellMode(input)).toBe(mode);
  });
});

describe("rail", () => {
  it("folds to the rail and back with the collapse button, and remembers it", async () => {
    renderApp("/settings");
    await userEvent.click(await within(await screen.findByRole("complementary", { name: "Sidebar" })).findByRole("button", { name: "Collapse sidebar" }));

    const rail = sidebar();
    expect(within(rail).getByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
    for (const [name, href] of [
      ["All papers", "/library"],
      ["Needs PDF", "/needs-pdf"],
      ["Labels", "/labels"],
      ["Graph", "/graph"],
      ["Activity", "/queue"],
      ["Settings", "/settings"],
    ] as const) {
      expect(within(rail).getByRole("link", { name })).toHaveAttribute("href", href);
    }
    expect(within(rail).getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
    expect(within(rail).getByRole("button", { name: "Search" })).toBeInTheDocument();
    expect(window.localStorage.getItem(SIDEBAR_STORAGE_KEY)).toBe("rail");
    // The attribution moves to the end of the page while the sidebar is folded.
    expect(screen.getByRole("contentinfo")).toHaveTextContent("Paper data from Semantic Scholar");

    await userEvent.click(within(rail).getByRole("button", { name: "Expand sidebar" }));
    expect(within(sidebar()).getByRole("button", { name: "Collapse sidebar" })).toBeInTheDocument();
    expect(window.localStorage.getItem(SIDEBAR_STORAGE_KEY)).toBe("expanded");
    expect(screen.queryByRole("contentinfo")).not.toBeInTheDocument();
  });

  it("opens folded when the rail was remembered", async () => {
    window.localStorage.setItem(SIDEBAR_STORAGE_KEY, "rail");
    resetSidebarStateCache();
    renderApp("/settings");
    expect(await within(await screen.findByRole("complementary", { name: "Sidebar" })).findByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
  });

  it("is the default between 900 and 1200 px, the expanded list from 1200 px", async () => {
    width = stubWindowWidth(1000);
    renderApp("/settings");
    expect(await within(await screen.findByRole("complementary", { name: "Sidebar" })).findByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
  });

  it("folds in the reader without changing the remembered choice; ⌘\\ expands it there", async () => {
    renderApp("/papers/p-1/read");
    const rail = await screen.findByRole("complementary", { name: "Sidebar" });
    expect(within(rail).getByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
    expect(window.localStorage.getItem(SIDEBAR_STORAGE_KEY)).toBeNull();

    fireEvent.keyDown(document.body, { key: "\\", metaKey: true });
    expect(within(sidebar()).getByRole("button", { name: "Collapse sidebar" })).toBeInTheDocument();
    expect(window.localStorage.getItem(SIDEBAR_STORAGE_KEY)).toBeNull();
  });

  it("'/' opens the rail's search with the field focused", async () => {
    window.localStorage.setItem(SIDEBAR_STORAGE_KEY, "rail");
    resetSidebarStateCache();
    const { router } = renderApp("/settings");
    await screen.findByRole("complementary", { name: "Sidebar" });
    fireEvent.keyDown(document.body, { key: "/" });
    const field = await screen.findByRole("searchbox", { name: "Search" });
    await waitFor(() => expect(field).toHaveFocus());
    await userEvent.type(field, "attention{Enter}");
    await waitFor(() => expect(router.state.location.pathname).toBe("/search"));
    expect(router.state.location.search).toMatchObject({ q: "attention" });
  });
});

describe("drawer (under 900 px)", () => {
  it("opens from the top bar, closes with Esc, and closes when a place is picked", async () => {
    width = stubWindowWidth(760);
    const { router } = renderApp("/settings");
    expect(screen.queryByRole("complementary", { name: "Sidebar" })).not.toBeInTheDocument();
    const open = await screen.findByRole("button", { name: "Open sidebar" });
    expect(open).toHaveAttribute("aria-expanded", "false");
    // The top bar keeps a search field.
    expect(screen.getByRole("searchbox", { name: "Search" })).toBeInTheDocument();

    await userEvent.click(open);
    const drawer = await screen.findByRole("dialog", { name: "Sidebar" });
    expect(within(drawer).getByRole("navigation", { name: "Main" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Sidebar" })).not.toBeInTheDocument());
    // The focus goes back to the button that opened it.
    await waitFor(() => expect(screen.getByRole("button", { name: "Open sidebar" })).toHaveFocus());

    await userEvent.click(screen.getByRole("button", { name: "Open sidebar" }));
    const again = await screen.findByRole("dialog", { name: "Sidebar" });
    await userEvent.click(within(again).getByRole("link", { name: "Explored" }));
    await waitFor(() => expect(router.state.location.search).toMatchObject({ seed: "explored" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Sidebar" })).not.toBeInTheDocument());
  });

  it("⌘\\ opens and closes the drawer", async () => {
    width = stubWindowWidth(760);
    renderApp("/settings");
    await screen.findByRole("button", { name: "Open sidebar" });
    fireEvent.keyDown(document.body, { key: "\\", ctrlKey: true });
    const drawer = await screen.findByRole("dialog", { name: "Sidebar" });
    await userEvent.click(within(drawer).getByRole("button", { name: "Close sidebar" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Sidebar" })).not.toBeInTheDocument());
  });

  it("Close sidebar puts the focus back on the button that opened the drawer", async () => {
    width = stubWindowWidth(760);
    renderApp("/settings");
    const open = await screen.findByRole("button", { name: "Open sidebar" });
    await userEvent.click(open);
    const drawer = await screen.findByRole("dialog", { name: "Sidebar" });
    await userEvent.click(within(drawer).getByRole("button", { name: "Close sidebar" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Sidebar" })).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByRole("button", { name: "Open sidebar" })).toHaveFocus());
  });
});

describe("shortcuts and keyboard help", () => {
  it("'?' opens the keyboard help listing the shortcuts, J/K among them", async () => {
    renderApp("/settings");
    await screen.findByRole("complementary", { name: "Sidebar" });
    fireEvent.keyDown(document.body, { key: "?" });
    const help = await screen.findByRole("dialog", { name: "Keyboard shortcuts" });
    for (const text of [
      "Search",
      "Show these shortcuts",
      "Show or hide the sidebar",
      "Close an open row, sheet, menu or dialog",
      "Next or previous paper in the list you came from",
      "Zoom in or out",
    ]) {
      expect(within(help).getByText(text)).toBeInTheDocument();
    }
    expect(within(help).getByText("J")).toBeInTheDocument();
    expect(within(help).getByText("K")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Keyboard shortcuts" })).not.toBeInTheDocument());
  });

  it("the user menu opens the keyboard help too", async () => {
    renderApp("/settings");
    await userEvent.click(await screen.findByRole("button", { name: /Ada Lovelace, Admin/ }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Keyboard shortcuts/ }));
    expect(await screen.findByRole("dialog", { name: "Keyboard shortcuts" })).toBeInTheDocument();
  });

  it("'?' and '/' keep their meaning while typing in a field", async () => {
    renderApp("/settings");
    await screen.findByRole("complementary", { name: "Sidebar" });
    const field = document.createElement("textarea");
    document.body.append(field);
    try {
      field.focus();
      fireEvent.keyDown(field, { key: "?" });
      fireEvent.keyDown(field, { key: "/" });
      expect(screen.queryByRole("dialog", { name: "Keyboard shortcuts" })).not.toBeInTheDocument();
      expect(field).toHaveFocus();
    } finally {
      field.remove();
    }
  });
});

describe("page turn", () => {
  it("fades the content in when the path changes, not on query changes", async () => {
    const animate = vi.fn(
      () => ({ cancel: vi.fn(), addEventListener: vi.fn(), finished: Promise.resolve() }) as unknown as Animation,
    );
    const original = HTMLElement.prototype.animate;
    HTMLElement.prototype.animate = animate;
    try {
      const { router } = renderApp("/settings");
      await screen.findByRole("complementary", { name: "Sidebar" });
      const pageTurns = () =>
        animate.mock.contexts.filter((element) => (element as HTMLElement).hasAttribute("data-page-transition"));
      expect(pageTurns()).toHaveLength(0);

      await act(async () => {
        await router.navigate({ to: "/queue" });
      });
      await waitFor(() => expect(pageTurns()).toHaveLength(1));
      const [keyframes, options] = animate.mock.calls[animate.mock.contexts.indexOf(pageTurns()[0]!)] as unknown as [
        Keyframe[],
        KeyframeAnimationOptions,
      ];
      expect(keyframes[0]).toMatchObject({ opacity: 0, transform: "translateY(6px)" });
      expect(options.duration).toBe(200);

      await act(async () => {
        await router.navigate({ to: "/queue", hash: "top" });
      });
      expect(pageTurns()).toHaveLength(1);
    } finally {
      HTMLElement.prototype.animate = original;
    }
  });
});
