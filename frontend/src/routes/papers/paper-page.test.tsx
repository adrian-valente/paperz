/**
 * Paper page tests (`/papers/$paperId`, "Reading Room", slides 04, 05): the essentials
 * header (type eyebrow, title, three authors + "+N", year · venue below the authors, the action
 * row, the quiet status line), the disclosure stack (three groups, previews from the detail,
 * lists loaded only when opened, open rows remembered per paper), the reference rows (the
 * "In library" mark, "Reference", unresolved as written), the record rows (details with field sources,
 * links & files, processing), J / K through the list the paper was opened from, and the errors.
 * API mocked via `@/lib/api`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { components } from "@/api/schema";
import * as authApi from "@/api/auth-api";
import { rememberPaperList, PAPER_LIST_STORAGE_KEY } from "@/components/papers/paper-list-context";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { stubWindowWidth } from "@/components/layout/shell-test-api";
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

const LIB = makeDetail({
  id: "lib-1",
  title: "Attention Is All You Need",
  authors: [
    { id: "a1", name: "Ashish Vaswani" },
    { id: "a2", name: "Noam Shazeer" },
    { id: "a3", name: "Niki Parmar" },
    { id: "a4", name: "Jakob Uszkoreit" },
    { id: "a5", name: "Llion Jones" },
  ],
  year: 2017,
  venue: "NeurIPS",
  status: "ready",
  pdf_status: "found",
  in_library: true,
  citation_key: "vaswani2017attention",
  ids: { doi: "10.48550/arxiv.1706.03762", arxiv_id: "1706.03762", s2_id: "abc123s2" },
  field_sources: { title: "s2", abstract: "s2", venue: "crossref", year: "arxiv" },
  classification: {
    primary: { key: "method", name: "Method / tool / algorithm" },
    secondary: [],
    confidence: 0.9,
    rationale: "Introduces the Transformer.",
    source: "llm",
    stale: false,
  },
  summary: {
    type_key: "method",
    type_version: 1,
    version: 1,
    stale: false,
    tldr: "The Transformer replaces recurrence with self-attention.",
    contributions: ["Attention-only sequence model"],
    fields: [{ key: "key_idea", label: "Key idea", type: "string", value: "Self-attention only." }],
  },
  reference_counts: { total: 3, linked: 2, in_library: 1, unresolved: 1, by_type: { background: 2 } },
  cited_by_count: 2,
  note_preview: null,
  queue: null,
});

/** A reference: not in the library, so its page is the strict reference page. */
const REFERENCE = makeDetail({
  id: "ref-1",
  title: "Relational Graph Networks",
  status: "unprocessed",
  pdf_status: "unknown",
  in_library: false,
});

/** A library paper cited by LIB: the references list marks it "In library". */
const LIBREF = makeDetail({
  id: "libref-1",
  title: "Deep Residual Learning",
  status: "ready",
  pdf_status: "found",
  in_library: true,
});

const STUB = makeDetail({
  id: "stub-1",
  title: "Graph Representation Learning with Transformers",
  status: "queued",
  pdf_status: "unknown",
  in_library: true,
});

const RUNNING = makeDetail({
  id: "running-1",
  title: "Benchmarking Graph Neural Networks",
  status: "pdf_search",
  pdf_status: "searching",
  artifacts: [],
  in_library: true,
  queue: {
    item_id: "item-1",
    kind: "process",
    state: "running",
    current_step: "pdf_search",
    priority: 40,
    position: null,
    attempts: 1,
    last_error: null,
    enqueued_at: "2026-11-25T17:45:00Z",
    started_at: "2026-11-26T10:02:00Z",
  },
});

const QUEUED = makeDetail({
  id: "queued-1",
  title: "A Queued Paper",
  status: "queued",
  in_library: true,
  queue: {
    item_id: "item-9",
    kind: "process",
    state: "queued",
    current_step: null,
    priority: 40,
    position: 3,
    attempts: 0,
    last_error: null,
    enqueued_at: "2026-11-25T17:45:00Z",
    started_at: null,
  },
});

const FAILED = makeDetail({
  id: "failed-1",
  title: "A Failing Paper",
  status: "failed",
  in_library: true,
  queue: {
    item_id: "item-7",
    kind: "process",
    state: "failed",
    current_step: "parse",
    priority: 40,
    position: null,
    attempts: 3,
    last_error: "GROBID timed out",
    enqueued_at: "2026-11-25T17:45:00Z",
    started_at: "2026-11-25T17:46:00Z",
  },
});

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router, view };
}

