/**
 * Display helpers of the settings page: dates, relative times and the one-line previews of the
 * collapsed rows ("1 token · last used yesterday"). `now` is injectable so tests run on a frozen
 * clock.
 */

import type { ApiTokenMeta, Invite, User } from "@/api/auth-api";

/** ISO datetime → "27 Oct 2026" (the user's locale); the raw value when unparseable. */
export function formatDay(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

/** ISO datetime → "yesterday", "3 days ago", "in 4 days", "in 5 hours"; the raw value when unparseable. */
export function relativeTime(iso: string, now: Date = new Date()): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return iso;
  const seconds = Math.round((then - now.getTime()) / 1000);
  const abs = Math.abs(seconds);
  const format = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  if (abs < 60) return format.format(0, "second");
  if (abs < 3600) return format.format(Math.round(seconds / 60), "minute");
  if (abs < 86_400) return format.format(Math.round(seconds / 3600), "hour");
  const days = Math.round(seconds / 86_400);
  if (Math.abs(days) < 30) return format.format(days, "day");
  if (Math.abs(days) < 365) return format.format(Math.round(days / 30), "month");
  return format.format(Math.round(days / 365), "year");
}

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function roleLabel(role: User["role"]): string {
  return role === "admin" ? "Admin" : "Member";
}

/** "Adrian Valente · admin · since 27 Oct 2026". */
export function accountPreview(user: User): string {
  return `${user.name} · ${user.role} · since ${formatDay(user.created_at)}`;
}

/** "No tokens yet", "1 token · never used", "2 tokens · last used yesterday". */
export function tokensPreview(tokens: readonly ApiTokenMeta[], now: Date = new Date()): string {
  if (tokens.length === 0) return "No tokens yet";
  let lastUsed: string | null = null;
  for (const token of tokens) {
    if (token.last_used_at !== null && (lastUsed === null || token.last_used_at > lastUsed)) lastUsed = token.last_used_at;
  }
  return `${plural(tokens.length, "token")} · ${lastUsed === null ? "never used" : `last used ${relativeTime(lastUsed, now)}`}`;
}

export function inviteExpired(invite: Invite, now: Date = new Date()): boolean {
  return new Date(invite.expires_at).getTime() <= now.getTime();
}

/** "No invites", "1 pending · expires in 4 days", "2 pending · 1 expired". */
export function invitesPreview(invites: readonly Invite[], now: Date = new Date()): string {
  if (invites.length === 0) return "No invites";
  const pending = invites.filter((invite) => !inviteExpired(invite, now));
  const expired = invites.length - pending.length;
  const parts: string[] = [`${pending.length} pending`];
  if (pending.length === 1 && pending[0] !== undefined) parts.push(`expires ${relativeTime(pending[0].expires_at, now)}`);
  if (expired > 0) parts.push(`${expired} expired`);
  return parts.join(" · ");
}

/** "1 person", "3 people · 1 admin". */
export function usersPreview(users: readonly User[]): string {
  const admins = users.filter((user) => user.role === "admin").length;
  const people = plural(users.length, "person", "people");
  return admins > 0 ? `${people} · ${plural(admins, "admin")}` : people;
}

/** "AV" for "Adrian Valente", "A" for "Ada". */
export function initials(name: string): string {
  const letters = name
    .trim()
    .split(/\s+/)
    .filter((part) => part !== "")
    .map((part) => part[0]?.toUpperCase() ?? "");
  return (letters.length > 1 ? `${letters[0] ?? ""}${letters[letters.length - 1] ?? ""}` : (letters[0] ?? "")) || "?";
}
