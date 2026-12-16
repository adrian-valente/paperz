/**
 * Auth-aware wrapper around the generated API client (`@/api/client` + `schema.d.ts`).
 *
 * - adds the `X-CSRF-Token` header to every mutating request (double-submit cookie, see
 *   `lib/csrf.ts`);
 * - sends cookies (`credentials: "same-origin"`) so the session cookie set by the auth API is
 *   used on same-origin `/api/*` requests (Vite dev proxy and Caddy both forward it);
 * - on a 401 from any non-auth endpoint, calls the registered unauthorized handler, which
 *   `main.tsx` wires to a client-side redirect to `/login`. Auth endpoints themselves are
 *   exempt so the login form can show "wrong email or password" instead of redirect-looping.
 *
 * Pages import `api` from here, not from `@/api/client`.
 */

import createClient from "openapi-fetch";

import type { paths } from "@/api/schema";
import { withCsrf } from "@/lib/csrf";

/** Endpoints under this prefix never trigger the 401 redirect (login/signup/me/...). */
const AUTH_PATH_PREFIX = "/api/v1/auth/";

export type UnauthorizedHandler = (response: Response) => void;

let unauthorizedHandler: UnauthorizedHandler | null = null;

/** Register the handler invoked on an authenticated-needed 401. `main.tsx` sets it. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

/**
 * Invoke the registered 401 handler when `response` is a 401 from a non-auth endpoint (the same
 * rule `authFetch` applies), so raw `fetch` calls outside openapi-fetch (the chat stream) send
 * the user to `/login` too.
 */
export function notifyUnauthorized(response: Response): void {
  if (response.status === 401 && !isAuthPath(response.url)) unauthorizedHandler?.(response);
}

function isAuthPath(url: string): boolean {
  try {
    return new URL(url, window.location.origin).pathname.startsWith(AUTH_PATH_PREFIX);
  } catch {
    return url.startsWith(AUTH_PATH_PREFIX);
  }
}

/**
 * The `fetch` implementation handed to openapi-fetch. Exported for tests; production code goes
 * through the `api` client below.
 */
export async function authFetch(input: Request): Promise<Response> {
  const headers = withCsrf(new Headers(input.headers), input.method);
  const request = new Request(input, { headers });
  const response = await fetch(request);
  if (response.status === 401 && !isAuthPath(input.url)) {
    unauthorizedHandler?.(response);
  }
  return response;
}

/** Typed API client with CSRF + 401 handling. Same generated `paths` as `@/api/client`. */
export const api = createClient<paths>({
  baseUrl: "",
  credentials: "same-origin",
  fetch: authFetch,
});
