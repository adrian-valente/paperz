import { authFetch, setUnauthorizedHandler } from "@/lib/api";

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "csrftoken=csrf-secret; path=/";
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  setUnauthorizedHandler(null);
  vi.restoreAllMocks();
});

function request(path: string, method = "GET"): Request {
  return new Request(`http://localhost${path}`, { method });
}

async function sentRequest(): Promise<Request> {
  const call = fetchMock.mock.calls.at(-1);
  if (!call) throw new Error("fetch was not called");
  return (await call[0]) as Request;
}

describe("authFetch CSRF handling", () => {
  it("adds X-CSRF-Token to mutating requests when the cookie exists", async () => {
    fetchMock.mockResolvedValue(new Response("{}", { status: 200 }));
    await authFetch(request("/api/v1/queue/pause", "POST"));
    expect((await sentRequest()).headers.get("X-CSRF-Token")).toBe("csrf-secret");
  });

  it("leaves GET requests without the CSRF header", async () => {
    fetchMock.mockResolvedValue(new Response("{}", { status: 200 }));
    await authFetch(request("/api/v1/papers"));
    expect((await sentRequest()).headers.get("X-CSRF-Token")).toBeNull();
  });

  it("keeps the original headers and method", async () => {
    fetchMock.mockResolvedValue(new Response("{}", { status: 200 }));
    const original = new Request("http://localhost/api/v1/papers", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Custom": "keep-me" },
    });
    await authFetch(original);
    const sent = await sentRequest();
    expect(sent.method).toBe("POST");
    expect(sent.headers.get("Content-Type")).toBe("application/json");
    expect(sent.headers.get("X-Custom")).toBe("keep-me");
    expect(sent.headers.get("X-CSRF-Token")).toBe("csrf-secret");
  });
});

describe("authFetch 401 handling", () => {
  it("invokes the registered handler on a 401 from a non-auth endpoint", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(new Response("{}", { status: 401 }));
    const response = await authFetch(request("/api/v1/papers"));
    expect(response.status).toBe(401);
    expect(handler).toHaveBeenCalledTimes(1);
    expect(handler.mock.calls[0]?.[0]).toBeInstanceOf(Response);
  });

  it("does not invoke the handler on 401 from auth endpoints (login form shows its own error)", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(new Response("{}", { status: 401 }));
    await authFetch(request("/api/v1/auth/login", "POST"));
    expect(handler).not.toHaveBeenCalled();
  });

  it("does not invoke the handler on other statuses", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(new Response("{}", { status: 200 }));
    await authFetch(request("/api/v1/papers"));
    fetchMock.mockResolvedValue(new Response("{}", { status: 500 }));
    await authFetch(request("/api/v1/queue"));
    expect(handler).not.toHaveBeenCalled();
  });
});
