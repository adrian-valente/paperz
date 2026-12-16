/**
 * The source list (A1, slide 02): All and Needs PDF with counts (skeletons while they load,
 * never zeros), links following the URL contract, the active entry from the URL, one Labels
 * disclosure group over the whole vocabulary (remembered open, busiest labels with their
 * counts first, "Show N more"), All labels, Graph, Activity with the live ring, Settings, the
 * user menu and the attribution; no admin pages (they are in Settings).
 * All is the one library entry (its count: all library papers); a label's count is
 * its library papers, the busiest labels ranked by their papers.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createElement } from "react";

import * as authApi from "@/api/auth-api";
import {
  IDLE_QUEUE,
  installShellBackend,
  installShellDomStubs,
  label,
  resetShellState,
  SHELL_ADMIN,
  SHELL_MEMBER,
} from "@/components/layout/shell-test-api";
import { renderApp } from "@/components/layout/shell-test-render";
import { SidebarNav } from "@/components/layout/SidebarNav";
import { LABELS_STORAGE_KEY } from "@/components/layout/sidebar-state";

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

const VOCABULARY = [
  label("l-agent", "Agent Harness"),
  label("l-crash", "Crashworthiness"),
  label("l-dyn", "Explicit Dynamics"),
  label("l-emb", "Multimodal Embedding"),
  label("l-op", "Neural Operator"),
  label("l-scale", "Scaling Laws"),
  label("l-merged", "Merged away", { merged_into: "l-agent" }),
  label("l-zero", "Zero-Shot"),
  label("l-ct", "Contrastive Learning"),
  label("l-vit", "Vision Transformer"),
];

const COUNTS = {
  all: 452,
  needs_pdf: 37,
  labels: { "l-agent": 6, "l-dyn": 5, "l-op": 4, "l-emb": 7, "l-crash": 2, "l-scale": 1, "l-ct": 8 },
};

beforeAll(() => {
  installShellDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  resetShellState();
  mockFetchMe.mockResolvedValue(SHELL_ADMIN);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installShellBackend({
    counts: COUNTS,
    labels: VOCABULARY,
  });
});

async function mainNav(): Promise<HTMLElement> {
  const sidebar = await screen.findByRole("complementary", { name: "Sidebar" });
  return within(sidebar).getByRole("navigation", { name: "Main" });
}

function hrefOf(link: HTMLElement): string {
  return link.getAttribute("href") ?? "";
}

describe("Sidebar: library", () => {
  it("links All and Needs PDF, All counting the library papers", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());
    const library = within(nav.getByRole("group", { name: "Library" }));

    const entry = library.getByRole("link", { name: "All" });
    expect(hrefOf(entry)).toBe("/library");
    expect(hrefOf(library.getByRole("link", { name: "Needs PDF" }))).toBe("/needs-pdf");
    // Exactly the two presets: the library's papers and Needs PDF.
    expect(library.getAllByRole("link")).toHaveLength(2);

    await waitFor(() => expect(entry).toHaveAccessibleDescription("452 papers"));
    expect(library.getByRole("link", { name: "Needs PDF" })).toHaveAccessibleDescription("37 papers");
    expect(within(entry).getByText("452")).toBeInTheDocument();
  });

  it("shows skeleton counts while the counts load, never zeros", async () => {
    installShellBackend({ counts: new Promise<never>(() => {}), labels: [] });
    renderApp("/settings");
    const nav = within(await mainNav());
    const entry = nav.getByRole("link", { name: "All" });
    expect(entry).not.toHaveAccessibleDescription();
    expect(entry.textContent).toBe("All");
    expect(nav.getByRole("link", { name: "Needs PDF" }).textContent).not.toMatch(/\d/);
  });

  it.each([
    ["/library", "All"],
    ["/library?q=bert", "All"],
    // A URL from before the library model still lands on the library place (params ignored).
    ["/library?seed=all&q=bert", "All"],
    ["/needs-pdf", "Needs PDF"],
    ["/queue", "Activity"],
    ["/labels", "All labels"],
    ["/settings", "Settings"],
    ["/admin/taxonomy", "Settings"],
    // /admin/usage redirects to Activity's Usage view.
    ["/queue?view=usage", "Activity"],
    ["/admin/usage", "Activity"],
  ])("marks the place of %s as current", async (path, name) => {
    renderApp(path);
    const sidebar = await screen.findByRole("complementary", { name: "Sidebar" });
    const current = await waitFor(() => {
      const links = within(sidebar).getAllByRole("link").filter((link) => link.getAttribute("aria-current") === "page");
      expect(links).toHaveLength(1);
      return links[0]!;
    });
    expect(current).toHaveAccessibleName(name);
  });
});

describe("Sidebar: labels", () => {
  it("shows one Labels group, open by default, with the busiest labels first", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());

    const toggle = await nav.findByRole("button", { name: "Labels" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");

    const list = await nav.findByRole("list", { name: "Labels" });
    await waitFor(() => expect(within(list).getAllByRole("link")).toHaveLength(5));
    const names = within(list)
      .getAllByRole("link")
      .map((link) => link.textContent?.replace(/,.*$/, "").replace(/\d+$/, ""));
    expect(names).toEqual([
      "Contrastive Learning",
      "Multimodal Embedding",
      "Agent Harness",
      "Explicit Dynamics",
      "Neural Operator",
    ]);

    // Each counted by its library papers, linking to the filtered library.
    const agent = within(list).getByRole("link", { name: /Agent Harness/ });
    expect(hrefOf(agent)).toBe("/library?label_id=l-agent");
    expect(agent).toHaveAccessibleName("Agent Harness, 6 papers");
    const dynamics = within(list).getByRole("link", { name: /Explicit Dynamics/ });
    expect(dynamics).toHaveAccessibleName("Explicit Dynamics, 5 papers");
    expect(within(dynamics).getByText("5")).toBeInTheDocument();
    // A merged label never shows.
    expect(within(list).queryByText("Merged away")).not.toBeInTheDocument();

    // The rest is one click away.
    await userEvent.click(within(list).getByRole("button", { name: "Show 4 more" }));
    expect(within(list).getByRole("link", { name: /Scaling Laws/ })).toBeInTheDocument();
    expect(within(list).getByRole("link", { name: /Zero-Shot/ })).toHaveAccessibleName("Zero-Shot, 0 papers");
    expect(within(list).getByRole("button", { name: "Show fewer" })).toBeInTheDocument();
  });

  it("closes and reopens the Labels group, and remembers it", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());
    const toggle = await nav.findByRole("button", { name: "Labels" });
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(nav.queryByRole("list", { name: "Labels" })).not.toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem(LABELS_STORAGE_KEY) ?? "null")).toBe(false);
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(JSON.parse(window.localStorage.getItem(LABELS_STORAGE_KEY) ?? "null")).toBe(true);
  });

  it("highlights the label filtered on in the URL and keeps the group open", async () => {
    renderApp("/library?label_id=l-vit");
    const nav = within(await mainNav());
    const vit = await nav.findByRole("link", { name: /Vision Transformer/ });
    expect(vit).toHaveAttribute("aria-current", "page");
    expect(nav.getByRole("button", { name: "Labels" })).toHaveAttribute("aria-expanded", "true");
    expect(nav.getByRole("link", { name: "All" })).not.toHaveAttribute("aria-current");
  });

  it("links All labels to /labels with the number of labels in the vocabulary", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());
    const all = nav.getByRole("link", { name: "All labels" });
    expect(hrefOf(all)).toBe("/labels");
    await waitFor(() => expect(all).toHaveAccessibleDescription("9 labels"));
  });
});

describe("Sidebar: views, foot and admin", () => {
  it("shows Graph and Activity, Settings, the user menu and the attribution; no admin links", async () => {
    renderApp("/settings");
    const sidebar = within(await screen.findByRole("complementary", { name: "Sidebar" }));
    const views = within(sidebar.getByRole("group", { name: "Views" }));
    expect(hrefOf(views.getByRole("link", { name: "Graph" }))).toBe("/graph");
    expect(hrefOf(views.getByRole("link", { name: "Activity" }))).toBe("/queue");
    expect(hrefOf(sidebar.getByRole("link", { name: "Settings" }))).toBe("/settings");
    expect(await sidebar.findByRole("button", { name: /Ada Lovelace, Admin/ })).toBeInTheDocument();
    expect(sidebar.getByText(/Paper data from/)).toHaveTextContent(
      "Paper data from Semantic Scholar, Crossref, arXiv and DataCite. Thank you to arXiv for use of its open access interoperability.",
    );
    expect(sidebar.getByRole("link", { name: "Semantic Scholar" })).toHaveAttribute("href", "https://www.semanticscholar.org/");
    for (const name of ["Taxonomy", "Prompts", "Models", "Usage", "Labelling", "Queue", "Search"]) {
      expect(sidebar.queryByRole("link", { name })).not.toBeInTheDocument();
    }
  });

  it("turns the live ring on Activity while the queue works", async () => {
    installShellBackend({
      counts: COUNTS,
      queue: { ...IDLE_QUEUE, counts: { by_state: { running: 1 } } },
    });
    renderApp("/settings");
    const sidebar = within(await screen.findByRole("complementary", { name: "Sidebar" }));
    const activity = sidebar.getByRole("link", { name: "Activity" });
    await waitFor(() => expect(activity).toHaveAccessibleDescription("The queue is processing"));
    expect(activity.querySelector("[data-live-ring]")).not.toBeNull();
  });

  it("has no ring while the queue is idle", async () => {
    renderApp("/settings");
    const sidebar = within(await screen.findByRole("complementary", { name: "Sidebar" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(sidebar.getByRole("link", { name: "Activity" }).querySelector("[data-live-ring]")).toBeNull();
  });

  it("the Chat entry is a button that opens the panel and calls onNavigate (closes the drawer, S16)", async () => {
    installShellBackend({ counts: COUNTS });
    const onNavigate = vi.fn();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const rootRoute = createRootRoute({
      component: () => (
        <QueryClientProvider client={queryClient}>
          <SidebarNav variant="drawer" onToggle={() => {}} onNavigate={onNavigate} />
        </QueryClientProvider>
      ),
    });
    const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: "/", component: () => null });
    const router = createRouter({ routeTree: rootRoute.addChildren([indexRoute]) });
    render(createElement(RouterProvider, { router }));
    const chat = await screen.findByRole("button", { name: "Chat" });
    await userEvent.click(chat);
    expect(onNavigate).toHaveBeenCalledTimes(1); // the drawer closes under the chat sheet
  });

  it("shows members the same places", async () => {
    mockFetchMe.mockResolvedValue(SHELL_MEMBER);
    renderApp("/settings");
    const sidebar = within(await screen.findByRole("complementary", { name: "Sidebar" }));
    expect(await sidebar.findByRole("button", { name: /Bob, Member/ })).toBeInTheDocument();
    expect(sidebar.getByRole("link", { name: "Settings" })).toBeInTheDocument();
  });
});
