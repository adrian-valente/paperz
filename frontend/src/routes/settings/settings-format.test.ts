/** The settings page's previews and relative times, on a frozen clock. */
import type { ApiTokenMeta, Invite, User } from "@/api/auth-api";
import {
  accountPreview,
  initials,
  invitesPreview,
  relativeTime,
  tokensPreview,
  usersPreview,
} from "@/routes/settings/settings-format";

const NOW = new Date("2026-12-07T10:30:00Z");
const daysFromNow = (days: number) => new Date(NOW.getTime() + days * 86_400_000).toISOString();

const token = (overrides: Partial<ApiTokenMeta> = {}): ApiTokenMeta => ({
  id: "tok-1",
  name: "browser extension",
  prefix: "pz_abc12",
  created_at: daysFromNow(-20),
  last_used_at: null,
  ...overrides,
});

const invite = (expiresInDays: number): Invite => ({
  id: `inv-${expiresInDays}`,
  email: "carol@example.org",
  role: "member",
  created_at: daysFromNow(-3),
  expires_at: daysFromNow(expiresInDays),
  token: null,
});

const user = (role: User["role"], name = "Ada"): User => ({
  id: name,
  name,
  email: `${name.toLowerCase()}@example.org`,
  role,
  created_at: "2026-10-27T10:00:00Z",
});

describe("relativeTime", () => {
  it("speaks in days, hours and minutes, past and future", () => {
    expect(relativeTime(daysFromNow(-1.2), NOW)).toBe("yesterday");
    expect(relativeTime(daysFromNow(-3), NOW)).toBe("3 days ago");
    expect(relativeTime(daysFromNow(4), NOW)).toBe("in 4 days");
    expect(relativeTime(new Date(NOW.getTime() - 2 * 3_600_000).toISOString(), NOW)).toBe("2 hours ago");
    expect(relativeTime(new Date(NOW.getTime() + 5 * 60_000).toISOString(), NOW)).toBe("in 5 minutes");
    expect(relativeTime("not a date", NOW)).toBe("not a date");
  });
});

describe("previews", () => {
  it("summarises the account", () => {
    expect(accountPreview(user("admin"))).toMatch(/^Ada · admin · since .*Oct.*2026$/);
  });

  it("counts the tokens and says when one was last used", () => {
    expect(tokensPreview([], NOW)).toBe("No tokens yet");
    expect(tokensPreview([token()], NOW)).toBe("1 token · never used");
    expect(
      tokensPreview([token({ last_used_at: daysFromNow(-3) }), token({ id: "tok-2", last_used_at: daysFromNow(-1.2) })], NOW),
    ).toBe("2 tokens · last used yesterday");
  });

  it("counts the pending and expired invites", () => {
    expect(invitesPreview([], NOW)).toBe("No invites");
    expect(invitesPreview([invite(4)], NOW)).toBe("1 pending · expires in 4 days");
    expect(invitesPreview([invite(4), invite(6), invite(-2)], NOW)).toBe("2 pending · 1 expired");
  });

  it("counts the people and the admins", () => {
    expect(usersPreview([user("admin")])).toBe("1 person · 1 admin");
    expect(usersPreview([user("admin"), user("member", "Bob"), user("member", "Cy")])).toBe("3 people · 1 admin");
    expect(usersPreview([user("member", "Bob")])).toBe("1 person");
  });

  it("makes initials from a name", () => {
    expect(initials("Adrian Valente")).toBe("AV");
    expect(initials("Ada")).toBe("A");
    expect(initials("Jean Paul Sartre")).toBe("JS");
    expect(initials("  ")).toBe("?");
  });
});