/** The disclosure row (`<section id="disclosure-<id>">`). */
function row(id: string): HTMLElement {
  const element = document.getElementById(`disclosure-${id}`);
  if (element === null) throw new Error(`no disclosure row ${id}`);
  return element;
}

/** The header button of a row, by its title. */
function rowButton(title: string): HTMLElement {
  return screen.getByRole("button", { name: new RegExp(`^${title}`) });
}

function citationCalls(): string[] {
  return mockApi.GET.mock.calls
    .filter(([path]) => String(path).endsWith("/citations"))
    .map((call) => (call[1] as { params: { query: { direction: string } } }).params.query.direction);
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
  resetDisclosureMemoryCache();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({
    papers: [LIB, REFERENCE, LIBREF, STUB, RUNNING, QUEUED, FAILED],
    notes: {},
    citations: [
      // LIB references: one in the library, one reference, one unresolved.
      [
        "lib-1",
        "libref-1",
        {
          kind: "library",
          raw_reference: null,
          sources: ["s2", "crossref"],
          types: [{ key: "background", confidence: 0.8, source: "llm" }],
        },
      ],
      ["lib-1", "ref-1", { kind: "stub", sources: ["s2"], types: [{ key: "background", confidence: 0.8, source: "llm" }] }],
      [
        "lib-1",
        null,
        {
          kind: "unresolved",
          display_title: "Journal of Examples",
          raw_title: "Journal of Examples",
          raw_authors: "Doe J.",
          raw_year: 2019,
          raw_reference: "Doe J. Journal of Examples 42, 2019.",
        },
      ],
      // In-library citers of LIB.
      ["ref-1", "lib-1", { kind: "stub", sources: ["s2"] }],
      ["running-1", "lib-1", { kind: "library", sources: ["s2"] }],
    ],
  });
});

