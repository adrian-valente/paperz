/**
 * Tests for `useLibraryCounts` (sprint 5): it reads `GET /api/v1/papers/counts` under the
 * `["papers", "counts"]` key (so paper events refresh it), and `labelCount` defaults to 0.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { labelCount, useLibraryCounts, type LibraryCounts } from "@/lib/use-library-counts";
import { queryKeys } from "@/lib/query-keys";

const COUNTS: LibraryCounts = {
  all: 452,
  seeds: 41,
  explored: 411,
  needs_pdf: 37,
  labels: { "label-1": 6 },
};

const { getMock } = vi.hoisted(() => ({ getMock: vi.fn() }));

vi.mock("@/lib/api", () => ({ api: { GET: getMock } }));

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

describe("useLibraryCounts", () => {
  beforeEach(() => {
    getMock.mockReset();
    getMock.mockResolvedValue({ data: COUNTS, error: undefined, response: new Response() });
  });

  it("fetches the counts endpoint", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useLibraryCounts(), { wrapper: wrapper(client) });
    await waitFor(() => expect(result.current.data).toEqual(COUNTS));
    expect(getMock).toHaveBeenCalledWith("/api/v1/papers/counts");
  });

  it("lives under the papers prefix so paper events invalidate it", () => {
    expect(queryKeys.papers.counts().slice(0, 1)).toEqual([...queryKeys.papers.all]);
  });

  it("labelCount defaults to 0", () => {
    expect(labelCount(COUNTS, "label-1")).toBe(6);
    expect(labelCount(COUNTS, "missing")).toBe(0);
    expect(labelCount(undefined, "label-1")).toBe(0);
  });
});
