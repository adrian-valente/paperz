/**
 * Adversarial review test for T47 `useCreateAnnotation` — the optimistic-create vs
 * SSE-refetch race. The `annotation.changed` SSE event (emitted for the creator too) invalidates
 * `queryKeys.annotations.paper(paperId)` (`lib/events.ts`); if that refetch lands while the POST
 * is still in flight and the server row is already in the refetched data, `onSuccess` must not
 * append the server row a second time — otherwise the cache briefly holds the annotation twice
 * (duplicate sidebar rows, duplicate React keys in the overlay).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { queryKeys } from "@/lib/query-keys";
import {
  ARTIFACT_CURRENT,
  installAnnotationsApi,
  makeAnnotation,
  type AnnotationsApiStore,
} from "@/components/annotations/annotations-test-utils";
import {
  useCreateAnnotation,
  usePaperAnnotations,
  type PaperAnnotationsResponse,
} from "@/components/annotations/use-annotations";
import { fail, mockApi, ok, TEST_USER } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

const A1 = makeAnnotation({ id: "ann-1", page: 1, quote: "Existing highlight." });

const BODY = {
  artifact_id: ARTIFACT_CURRENT,
  page: 2,
  quote: "A fresh highlight.",
  rects: [{ x0: 0.1, y0: 0.5, x1: 0.7, y1: 0.52 }],
  color: "green" as const,
  note_md: null,
};

const KEY = queryKeys.annotations.paper("paper-1");

function cacheOf(queryClient: QueryClient): PaperAnnotationsResponse | undefined {
  return queryClient.getQueryData<PaperAnnotationsResponse>(KEY);
}

let store: AnnotationsApiStore;

beforeEach(() => {
  vi.clearAllMocks();
  store = installAnnotationsApi({ annotations: [A1] });
});

describe("T47 review: SSE refetch racing the optimistic create", () => {
  it("does not duplicate the annotation when the invalidation refetch lands before the POST resolves", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    // The reader is open: the annotations query is active, so an invalidation refetches it.
    // GET call 1 = initial load; call 2 = the SSE-race refetch (server row already persisted);
    // later calls hang so the post-success invalidation cannot mask the duplicate.
    let getCalls = 0;
    mockApi.GET.mockImplementation((path: string) => {
      if (path === "/api/v1/auth/me") {
        return Promise.resolve(ok(TEST_USER));
      }
      if (path === "/api/v1/papers/{paper_id}/annotations") {
        getCalls += 1;
        if (getCalls <= 2) return Promise.resolve(ok(store.response()));
        return new Promise(() => {});
      }
      return Promise.resolve(fail(404, `no fake for GET ${path}`));
    });
    // The POST hangs until we resolve it (the SSE event arrives first).
    let resolvePost: ((value: unknown) => void) | null = null;
    mockApi.POST.mockImplementation((path: string) => {
      if (path === "/api/v1/papers/{paper_id}/annotations") {
        return new Promise((resolve) => {
          resolvePost = resolve;
        });
      }
      return Promise.resolve(fail(404, `no fake for POST ${path}`));
    });

    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => ({ list: usePaperAnnotations("paper-1"), create: useCreateAnnotation("paper-1") }), {
      wrapper,
    });
    await waitFor(() => expect(result.current.list.data?.current?.map((a) => a.id)).toEqual(["ann-1"]));
    // Wait for the session (the optimistic row's author) to load.
    await waitFor(() => expect(queryClient.getQueryData(queryKeys.session())).toBeTruthy());

    // Start the create; the optimistic row lands in the cache.
    await act(async () => {
      void result.current.create.mutateAsync(BODY).catch(() => {});
    });
    expect(cacheOf(queryClient)?.current?.at(-1)?.id).toMatch(/^optimistic-/);

    // While the POST is in flight, the server persists the row and the `annotation.changed`
    // SSE event invalidates the query: the refetch returns data that ALREADY contains the new
    // annotation (and the optimistic row is gone).
    const created = makeAnnotation({ id: "ann-server", page: 2, quote: BODY.quote, color: "green" });
    store.rows.push(created);
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: KEY });
    });
    await waitFor(() => expect(cacheOf(queryClient)?.current?.map((a) => a.id)).toContain("ann-server"));
    expect(cacheOf(queryClient)?.current?.map((a) => a.id)).toEqual(["ann-1", "ann-server"]);

    // Now the POST resolves with the same server row.
    await act(async () => {
      resolvePost?.(ok(created));
    });
    await waitFor(() => expect(result.current.create.isSuccess).toBe(true));

    // The cache must hold the annotation exactly once — no duplicate from the race.
    const ids = cacheOf(queryClient)?.current?.map((a) => a.id) ?? [];
    expect(ids.filter((id) => id === "ann-server")).toHaveLength(1);
    expect(ids).toEqual(["ann-1", "ann-server"]);
  });
});
