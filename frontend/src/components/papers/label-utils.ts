/**
 * Pure helpers for label text and search (kept out of the component files so those only export
 * components): alias-aware matching for the pickers, and the tooltip lines of a paper-label
 * assignment.
 */

import type { LabelOut, PaperLabelOut } from "@/components/papers/use-paper-labels";

/** How long the paper page's remove-undo toast stays visible, in ms. */
export const UNDO_TOAST_MS = 6000;

/** A label matches the search when the query is contained in its name or any alias. */
export function labelMatches(label: LabelOut, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (q === "") return true;
  return (
    label.name.toLowerCase().includes(q) ||
    (label.aliases ?? []).some((alias) => alias.toLowerCase().includes(q))
  );
}

/** True when the query is exactly a name or alias of the label (so "create" is not offered). */
export function labelExactMatch(label: LabelOut, query: string): boolean {
  const q = query.trim().toLowerCase();
  return (
    q !== "" &&
    (label.name.toLowerCase() === q || (label.aliases ?? []).some((alias) => alias.toLowerCase() === q))
  );
}

/** The tooltip lines of one label assignment (also the chip's `title`). */
export function labelTooltip(label: PaperLabelOut): string {
  const lines = [
    label.source === "human" ? "Added by you (human rows are never changed by reprocessing)" : "Suggested by the LLM",
    label.confidence != null ? `Confidence ${(label.confidence * 100).toFixed(0)}%` : null,
    label.rationale,
    label.basis === "abstract"
      ? "Labelled from the title and abstract only (no PDF yet); redone from the full text once parsed"
      : null,
  ];
  return lines.filter((line): line is string => line != null && line !== "").join("\n");
}
