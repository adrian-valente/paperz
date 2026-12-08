/**
 * Adversarial review test (T43): navigating between two papers' readers keeps the same route
 * component mounted (only the `$paperId` param changes), so `PdfViewer` receives a new `file`
 * without remounting. The deep link of the NEW paper (`?page=N`) must still be applied and the
 * passage flash must still work — the viewer's one-shot flags (`deepLinkAppliedRef`,
 * `flashConsumed`) must reset when the document changes.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor } from "@testing-library/react";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import { pdfjsFake } from "@/components/reader/pdfjs-fake";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import { computePageLayout } from "@/components/reader/zoom";
import { readerGeometry } from "@/components/reader/reader-geometry";
import { GAP_BASE } from "@/components/reader/PdfViewer";
import { installDomStubs, installFakeBackend, makeDetail, TEST_USER } from "@/components/papers/test-mocks";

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

const PAPER_A = makeDetail({ id: "paper-a", title: "Paper A", status: "ready", pdf_status: "found" });
const PAPER_B = makeDetail({ id: "paper-b", title: "Paper B", status: "ready", pdf_status: "found" });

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
  installFakeBackend({ papers: [PAPER_A, PAPER_B] });
});

function expectedLayout() {
  const sizes = Array.from({ length: pdfjsFake.numPages }, () => ({ width: 612, height: 792 }));
  const scale = readerGeometry(pdfjsFake.containerWidth, sizes).fit;
  return computePageLayout(sizes, scale, GAP_BASE * scale);
}

describe("reader→reader navigation (same route, new $paperId)", () => {
  it("applies the new paper's ?page=N deep link without remounting the viewer", { timeout: 20000 }, async () => {
    const router = renderAt("/papers/paper-a/read");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 8000 });
    const scroll = screen.getByTestId("reader-scroll");
    await waitFor(() => expect(scroll.scrollTop).toBe(0));

    // same-route navigation: only the param (and the search) change — the viewer is not remounted
    await act(async () => {
      await router.navigate({
        to: "/papers/$paperId/read",
        params: { paperId: "paper-b" },
        search: { page: 3 },
      });
    });
    // the viewer now loads paper B's PDF
    const artifactB = PAPER_B.artifacts?.find((a) => a.kind === "pdf");
    await waitFor(
      () =>
        expect(document.querySelector(".react-pdf__Document")).toHaveAttribute(
          "data-file",
          `/api/v1/files/${artifactB?.id}`,
        ),
      { timeout: 8000 },
    );
    // the deep link ?page=3 of the NEW paper must scroll there
    await waitFor(() => expect(scroll.scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5), {
      timeout: 5000,
    });
  });
});
