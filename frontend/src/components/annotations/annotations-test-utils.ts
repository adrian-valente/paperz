/**
 * Shared test doubles for the annotations UI tests (planning T47): an in-memory implementation
 * of the four annotations endpoints on the mocked `api` client (`mockApi` from
 * `components/papers/test-mocks`), plus an `AnnotationOut` factory. Every test file wires the
 * client mock in with:
 *
 *   vi.mock("@/lib/api", async () => {
 *     const { mockApi } = await import("@/components/papers/test-mocks");
 *     return { api: mockApi };
 *   });
 *
 * and then calls `installAnnotationsApi(...)` in `beforeEach`.
 */

import type { components } from "@/api/schema";
import { fail, mockApi, ok, TEST_USER } from "@/components/papers/test-mocks";
import type { AnnotationOut, PaperAnnotationsResponse } from "@/components/annotations/use-annotations";

export type { AnnotationOut, PaperAnnotationsResponse };

let idCounter = 0;
function nextId(prefix: string): string {
  idCounter += 1;
  return `${prefix}-${String(idCounter).padStart(4, "0")}`;
}

export const ARTIFACT_CURRENT = "artifact-current-1";
export const ARTIFACT_OTHER = "artifact-other-1";

/** An `AnnotationOut` with sane defaults; override anything. */
export function makeAnnotation(overrides: Partial<AnnotationOut> = {}): AnnotationOut {
  return {
    id: nextId("ann"),
    paper_id: "paper-1",
    artifact_id: ARTIFACT_CURRENT,
    page: 1,
    rects: [{ x0: 0.1, y0: 0.2, x1: 0.6, y1: 0.22 }],
    quote: "A highlighted passage.",
    note_md: null,
    color: "yellow",
    author: { id: TEST_USER.id, name: TEST_USER.name },
    can_edit: true,
    can_delete: true,
    created_at: "2026-12-04T10:00:00Z",
    updated_at: "2026-12-04T10:00:00Z",
    ...overrides,
  };
}

export interface AnnotationsApiStore {
  /** The live annotation rows; the GET response is derived from them. */
  rows: AnnotationOut[];
  currentArtifactId: string | null;
  /** When set, POST fails with this status/detail. */
  createFailure: { status: number; detail: string } | null;
  response(): PaperAnnotationsResponse;
}

interface InstallOptions {
  paperId?: string;
  annotations?: AnnotationOut[];
  currentArtifactId?: string | null;
  createFailure?: { status: number; detail: string } | null;
}

/**
 * Install the annotations endpoints on `mockApi`: GET groups `rows` by `currentArtifactId`,
 * POST appends a row (author = TEST_USER), PATCH applies `{color, note_md}`, DELETE removes.
 * Paths outside the annotations API (and `/api/v1/auth/me`, served as TEST_USER) fall through to
 * any previously installed implementation, so this composes with `installFakeBackend`.
 */
export function installAnnotationsApi({
  paperId = "paper-1",
  annotations = [],
  currentArtifactId = ARTIFACT_CURRENT,
  createFailure = null,
}: InstallOptions = {}): AnnotationsApiStore {
  const store: AnnotationsApiStore = {
    rows: [...annotations],
    currentArtifactId,
    createFailure,
    response() {
      return {
        current_artifact_id: this.currentArtifactId,
        current: this.rows.filter((row) => row.artifact_id === this.currentArtifactId),
        other_pdfs: this.rows.filter((row) => row.artifact_id !== this.currentArtifactId),
      };
    },
  };

  const previousGet = mockApi.GET.getMockImplementation();
  mockApi.GET.mockImplementation((path: string, options?: { params?: { path?: { paper_id?: string } } }) => {
    if (path === "/api/v1/auth/me") {
      return Promise.resolve(ok(TEST_USER));
    }
    if (path === "/api/v1/papers/{paper_id}/annotations") {
      return Promise.resolve(ok(store.response()));
    }
    if (previousGet != null) return previousGet(path, options);
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });

  const previousPost = mockApi.POST.getMockImplementation();
  mockApi.POST.mockImplementation((path: string, options?: { params?: { path?: { paper_id?: string } }; body?: unknown }) => {
    if (path === "/api/v1/papers/{paper_id}/annotations") {
      if (store.createFailure != null) {
        return Promise.resolve(fail(store.createFailure.status, store.createFailure.detail));
      }
      const body = options?.body as components["schemas"]["AnnotationCreate"];
      const now = new Date().toISOString();
      const created: AnnotationOut = {
        id: nextId("ann-created"),
        paper_id: options?.params?.path?.paper_id ?? paperId,
        artifact_id: body.artifact_id,
        page: body.page,
        rects: body.rects,
        quote: body.quote,
        note_md: body.note_md ?? null,
        color: body.color,
        author: { id: TEST_USER.id, name: TEST_USER.name },
        can_edit: true,
        can_delete: true,
        created_at: now,
        updated_at: now,
      };
      store.rows.push(created);
      return Promise.resolve(ok(created));
    }
    if (previousPost != null) return previousPost(path, options);
    return Promise.resolve(fail(404, `no fake for POST ${path}`));
  });

  const previousPatch = mockApi.PATCH.getMockImplementation();
  mockApi.PATCH.mockImplementation((path: string, options?: { params?: { path?: { annotation_id?: string } }; body?: unknown }) => {
    if (path === "/api/v1/annotations/{annotation_id}") {
      const id = options?.params?.path?.annotation_id;
      const row = store.rows.find((item) => item.id === id);
      if (row == null) return Promise.resolve(fail(404, "annotation not found"));
      const body = options?.body as components["schemas"]["AnnotationUpdate"];
      if (body.color !== undefined && body.color !== null) row.color = body.color;
      if (body.note_md !== undefined) row.note_md = body.note_md;
      row.updated_at = new Date().toISOString();
      return Promise.resolve(ok(row));
    }
    if (previousPatch != null) return previousPatch(path, options);
    return Promise.resolve(fail(404, `no fake for PATCH ${path}`));
  });

  const previousDelete = mockApi.DELETE.getMockImplementation();
  mockApi.DELETE.mockImplementation((path: string, options?: { params?: { path?: { annotation_id?: string } } }) => {
    if (path === "/api/v1/annotations/{annotation_id}") {
      const id = options?.params?.path?.annotation_id;
      const index = store.rows.findIndex((item) => item.id === id);
      if (index < 0) return Promise.resolve(fail(404, "annotation not found"));
      store.rows.splice(index, 1);
      return Promise.resolve({ data: undefined, error: undefined, response: new Response(null, { status: 204 }) });
    }
    if (previousDelete != null) return previousDelete(path, options);
    return Promise.resolve(fail(404, `no fake for DELETE ${path}`));
  });

  return store;
}
