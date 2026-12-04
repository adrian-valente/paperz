/**
 * Tests for the annotations data hooks (`use-annotations.ts`, planning T47): the paper
 * annotations query, the `annotation.changed` SSE invalidation refetching it (what
 * `lib/events.ts` does on the event), and the create mutation's optimistic insert with rollback
 * on error. The API client is mocked with the in-memory annotations backend.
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
import { fail, mockApi, ok } from "@/components/papers/test-mocks";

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
});