describe("PaperPage — essentials header (A2)", () => {
  it("shows the type eyebrow, the title, three authors then +N, and year · venue below them", async () => {
    renderAt("/papers/lib-1");
    const title = await screen.findByRole("heading", { level: 1, name: "Attention Is All You Need" });
    expect(title).toBeInTheDocument();
    expect(screen.getByText("Method")).toBeInTheDocument();
    const authors = screen.getByTestId("paper-authors");
    expect(authors).toHaveTextContent("Ashish Vaswani, Noam Shazeer, Niki Parmar +2");
    expect(authors).not.toHaveTextContent("Llion Jones");
    // year · venue sit on their own line below the authors
    const yearVenue = screen.getByTestId("paper-year-venue");
    expect(yearVenue).toHaveTextContent("2017 · NeurIPS");
    expect(authors.compareDocumentPosition(yearVenue) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // No on-screen previous / next control (design decision of 2026-12-07).
    expect(screen.queryByText(/Previous/)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Show all 5 authors" }));
    expect(authors).toHaveTextContent("Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones");
    await userEvent.click(screen.getByRole("button", { name: "Show fewer authors" }));
    expect(authors).not.toHaveTextContent("Llion Jones");
  });

  it("shows the TL;DR and the labels line with + Add", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(screen.getByTestId("summary-tldr")).toHaveTextContent(
      "TL;DR: The Transformer replaces recurrence with self-attention.",
    );
    expect(rowButton("Summary")).toHaveAccessibleDescription("Self-attention only. · 1 field · 1 contribution");
    expect(within(screen.getByTestId("paper-labels")).getByText("None yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add label" })).toBeInTheDocument();
  });

  it("links Read to the reader when a PDF is stored, and disables it with the reason otherwise", async () => {
    const { view } = renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(screen.getByRole("link", { name: /Read/ })).toHaveAttribute("href", "/papers/lib-1/read");
    view.unmount();

    renderAt("/papers/running-1");
    await screen.findByRole("heading", { level: 1, name: /Benchmarking/ });
    const read = screen.getByRole("button", { name: "Read" });
    expect(read).toBeDisabled();
    expect(read).toHaveAccessibleDescription(/Looking for a PDF/);
  });

  it("Note unfolds the Notes row and opens the editor", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(row("notes")).toHaveAttribute("data-state", "closed");
    await userEvent.click(screen.getByRole("button", { name: "Note" }));
    expect(row("notes")).toHaveAttribute("data-state", "open");
    const editor = await screen.findByRole("textbox", { name: "Note (Markdown)" });
    await waitFor(() => expect(editor).toHaveFocus());
  });

  it("More: reprocess all or one step, copy the citation key, external pages", async () => {
    mockApi.POST.mockResolvedValue(ok(LIB));
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    // user-event installs a clipboard stub on navigator.
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "More actions" }));
    const menu = await screen.findByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: /doi:10.48550\/arxiv.1706.03762/ })).toHaveAttribute(
      "href",
      "https://doi.org/10.48550/arxiv.1706.03762",
    );
    expect(within(menu).getByRole("menuitem", { name: /Semantic Scholar/ })).toHaveAttribute(
      "href",
      "https://www.semanticscholar.org/paper/abc123s2",
    );
    await user.click(within(menu).getByRole("menuitem", { name: /Reprocess all steps/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "lib-1" } },
        body: { steps: null },
      }),
    );

    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: /Copy citation key/ }));
    expect(await navigator.clipboard.readText()).toBe("vaswani2017attention");
    expect(await screen.findByText("Copied vaswani2017attention")).toBeInTheDocument();
  });

  it("shows no status line when the paper is ready and nothing runs", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(screen.queryByTestId("paper-status-line")).not.toBeInTheDocument();
  });

  it("shows one status line while a step runs", async () => {
    renderAt("/papers/running-1");
    await screen.findByRole("heading", { level: 1, name: /Benchmarking/ });
    const line = screen.getByTestId("paper-status-line");
    expect(line).toHaveTextContent("Searching for a PDF");
    expect(line).toHaveTextContent("step 2 of 5");
    expect(within(line).getByRole("link", { name: /Activity/ })).toHaveAttribute("href", "/queue");
  });

  it('offers "Run next" for a queued item — the same PATCH as the queue page', async () => {
    const itemView: components["schemas"]["QueueItemView"] = {
      id: "item-9",
      paper: makeListItem({ id: "queued-1", title: "A Queued Paper", in_library: true }),
      kind: "process",
      state: "queued",
      priority: 40,
      current_step: null,
      attempts: 0,
      last_error: null,
      position: 3,
      enqueued_by: null,
      enqueued_at: "2026-11-25T17:45:00Z",
      started_at: null,
      finished_at: null,
    };
    installFakeBackend({
      papers: [QUEUED],
      notes: {},
      queueOverview: { ...EMPTY_QUEUE_OVERVIEW, next_items: [itemView, { ...itemView, id: "item-10", priority: 30 }] },
    });
    mockApi.PATCH.mockResolvedValue(ok(itemView));
    renderAt("/papers/queued-1");
    await screen.findByRole("heading", { level: 1, name: /A Queued Paper/ });
    const line = screen.getByTestId("paper-status-line");
    expect(line).toHaveTextContent("Queued");
    expect(line).toHaveTextContent("position 3");
    await userEvent.click(within(line).getByRole("button", { name: "Run next" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        // same rule as the queue page: max(100, visible priorities 40/30) + 1
        body: { priority: 101 },
      }),
    );
  });

  it("shows a failed item's error with Retry", async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-7" }));
    renderAt("/papers/failed-1");
    await screen.findByRole("heading", { level: 1, name: /A Failing Paper/ });
    const line = screen.getByTestId("paper-status-line");
    expect(line).toHaveAttribute("data-tone", "failed");
    expect(line).toHaveTextContent("GROBID timed out");
    await userEvent.click(within(line).getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-7" } },
        body: {},
      }),
    );
  });
});

