import { CSRF_COOKIE_NAME, CSRF_HEADER_NAME, csrfToken, isMutatingMethod, withCsrf } from "@/lib/csrf";

function setCookie(value: string | null) {
  document.cookie =
    value === null
      ? `${CSRF_COOKIE_NAME}=; expires=Thu, 01 Jan 1970 00:00:00 GMT`
      : `${CSRF_COOKIE_NAME}=${value}`;
}

describe("csrfToken", () => {
  afterEach(() => setCookie(null));

  it("returns null when no cookie is set", () => {
    setCookie(null);
    expect(csrfToken()).toBeNull();
  });

  it("reads the csrf cookie value", () => {
    setCookie("token123");
    expect(csrfToken()).toBe("token123");
  });

  it("decodes URI-encoded values and ignores other cookies", () => {
    document.cookie = "other=zzz";
    setCookie("a%2Bb%3Dc");
    expect(csrfToken()).toBe("a+b=c");
  });
});

describe("isMutatingMethod", () => {
  it.each([
    ["GET", false],
    ["HEAD", false],
    ["OPTIONS", false],
    ["POST", true],
    ["PUT", true],
    ["PATCH", true],
    ["DELETE", true],
    ["post", true],
  ])("%s → %s", (method, expected) => {
    expect(isMutatingMethod(method)).toBe(expected);
  });
});

describe("withCsrf", () => {
  afterEach(() => setCookie(null));

  it("leaves safe-method headers untouched", () => {
    setCookie("tok");
    const headers = new Headers({ Accept: "application/json" });
    const result = withCsrf(headers, "GET");
    expect(result.get(CSRF_HEADER_NAME)).toBeNull();
    expect(result.get("Accept")).toBe("application/json");
  });

  it("adds the header on mutating methods when the cookie exists", () => {
    setCookie("tok");
    const result = withCsrf(new Headers(), "POST");
    expect(result.get(CSRF_HEADER_NAME)).toBe("tok");
  });

  it("adds nothing when there is no cookie yet", () => {
    setCookie(null);
    const result = withCsrf(new Headers(), "DELETE");
    expect(result.get(CSRF_HEADER_NAME)).toBeNull();
  });
});
