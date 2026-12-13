/**
 * The reference page (`/papers/$paperId` of a paper that is not in the library): the strict,
 * quiet layout — the "Reference" eyebrow, the serif title, three authors + "+N", year · venue,
 * the action row (Add to library as the primary button, then the external links: DOI, arXiv,
 * Semantic Scholar, the open-access PDF URL when known), the abstract (serif, clamped with
 * "More"; muted "No abstract available"), and Cited by in your library (citation-type chips,
 * the context card with its reader link). Nothing else is rendered and no other endpoint is
 * requested. Plus the skeleton and the error states. API mocked via `@/lib/api`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { createAppRouter } from "@/router";
import {
  fail,
  installDomStubs,
  installFakeBackend,
  makeDetail,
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

const LONG_ABSTRACT =
  "We study residual learning frameworks to ease the training of networks that are substantially deeper than those used previously. " +
  "We explicitly reformulate the layers as learning residual functions with reference to the layer inputs, instead of learning unreferenced functions. " +
  "We provide comprehensive empirical evidence showing that these residual networks are easier to optimize, and can gain accuracy from considerably increased scale.";

const REFERENCE = makeDetail({
  id: "ref-1",
  title: "Deep Residual Learning for Image Recognition",
  authors: [
    { id: "a1", name: "Kaiming He" },
    { id: "a2", name: "Xiangyu Zhang" },
    { id: "a3", name: "Shaoqing Ren" },
    { id: "a4", name: "Jian Sun" },
    { id: "a5", name: "Ross Girshick" },
  ],
  year: 2015,
  venue: "CVPR",
  status: "unprocessed",
  pdf_status: "unknown",
  in_library: false,
  abstract: LONG_ABSTRACT,
  ids: { doi: "10.1109/ICCV.2015.123", arxiv_id: "1512.03385", s2_id: "s2-ref-1" },
  artifacts: [
    { id: "art-pdf", kind: "pdf", url: "https://open.example.org/resnet.pdf", source: "unpaywall", label: "Open PDF" },
  ],
  cited_by_count: 1,
  queue: null,
});

const NO_ABSTRACT_REFERENCE = makeDetail({
  id: "ref-2",
  title: "A Reference Without Abstract",
  authors: [{ id: "a9", name: "Jane Doe" }],
  year: 2020,
  venue: null,
  status: "unprocessed",
  pdf_status: "unknown",
  in_library: false,
  abstract: null,
  ids: {},
  cited_by_count: 0,
  queue: null,
});

/** A library paper citing the reference, with a typed citation and a context. */
const CITING = makeDetail({
  id: "lib-1",
  title: "Attention Is All You Need",
  status: "ready",
  pdf_status: "found",
  in_library: true,
  queue: null,
});

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router };
}

/** Every API path requested so far. */
function requestedPaths(): string[] {
  return mockApi.GET.mock.calls.map(([path]) => String(path));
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
    papers: [REFERENCE, NO_ABSTRACT_REFERENCE, CITING],
    notes: {},
    citations: [
      [
        "lib-1",
        "ref-1",
        {
          kind: "stub",
          sources: ["s2"],
          types: [{ key: "builds_on", confidence: 0.9, source: "llm", rationale: null }],
          contexts: ["ResNet made deeper networks trainable."],
          context_details: [{ sentence: "ResNet made deeper networks trainable.", section_kind: "methods", page: 3 }],
        },
      ],
    ],
  });
});

