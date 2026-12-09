/**
 * The date range of the usage views and the days their charts span (sprint 5 S2). Both usage
 * endpoints (`GET /admin/usage`, `GET /usage/sources`) take UTC days, `from` inclusive and `to`
 * exclusive, as `YYYY-MM-DD`; a `null` side is unbounded. Pure functions, no React.
 */

export type UsageRangePreset = "7d" | "30d" | "custom";

export interface UsageRange {
  /** Inclusive first UTC day, `YYYY-MM-DD`; `null`: unbounded. */
  from: string | null;
  /** Exclusive last UTC day, `YYYY-MM-DD`; `null`: unbounded. */
  to: string | null;
}

export const USAGE_RANGE_PRESETS: ReadonlyArray<{ value: UsageRangePreset; label: string }> = [
  { value: "7d", label: "Last 7 days" },
  { value: "30d", label: "Last 30 days" },
  { value: "custom", label: "Custom" },
];

const DAY_MS = 86_400_000;

/** The most days a chart draws: a long custom range keeps its latest year. */
export const MAX_CHART_DAYS = 366;

/** The UTC day of an instant, `YYYY-MM-DD`. */
export function utcDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

/** `day` moved by `n` days (negative: earlier). */
export function addDays(day: string, n: number): string {
  return utcDay(Date.parse(`${day}T00:00:00Z`) + n * DAY_MS);
}

function isDay(value: string | null): value is string {
  return value !== null && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(`${value}T00:00:00Z`));
}

/** The last 7 or 30 UTC days, today included. */
export function presetRange(preset: Exclude<UsageRangePreset, "custom">, now: number): UsageRange {
  const today = utcDay(now);
  const span = preset === "7d" ? 7 : 30;
  return { from: addDays(today, -(span - 1)), to: addDays(today, 1) };
}

/** The range of a preset, or the custom bounds (empty or malformed inputs read as unbounded). */
export function resolveRange(preset: UsageRangePreset, custom: UsageRange, now: number): UsageRange {
  if (preset !== "custom") return presetRange(preset, now);
  return { from: isDay(custom.from) ? custom.from : null, to: isDay(custom.to) ? custom.to : null };
}

/** A bounded range whose end is not after its start (the API answers 422). */
export function isEmptyRange(range: UsageRange): boolean {
  return range.from !== null && range.to !== null && range.to <= range.from;
}

/**
 * The days a per-day chart spans, oldest first: every day of the range when it is bounded, else
 * from the earliest to the latest day with data on the open side(s). At most
 * {@link MAX_CHART_DAYS} (the latest ones).
 */
export function chartDays(range: UsageRange, dataDays: readonly string[]): string[] {
  const sorted = dataDays.filter((day) => isDay(day)).sort();
  const first = range.from ?? sorted[0];
  const lastExclusive = range.to ?? (sorted.length > 0 ? addDays(sorted[sorted.length - 1]!, 1) : undefined);
  if (first === undefined || lastExclusive === undefined || lastExclusive <= first) return [];
  const start = Date.parse(`${first}T00:00:00Z`);
  const end = Date.parse(`${lastExclusive}T00:00:00Z`);
  const count = Math.round((end - start) / DAY_MS);
  const skip = Math.max(0, count - MAX_CHART_DAYS);
  const days: string[] = [];
  for (let index = skip; index < count; index += 1) days.push(utcDay(start + index * DAY_MS));
  return days;
}

const SHORT_DAY = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", timeZone: "UTC" });

/** `5 Dec` for `2026-12-05` (the UTC day, whatever the browser's zone). */
export function shortDay(day: string): string {
  const ms = Date.parse(`${day}T00:00:00Z`);
  return Number.isNaN(ms) ? day : SHORT_DAY.format(ms);
}

/**
 * The range as words, after "No LLM calls": `in the last 7 days`, `from 1 Dec to 7 Dec`
 * (the inclusive last day), `since 1 Dec`, `before 8 Dec`, or `yet` for all time.
 */
export function rangePhrase(preset: UsageRangePreset, range: UsageRange): string {
  if (preset === "7d") return "in the last 7 days";
  if (preset === "30d") return "in the last 30 days";
  if (range.from !== null && range.to !== null) return `from ${shortDay(range.from)} to ${shortDay(addDays(range.to, -1))}`;
  if (range.from !== null) return `since ${shortDay(range.from)}`;
  if (range.to !== null) return `before ${shortDay(range.to)}`;
  return "yet";
}
