/**
 * The shell's full-bleed layout (sprint 5 W1, slide 06): `/graph` fills the window under the top
 * bar without the content padding or a page scroll, with the attribution in one line under it
 * while the sidebar is folded; every other page keeps the padded, scrolling layout. Hovering or
 * focusing the sidebar's Graph link starts loading the graph's Cytoscape chunk.
 */
import { screen, waitFor, within } from "@testing-library/react";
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

const preload = vi.hoisted(() => vi.fn());

vi.mock("@/graph/load-adapter", () => ({
  // The canvas never loads here: the layout is what is under test.
  loadCytoscapeAdapter: () => new Promise<never>(() => {}),
  preloadCytoscapeAdapter: preload,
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

describe("full-bleed layout", () => {
  it("renders /graph without content padding, at the window's height, without page scroll", async () => {
    renderApp("/graph");
    await screen.findByRole("heading", { level: 1, name: "Graph" });
    expect(shellRoot()).toHaveAttribute("data-shell-layout", "full-bleed");
    expect(shellRoot()).toHaveClass("h-dvh", "overflow-hidden");
    const main = screen.getByRole("main");
    expect(main).not.toHaveClass("p-6");
    expect(main).toHaveClass("flex", "min-h-0", "flex-1");
  });

  it("keeps the padded, scrolling layout on other pages", async () => {
    renderApp("/library");
    await screen.findByRole("heading", { level: 1, name: "Library" });
    expect(shellRoot()).toHaveAttribute("data-shell-layout", "page");
    expect(shellRoot()).toHaveClass("min-h-dvh");
    expect(shellRoot()).not.toHaveClass("overflow-hidden");
    expect(screen.getByRole("main")).toHaveClass("p-6");
  });

  it("keeps the attribution on screen, in one line under the canvas, while the sidebar is a rail", async () => {
    width = stubWindowWidth(1000);
    renderApp("/graph");
    await screen.findByRole("heading", { level: 1, name: "Graph" });
    expect(shellRoot()).toHaveAttribute("data-shell-mode", "rail");
    const footer = screen.getByRole("contentinfo");
    expect(footer).toHaveTextContent("Paper data from Semantic Scholar");
    expect(footer.firstElementChild).toHaveClass("truncate");
  });
});

describe("Graph link preload", () => {
  it("starts loading the graph's code on hover or focus of the sidebar's Graph link", async () => {
    const user = userEvent.setup();
    renderApp("/library");
    const sidebar = await screen.findByRole("complementary", { name: "Sidebar" });
    const graph = within(sidebar).getByRole("link", { name: "Graph" });
    expect(preload).not.toHaveBeenCalled();
    await user.hover(graph);
    expect(preload).toHaveBeenCalled();
    preload.mockClear();
    graph.focus();
    expect(preload).toHaveBeenCalled();
  });

  it("does the same from the rail's Graph icon", async () => {
    width = stubWindowWidth(1000);
    const user = userEvent.setup();
    renderApp("/library");
    await waitFor(() => expect(shellRoot()).toHaveAttribute("data-shell-mode", "rail"));
    const sidebar = screen.getByRole("complementary", { name: "Sidebar" });
    await user.hover(within(sidebar).getByRole("link", { name: "Graph" }));
    expect(preload).toHaveBeenCalled();
  });
});