describe("PaperPage — disclosure stack (A3)", () => {
  it("groups the rows under Reading, Yours and Record, with previews from the detail", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    for (const group of ["Reading", "Yours", "Record"]) {
      expect(screen.getByRole("heading", { level: 2, name: group })).toBeInTheDocument();
    }
    for (const title of ["Summary", "Abstract", "References", "Cited by", "Notes", "Annotations", "Links & files", "Details", "Analysis", "Processing"]) {
      expect(rowButton(title)).toHaveAttribute("aria-expanded", "false");
    }
    expect(rowButton("References")).toHaveAccessibleDescription("1 in library · 1 reference · 1 unresolved · 3");
    expect(rowButton("Cited by")).toHaveAccessibleDescription("Papers in this library that cite it · 2");
    expect(rowButton("Notes")).toHaveAccessibleDescription("Add a private note in Markdown");
    expect(rowButton("Processing")).toHaveAccessibleDescription("Ready · nothing queued");
  });

  it("loads the reference lists only when their row opens", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(citationCalls()).toEqual([]);
    await userEvent.click(rowButton("References"));
    await waitFor(() => expect(citationCalls()).toEqual(["out"]));
    await userEvent.click(rowButton("Cited by"));
    await waitFor(() => expect(citationCalls()).toEqual(["out", "in"]));
    const citedBy = row("cited-by");
    expect(await within(citedBy).findByRole("link", { name: /Benchmarking Graph Neural Networks/ })).toHaveAttribute(
      "href",
      "/papers/running-1",
    );
  });

  it("lists references: the in-library mark, references, and unresolved as written", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    await userEvent.click(rowButton("References"));
    const references = row("references");
    const inLibraryRow = await within(references).findByRole("link", { name: /Deep Residual Learning/ });
    expect(inLibraryRow).toHaveAttribute("href", "/papers/libref-1");
    expect(within(references).getByText("In library")).toBeInTheDocument();
    expect(within(references).getByRole("link", { name: /Relational Graph Networks/ })).toHaveAttribute(
      "href",
      "/papers/ref-1",
    );
    expect(within(references).getByText("Reference")).toBeInTheDocument();
    // The unresolved edge reads as written, with its tag and a Scholar search.
    const unresolvedTitle = within(references).getByText("Journal of Examples");
    expect(unresolvedTitle.className).toContain("italic");
    expect(within(references).getByText("unresolved")).toHaveAttribute("title", expect.stringMatching(/Semantic Scholar or Crossref/));
    expect(within(references).getByRole("link", { name: "Search Scholar" })).toHaveAttribute(
      "href",
      "https://scholar.google.com/scholar?q=Journal%20of%20Examples",
    );
    expect(within(references).queryByText("Unresolved reference")).not.toBeInTheDocument();
    await userEvent.click(within(references).getByRole("button", { name: "Show raw" }));
    expect(await screen.findByTestId("raw-reference")).toHaveTextContent("Doe J. Journal of Examples 42, 2019.");
    expect(within(references).getByRole("link", { name: /Search papers citing this/ })).toHaveAttribute(
      "href",
      "/search?cites=lib-1",
    );
  });

  it("filters references by citation type and Unresolved", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    await userEvent.click(rowButton("References"));
    const references = row("references");
    await within(references).findByRole("link", { name: /Deep Residual Learning/ });
    const segments = within(references).getByRole("radiogroup", { name: "Citation type" });
    expect(within(segments).getAllByRole("radio").map((radio) => radio.textContent)).toEqual([
      "All 3",
      "Background 2",
      "Unresolved 1",
    ]);
    await userEvent.click(within(segments).getByRole("radio", { name: /Unresolved/ }));
    expect(within(references).queryByRole("link", { name: /Deep Residual Learning/ })).not.toBeInTheDocument();
    expect(within(references).getByText("Journal of Examples")).toBeInTheDocument();
  });

  it("remembers the open rows per paper", async () => {
    const first = renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    await userEvent.click(rowButton("Details"));
    expect(row("details")).toHaveAttribute("data-state", "open");
    first.view.unmount();

    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(row("details")).toHaveAttribute("data-state", "open");
    expect(row("summary")).toHaveAttribute("data-state", "closed");
  });

  it("Details: citation key, identifiers and the per-field sources", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    await userEvent.click(rowButton("Details"));
    const details = screen.getByTestId("details-panel");
    expect(within(details).getByText("vaswani2017attention")).toBeInTheDocument();
    expect(within(details).getByRole("link", { name: /arXiv:1706.03762/ })).toHaveAttribute(
      "href",
      "https://arxiv.org/abs/1706.03762",
    );
    const sources = within(details).getAllByTitle(/^Source: /).map((hint) => hint.getAttribute("title"));
    expect(sources).toContain("Source: Crossref"); // venue
    expect(sources).toContain("Source: arXiv"); // year
    expect(within(details).getByText(/Title: Semantic Scholar/)).toBeInTheDocument();
    expect(within(details).getByText("In your library (added by hand)")).toBeInTheDocument();
  });

  it("Links & files: the landing page externally, the stored PDF from the files route", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    await userEvent.click(rowButton("Links & files"));
    const links = row("links");
    const landing = within(links).getByRole("link", { name: /Landing page/ });
    expect(landing).toHaveAttribute("href", "https://arxiv.org/abs/2401.00001");
    expect(landing).toHaveAttribute("target", "_blank");
    const pdf = within(links).getByRole("link", { name: /Publisher PDF/ });
    expect(pdf).toHaveAttribute("href", `/api/v1/files/${LIB.artifacts?.[1]?.id}`);
    expect(pdf).toHaveAttribute("download");
    expect(within(links).getByRole("button", { name: "Upload PDF" })).toBeInTheDocument();
  });

  it("Abstract: the full text when opened", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    await userEvent.click(rowButton("Abstract"));
    expect(within(screen.getByTestId("abstract-panel")).getByText("An abstract.")).toBeInTheDocument();
  });

  it("Processing: the running item with its step, priority and attempts", async () => {
    renderAt("/papers/running-1");
    await screen.findByRole("heading", { level: 1, name: /Benchmarking/ });
    expect(rowButton("Processing")).toHaveAccessibleDescription("Searching for a PDF");
    await userEvent.click(rowButton("Processing"));
    const panel = within(row("processing"));
    expect(panel.getByText("Running")).toBeInTheDocument();
    expect(panel.getByText("pdf_search")).toBeInTheDocument();
    expect(panel.getByText("Priority")).toBeInTheDocument();
    expect(panel.getByText("40")).toBeInTheDocument();
    expect(panel.getByText("Attempts")).toBeInTheDocument();
    expect(panel.queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
  });
});