describe("Reference page — strict content", () => {
  it("shows the Reference eyebrow, the title, three authors +N, and year · venue on their own line", async () => {
    renderAt("/papers/ref-1");
    expect(await screen.findByRole("heading", { level: 1, name: "Deep Residual Learning for Image Recognition" })).toBeInTheDocument();
    expect(screen.getByText("Reference")).toBeInTheDocument();
    const authors = screen.getByTestId("paper-authors");
    expect(authors).toHaveTextContent("Kaiming He, Xiangyu Zhang, Shaoqing Ren +2");
    const yearVenue = screen.getByTestId("paper-year-venue");
    expect(yearVenue).toHaveTextContent("2015 · CVPR");
    expect(authors.compareDocumentPosition(yearVenue) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Show all 5 authors" }));
    expect(authors).toHaveTextContent("Ross Girshick");
  });

  it("has Add to library as the primary action, then the external links", async () => {
    renderAt("/papers/ref-1");
    const actions = await screen.findByTestId("reference-actions");
    const add = within(actions).getByRole("button", { name: "Add to library" });
    expect(add.className).toContain("bg-primary");
    // DOI, arXiv, Semantic Scholar, the open-access PDF URL.
    expect(within(actions).getByRole("link", { name: "DOI" })).toHaveAttribute("href", "https://doi.org/10.1109/ICCV.2015.123");
    expect(within(actions).getByRole("link", { name: "arXiv" })).toHaveAttribute("href", "https://arxiv.org/abs/1512.03385");
    expect(within(actions).getByRole("link", { name: "Semantic Scholar" })).toHaveAttribute(
      "href",
      "https://www.semanticscholar.org/paper/s2-ref-1",
    );
    expect(within(actions).getByRole("link", { name: "Open PDF" })).toHaveAttribute("href", "https://open.example.org/resnet.pdf");
  });

  it("shows the abstract in serif, clamped, with a More that unfolds it", async () => {
    renderAt("/papers/ref-1");
    const abstract = await screen.findByTestId("reference-abstract");
    expect(abstract.className).toContain("font-serif");
    expect(abstract.className).toContain("line-clamp-5");
    expect(abstract).toHaveTextContent(LONG_ABSTRACT);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    expect(abstract.className).not.toContain("line-clamp-5");
    await userEvent.click(screen.getByRole("button", { name: "Show less" }));
    expect(abstract.className).toContain("line-clamp-5");
  });

  it("says No abstract available, muted, when there is none", async () => {
    renderAt("/papers/ref-2");
    const abstract = await screen.findByTestId("reference-abstract");
    expect(abstract).toHaveTextContent("No abstract available");
    expect(abstract.className).toContain("text-ink-2");
    expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
  });

  it("lists Cited by in your library, with the citation-type chip and the context card's reader link", async () => {
    renderAt("/papers/ref-1");
    const section = await screen.findByRole("heading", { level: 2, name: "Cited by in your library" });
    const panel = section.parentElement!;
    const citing = await within(panel).findByRole("link", { name: /Attention Is All You Need/ });
    expect(citing).toHaveAttribute("href", "/papers/lib-1");
    // The citation-type chip (opens Change type).
    const chip = within(panel).getByRole("button", { name: /citation type: builds on/i });
    expect(chip).toBeInTheDocument();
    // The context card: the quoting sentence and its reader link.
    await userEvent.click(within(panel).getByRole("button", { name: /1 citation context/ }));
    expect(await screen.findByText("ResNet made deeper networks trainable.")).toBeInTheDocument();
    const readerLink = screen.getByRole("link", { name: /Read at p. 3/ });
    expect(readerLink).toHaveAttribute("href", expect.stringContaining("/papers/lib-1/read"));
  });

  it("renders nothing else and requests only the detail and citations?direction=in", async () => {
    renderAt("/papers/ref-1");
    await screen.findByRole("heading", { level: 2, name: "Cited by in your library" });
    // No TL;DR, summary, type, labels, notes, annotations, references row, analysis, processing, reader.
    expect(screen.queryByTestId("paper-stack")).not.toBeInTheDocument();
    expect(screen.queryByTestId("summary-tldr")).not.toBeInTheDocument();
    expect(screen.queryByTestId("paper-labels")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Read" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Note" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More actions" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Graph/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "References" })).not.toBeInTheDocument();
    await waitFor(() => expect(requestedPaths()).toContain("/api/v1/papers/{paper_id}/citations"));
    // (The sidebar's own `/papers/counts` is not the page's business.)
    const paperPaths = requestedPaths().filter(
      (path) => path.startsWith("/api/v1/papers/") && path !== "/api/v1/papers/counts",
    );
    expect(paperPaths).toEqual(["/api/v1/papers/{paper_id}", "/api/v1/papers/{paper_id}/citations"]);
    const citationsCall = mockApi.GET.mock.calls.find(([path]) => String(path).endsWith("/citations"));
    expect((citationsCall?.[1] as { params: { query: { direction: string } } }).params.query.direction).toBe("in");
  });
});

describe("Reference page — skeleton and errors", () => {
  it("shows the header skeleton while the paper loads", async () => {
    mockApi.GET.mockImplementation((path: string) => {
      if (String(path).endsWith("/papers/{paper_id}")) return new Promise(() => {});
      return Promise.resolve(ok({}));
    });
    renderAt("/papers/ref-1");
    expect(await screen.findByRole("status", { name: "Loading paper" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Paper" })).toBeInTheDocument();
  });

  it("shows the deleted state when the paper is gone (the detail answers 404)", async () => {
    renderAt("/papers/does-not-exist");
    expect(await screen.findByTestId("paper-deleted")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "This paper was deleted" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the library" })).toHaveAttribute("href", "/library");
  });

  it("shows the error state when the detail fails to load", async () => {
    mockApi.GET.mockImplementation((path: string) => {
      if (String(path).endsWith("/papers/{paper_id}")) return Promise.resolve(fail(500, "database unavailable"));
      return Promise.resolve(ok({}));
    });
    renderAt("/papers/ref-1");
    expect(await screen.findByRole("heading", { name: "Could not load the paper" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("database unavailable");
  });
});
