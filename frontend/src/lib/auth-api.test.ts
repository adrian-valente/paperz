import {
  AuthApiError,
  createInvite,
  createToken,
  fetchInvite,
  fetchMe,
  fetchSetupRequired,
  listTokens,
  listUsers,
  login,
  logout,
  revokeInvite,
  revokeToken,
  setupAccount,
  signup,
  type User,
} from "@/lib/auth-api";

const USER: User = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "ada@example.org",
  name: "Ada",
  role: "admin",
  created_at: "2026-11-26T10:00:00Z",
};

function jsonResponse(status: number, body: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function lastCall(): { url: string; init: RequestInit } {
  const call = fetchMock.mock.calls.at(-1);
  if (!call) throw new Error("fetch was not called");
  return { url: String(call[0]), init: (call[1] ?? {}) as RequestInit };
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "csrftoken=csrf-secret; path=/";
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  vi.restoreAllMocks();
});

describe("request wiring", () => {
  it("calls the assumed endpoint with JSON body and CSRF header on POST", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, USER));
    const user = await login({ email: "ada@example.org", password: "hunter2hunter2" });

    expect(user).toEqual(USER);
    const { url, init } = lastCall();
    expect(url).toBe("/api/v1/auth/login");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("same-origin");
    expect(JSON.parse(String(init.body))).toEqual({
      email: "ada@example.org",
      password: "hunter2hunter2",
    });
    const headers = new Headers(init.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("X-CSRF-Token")).toBe("csrf-secret");
  });

  it("does not send a CSRF header or body on GET", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { setup_required: true }));
    await fetchSetupRequired();

    const { url, init } = lastCall();
    expect(url).toBe("/api/v1/auth/setup-required");
    expect(init.method).toBe("GET");
    expect(init.body).toBeUndefined();
    expect(new Headers(init.headers).get("X-CSRF-Token")).toBeNull();
  });

  it("encodes path parameters", async () => {
    fetchMock.mockResolvedValue(jsonResponse(204, undefined));
    await revokeToken("tok id/1");
    expect(lastCall().url).toBe("/api/v1/auth/tokens/tok%20id%2F1");
    expect(lastCall().init.method).toBe("DELETE");
  });

  it("returns undefined for 204 responses", async () => {
    fetchMock.mockResolvedValue(jsonResponse(204, undefined));
    await expect(logout()).resolves.toBeUndefined();
  });
});

describe("fetchMe", () => {
  it("returns the user when authenticated", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, USER));
    await expect(fetchMe()).resolves.toEqual(USER);
    expect(lastCall().url).toBe("/api/v1/auth/me");
  });

  it("returns null on 401 and 403 (anonymous)", async () => {
    fetchMock.mockResolvedValue(jsonResponse(401, { detail: "Not authenticated" }));
    await expect(fetchMe()).resolves.toBeNull();
    fetchMock.mockResolvedValue(jsonResponse(403, { detail: "Forbidden" }));
    await expect(fetchMe()).resolves.toBeNull();
  });

  it("rejects on other statuses", async () => {
    fetchMock.mockResolvedValue(jsonResponse(500, { detail: "boom" }));
    await expect(fetchMe()).rejects.toMatchObject({ status: 500, message: "boom" });
  });

  it("rejects with status 0 on network errors (not treated as logged out)", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(fetchMe()).rejects.toMatchObject({ status: 0 });
  });
});

describe("error mapping", () => {
  it("uses FastAPI string detail", async () => {
    fetchMock.mockResolvedValue(jsonResponse(401, { detail: "Wrong password" }));
    await expect(login({ email: "a", password: "b" })).rejects.toThrow("Wrong password");
  });

  it("joins validation error details", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(422, { detail: [{ msg: "field required" }, { msg: "value too short" }] }),
    );
    await expect(setupAccount({ name: "", email: "", password: "" })).rejects.toThrow(
      "field required; value too short",
    );
  });

  it("falls back to the status line for non-JSON errors", async () => {
    fetchMock.mockResolvedValue(new Response("nope", { status: 502, statusText: "Bad Gateway" }));
    await expect(listUsers()).rejects.toMatchObject({ status: 502, message: "502 Bad Gateway" });
  });

  it("throws AuthApiError instances", async () => {
    fetchMock.mockResolvedValue(jsonResponse(404, { detail: "not found" }));
    const error = await fetchInvite("tok").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(AuthApiError);
    expect((error as AuthApiError).status).toBe(404);
  });
});

describe("remaining endpoints hit the documented paths", () => {
  it.each([
    ["setup", () => setupAccount({ name: "A", email: "a@b.c", password: "long-password" }), "/api/v1/auth/setup", "POST"],
    ["signup", () => signup({ token: "t", name: "A", password: "long-password" }), "/api/v1/auth/signup", "POST"],
    ["listInvites", () => createInvite({ email: "a@b.c", role: "member" }), "/api/v1/auth/invites", "POST"],
    ["listTokens", () => listTokens(), "/api/v1/auth/tokens", "GET"],
    ["createToken", () => createToken({ name: "ext" }), "/api/v1/auth/tokens", "POST"],
    ["revokeInvite", () => revokeInvite("inv-1"), "/api/v1/auth/invites/inv-1", "DELETE"],
    ["fetchInvite", () => fetchInvite("inv-token"), "/api/v1/auth/invites/inv-token", "GET"],
    ["listUsers", () => listUsers(), "/api/v1/users", "GET"],
  ] as const)("%s", async (_name, call, expectedUrl, expectedMethod) => {
    fetchMock.mockResolvedValue(jsonResponse(200, []));
    await call();
    const { url, init } = lastCall();
    expect(url).toBe(expectedUrl);
    expect(init.method).toBe(expectedMethod);
  });
});
