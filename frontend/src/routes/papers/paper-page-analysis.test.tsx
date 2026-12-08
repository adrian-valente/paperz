/**
 * Paper page sprint-2 integration tests (planning T23, against the T19 contract shapes), in the
 * sprint-5 disclosure stack: the Analysis row (type, override + "LLM suggests X", outputs and
 * their staleness), the type-directed Summary row (contributions first, fields in schema order,
 * "Not reported"), the Links & files row (artifacts grouped by kind), reprocess from More, and
 * the References row with citation-type chips, Change type and the context card. API mocked via
 * `@/lib/api` (the in-memory fake backend for GETs, `mockApi.PATCH/POST` for the writes).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  installFakeBackend,
  makeCitationEdge,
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
  status: "ready",
  pdf_status: "found",
  is_seed: true,
  analysis_status: "done",
  primary_type: { key: "method", name: "Method / tool / algorithm" },
  classification: {
    primary: { key: "review", name: "Review / survey" },
    secondary: [],
    confidence: 1.0,
    rationale: "Chosen by the user.",
    source: "human",
    stale: false,
    llm_suggestion: {
      primary: { key: "method", name: "Method / tool / algorithm" },
      secondary: [{ key: "observation", name: "Observation / new data" }],
    },
    model: "mistral/mistral-large-4",
    prompt_version: 1,
    updated_at: "2026-11-28T16:45:00Z",
  },
  summary: {
    type_key: "method",
    type_version: 1,
    fields: [
      {
        key: "problem",
        label: "Problem",
        description: "What problem the method solves.",
        type: "string",
        value: "Recurrence limits parallelization.",
      },
      { key: "key_idea", label: "Key idea", type: "string", value: "Self-attention only." },
      { key: "limitations", label: "Limitations", type: "string", value: null },
    ],
    tldr: "The Transformer replaces recurrence with self-attention.",
    contributions: ["Attention-only sequence model", "28.4 BLEU on WMT 2014 En-De"],
    model: "mistral/mistral-large-4",
    prompt_version: 1,
    version: 1,
    stale: false,
    created_at: "2026-11-28T16:45:00Z",
  },
  artifacts: [
    {
      id: "art-landing",
      kind: "landing_url",
      url: "https://arxiv.org/abs/1706.03762",
      source: "arxiv",
    },
    {
      id: "art-pdf",
      kind: "pdf",
      storage_key: "pdf/9f/86/d0/paper.pdf",
      sha256: "9f86d081",
      mime: "application/pdf",
      source: "unpaywall",
      label: "Publisher PDF",
    },
    {
      id: "art-ds",
      kind: "dataset",
      url: "https://doi.org/10.5281/zenodo.1234567",
      source: "llm_extracted",
      label: "WikiText-103 preprocessed (Zenodo)",
    },
    {
      id: "art-code",
      kind: "code",
      url: "https://github.com/example/attention",
      source: "regex_extracted",
      label: "Reference implementation",
    },
  ],
  artifacts_by_kind: {
    landing_url: [
      {
        id: "art-landing",
        kind: "landing_url",
        url: "https://arxiv.org/abs/1706.03762",
        source: "arxiv",
      },
    ],
    pdf: [
      {
        id: "art-pdf",
        kind: "pdf",
        storage_key: "pdf/9f/86/d0/paper.pdf",
        sha256: "9f86d081",
        mime: "application/pdf",
        source: "unpaywall",
        label: "Publisher PDF",
      },
    ],
    dataset: [
      {
        id: "art-ds",
        kind: "dataset",
        url: "https://doi.org/10.5281/zenodo.1234567",
        source: "llm_extracted",
        label: "WikiText-103 preprocessed (Zenodo)",
      },
    ],
    code: [
      {
        id: "art-code",
        kind: "code",
        url: "https://github.com/example/attention",
        source: "regex_extracted",
        label: "Reference implementation",
      },
    ],
  },
});

const REFERENCE = makeDetail({ id: "ref-1", title: "Deep Residual Learning" });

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
  window.localStorage.clear();
  resetDisclosureMemoryCache();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({
    papers: [SEED, REFERENCE],
    notes: {},
    citations: [
      [
        "seed-1",
        "ref-1",
        {
          kind: "library",
          raw_reference: null,
          sources: ["s2"],
          types: [
            { key: "uses_method", confidence: 1.0, rationale: "Adopts ResNet blocks.", source: "human" },
          ],
          human_override: true,
          llm_suggestion: [{ key: "builds_on", confidence: 0.7, source: "llm" }],
          context_details: [
            {
              sentence: "Following He et al. (2016), we use residual connections.",
              section_kind: "methods",
              page: 4,
            },
          ],
          contexts: ["Following He et al. (2016), we use residual connections."],
        },
      ],
    ],
  });
});

/** Opens a disclosure row by its title and returns the row element. */
async function openRow(title: string, id: string): Promise<HTMLElement> {
  await userEvent.click(screen.getByRole("button", { name: new RegExp(`^${title}`) }));
  const row = document.getElementById(`disclosure-${id}`);
  if (row === null) throw new Error(`no row ${id}`);
  return row;
}

