/**
 * CSRF protection for mutating requests (design §13: sessions use HTTP-only cookies, marked
 * `Secure` exactly when the request arrived over HTTPS, with CSRF protection on mutating
 * requests).
 *
 * Mechanism (double-submit cookie, mirrored by `backend/paperz/auth/sessions.py`):
 * - the API sets a readable (non-HttpOnly) cookie named `csrftoken` alongside the session cookie;
 * - every mutating request (POST/PUT/PATCH/DELETE) must echo that value in the `X-CSRF-Token`
 *   header. The session cookie itself stays HttpOnly.
 *
 * The helpers are pure DOM reads so they can be unit-tested in jsdom.
 */

/** Name of the CSRF cookie the server sets. */
export const CSRF_COOKIE_NAME = "csrftoken";

/** Header mutating requests must send. */
export const CSRF_HEADER_NAME = "X-CSRF-Token";

/** Read the CSRF token from `document.cookie`, or `null` when absent (e.g. SSR/tests). */
export function csrfToken(): string | null {
  if (typeof document === "undefined") return null;
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim();
    if (trimmed === "") continue;
    const eq = trimmed.indexOf("=");
    const name = eq === -1 ? trimmed : trimmed.slice(0, eq);
    if (name !== CSRF_COOKIE_NAME) continue;
    const value = eq === -1 ? "" : trimmed.slice(eq + 1);
    try {
      return decodeURIComponent(value);
    } catch {
      return value;
    }
  }
  return null;
}

/** True when the HTTP method needs a CSRF header. */
export function isMutatingMethod(method: string): boolean {
  const m = method.toUpperCase();
  return m !== "GET" && m !== "HEAD" && m !== "OPTIONS";
}

/**
 * Return a copy of `headers` with the CSRF header set when the method is mutating and a token
 * cookie exists. Returns the input unchanged for safe methods.
 */
export function withCsrf(headers: Headers, method: string): Headers {
  if (!isMutatingMethod(method)) return headers;
  const token = csrfToken();
  if (token === null) return headers;
  const next = new Headers(headers);
  next.set(CSRF_HEADER_NAME, token);
  return next;
}
