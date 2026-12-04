/**
 * Citation-type chips, override popover and context hover card tests (design §4.3, §6.5(d),
 * §11; planning T23): chips are colored per type key via the shared palette; the popover
 * offers the default citation types plus keys on the edge and saves through
 * `PATCH /citations/{id}`; while a human override is in effect the LLM answer shows as
 * "LLM suggests …"; the in-text contexts (`context_details`, with section kind and page)
 * open in a hover card.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { citationTypeColor, DEFAULT_CITATION_TYPES } from "@/components/papers/citation-type-colors";
import { citationTypeOptions, sectionKindLabel } from "@/components/papers/citation-type-meta";
import {
  CitationContexts,
  CitationTypeChips,
  CitationTypeOverridePopover,
} from "@/components/papers/citation-types";
import { installDomStubs, mockApi, ok, makeCitationEdge, makeListItem } from "@/components/papers/test-mocks";
import type { CitationEdge } from "@/components/papers/use-papers";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
});

function renderWithClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

/** Renders inside a minimal router, for components that use `Link` (the reader page links). */
function renderWithRouter(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute({
    component: () => <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  return render(<RouterProvider router={router} />);
}

const EDGE: CitationEdge = makeCitationEdge(makeListItem({ id: "citing-1" }), {
  id: "citation-1",
  kind: "library",
  cited: makeListItem({ id: "cited-1", title: "Deep Residual Learning" }),
  raw_reference: null,
  context_details: [
    {
      sentence: "Following He et al. (2016), we use residual connections.",
      section_kind: "methods",
      page: 4,
    },
    {
      sentence: "Our best models use the same residual setup as ResNet.",
      section_kind: "results",
      page: 8,
    },
  ],
  contexts: [
    "Following He et al. (2016), we use residual connections.",
    "Our best models use the same residual setup as ResNet.",
  ],
  types: [
    {
      key: "uses_method",
      confidence: 1.0,
      rationale: "Set by a human.",
      source: "human",
    },
  ],
  human_override: true,
  llm_suggestion: [
    { key: "builds_on", confidence: 0.7, rationale: "Extends ResNet.", source: "llm" },
  ],
});

describe("citationTypeOptions / sectionKindLabel", () => {
  it("offers the defaults plus the edge's keys", () => {
    const options = citationTypeOptions(EDGE);
    for (const key of DEFAULT_CITATION_TYPES) expect(options).toContain(key);
    expect(options).toContain("uses_method");
    expect(options).toContain("builds_on");
  });

  it("labels section kinds", () => {
    expect(sectionKindLabel("methods")).toBe("Methods");
    expect(sectionKindLabel("data_availability")).toBe("Data availability");
    expect(sectionKindLabel(null)).toBe("unknown section");
    expect(sectionKindLabel("weird")).toBe("weird");
  });
});

describe("CitationTypeChips", () => {
  it("renders one chip per effective type, colored by the shared palette", () => {
    renderWithClient(<CitationTypeChips edge={EDGE} />);
    const chip = screen.getByTitle(/Uses method/);
    expect(chip).toHaveAttribute("data-citation-type", "uses_method");
    expect(chip.querySelector("span")?.style.backgroundColor).toBe("rgb(139, 92, 246)");
    expect(citationTypeColor("uses_method")).toBe("#8b5cf6");
  });

  it('shows the LLM suggestion as muted "LLM suggests" chips while overridden', () => {
    renderWithClient(<CitationTypeChips edge={EDGE} />);
    expect(screen.getByText("LLM suggests")).toBeInTheDocument();
    expect(screen.getByTitle(/Builds on/)).toHaveAttribute("data-citation-type", "builds_on");
  });

  it("renders nothing when the edge has no types and no suggestion", () => {
    const { container } = renderWithClient(
      <CitationTypeChips edge={makeCitationEdge(makeListItem(), { types: [], llm_suggestion: [] })} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe("CitationTypeOverridePopover", () => {
  it("saves the selected types through PATCH /citations/{id}", async () => {
    mockApi.PATCH.mockResolvedValue(ok(EDGE));
    renderWithClient(<CitationTypeOverridePopover edge={EDGE} />);
    await userEvent.click(screen.getByRole("button", { name: /Edit citation types/ }));

    // the defaults are all offered, pre-checked with the edge's current types
    for (const key of DEFAULT_CITATION_TYPES) {
      expect(await screen.findByLabelText(new RegExp(key.replace(/_/g, " "), "i"))).toBeInTheDocument();
    }
    const usesMethod = screen.getByLabelText(/Uses method/i);
    expect(usesMethod).toBeChecked();

    // toggle: drop uses_method, add supports
    await userEvent.click(usesMethod);
    await userEvent.click(screen.getByLabelText(/Supports/i));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/citations/{citation_id}", {
        params: { path: { citation_id: "citation-1" } },
        body: { types: ["supports"] },
      }),
    );
  });

  it("shows the LLM suggestion inside the popover while overridden", async () => {
    mockApi.PATCH.mockResolvedValue(ok(EDGE));
    renderWithClient(<CitationTypeOverridePopover edge={EDGE} />);
    await userEvent.click(screen.getByRole("button", { name: /Edit citation types/ }));
    expect(await screen.findByText(/LLM suggested: Builds on/)).toBeInTheDocument();
  });
});

describe("CitationContexts", () => {
  it("shows the context count and the sentences with section and page on hover", async () => {
    renderWithRouter(<CitationContexts edge={EDGE} />);
    const trigger = await screen.findByRole("button", { name: "2 citation contexts" });
    await userEvent.hover(trigger);
    expect(await screen.findByText("Following He et al. (2016), we use residual connections.")).toBeInTheDocument();
    expect(screen.getByText("Our best models use the same residual setup as ResNet.")).toBeInTheDocument();
    // T43: the page numbers link to the citing paper's reader at that page with the sentence.
    const pageLink = screen.getByRole("link", { name: "p. 4" });
    expect(pageLink).toHaveAttribute("href", expect.stringContaining("/papers/citing-1/read"));
    expect(pageLink).toHaveAttribute("href", expect.stringContaining("page=4"));
    expect(pageLink).toHaveAttribute("href", expect.stringContaining("q="));
    expect(screen.getByRole("link", { name: "p. 8" })).toBeInTheDocument();
  });

  it("falls back to the plain contexts when there are no details", async () => {
    const edge = makeCitationEdge(makeListItem(), {
      contexts: ["A plain context sentence."],
      context_details: [],
    });
    renderWithRouter(<CitationContexts edge={edge} />);
    await userEvent.hover(await screen.findByRole("button", { name: "1 citation context" }));
    expect(await screen.findByText("A plain context sentence.")).toBeInTheDocument();
  });

  it("renders nothing without contexts", () => {
    const { container } = renderWithRouter(
      <CitationContexts edge={makeCitationEdge(makeListItem(), { contexts: [], context_details: [] })} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
