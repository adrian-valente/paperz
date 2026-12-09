/**
 * Tests for the annotations data hooks (`use-annotations.ts`): the paper annotations query, the
 * `annotation.changed` SSE invalidation refetching it (what `lib/events.ts` does on the event),
 * and the create mutation's optimistic insert with rollback on error and its race with the SSE
 * refetch. The API client is mocked with the in-memory annotations backend.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { queryKeysForEvent } from "@/lib/events";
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

const A1 = makeAnnotation({ id: "ann-1", page: 1, quote: "First highlight." });
const A2 = makeAnnotation({ id: "ann-2", page: 3, quote: "Second highlight.", color: "blue" });

function makeWrapper(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

function annotationGetCalls(): number {
  return mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/papers/{paper_id}/annotations").length;
}

function cacheOf(queryClient: QueryClient): PaperAnnotationsResponse | undefined {
  return queryClient.getQueryData<PaperAnnotationsResponse>(queryKeys.annotations.paper("paper-1"));
}

let store: AnnotationsApiStore;

beforeEach(() => {
  vi.clearAllMocks();
  store = installAnnotationsApi({ annotations: [A1, A2] });
});

describe("usePaperAnnotations", () => {
  it("fetches the paper's annotations, grouped by PDF", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => usePaperAnnotations("paper-1"), {
      wrapper: makeWrapper(queryClient),
    });
    await waitFor(() => expect(result.current.data?.current?.map((a) => a.id)).toEqual(["ann-1", "ann-2"]));
    expect(result.current.data?.current_artifact_id).toBe(ARTIFACT_CURRENT);
    expect(result.current.data?.other_pdfs).toEqual([]);
  });

  it("is refetched when an `annotation.changed` event invalidates its key (SSE live updates)", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => usePaperAnnotations("paper-1"), {
      wrapper: makeWrapper(queryClient),
    });
    await waitFor(() => expect(result.current.data?.current).toHaveLength(2));
    const before = annotationGetCalls();
    // The other user's new annotation lands on the server, then the SSE event arrives.
    const ann9 = makeAnnotation({ id: "ann-9", quote: "From the other user." });
    store.rows.push(ann9);
    // What `useEvents` does for an `annotation.changed` event.
    act(() => {
      for (const key of queryKeysForEvent({
        type: "annotation.changed",
        paper_id: "paper-1",
        annotation_id: "ann-9",
        action: "created",
      })) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
    });
    // The invalidation refetches, and the new annotation shows up without a reload.
    await waitFor(() => expect(annotationGetCalls()).toBeGreaterThan(before));
    await waitFor(() =>
      expect(cacheOf(queryClient)?.current?.map((a) => a.id)).toContain("ann-9"),
    );
  });
});

describe("useCreateAnnotation", () => {
  const BODY = {
    artifact_id: ARTIFACT_CURRENT,
    page: 2,
    quote: "A fresh highlight.",
    rects: [{ x0: 0.1, y0: 0.5, x1: 0.7, y1: 0.52 }],
    color: "green" as const,
    note_md: null,
  };

  it("inserts the annotation optimistically and swaps in the server row on success", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData(queryKeys.annotations.paper("paper-1"), store.response());
    let resolvePost: ((value: unknown) => void) | null = null;
    mockApi.POST.mockImplementation((path: string) => {
      if (path === "/api/v1/papers/{paper_id}/annotations") {
        return new Promise((resolve) => {
          resolvePost = resolve;
        });
      }
      return Promise.resolve(fail(404, `no fake for POST ${path}`));
    });
    const { result } = renderHook(() => useCreateAnnotation("paper-1"), {
      wrapper: makeWrapper(queryClient),
    });
    // Wait for the session (the optimistic row's author) to load.
    await waitFor(() => expect(queryClient.getQueryData(queryKeys.session())).toBeTruthy());
    await act(async () => {
      void result.current.mutateAsync(BODY).catch(() => {});
    });
    // Optimistic row is in the cache while the POST is in flight.
    const optimistic = cacheOf(queryClient)?.current?.at(-1);
    expect(optimistic?.id).toMatch(/^optimistic-/);
    expect(optimistic?.quote).toBe(BODY.quote);
    expect(optimistic?.color).toBe("green");
    expect(optimistic?.author.name).toBe("Ada");
    // The request went out with the converted payload.
    expect(mockApi.POST).toHaveBeenCalledWith(
      "/api/v1/papers/{paper_id}/annotations",
      expect.objectContaining({ body: BODY, params: { path: { paper_id: "paper-1" } } }),
    );
    // Resolve with the server row: the optimistic one is replaced.
    const created = makeAnnotation({ id: "ann-server", page: 2, quote: BODY.quote, color: "green" });
    await act(async () => {
      store.rows.push(created); // the server persisted it
      resolvePost?.(ok(created));
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const ids = cacheOf(queryClient)?.current?.map((a) => a.id);
    expect(ids).toContain("ann-server");
    expect(ids).not.toContain(optimistic?.id);
  });

  it("rolls the optimistic insert back on error", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const original = store.response();
    queryClient.setQueryData(queryKeys.annotations.paper("paper-1"), original);
    mockApi.POST.mockResolvedValue(fail(500, "annotations are full"));
    const { result } = renderHook(() => useCreateAnnotation("paper-1"), {
      wrapper: makeWrapper(queryClient),
    });
    await act(async () => {
      await result.current.mutateAsync(BODY).catch(() => {});
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(cacheOf(queryClient)?.current?.map((a) => a.id)).toEqual(["ann-1", "ann-2"]);
  });

  /**
   * The `annotation.changed` SSE event (emitted for the creator too) invalidates the paper's
   * annotations key; if that refetch lands while the POST is still in flight and the server row
   * is already in the refetched data, `onSuccess` must not append the server row a second time —
   * otherwise the cache briefly holds the annotation twice (duplicate sidebar rows, duplicate
   * React keys in the overlay).
   */
  it("does not duplicate the annotation when an SSE invalidation refetch lands before the POST resolves", async () => {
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

    const { result } = renderHook(() => ({ list: usePaperAnnotations("paper-1"), create: useCreateAnnotation("paper-1") }), {
      wrapper: makeWrapper(queryClient),
    });
    await waitFor(() => expect(result.current.list.data?.current?.map((a) => a.id)).toEqual(["ann-1", "ann-2"]));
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
      await queryClient.invalidateQueries({ queryKey: queryKeys.annotations.paper("paper-1") });
    });
    await waitFor(() => expect(cacheOf(queryClient)?.current?.map((a) => a.id)).toContain("ann-server"));
    expect(cacheOf(queryClient)?.current?.map((a) => a.id)).toEqual(["ann-1", "ann-2", "ann-server"]);

    // Now the POST resolves with the same server row.
    await act(async () => {
      resolvePost?.(ok(created));
    });
    await waitFor(() => expect(result.current.create.isSuccess).toBe(true));

    // The cache must hold the annotation exactly once — no duplicate from the race.
    const ids = cacheOf(queryClient)?.current?.map((a) => a.id) ?? [];
    expect(ids.filter((id) => id === "ann-server")).toHaveLength(1);
    expect(ids).toEqual(["ann-1", "ann-2", "ann-server"]);
  });
});
