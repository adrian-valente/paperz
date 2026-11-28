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
