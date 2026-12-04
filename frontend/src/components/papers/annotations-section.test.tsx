/**
 * Tests for the paper page's annotations section (`components/papers/annotations-section.tsx`,
 * planning T47): "Annotations (N)" from `annotation_count`, the compact by-page list linking to
 * `/papers/$paperId/read?annotation=<id>`, and hidden when the paper has no PDF and no
 * annotations.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";

import type { components } from "@/api/schema";
import { PaperAnnotationsSection } from "@/components/papers/annotations-section";
import {
  ARTIFACT_CURRENT,
  ARTIFACT_OTHER,
  installAnnotationsApi,
  makeAnnotation,
} from "@/components/annotations/annotations-test-utils";
import { installDomStubs, makeDetail, makePdfArtifact } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

type PaperDetail = components["schemas"]["PaperDetail"];

const A_PAGE1 = makeAnnotation({ id: "ann-p1", page: 1, quote: "Highlight on page one." });
const A_PAGE3 = makeAnnotation({ id: "ann-p3", page: 3, quote: "Highlight on page three.", color: "pink" });
const A_OLD = makeAnnotation({
  id: "ann-old",
  artifact_id: ARTIFACT_OTHER,
  page: 7,
  quote: "On a replaced PDF.",
});

function paperWith(overrides: Partial<PaperDetail>): PaperDetail {
  // Spread after `makeDetail` (its `labels` override collides with the list row's chips, like in
  // the labels-section tests).
  return { ...makeDetail({ id: "paper-1", title: "A paper" }), ...overrides } as PaperDetail;
}

function renderSection(paper: PaperDetail) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute({
    component: () => (
      <QueryClientProvider client={queryClient}>
        <PaperAnnotationsSection paper={paper} />
      </QueryClientProvider>
    ),
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  render(<RouterProvider router={router} />);
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  installAnnotationsApi({ annotations: [A_PAGE3, A_PAGE1, A_OLD], currentArtifactId: ARTIFACT_CURRENT });
});

describe("PaperAnnotationsSection", () => {
  it("shows 'Annotations (N)' and the by-page list with reader deep links", async () => {
    const paper = paperWith({
      annotation_count: 3,
      reader: { artifact_id: ARTIFACT_CURRENT, mime: "application/pdf", page_count: 9 },
    });
    renderSection(paper);
    expect(await screen.findByText("Annotations (3)")).toBeInTheDocument();
    const p1 = await screen.findByTestId("paper-annotation-ann-p1");
    const link = p1.querySelector("a");
    expect(link).toHaveAttribute("href", "/papers/paper-1/read?annotation=ann-p1");
    expect(p1).toHaveTextContent("Highlight on page one.");
    expect(screen.getByTestId("paper-annotation-ann-p3").querySelector("a")).toHaveAttribute(
      "href",
      "/papers/paper-1/read?annotation=ann-p3",
    );
    // On a replaced PDF too.
    expect(screen.getByTestId("paper-annotation-ann-old").querySelector("a")).toHaveAttribute(
      "href",
      "/papers/paper-1/read?annotation=ann-old",
    );
    // Sorted by page.
    const items = screen.getAllByTestId(/^paper-annotation-/);
    expect(items.map((el) => el.getAttribute("data-testid"))).toEqual([
      "paper-annotation-ann-p1",
      "paper-annotation-ann-p3",
      "paper-annotation-ann-old",
    ]);
  });

  it("is hidden when the paper has no PDF and no annotations", () => {
    renderSection(paperWith({ annotation_count: 0, artifacts: [] }));
    expect(screen.queryByTestId("annotations-section")).not.toBeInTheDocument();
  });

  it("is shown when there are annotations even without a current PDF", async () => {
    const paper = paperWith({ annotation_count: 1, artifacts: [], reader: null });
    renderSection(paper);
    expect(await screen.findByText("Annotations (1)")).toBeInTheDocument();
    expect(await screen.findByTestId("paper-annotation-ann-old")).toBeInTheDocument();
  });

  it("is shown when the paper has a PDF but no annotations yet", async () => {
    installAnnotationsApi({ annotations: [], currentArtifactId: ARTIFACT_CURRENT });
    const paper = paperWith({
      annotation_count: 0,
      artifacts: [makePdfArtifact()],
    });
    renderSection(paper);
    expect(await screen.findByText("Annotations (0)")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/No annotations yet/)).toBeInTheDocument());
  });
});
