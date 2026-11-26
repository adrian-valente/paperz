/**
 * All auth (and user-management) HTTP calls live in this one module.
 *
 * T2's auth API is not merged yet, so these calls are hand-written against the endpoints below
 * instead of the generated client in `@/api/client`. When T2 lands, replace the bodies of these
 * functions with generated-client calls and delete the local interfaces; the signatures (and the
 * module boundary) stay the same, so no call site changes.
 *
 * ASSUMED ENDPOINTS (all under `/api/v1`, session-cookie auth, relative URLs so the Vite dev
 * proxy and the Caddy `/api/*` proxy both work). Mutating requests carry `X-CSRF-Token`
 * (double-submit cookie, see `csrf.ts`):
 *
 *   GET    /api/v1/auth/setup-required  -> { setup_required: boolean }                     (public)
 *   GET    /api/v1/auth/me               -> User, or 401 when anonymous                       (public)
 *   POST   /api/v1/auth/setup            { name, email, password } -> User                  (public; only while no admin exists, else 403)
 *   POST   /api/v1/auth/login            { email, password } -> User                        (public; 401 on bad credentials)
 *   POST   /api/v1/auth/logout           -> 204                                              (auth)
 *   POST   /api/v1/auth/signup           { token, name, password } -> User                  (public; invite token, 404/410 when invalid/expired)
 *   GET    /api/v1/auth/invites          -> Invite[]                                          (admin)
 *   POST   /api/v1/auth/invites          { email, role } -> Invite (includes the raw token) (admin)
 *   DELETE /api/v1/auth/invites/{id}     -> 204                                              (admin)
 *   GET    /api/v1/auth/invites/{token}  -> InviteInfo                                        (public)
 *   GET    /api/v1/auth/tokens           -> ApiTokenMeta[]                                    (self)
 *   POST   /api/v1/auth/tokens           { name } -> ApiTokenCreated (token shown once)    (self)
 *   DELETE /api/v1/auth/tokens/{id}      -> 204                                              (self)
 *   GET    /api/v1/users                 -> User[]                                            (admin)
 *
 * Response shapes are FastAPI-style: JSON bodies, errors as `{ detail: string | { msg }[] }`.
 * The first user to sign up (via /setup) becomes admin; afterwards signup requires an invite.
 */

import { CSRF_HEADER_NAME, csrfToken, isMutatingMethod } from "@/lib/csrf";

export const API_BASE = "/api/v1";

export type UserRole = "admin" | "member";

/** `users` row as exposed to the frontend (never the password hash). */
export interface User {
  id: string;
  email: string;
  name: string;
  role: UserRole;
  created_at: string;
}

export interface SetupRequired {
  setup_required: boolean;
}

/** `invites` row. `token` is the secret part of the invite link `/invite/{token}`. */
export interface Invite {
  id: string;
  token: string;
  email: string;
  role: UserRole;
  expires_at: string;
  created_at: string;
}

/** Public view of an invite, used by the accept-invite page. */
export interface InviteInfo {
  token: string;
  email: string;
  role: UserRole;
  expires_at: string;
  /** false when the token is unknown, already used, or expired. */
  valid: boolean;
}

/** `api_tokens` row without the secret. */
export interface ApiTokenMeta {
  id: string;
  name: string;
  /** First characters of the token, for recognising it in the list. */
  prefix: string;
  created_at: string;
  last_used_at: string | null;
}

/** Returned once, right after creation: the only time the full token is visible. */
export interface ApiTokenCreated extends ApiTokenMeta {
  token: string;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface SetupRequest {
  name: string;
  email: string;
  password: string;
}

export interface SignupRequest {
  token: string;
  name: string;
  password: string;
}

export interface CreateInviteRequest {
  email: string;
  role: UserRole;
}

export interface CreateTokenRequest {
  name: string;
}

/** Error thrown for any non-2xx auth API response. `status` is 0 for network failures. */
export class AuthApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "AuthApiError";
    this.status = status;
  }
}