describe("PaperPage — J / K through the list it was opened from", () => {
  it("J opens the next paper of the recorded list, K the previous one", async () => {
    rememberPaperList({ ids: ["libref-1", "lib-1", "stub-1"], label: "All papers", href: "/library" });
    const { router } = renderAt("/papers/lib-1");
    await screen.findByRole("heading", { level: 1, name: "Attention Is All You Need" });
    expect(within(screen.getByRole("main")).getByRole("link", { name: "All papers" })).toHaveAttribute("href", "/library");

    fireEvent.keyDown(document.body, { key: "j" });
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/stub-1"));
    await screen.findByRole("heading", { level: 1, name: /Graph Representation Learning/ });
    fireEvent.keyDown(document.body, { key: "k" });
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/lib-1"));
  });

  it("does nothing without a recorded list, while typing, or at the end of the list", async () => {
    const { router } = renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(within(screen.getByRole("main")).getByRole("link", { name: "Library" })).toHaveAttribute("href", "/library");
    fireEvent.keyDown(document.body, { key: "j" });
    expect(router.state.location.pathname).toBe("/papers/lib-1");

    window.sessionStorage.setItem(PAPER_LIST_STORAGE_KEY, JSON.stringify({ ids: ["libref-1", "lib-1"], label: "All papers", href: "/library" }));
    fireEvent.keyDown(document.body, { key: "j" });
    expect(router.state.location.pathname).toBe("/papers/lib-1");
    const input = document.createElement("input");
    document.body.appendChild(input);
    fireEvent.keyDown(input, { key: "k" });
    expect(router.state.location.pathname).toBe("/papers/lib-1");
    input.remove();
  });

  it("puts the back link in the top bar of the narrow window, next to the sidebar button", async () => {
    const width = stubWindowWidth(760);
    try {
      rememberPaperList({ ids: ["lib-1"], label: "All papers", href: "/library" });
      renderAt("/papers/lib-1");
      await screen.findByRole("heading", { level: 1, name: "Attention Is All You Need" });
      const back = screen.getByRole("link", { name: "All papers" });
      expect(back).toHaveAttribute("href", "/library");
      expect(screen.getByRole("main")).not.toContainElement(back);
      expect(screen.getByRole("button", { name: "Open sidebar" }).parentElement).toContainElement(back);
    } finally {
      width.restore();
    }
  });
});

describe("PaperPage — loading and errors", () => {
  it("shows the header and stack skeletons while the paper loads", async () => {
    mockApi.GET.mockImplementation(() => new Promise(() => {}));
    renderAt("/papers/lib-1");
    expect(await screen.findByRole("status", { name: "Loading paper" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Loading sections" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Paper" })).toBeInTheDocument();
  });

  it("shows the deleted state when the paper is gone (the detail answers 404)", async () => {
    renderAt("/papers/does-not-exist");
    expect(await screen.findByTestId("paper-deleted")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "This paper was deleted" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the library" })).toHaveAttribute("href", "/library");
  });
});
