/**
 * Session and account fixtures: signed in as the admin by default. Routes that need another
 * session prepend one of the overrides (`signedOut`, `setupOpen`, `signedInAsMember`).
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, post, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";

type User = components["schemas"]["User"];

export const ADMIN: User = {
  id: uuid(0xa0, 1),
  name: "Adrian Valente",
  email: "adrian@example.org",
  role: "admin",
  created_at: daysAgo(41),
};

export const MEMBER: User = {
  id: uuid(0xa0, 2),
  name: "Lea Martin",
  email: "lea@example.org",
  role: "member",
  created_at: daysAgo(12),
};

export const routes: FixtureRoute[] = [
  get("/api/v1/auth/me", () => ADMIN),
  get("/api/v1/auth/setup-required", () => ({ setup_required: false })),
  get("/api/v1/auth/tokens", () => [
    {
      id: uuid(0xa1, 1),
      name: "Zotero import script",
      prefix: "pz_7Hq2",
      created_at: daysAgo(20),
      last_used_at: daysAgo(1.2),
    },
  ]),
  get("/api/v1/auth/invites", () => [
    {
      id: uuid(0xa2, 1),
      email: "sam@example.org",
      role: "member",
      created_at: daysAgo(3),
      expires_at: daysAgo(-4),
      token: null,
    },
  ]),
  get("/api/v1/users", () => [ADMIN, MEMBER]),
];

/** Nobody signed in (login page). */
export const signedOut: FixtureRoute[] = [get("/api/v1/auth/me", () => reply.status(401, "Not authenticated"))];

/** Fresh install: no admin yet (setup page). */
export const setupOpen: FixtureRoute[] = [
  get("/api/v1/auth/me", () => reply.status(401, "Not authenticated")),
  get("/api/v1/auth/setup-required", () => ({ setup_required: true })),
];

/** Signed in as a member (no admin entries). */
export const signedInAsMember: FixtureRoute[] = [get("/api/v1/auth/me", () => MEMBER)];

/** No API token and no invite yet (the settings panels' empty states). */
export const noTokensOrInvites: FixtureRoute[] = [
  get("/api/v1/auth/tokens", () => []),
  get("/api/v1/auth/invites", () => []),
];

/** Login with a wrong password: the API answers 401. */
export const wrongPassword: FixtureRoute[] = [
  ...signedOut,
  post("/api/v1/auth/login", () => reply.status(401, "invalid email or password")),
];

/** Setup submitted after another browser created the admin: the API answers 403. */
export const setupAlreadyDone: FixtureRoute[] = [
  ...setupOpen,
  post("/api/v1/auth/setup", () => reply.status(403, "setup already done")),
];

/** Invite tokens of the accept-invite shots. */
export const INVITE_TOKENS = { valid: "inv_valid_7Hq2", expired: "inv_expired_3Kd9", unknown: "inv_unknown_0000" };

/** `GET /auth/invites/{token}` (signed out): one valid, one expired, the rest unknown (404). */
export const inviteLinks: FixtureRoute[] = [
  ...signedOut,
  get("/api/v1/auth/invites/{token}", ({ params }) => {
    if (params.token === INVITE_TOKENS.valid) {
      return { token: params.token, email: "sam@example.org", role: "member", expires_at: daysAgo(-4), valid: true };
    }
    if (params.token === INVITE_TOKENS.expired) {
      return { token: params.token, email: "noor@example.org", role: "member", expires_at: daysAgo(2), valid: false };
    }
    return reply.status(404, "invite not found");
  }),
];
