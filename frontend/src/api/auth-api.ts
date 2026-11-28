/**
 * Auth (and user-management) API module — every auth HTTP call in one place.
 *
 * T9 originally shipped this as a hand-written fetch wrapper in `lib/` while the backend was
 * not merged yet; T26 moved it here and switched it to the generated client: all calls go
 * through the auth-aware `api` from `@/lib/api` (built on `@/api/schema`), which adds the
 * `X-CSRF-Token` header to mutating requests (double-submit cookie, see `lib/csrf.ts`), sends
 * cookies (`credentials: "same-origin"`), and never triggers the 401 redirect on
 * `/api/v1/auth/*` paths. The exported signatures (and the module boundary) are unchanged, so
 * no call site changed behaviour.
 *
 * Endpoints (all under `/api/v1`, session-cookie auth):
 *
 *   GET    /auth/setup-required  -> { setup_required: boolean }                     (public)
 *   GET    /auth/me               -> User, or 401 when anonymous                       (public)
 *   POST   /auth/setup            { name, email, password } -> User                  (public; only while no admin exists, else 403)
 *   POST   /auth/login            { email, password } -> User                        (public; 401 on bad credentials)
 *   POST   /auth/logout           -> 204                                              (auth)
 *   POST   /auth/signup           { token, name, password } -> User                  (public; invite token, 404/410 when invalid/expired)
 *   GET    /auth/invites          -> Invite[] (token null: stored hashed at rest)    (admin)
 *   POST   /auth/invites          { email, role } -> CreatedInvite (raw token, once)  (admin)
 *   DELETE /auth/invites/{id}     -> 204                                              (admin)
 *   GET    /auth/invites/{token}  -> InviteInfo                                        (public)
 *   GET    /auth/tokens           -> ApiTokenMeta[]                                    (self)
 *   POST   /auth/tokens           { name } -> ApiTokenCreated (token shown once)    (self)
 *   DELETE /auth/tokens/{id}      -> 204                                              (self)
 *   GET    /users                 -> User[]                                            (admin)
 *
 * Errors are FastAPI-style (`{ detail: string | { msg }[] }`); they are thrown as
 * {@link AuthApiError} with the HTTP status (`0` for network failures).
 */

import type { components } from "@/api/schema";
import { api } from "@/lib/api";

export type UserRole = components["schemas"]["UserRole"];

/** `users` row as exposed to the frontend (never the password hash). */
export type User = components["schemas"]["User"];

export type SetupRequired = components["schemas"]["SetupRequired"];

/** `invites` row. `token` is the secret part of the invite link `/invite/{token}`; invites are
 * stored hashed at rest, so it is `null` in list responses and only set on creation. */
export type Invite = components["schemas"]["Invite"];

/** The `POST /auth/invites` response: the raw token is returned exactly once, here. */
export type CreatedInvite = Omit<Invite, "token"> & { token: string };

/** Public view of an invite, used by the accept-invite page. */
export type InviteInfo = components["schemas"]["InviteInfo"];

/** `api_tokens` row without the secret. */
export type ApiTokenMeta = components["schemas"]["ApiTokenMeta"];

/** Returned once, right after creation: the only time the full token is visible. */
export type ApiTokenCreated = components["schemas"]["ApiTokenCreated"];

export type LoginRequest = components["schemas"]["LoginRequest"];
export type SetupRequest = components["schemas"]["SetupRequest"];
export type SignupRequest = components["schemas"]["SignupRequest"];
export type CreateInviteRequest = components["schemas"]["CreateInviteRequest"];
export type CreateTokenRequest = components["schemas"]["CreateTokenRequest"];

/** Error thrown for any non-2xx auth API response. `status` is 0 for network failures. */
export class AuthApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "AuthApiError";
    this.status = status;
  }
}

/** Human-readable message for an openapi-fetch `error` payload (FastAPI `detail`), falling
 * back to the status line for non-JSON error bodies. */
function errorMessage(error: unknown, response: Response): string {
  const fallback = `${response.status} ${response.statusText}`.trim();
  if (typeof error === "object" && error !== null && "detail" in error) {
    const detail = (error as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item) =>
          typeof item === "object" && item !== null && "msg" in item
            ? String((item as { msg: unknown }).msg)
            : String(item),
        )
        .join("; ");
    }
    if (detail !== undefined) return String(detail);
  }
  return fallback;
}