describe("PaperPage — analysis, summary, artifacts and citations in the stack", () => {
  it("Analysis: the type with the override and the LLM suggestion, the outputs", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { level: 1, name: /Attention Is All You Need/ });
    // The eyebrow shows the effective type; the row previews it.
    expect(screen.getByRole("button", { name: /^Analysis/ })).toHaveAccessibleDescription(
      "Review · confidence 100% · set by you",
    );
    const analysis = await openRow("Analysis", "analysis");
    expect(within(analysis).getByTitle("Paper type: review")).toHaveTextContent("Review / survey");
    expect(within(analysis).getByTestId("llm-suggestion")).toHaveTextContent(
      "LLM suggests Method / tool / algorithm + Observation / new data",
    );
    expect(within(analysis).getByText("Chosen by the user.")).toBeInTheDocument();
  });

  it("sends the type override through PATCH /papers/{id}", async () => {
    mockApi.PATCH.mockResolvedValue(ok(SEED));
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { level: 1, name: /Attention Is All You Need/ });
    const analysis = await openRow("Analysis", "analysis");
    await userEvent.click(within(analysis).getByRole("combobox", { name: "Override paper type" }));
    await userEvent.click(await screen.findByRole("option", { name: "Method / tool / algorithm" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: "seed-1" } },
        body: { primary_type: "method" },
      }),
    );
  });

  it("Summary: contributions first, then the fields in schema order with Not reported", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { level: 1, name: /Attention Is All You Need/ });
    expect(screen.getByTestId("summary-tldr")).toHaveTextContent(
      "The Transformer replaces recurrence with self-attention.",
    );
    const summary = within(await openRow("Summary", "summary")).getByTestId("summary-panel");
    const contributions = within(summary).getByRole("region", { name: "Contributions" });
    expect(within(contributions).getAllByRole("listitem")).toHaveLength(2);
    const labels = within(summary)
      .getAllByText((_, el) => el?.tagName === "DT")
      .map((el) => el.textContent ?? "");
    expect(labels).toEqual(["Problem", "Key idea", "Limitations"]);
    expect(within(summary).getByText("Recurrence limits parallelization.")).toBeInTheDocument();
    expect(within(summary).getByText("Self-attention only.")).toBeInTheDocument();
    expect(within(summary).getByText("Not reported")).toBeInTheDocument();
    // Contributions come before the fields.
    const problem = within(summary).getByText("Problem");
    expect(contributions.compareDocumentPosition(problem) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("Links & files: the artifacts grouped by kind", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { level: 1, name: /Attention Is All You Need/ });
    const links = await openRow("Links & files", "links");
    for (const heading of ["PDF", "Landing page", "Datasets", "Code", "External pages"]) {
      expect(within(links).getByRole("heading", { name: heading })).toBeInTheDocument();
    }
    expect(within(links).getByRole("link", { name: /Publisher PDF/ })).toHaveAttribute("href", "/api/v1/files/art-pdf");
    expect(within(links).getByRole("link", { name: /WikiText-103 preprocessed \(Zenodo\)/ })).toHaveAttribute(
      "href",
      "https://doi.org/10.5281/zenodo.1234567",
    );
  });

  it("reprocesses one step from More and posts to the reprocess endpoint", async () => {
    mockApi.POST.mockResolvedValue(ok(SEED));
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { level: 1, name: /Attention Is All You Need/ });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Reprocess one step" }));
    // Radix submenu items select on click; user-event's pointer sequence does not reach them in jsdom.
    fireEvent.click(await screen.findByRole("menuitem", { name: "Analyze (LLM)" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "seed-1" } },
        body: { steps: ["analyze"] },
      }),
    );
  });

  it("References: the type chip, the context card with Read at p. N, and Change type", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { level: 1, name: /Attention Is All You Need/ });
    const references = await openRow("References", "references");
    await within(references).findByRole("link", { name: /Deep Residual Learning/ });
    expect(within(references).getByTitle(/Uses method/)).toHaveAttribute("data-citation-type", "uses_method");

    // The quote mark opens the context card (portaled to document.body).
    await userEvent.click(within(references).getByRole("button", { name: "1 citation context" }));
    const card = await screen.findByTestId("citation-context-card");
    expect(within(card).getByText("Following He et al. (2016), we use residual connections.")).toBeInTheDocument();
    expect(within(card).getByText("Cited in Methods")).toBeInTheDocument();
    // The reader of the citing paper, at the page, with the sentence to flash.
    expect(within(card).getByRole("link", { name: /Read at p. 4/ })).toHaveAttribute(
      "href",
      expect.stringMatching(/^\/papers\/seed-1\/read\?page=4&q=Following/),
    );
    expect(within(card).getByText("LLM suggests")).toBeInTheDocument();
    expect(within(card).getByText("by you")).toBeInTheDocument();

    // Change type saves the human override through PATCH /citations/{id}.
    mockApi.PATCH.mockResolvedValue(
      ok(
        makeCitationEdge(makeListItem({ id: "seed-1" }), {
          id: "citation-0",
          types: [{ key: "builds_on", confidence: 1, source: "human" }],
        }),
      ),
    );
    await userEvent.click(within(card).getByRole("button", { name: "Change type" }));
    await userEvent.click(await screen.findByLabelText(/Builds on/i));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/citations/{citation_id}", {
        params: { path: { citation_id: "citation-0" } },
        body: { types: ["builds_on", "uses_method"] },
      }),
    );
  });
});
