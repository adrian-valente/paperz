/**
 * Adversarial review tests for the ReaderPage URL sync (T43): scrolling must sync `page` into the
 * URL (replace) while preserving `q` (and later `annotation`), and the deep link `?page=N&q=…`
 * must not fight the sync (no scroll loop). Full-router render with the fake backend, like
 * `reader-page.test.tsx`.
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
  installFakeBackend({ papers: [SEED] });
});

function expectedLayout() {
  const sizes = Array.from({ length: pdfjsFake.numPages }, () => ({ width: 612, height: 792 }));
  const scale = readerGeometry(pdfjsFake.containerWidth, sizes).fit;
  return computePageLayout(sizes, scale, GAP_BASE * scale);
}

describe("ReaderPage URL sync review", () => {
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