interface FetchResult<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

/** Await an openapi-fetch call and unwrap it: data on 2xx (``undefined`` on 204), otherwise an
 * {@link AuthApiError} with the status and the FastAPI error message. Network failures reject
 * with `AuthApiError` status 0. */
async function unwrap<T>(result: Promise<FetchResult<T>>): Promise<T> {
  let outcome: FetchResult<T>;
  try {
    outcome = await result;
  } catch (cause) {
    throw new AuthApiError(
      0,
      `network error: ${cause instanceof Error ? cause.message : String(cause)}`,
    );
  }
  const { data, error, response } = outcome;
  if (response.status === 204) return undefined as T;
  if (error !== undefined || data === undefined) {
    throw new AuthApiError(response.status, errorMessage(error, response));
  }
  return data;
}

/** `GET /auth/setup-required` — true while no admin account exists yet. */
export function fetchSetupRequired(): Promise<SetupRequired> {
  return unwrap(api.GET("/api/v1/auth/setup-required"));
}

/**
 * `GET /auth/me` — the current user, or `null` when the session cookie is absent/invalid
 * (401/403). Network failures reject with `AuthApiError` (status 0) instead of returning null.
 */
export async function fetchMe(): Promise<User | null> {
  try {
    return await unwrap(api.GET("/api/v1/auth/me"));
  } catch (error) {
    if (error instanceof AuthApiError && (error.status === 401 || error.status === 403)) return null;
    throw error;
  }
}

/** `POST /auth/setup` — create the first (admin) account and start a session. */
export function setupAccount(body: SetupRequest): Promise<User> {
  return unwrap(api.POST("/api/v1/auth/setup", { body }));
}

/** `POST /auth/login` — start a session. Rejects with status 401 on bad credentials. */
export function login(body: LoginRequest): Promise<User> {
  return unwrap(api.POST("/api/v1/auth/login", { body }));
}

/** `POST /auth/logout` — end the session (clears the session cookie server-side). */
export function logout(): Promise<void> {
  return unwrap(api.POST("/api/v1/auth/logout"));
}

/** `POST /auth/signup` — create an account from an invite token and start a session. */
export function signup(body: SignupRequest): Promise<User> {
  return unwrap(api.POST("/api/v1/auth/signup", { body }));
}

/** `GET /auth/invites` — all invites (admin); `token` is null (stored hashed at rest). */
export function listInvites(): Promise<Invite[]> {
  return unwrap(api.GET("/api/v1/auth/invites"));
}

/** `POST /auth/invites` — create an invite link (admin); the raw token is only in the response. */
export async function createInvite(body: CreateInviteRequest): Promise<CreatedInvite> {
  // The backend returns the raw token exactly once, here; the schema types it optional because
  // list responses carry null.
  return (await unwrap(api.POST("/api/v1/auth/invites", { body }))) as CreatedInvite;
}

/** `DELETE /auth/invites/{id}` — revoke an invite (admin). */
export function revokeInvite(id: string): Promise<void> {
  return unwrap(
    api.DELETE("/api/v1/auth/invites/{invite_id}", { params: { path: { invite_id: id } } }),
  );
}

/** `GET /auth/invites/{token}` — public invite info for the accept-invite page. */
export function fetchInvite(token: string): Promise<InviteInfo> {
  return unwrap(api.GET("/api/v1/auth/invites/{token}", { params: { path: { token } } }));
}

/** `GET /auth/tokens` — the current user's personal API tokens. */
export function listTokens(): Promise<ApiTokenMeta[]> {
  return unwrap(api.GET("/api/v1/auth/tokens"));
}

/** `POST /auth/tokens` — create a token; the full secret is only in the response. */
export function createToken(body: CreateTokenRequest): Promise<ApiTokenCreated> {
  return unwrap(api.POST("/api/v1/auth/tokens", { body }));
}

/** `DELETE /auth/tokens/{id}` — revoke a token. */
export function revokeToken(id: string): Promise<void> {
  return unwrap(
    api.DELETE("/api/v1/auth/tokens/{token_id}", { params: { path: { token_id: id } } }),
  );
}

/** `GET /users` — all users (admin). */
export function listUsers(): Promise<User[]> {
  return unwrap(api.GET("/api/v1/users"));
}
