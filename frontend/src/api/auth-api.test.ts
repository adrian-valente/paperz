/**
 * Tests for `@/api/auth-api` — the auth API module on the generated client: every function
 * calls the right generated-client path/method/body, and the unwrap semantics are unchanged
 * from T9's hand-written wrapper (204 → undefined, FastAPI `detail` mapping into
 * `AuthApiError`, `fetchMe` → null on 401/403, network failure → status 0). The client itself
 * (`@/lib/api`: CSRF header, credentials, 401 redirect exemption) is mocked, as everywhere
 * else; its own wiring is covered by `src/lib/api.test.ts`.
 */
import {
  AuthApiError,
  createInvite,
  createToken,
  fetchInvite,
  fetchMe,
  fetchSetupRequired,
  listInvites,
  listTokens,
  listUsers,
  login,
  logout,
  revokeInvite,
  revokeToken,
  setupAccount,
  signup,
  type User,
} from "@/api/auth-api";

/** Stands in for the generated client from `@/lib/api`. */
const mockApi = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), DELETE: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: mockApi }));

const USER: User = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "ada@example.org",
  name: "Ada",
  role: "admin",
  created_at: "2026-11-26T10:00:00Z",
};

function response(status: number, body?: unknown, statusText = ""): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    statusText,
    headers: { "Content-Type": "application/json" },
  });
}

/** A successful openapi-fetch result. */
function ok(data: unknown) {
  return { data, error: undefined, response: response(200, data) };
}

/** A failed openapi-fetch result (FastAPI error body). */
function fail(status: number, body: unknown, statusText = "") {
  return { data: undefined, error: body, response: response(status, body, statusText) };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("request wiring (generated client calls)", () => {
  it("POSTs the login body to /auth/login", async () => {
    mockApi.POST.mockResolvedValue(ok(USER));
    const user = await login({ email: "ada@example.org", password: "hunter2hunter2" });
    expect(user).toEqual(USER);
    expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/auth/login", {
      body: { email: "ada@example.org", password: "hunter2hunter2" },
    });
  });

  it("GETs setup-required with no body", async () => {
    mockApi.GET.mockResolvedValue(ok({ setup_required: true }));
    await expect(fetchSetupRequired()).resolves.toEqual({ setup_required: true });
    expect(mockApi.GET).toHaveBeenCalledWith("/api/v1/auth/setup-required");
  });

  it("encodes path parameters", async () => {
    mockApi.DELETE.mockResolvedValue({ data: undefined, error: undefined, response: response(204) });
    await revokeToken("tok id/1");
    expect(mockApi.DELETE).toHaveBeenCalledWith("/api/v1/auth/tokens/{token_id}", {
      params: { path: { token_id: "tok id/1" } },
    });
  });

  it("returns undefined for 204 responses", async () => {
    mockApi.POST.mockResolvedValue({ data: undefined, error: undefined, response: response(204) });
    await expect(logout()).resolves.toBeUndefined();
  });
});

describe("fetchMe", () => {
  it("returns the user when authenticated", async () => {
    mockApi.GET.mockResolvedValue(ok(USER));
    await expect(fetchMe()).resolves.toEqual(USER);
    expect(mockApi.GET).toHaveBeenCalledWith("/api/v1/auth/me");
  });

  it("returns null on 401 and 403 (anonymous)", async () => {
    mockApi.GET.mockResolvedValueOnce(fail(401, { detail: "Not authenticated" }));
    await expect(fetchMe()).resolves.toBeNull();
    mockApi.GET.mockResolvedValueOnce(fail(403, { detail: "Forbidden" }));
    await expect(fetchMe()).resolves.toBeNull();
  });

  it("rejects on other statuses", async () => {
    mockApi.GET.mockResolvedValue(fail(500, { detail: "boom" }));
    await expect(fetchMe()).rejects.toMatchObject({ status: 500, message: "boom" });
  });

  it("rejects with status 0 on network errors (not treated as logged out)", async () => {
    mockApi.GET.mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(fetchMe()).rejects.toMatchObject({ status: 0 });
  });
});

describe("error mapping", () => {
  it("uses FastAPI string detail", async () => {
    mockApi.POST.mockResolvedValue(fail(401, { detail: "Wrong password" }));
    await expect(login({ email: "a", password: "b" })).rejects.toThrow("Wrong password");
  });

  it("joins validation error details", async () => {
    mockApi.POST.mockResolvedValue(
      fail(422, { detail: [{ msg: "field required" }, { msg: "value too short" }] }),
    );
    await expect(setupAccount({ name: "", email: "", password: "" })).rejects.toThrow(
      "field required; value too short",
    );
  });

  it("falls back to the status line for non-JSON errors", async () => {
    mockApi.GET.mockResolvedValue({
      data: undefined,
      error: "nope", // openapi-fetch leaves the raw text when the body is not JSON
      response: response(502, "nope", "Bad Gateway"),
    });
    await expect(listUsers()).rejects.toMatchObject({ status: 502, message: "502 Bad Gateway" });
  });

  it("throws AuthApiError instances", async () => {
    mockApi.GET.mockResolvedValue(fail(404, { detail: "not found" }));
    const error = await fetchInvite("tok").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(AuthApiError);
    expect((error as AuthApiError).status).toBe(404);
  });
});

describe("remaining endpoints hit the documented paths", () => {
  it.each([
    ["setup", () => setupAccount({ name: "A", email: "a@b.c", password: "long-password" }), "POST", "/api/v1/auth/setup", { body: { name: "A", email: "a@b.c", password: "long-password" } }],
    ["signup", () => signup({ token: "t", name: "A", password: "long-password" }), "POST", "/api/v1/auth/signup", { body: { token: "t", name: "A", password: "long-password" } }],
    ["createInvite", () => createInvite({ email: "a@b.c", role: "member" }), "POST", "/api/v1/auth/invites", { body: { email: "a@b.c", role: "member" } }],
    ["listInvites", () => listInvites(), "GET", "/api/v1/auth/invites", undefined],
    ["listTokens", () => listTokens(), "GET", "/api/v1/auth/tokens", undefined],
    ["createToken", () => createToken({ name: "ext" }), "POST", "/api/v1/auth/tokens", { body: { name: "ext" } }],
    ["revokeInvite", () => revokeInvite("inv-1"), "DELETE", "/api/v1/auth/invites/{invite_id}", { params: { path: { invite_id: "inv-1" } } }],
    ["fetchInvite", () => fetchInvite("inv-token"), "GET", "/api/v1/auth/invites/{token}", { params: { path: { token: "inv-token" } } }],
    ["listUsers", () => listUsers(), "GET", "/api/v1/users", undefined],
  ] as const)("%s", async (_name, call, method, path, options) => {
    mockApi[method].mockResolvedValue(ok([]));
    await call();
    const sent = mockApi[method].mock.calls.at(-1);
    expect(sent?.[0]).toBe(path);
    expect(sent?.[1]).toEqual(options);
  });
});
