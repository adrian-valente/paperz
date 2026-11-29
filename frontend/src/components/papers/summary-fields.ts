/**
 * Pure helpers for rendering a type-directed summary field (design §6.5(b)); kept out of
 * `summary.tsx` so that file only exports components.
 */

import type { SummaryFieldOut } from "@/components/papers/use-papers";

/**
 * The list items of a summary field's value, or `null` when the value is a plain string.
 * List-typed fields (`type` "array"/"list"/"string[]") carry either a JSON array or
 * newline/bullet separated lines; both render as a `<ul>` on the paper page.
 */
export function summaryFieldItems(field: SummaryFieldOut): string[] | null {
  const value = field.value;
  if (value == null || value.trim() === "") return null;
  const type = field.type.toLowerCase();
  if (type !== "array" && type !== "list" && type !== "string[]") return null;
  const trimmed = value.trim();
  if (trimmed.startsWith("[")) {
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (Array.isArray(parsed)) return parsed.map((item) => String(item));
    } catch {
      // not JSON — fall through to line splitting
    }
  }
  const lines = value
    .split("\n")
    .map((line) => line.replace(/^\s*[-*•]\s*/, "").trim())
    .filter((line) => line !== "");
  if (lines.length > 1) return lines;
  return [trimmed];
}

/** A summary field value as the paper page renders it: text, a list, or labelled entries (a
 * JSON object such as a method paper's `evaluation: {metrics, datasets, baselines}`). */
export type SummaryValue =
  | { kind: "empty" }
  | { kind: "text"; text: string }
  | { kind: "list"; items: SummaryValue[] }
  | { kind: "record"; entries: { key: string; label: string; value: SummaryValue }[] };

/** `"prior_limitations"` → `"Prior limitations"`. */
export function humanizeKey(key: string): string {
  const words = key.replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function fromJson(value: unknown): SummaryValue {
  if (value === null || value === undefined) return { kind: "empty" };
  if (Array.isArray(value)) {
    const items = value.map(fromJson).filter((item) => item.kind !== "empty");
    return items.length === 0 ? { kind: "empty" } : { kind: "list", items };
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).map(([key, inner]) => ({
      key,
      label: humanizeKey(key),
      value: fromJson(inner),
    }));
    return entries.length === 0 ? { kind: "empty" } : { kind: "record", entries };
  }
  const text = String(value).trim();
  return text === "" ? { kind: "empty" } : { kind: "text", text };
}

/**
 * Structured view of a summary field. The API serializes non-string field values (lists,
 * objects, lists of objects) as compact JSON, whatever the schema's declared type; those are
 * parsed back so they render as lists and labelled entries instead of raw JSON. Plain strings
 * stay text, except list-typed fields written as newline/bullet lines (see
 * {@link summaryFieldItems}).
 */
export function parseSummaryValue(field: SummaryFieldOut): SummaryValue {
  const value = field.value;
  if (value == null || value.trim() === "") return { kind: "empty" };
  const trimmed = value.trim();
  if (trimmed.startsWith("[") || trimmed.startsWith("{")) {
    try {
      return fromJson(JSON.parse(trimmed));
    } catch {
      // not JSON — treat as text below
    }
  }
  const items = summaryFieldItems(field);
  if (items != null && items.length > 1) {
    return { kind: "list", items: items.map((text) => ({ kind: "text", text })) };
  }
  return { kind: "text", text: items != null ? (items[0] ?? trimmed) : value };
}
