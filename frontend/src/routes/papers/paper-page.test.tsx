/**
 * Paper page tests (`/papers/$paperId`, objective 8 + design §13.1 attribution): metadata with
 * per-field source hints, external ID links including the Semantic Scholar page, artifacts
 * (landing URL + PDF download from the files route), the queue status panel, and the references
 * / cited-by lists distinguishing library, stub and unresolved edges. API mocked via `@/lib/api`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { components } from "@/api/schema";
import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  EMPTY_QUEUE_OVERVIEW,
  installDomStubs,
  installFakeBackend,
  makeDetail,
  makeListItem,
  mockApi,
  ok,
  TEST_USER,
} from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const SEED = makeDetail({
  id: "seed-1",
  title: "Attention Is All You Need",
  authors: [
    { id: "a1", name: "Ashish Vaswani" },
    { id: "a2", name: "Noam Shazeer" },
  ],
  year: 2017,
  venue: "NeurIPS",
  status: "ready",
  pdf_status: "found",
  is_seed: true,
  min_depth: 0,
  ids: { doi: "10.48550/arxiv.1706.03762", arxiv_id: "1706.03762", s2_id: "abc123s2" },
  field_sources: { title: "s2", abstract: "s2", venue: "crossref", year: "arxiv" },
  queue: null,
});

const REFERENCE = makeDetail({
  id: "ref-1",
  title: "Deep Residual Learning",
  status: "ready",
  pdf_status: "found",
  is_seed: false,
  min_depth: 1,
});

const STUB = makeDetail({
  id: "stub-1",
  title: "Graph Representation Learning with Transformers",
  status: "queued",
  pdf_status: "unknown",
  is_seed: false,
  min_depth: 1,
});

const RUNNING = makeDetail({
  id: "running-1",
  title: "Benchmarking Graph Neural Networks",
  status: "pdf_search",
  pdf_status: "searching",
  is_seed: false,
  min_depth: 2,
  queue: {
    item_id: "item-1",
    kind: "process",
    state: "running",
    current_step: "pdf_search",
    priority: 40,
    depth: 2,
    position: null,
    attempts: 1,
    last_error: null,
    enqueued_at: "2026-11-25T17:45:00Z",
    started_at: "2026-11-26T10:02:00Z",
  },
});

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({
    papers: [SEED, REFERENCE, STUB, RUNNING],
    citations: [
      // SEED references: one in-library, one stub, one unresolved.
      ["seed-1", "ref-1", { kind: "library", raw_reference: null, sources: ["s2", "crossref"] }],
      ["seed-1", "stub-1", { kind: "stub", sources: ["s2"] }],
      ["seed-1", null, { kind: "unresolved", raw_reference: "Doe J. Journal of Examples 42, 2019." }],
      // In-library citers of SEED.
      ["ref-1", "seed-1", { kind: "library", sources: ["s2"] }],
      ["running-1", "seed-1", { kind: "library", sources: ["s2"] }],
    ],
  });
});

describe("PaperPage — metadata and attribution", () => {
  it("renders title, authors, venue, year and the status badges", async () => {
    renderAt("/papers/seed-1");
    expect(await screen.findByRole("heading", { name: /Attention Is All You Need/ })).toBeInTheDocument();
    expect(screen.getByText(/Ashish Vaswani, Noam Shazeer/)).toBeInTheDocument();
    expect(screen.getByText("NeurIPS")).toBeInTheDocument();
    expect(screen.getByText("2017")).toBeInTheDocument();
    expect(screen.getByText("Ready")).toBeInTheDocument();
    expect(screen.getByText("PDF found")).toBeInTheDocument();
    expect(screen.getByText("seed")).toBeInTheDocument();
  });

  it("shows per-field source hints from field_sources", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    // Title hint (s2 → "Semantic Scholar"), venue hint (crossref), year hint (arxiv).
    const hints = screen.getAllByTitle(/^Source: /);
    const labels = hints.map((hint) => hint.getAttribute("title"));
    expect(labels).toContain("Source: Semantic Scholar");
    expect(labels).toContain("Source: Crossref");
    expect(labels).toContain("Source: arXiv");
  });

  it("links external ids, including the Semantic Scholar page for s2_id", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    expect(screen.getByRole("link", { name: /doi:10.48550\/arxiv.1706.03762/ })).toHaveAttribute(
      "href",
      "https://doi.org/10.48550/arxiv.1706.03762",
    );
    expect(screen.getByRole("link", { name: /arXiv:1706.03762/ })).toHaveAttribute(
      "href",
      "https://arxiv.org/abs/1706.03762",
    );
    const s2Links = screen.getAllByRole("link", { name: "Semantic Scholar" });
    expect(s2Links.some((link) => link.getAttribute("href") === "https://www.semanticscholar.org/paper/abc123s2")).toBe(true);
  });

  it("renders artifacts: landing URL externally, stored PDF via the files route", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    const landing = screen.getByRole("link", { name: /Landing page/ });
    expect(landing).toHaveAttribute("href", "https://arxiv.org/abs/2401.00001");
    expect(landing).toHaveAttribute("target", "_blank");
    const pdf = screen.getByRole("link", { name: /Publisher PDF/ });
    expect(pdf).toHaveAttribute("href", `/api/v1/files/${SEED.artifacts?.[1]?.id}`);
    expect(pdf).toHaveAttribute("download");
  });

  it("shows the abstract", async () => {
    renderAt("/papers/seed-1");
    expect(await screen.findByText("An abstract.")).toBeInTheDocument();
  });
});

describe("PaperPage — queue status panel", () => {
  it("shows the running item with its current step", async () => {
    renderAt("/papers/running-1");
    await screen.findByRole("heading", { name: /Benchmarking Graph Neural Networks/ });
    const panel = screen.getByText("Queue status").closest('[data-slot="card"]') as HTMLElement;
    expect(within(panel).getByText("Running")).toBeInTheDocument();
    expect(within(panel).getByText("pdf_search")).toBeInTheDocument();
    expect(within(panel).getByText("Priority")).toBeInTheDocument();
    expect(within(panel).getByText("40")).toBeInTheDocument();
    expect(within(panel).getByText("Attempts")).toBeInTheDocument();
  });

  it("shows the pending position for a queued paper", async () => {
    const queued = makeDetail({
      id: "queued-1",
      title: "A Queued Stub",
      status: "queued",
      queue: {
        item_id: "item-9",
        kind: "process",
        state: "queued",
        current_step: null,
        priority: 40,
        depth: 1,
        position: 3,
        attempts: 0,
        last_error: null,
        enqueued_at: "2026-11-25T17:45:00Z",
        started_at: null,
      },
    });
    installFakeBackend({ papers: [queued] });
    renderAt("/papers/queued-1");
    await screen.findByRole("heading", { name: /A Queued Stub/ });
    expect(await screen.findByText("#3 pending")).toBeInTheDocument();
    const panel = screen.getByText("Queue status").closest('[data-slot="card"]') as HTMLElement;
    expect(within(panel).getByText("Queued")).toBeInTheDocument();
  });

  it("shows a parked message when the paper is not in the queue", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    expect(await screen.findByText(/Not in the queue/)).toBeInTheDocument();
  });

  it('offers "Run next" on a queued item — the same PATCH as the queue page', async () => {
    const queued = makeDetail({
      id: "queued-1",
      title: "A Queued Stub",
      status: "queued",
      queue: {
        item_id: "item-9",
        kind: "process",
        state: "queued",
        current_step: null,
        priority: 40,
        depth: 1,
        position: 3,
        attempts: 0,
        last_error: null,
        enqueued_at: "2026-11-25T17:45:00Z",
        started_at: null,
      },
    });
    const itemView: components["schemas"]["QueueItemView"] = {
      id: "item-9",
      paper: makeListItem({ id: "queued-1", title: "A Queued Stub" }),
      kind: "process",
      state: "queued",
      priority: 40,
      depth: 1,
      current_step: null,
      attempts: 0,
      last_error: null,
      position: 3,
      exploration_run_id: null,
      enqueued_by: null,
      enqueued_at: "2026-11-25T17:45:00Z",
      started_at: null,
      finished_at: null,
    };
    const otherView: components["schemas"]["QueueItemView"] = {
      ...itemView,
      id: "item-10",
      priority: 30,
      position: 4,
    };
    installFakeBackend({
      papers: [queued],
      queueOverview: { ...EMPTY_QUEUE_OVERVIEW, next_items: [itemView, otherView] },
    });
    mockApi.PATCH.mockResolvedValue(ok(itemView));
    renderAt("/papers/queued-1");
    await screen.findByRole("heading", { name: /A Queued Stub/ });
    const panel = screen.getByText("Queue status").closest('[data-slot="card"]') as HTMLElement;
    const runNext = within(panel).getByRole("button", { name: "Run next" });
    expect(runNext).toHaveAttribute("title", "Move to the front of the queue");
    const user = userEvent.setup();
    await user.click(runNext);
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        // same rule as the queue page: max(100, visible priorities 40/30) + 1
        body: { priority: 101 },
      }),
    );
  });

  it('shows no "Run next" button while the item is running', async () => {
    renderAt("/papers/running-1");
    await screen.findByRole("heading", { name: /Benchmarking Graph Neural Networks/ });
    const panel = screen.getByText("Queue status").closest('[data-slot="card"]') as HTMLElement;
    expect(within(panel).getByText("Running")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
  });
});

describe("PaperPage — references and cited-by", () => {
  it("lists references: in-library link, stub badge, unresolved raw text", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    const references = (await screen.findByText("References")).closest('[data-slot="card"]') as HTMLElement;
    await waitFor(() => expect(within(references).getByRole("link", { name: "Deep Residual Learning" })).toBeInTheDocument());
    expect(within(references).getByRole("link", { name: "Deep Residual Learning" })).toHaveAttribute(
      "href",
      "/papers/ref-1",
    );
    const stubLink = within(references).getByRole("link", {
      name: "Graph Representation Learning with Transformers",
    });
    expect(stubLink).toHaveAttribute("href", "/papers/stub-1");
    expect(within(references).getByText("stub")).toBeInTheDocument();
    // R6: an unresolved edge with a raw string shows it as the title (never "Unresolved
    // reference" when anything is known), plus the unresolved badge
    expect(within(references).getByText(/Doe J. Journal of Examples 42, 2019./).className).toContain("font-medium");
    expect(within(references).getByText("unresolved")).toBeInTheDocument();
    expect(within(references).queryByText("Unresolved reference")).not.toBeInTheDocument();
  });

  it("lists in-library citers under Cited by", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    const citedBy = (await screen.findByText("Cited by (in this library)")).closest(
      '[data-slot="card"]',
    ) as HTMLElement;
    await waitFor(() =>
      expect(within(citedBy).getByRole("link", { name: "Deep Residual Learning" })).toBeInTheDocument(),
    );
    expect(within(citedBy).getByRole("link", { name: "Benchmarking Graph Neural Networks" })).toHaveAttribute(
      "href",
      "/papers/running-1",
    );
  });

  it("requests both citation directions from the API", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    await waitFor(() => {
      const citationCalls = mockApi.GET.mock.calls.filter(([path]) =>
        String(path).endsWith("/citations"),
      );
      const directions = citationCalls.map(
        (call) => (call[1] as { params: { query: { direction: string } } }).params.query.direction,
      );
      expect(directions).toContain("out");
      expect(directions).toContain("in");
    });
  });
});

describe("PaperPage — errors", () => {
  it("shows a not-found state for an unknown paper id", async () => {
    renderAt("/papers/does-not-exist");
    expect(await screen.findByText("Paper not found")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the library" })).toHaveAttribute(
      "href",
      "/library",
    );
  });
});
