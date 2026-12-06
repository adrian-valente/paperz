/**
 * Paper page sprint-2 integration tests (planning T23, against the T19 contract shapes):
 * the type badge with override + "LLM suggests X", the analysis card, the type-directed
 * summary card, the grouped artifacts, the Reprocess menu, and the references list with
 * citation-type chips, the override popover and the context hover card. API mocked via
 * `@/lib/api` (the in-memory fake backend for GETs, `mockApi.PATCH/POST` for the writes).
 */
import { ANALYSIS_SUBSTEPS } from "@/components/papers/analysis";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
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
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({
    papers: [SEED, REFERENCE],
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

describe("PaperPage — sprint 2 sections", () => {
  it("shows the type badge with the override and the LLM suggestion", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    expect(screen.getByTitle("Paper type: review")).toHaveTextContent("Review / survey");
    expect(screen.getByTestId("llm-suggestion")).toHaveTextContent(
      "LLM suggests Method / tool / algorithm + Observation / new data",
    );
  });

  it("sends the type override through PATCH /papers/{id}", async () => {
    mockApi.PATCH.mockResolvedValue(ok(SEED));
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    await userEvent.click(screen.getByRole("combobox", { name: "Override paper type" }));
    await userEvent.click(await screen.findByRole("option", { name: "Method / tool / algorithm" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: "seed-1" } },
        body: { primary_type: "method" },
      }),
    );
  });

  it("renders the analysis card with its status", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    const analysis = screen.getByText("Analysis").closest('[data-slot="card"]') as HTMLElement;
    expect(within(analysis).getByText("Analysis done")).toBeInTheDocument();
    expect(within(analysis).getAllByRole("listitem")).toHaveLength(ANALYSIS_SUBSTEPS.length);
  });

  it("renders the type-directed summary: tldr, contributions, fields in order, Not reported", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    const summary = screen.getByText("Summary").closest('[data-slot="card"]') as HTMLElement;
    expect(within(summary).getByTestId("summary-tldr")).toHaveTextContent(
      "The Transformer replaces recurrence with self-attention.",
    );
    expect(within(summary).getAllByRole("listitem")).toHaveLength(2); // contributions
    const labels = within(summary)
      .getAllByText((_, el) => el?.tagName === "DT")
      .map((el) => el.textContent ?? "");
    expect(labels.map((l) => l.replace(/ — .*$/, ""))).toEqual(["Problem", "Key idea", "Limitations"]);
    expect(within(summary).getByText("Recurrence limits parallelization.")).toBeInTheDocument();
    expect(within(summary).getByText("Self-attention only.")).toBeInTheDocument();
    expect(within(summary).getByText("Not reported")).toBeInTheDocument();
  });

  it("renders the artifacts grouped by kind", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    const artifacts = screen.getByText("Artifacts").closest('[data-slot="card"]') as HTMLElement;
    for (const heading of ["PDF", "Landing page", "Datasets", "Code"]) {
      expect(within(artifacts).getByRole("heading", { name: heading })).toBeInTheDocument();
    }
    expect(within(artifacts).getByRole("link", { name: /Publisher PDF/ })).toHaveAttribute(
      "href",
      "/api/v1/files/art-pdf",
    );
    expect(
      within(artifacts).getByRole("link", { name: /WikiText-103 preprocessed \(Zenodo\)/ }),
    ).toHaveAttribute("href", "https://doi.org/10.5281/zenodo.1234567");
  });

  it("offers the Reprocess menu and posts to the reprocess endpoint", async () => {
    mockApi.POST.mockResolvedValue(ok(SEED));
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    await userEvent.click(screen.getByRole("button", { name: /Reprocess/ }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Analyze (LLM)" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "seed-1" } },
        body: { steps: ["analyze"] },
      }),
    );
  });

  it("shows citation-type chips, the override popover and the context hover card in the references", async () => {
    renderAt("/papers/seed-1");
    await screen.findByRole("heading", { name: /Attention Is All You Need/ });
    const references = (await screen.findByText("References")).closest('[data-slot="card"]') as HTMLElement;
    await waitFor(() =>
      expect(within(references).getByRole("link", { name: "Deep Residual Learning" })).toBeInTheDocument(),
    );
    // chips: effective human type + muted LLM suggestion
    expect(within(references).getByTitle(/Uses method/)).toHaveAttribute(
      "data-citation-type",
      "uses_method",
    );
    expect(within(references).getByText("LLM suggests")).toBeInTheDocument();
    // context hover card trigger (content is portaled to document.body)
    await userEvent.hover(within(references).getByRole("button", { name: "1 citation context" }));
    expect(
      await screen.findByText("Following He et al. (2016), we use residual connections."),
    ).toBeInTheDocument();
    expect(
      screen.getByText((_, el) => el?.tagName === "SPAN" && el.textContent === "Methods · p. 4"),
    ).toBeInTheDocument();
    // override popover saves through PATCH /citations/{id}
    mockApi.PATCH.mockResolvedValue(
      ok(
        makeCitationEdge(makeListItem({ id: "seed-1" }), {
          id: "citation-0",
          types: [{ key: "builds_on", confidence: 1, source: "human" }],
        }),
      ),
    );
    await userEvent.click(within(references).getByRole("button", { name: /Edit citation types/ }));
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
