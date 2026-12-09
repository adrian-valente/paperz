/**
 * The source list (sprint 5 A1, slide 02): Library and Needs PDF with counts (skeletons while
 * they load, never zeros), links following the URL contract, the active entry from the URL, label
 * pools as remembered disclosure groups with per-label counts, All labels, Graph, Activity with
 * the live ring, Settings, the user menu and the attribution; the admin pages left the sidebar.
 * F1: Library is the one library entry (its count: the seeds) for every origin; a label's count
 * is its seeds, the busiest labels still ranked by all their papers.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  IDLE_QUEUE,
  installShellBackend,
  installShellDomStubs,
  label,
  pool,
  resetShellState,
  SHELL_ADMIN,
  SHELL_MEMBER,
} from "@/components/layout/shell-test-api";
import { renderApp } from "@/components/layout/shell-test-render";
import { POOLS_STORAGE_KEY } from "@/components/layout/sidebar-state";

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

const TOPICS = pool("pool-topics", "Topics", { label_count: 7 });
const METHODS = pool("pool-methods", "Methods", { label_count: 2 });
const MINE = pool("pool-mine", "My labels", { auto_label: false, label_count: 1 });
const ARCHIVED = pool("pool-old", "Old pool", { archived_at: "2026-11-01T00:00:00Z", label_count: 4 });

const TOPIC_LABELS = [
  label("l-agent", TOPICS.id, "Agent Harness"),
  label("l-crash", TOPICS.id, "Crashworthiness"),
  label("l-dyn", TOPICS.id, "Explicit Dynamics"),
  label("l-emb", TOPICS.id, "Multimodal Embedding"),
  label("l-op", TOPICS.id, "Neural Operator"),
  label("l-scale", TOPICS.id, "Scaling Laws"),
  label("l-merged", TOPICS.id, "Merged away", { merged_into: "l-agent" }),
  label("l-zero", TOPICS.id, "Zero-Shot"),
];
const METHOD_LABELS = [label("l-ct", METHODS.id, "Contrastive Learning"), label("l-vit", METHODS.id, "Vision Transformer")];

const COUNTS = {
  all: 452,
  seeds: 41,
  explored: 411,
  needs_pdf: 37,
  labels: { "l-agent": 6, "l-dyn": 5, "l-op": 4, "l-emb": 7, "l-crash": 2, "l-scale": 1, "l-ct": 8 },
  label_seeds: { "l-agent": 2, "l-dyn": 0, "l-op": 1, "l-emb": 3, "l-crash": 2, "l-scale": 0, "l-ct": 4 },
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
    pools: [TOPICS, METHODS, MINE, ARCHIVED],
    labels: [...TOPIC_LABELS, ...METHOD_LABELS],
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
  it("links Library and Needs PDF, Library counting the seeds", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());
    const library = within(nav.getByRole("group", { name: "Library" }));

    const entry = library.getByRole("link", { name: "Library" });
    expect(hrefOf(entry)).toBe("/library");
    expect(hrefOf(library.getByRole("link", { name: "Needs PDF" }))).toBe("/needs-pdf");
    expect(library.getAllByRole("link")).toHaveLength(2);
    for (const gone of ["All papers", "Seeds", "Explored"]) {
      expect(nav.queryByRole("link", { name: gone })).not.toBeInTheDocument();
    }

    await waitFor(() => expect(entry).toHaveAccessibleDescription("41 seeds"));
    expect(library.getByRole("link", { name: "Needs PDF" })).toHaveAccessibleDescription("37 papers");
    expect(within(entry).getByText("41")).toBeInTheDocument();
  });

  it("shows skeleton counts while the counts load, never zeros", async () => {
    installShellBackend({ counts: new Promise<never>(() => {}), pools: [] });
    renderApp("/settings");
    const nav = within(await mainNav());
    const entry = nav.getByRole("link", { name: "Library" });
    expect(entry).not.toHaveAccessibleDescription();
    expect(entry.textContent).toBe("Library");
    expect(nav.getByRole("link", { name: "Needs PDF" }).textContent).not.toMatch(/\d/);
  });

  it.each([
    ["/library", "Library"],
    ["/library?seed=seed", "Library"],
    ["/library?seed=explored", "Library"],
    ["/library?seed=all&q=bert", "Library"],
    ["/needs-pdf", "Needs PDF"],
    ["/queue", "Activity"],
    ["/labels", "All labels"],
    ["/settings", "Settings"],
    ["/admin/taxonomy", "Settings"],
    // The usage moved into Activity (sprint 5 S2): /admin/usage redirects there.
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
  it("lists the active pools; the first is open with its busiest labels first", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());

    expect(await nav.findByRole("button", { name: "Topics" })).toHaveAttribute("aria-expanded", "true");
    expect(nav.getByRole("button", { name: "Methods" })).toHaveAttribute("aria-expanded", "false");
    expect(nav.getByRole("button", { name: "My labels" })).toBeInTheDocument();
    expect(nav.queryByRole("button", { name: "Old pool" })).not.toBeInTheDocument();

    const list = await nav.findByRole("list", { name: "Topics labels" });
    await waitFor(() => expect(within(list).getAllByRole("link")).toHaveLength(5));
    const names = within(list)
      .getAllByRole("link")
      .map((link) => link.textContent?.replace(/,.*$/, "").replace(/\d+$/, ""));
    expect(names).toEqual(["Multimodal Embedding", "Agent Harness", "Explicit Dynamics", "Neural Operator", "Crashworthiness"]);

    // Ranked by all their papers, counted by their seeds (what a click lists by default).
    const agent = within(list).getByRole("link", { name: /Agent Harness/ });
    expect(hrefOf(agent)).toBe("/library?label_id=l-agent");
    expect(agent).toHaveAccessibleName("Agent Harness, 2 seeds");
    // A label no seed carries still shows, at 0.
    const dynamics = within(list).getByRole("link", { name: /Explicit Dynamics/ });
    expect(dynamics).toHaveAccessibleName("Explicit Dynamics, 0 seeds");
    expect(within(dynamics).getByText("0")).toBeInTheDocument();
    expect(within(list).queryByText("Merged away")).not.toBeInTheDocument();

    // The rest is one click away.
    await userEvent.click(within(list).getByRole("button", { name: "Show 2 more" }));
    expect(within(list).getByRole("link", { name: /Scaling Laws/ })).toBeInTheDocument();
    expect(within(list).getByRole("link", { name: /Zero-Shot/ })).toHaveAccessibleName("Zero-Shot, 0 seeds");
    expect(within(list).getByRole("button", { name: "Show fewer" })).toBeInTheDocument();
  });

  it("opens and closes a pool, and remembers it", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());
    const methods = await nav.findByRole("button", { name: "Methods" });
    await userEvent.click(methods);
    expect(methods).toHaveAttribute("aria-expanded", "true");
    const list = await nav.findByRole("list", { name: "Methods labels" });
    expect(await within(list).findByRole("link", { name: /Contrastive Learning/ })).toHaveAttribute(
      "href",
      "/library?label_id=l-ct",
    );
    await userEvent.click(nav.getByRole("button", { name: "Topics" }));
    expect(nav.getByRole("button", { name: "Topics" })).toHaveAttribute("aria-expanded", "false");
    expect(nav.queryByRole("list", { name: "Topics labels" })).not.toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem(POOLS_STORAGE_KEY) ?? "{}")).toEqual({
      "pool-methods": true,
      "pool-topics": false,
    });
  });

  it("highlights the label filtered on in the URL and opens its pool", async () => {
    renderApp("/library?label_id=l-vit");
    const nav = within(await mainNav());
    const vit = await nav.findByRole("link", { name: /Vision Transformer/ });
    expect(vit).toHaveAttribute("aria-current", "page");
    expect(nav.getByRole("button", { name: "Methods" })).toHaveAttribute("aria-expanded", "true");
    expect(nav.getByRole("link", { name: "Library" })).not.toHaveAttribute("aria-current");
  });

  it("links All labels to /labels with the number of labels in the active pools", async () => {
    renderApp("/settings");
    const nav = within(await mainNav());
    const all = nav.getByRole("link", { name: "All labels" });
    expect(hrefOf(all)).toBe("/labels");
    await waitFor(() => expect(all).toHaveAccessibleDescription("10 labels"));
  });
});

describe("Sidebar: explore, foot and admin", () => {
  it("shows Graph and Activity, Settings, the user menu and the attribution; no admin links", async () => {
    renderApp("/settings");
    const sidebar = within(await screen.findByRole("complementary", { name: "Sidebar" }));
    expect(hrefOf(sidebar.getByRole("link", { name: "Graph" }))).toBe("/graph");
    expect(hrefOf(sidebar.getByRole("link", { name: "Activity" }))).toBe("/queue");
    expect(hrefOf(sidebar.getByRole("link", { name: "Settings" }))).toBe("/settings");
    expect(await sidebar.findByRole("button", { name: /Ada Lovelace, Admin/ })).toBeInTheDocument();
    expect(sidebar.getByText(/Paper data from/)).toHaveTextContent(
      "Paper data from Semantic Scholar, Crossref, arXiv. Thank you to arXiv for use of its open access interoperability.",
    );
    expect(sidebar.getByRole("link", { name: "Semantic Scholar" })).toHaveAttribute("href", "https://www.semanticscholar.org/");
    for (const name of ["Taxonomy", "Prompts", "Models", "Usage", "Label pools", "Queue", "Search"]) {
      expect(sidebar.queryByRole("link", { name })).not.toBeInTheDocument();
    }
  });

  it("turns the live ring on Activity while the queue works", async () => {
    installShellBackend({
      counts: COUNTS,
      queue: { ...IDLE_QUEUE, counts: { by_state: { running: 1 }, by_depth: {} } },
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

  it("shows members the same places", async () => {
    mockFetchMe.mockResolvedValue(SHELL_MEMBER);
    renderApp("/settings");
    const sidebar = within(await screen.findByRole("complementary", { name: "Sidebar" }));
    expect(await sidebar.findByRole("button", { name: /Bob, Member/ })).toBeInTheDocument();
    expect(sidebar.getByRole("link", { name: "Settings" })).toBeInTheDocument();
  });
});