async function errorMessage(response: Response): Promise<string> {
  const fallback = `${response.status} ${response.statusText}`.trim();
  try {
    const body: unknown = await response.json();
    if (typeof body === "object" && body !== null && "detail" in body) {
      const detail = (body as { detail: unknown }).detail;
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
      return String(detail);
    }
  } catch {
    // not JSON; fall through to the status-line fallback
  }
  return fallback;
}

interface RequestOptions {
  method?: string;
  body?: unknown;
}

/** Single fetch wrapper used by every function below. */
async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers = new Headers({ Accept: "application/json" });
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  if (isMutatingMethod(method)) {
    const token = csrfToken();
    if (token !== null) headers.set(CSRF_HEADER_NAME, token);
  }
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      credentials: "same-origin",
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
  } catch (cause) {
    throw new AuthApiError(
      0,
      `network error calling ${method} ${path}: ${cause instanceof Error ? cause.message : String(cause)}`,
    );
  }
  if (!response.ok) {
    throw new AuthApiError(response.status, await errorMessage(response));
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/** `GET /auth/setup-required` — true while no admin account exists yet. */
export function fetchSetupRequired(): Promise<SetupRequired> {
  return request<SetupRequired>("/auth/setup-required");
}

/**
 * `GET /auth/me` — the current user, or `null` when the session cookie is absent/invalid
 * (401/403). Network failures reject with `AuthApiError` (status 0) instead of returning null.
 */
export async function fetchMe(): Promise<User | null> {
  try {
    return await request<User>("/auth/me");
  } catch (error) {
    if (error instanceof AuthApiError && (error.status === 401 || error.status === 403)) return null;
    throw error;
  }
}

/** `POST /auth/setup` — create the first (admin) account and start a session. */
export function setupAccount(body: SetupRequest): Promise<User> {
  return request<User>("/auth/setup", { method: "POST", body });
}

/** `POST /auth/login` — start a session. Rejects with status 401 on bad credentials. */
export function login(body: LoginRequest): Promise<User> {
  return request<User>("/auth/login", { method: "POST", body });
}

/** `POST /auth/logout` — end the session (clears the session cookie server-side). */
export function logout(): Promise<void> {
  return request<void>("/auth/logout", { method: "POST" });
}

/** `POST /auth/signup` — create an account from an invite token and start a session. */
export function signup(body: SignupRequest): Promise<User> {
  return request<User>("/auth/signup", { method: "POST", body });
}

/** `GET /auth/invites` — all invites (admin). */
export function listInvites(): Promise<Invite[]> {
  return request<Invite[]>("/auth/invites");
}

/** `POST /auth/invites` — create an invite link (admin). */
export function createInvite(body: CreateInviteRequest): Promise<Invite> {
  return request<Invite>("/auth/invites", { method: "POST", body });
}

/** `DELETE /auth/invites/{id}` — revoke an invite (admin). */
export function revokeInvite(id: string): Promise<void> {
  return request<void>(`/auth/invites/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** `GET /auth/invites/{token}` — public invite info for the accept-invite page. */
export function fetchInvite(token: string): Promise<InviteInfo> {
  return request<InviteInfo>(`/auth/invites/${encodeURIComponent(token)}`);
}

/** `GET /auth/tokens` — the current user's personal API tokens. */
export function listTokens(): Promise<ApiTokenMeta[]> {
  return request<ApiTokenMeta[]>("/auth/tokens");
}

/** `POST /auth/tokens` — create a token; the full secret is only in the response. */
export function createToken(body: CreateTokenRequest): Promise<ApiTokenCreated> {
  return request<ApiTokenCreated>("/auth/tokens", { method: "POST", body });
}

/** `DELETE /auth/tokens/{id}` — revoke a token. */
export function revokeToken(id: string): Promise<void> {
  return request<void>(`/auth/tokens/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** `GET /users` — all users (admin). */
export function listUsers(): Promise<User[]> {
  return request<User[]>("/users");
}
