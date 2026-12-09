/**
 * Reader page tests (`/papers/$paperId/read`): the stored PDF is picked from the
 * paper's artifacts and opened at `/api/v1/files/{artifact_id}` in the lazily loaded viewer
 * (pdf.js faked); the deep link `?page=N` scrolls there (an out-of-range page clamps to the last
 * one) and the URL is synced with the current page as the user scrolls (replace, debounced,
 * keeping `q`, without the deep link scrolling back); a paper without a stored PDF shows why
 * (`needs_pdf` → Needs-PDF page + paper page links; otherwise "No PDF stored") and a missing paper
 * shows the 404 state. The API client and auth are mocked like the paper page tests.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import { pdfjsFake } from "@/components/reader/pdfjs-fake";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import { computePageLayout } from "@/components/reader/zoom";
import { readerGeometry } from "@/components/reader/reader-geometry";
import { GAP_BASE } from "@/components/reader/PdfViewer";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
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

vi.mock("@/lib/pdfjs", async () => await import("@/components/reader/pdfjs-fake"));

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const SEED = makeDetail({ id: "seed-1", title: "Attention Is All You Need", status: "ready", pdf_status: "found" });
const NEEDS_PDF = makeDetail({
  id: "needs-1",
  title: "A paper without a PDF",
  status: "needs_pdf",
  pdf_status: "not_found",
  artifacts: [],
});
const READY_NO_PDF = makeDetail({
  id: "ready-1",
  title: "Ready but no PDF",
  status: "ready",
  pdf_status: "unknown",
  artifacts: [],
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
  installReaderDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  pdfjsFake.reset();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [SEED, NEEDS_PDF, READY_NO_PDF] });
});

/** The expected page layout of the fake 3-page document at the stubbed container width. */
function expectedLayout() {
  const sizes = Array.from({ length: pdfjsFake.numPages }, () => ({ width: 612, height: 792 }));
  const scale = readerGeometry(pdfjsFake.containerWidth, sizes).fit;
  return computePageLayout(sizes, scale, GAP_BASE * scale);
}

describe("ReaderPage", () => {
  it("opens the stored PDF of the paper in the viewer", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read");
    expect(await screen.findByRole("heading", { name: "Reader" })).toBeInTheDocument();
    expect(await screen.findByText("Attention Is All You Need", undefined, { timeout: 5000 })).toBeInTheDocument();
    const viewer = await screen.findByTestId("pdf-viewer", undefined, { timeout: 5000 });
    await waitFor(() => expect(viewer).toHaveAttribute("data-page-count", "3"), { timeout: 5000 });
    // the file URL is the stored pdf artifact's files route
    const pdfArtifact = SEED.artifacts?.find((a) => a.kind === "pdf");
    expect(document.querySelector(".react-pdf__Document")).toHaveAttribute(
      "data-file",
      `/api/v1/files/${pdfArtifact?.id}`,
    );
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    expect(await screen.findByText("Text of page 1.", undefined, { timeout: 5000 })).toBeInTheDocument();
  });

  it("scrolls to ?page=N once the page sizes are known", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read?page=3");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    await waitFor(() =>
      expect(screen.getByTestId("reader-scroll").scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5),
    );
  });

  it("keeps the URL in sync with the current page while scrolling (replace)", { timeout: 20000 }, async () => {
    const router = renderAt("/papers/seed-1/read");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    const el = screen.getByTestId("reader-scroll");
    el.scrollTop = expectedLayout().entries.at(1)!.top + 10;
    fireEvent.scroll(el);
    await waitFor(
      () => expect(router.state.location.search.page).toBe(2),
      { timeout: 8000 },
    );
    expect(router.state.location.pathname).toBe("/papers/seed-1/read");
  });

  it("shows why a needs_pdf paper has nothing to read, with links", async () => {
    renderAt("/papers/needs-1/read");
    expect(await screen.findByText("This paper needs a PDF")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Needs-PDF page/ })).toHaveAttribute("href", "/needs-pdf");
    expect(screen.getByRole("link", { name: /Back to the paper page/ })).toHaveAttribute(
      "href",
      "/papers/needs-1",
    );
    expect(screen.queryByTestId("pdf-viewer")).not.toBeInTheDocument();
  });

  it("shows 'no PDF stored' for a ready paper without a PDF, with a link back", async () => {
    renderAt("/papers/ready-1/read");
    expect(await screen.findByText("No PDF stored")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Back to the paper page/ })).toHaveAttribute(
      "href",
      "/papers/ready-1",
    );
  });

  it("shows the 404 state for an unknown paper", async () => {
    renderAt("/papers/nope-1/read");
    expect(await screen.findByText("Paper not found")).toBeInTheDocument();
  });
});

describe("ReaderPage deep links and URL sync", () => {
  it("syncs the scrolled page into the URL and preserves q", { timeout: 20000 }, async () => {
    const router = renderAt("/papers/seed-1/read?page=2&q=Text%20of%20page%202.");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 8000 });
    // the deep link scrolled to page 2
    await waitFor(
      () => expect(screen.getByTestId("reader-scroll").scrollTop).toBeCloseTo(expectedLayout().entries.at(1)!.top, 5),
      { timeout: 8000 },
    );
    // scroll to page 3: the URL must follow, keeping q
    const el = screen.getByTestId("reader-scroll");
    el.scrollTop = expectedLayout().entries.at(2)!.top + 10;
    fireEvent.scroll(el);
    await waitFor(() => expect(router.state.location.search.page).toBe(3), { timeout: 8000 });
    expect(router.state.location.search.q).toBe("Text of page 2.");
    // the deep link must not re-scroll after the sync (no loop): still on page 3's offset
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(el.scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top + 10, 5);
  });

  it("clamps an out-of-range ?page= to the last page instead of breaking", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read?page=999");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 8000 });
    await waitFor(
      () => expect(screen.getByTestId("reader-scroll").scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5),
      { timeout: 8000 },
    );
  });
});
