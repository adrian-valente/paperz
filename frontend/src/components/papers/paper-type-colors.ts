/**
 * Paper-type palette and the default paper types (design §6.5(a)). Node color in the graph
 * view and badge color on the paper page / library table both come from here, so a
 * type renders in the same color everywhere.
 *
 * The default types' summary field keys come from design §6.5(a); the API carries the actual
 * field definitions (label/description/order) on each `SummaryFieldOut`, so rendering never
 * depends on this list — it is used for the type override's and the type filters' options, and
 * for tests.
 */

import { fallbackTypeColor } from "@/components/papers/citation-type-colors";

export interface DefaultPaperType {
  key: string;
  name: string;
  /** Summary schema field keys of design §6.5(a), in order. */
  fields: readonly string[];
}

/** The default paper types of design §6.5(a), plus `experiment` (migration 0011). */
export const DEFAULT_PAPER_TYPES: readonly DefaultPaperType[] = [
  {
    key: "observation",
    name: "Observation / new data",
    fields: [
      "system_or_sample",
      "what_was_measured",
      "data_collection",
      "key_findings",
      "novelty",
      "data_availability",
      "caveats",
    ],
  },
  {
    key: "experiment",
    name: "Experiment",
    fields: [
      "hypothesis",
      "experimental_design",
      "system_or_sample",
      "measurements",
      "results",
      "verdict_on_hypothesis",
      "limitations",
      "data_availability",
    ],
  },
  {
    key: "method",
    name: "Method / tool / algorithm",
    fields: [
      "problem",
      "prior_limitations",
      "key_idea",
      "approach",
      "evaluation",
      "results",
      "limitations",
      "code_availability",
    ],
  },
  {
    key: "theory",
    name: "Theory / framework",
    fields: [
      "phenomena_addressed",
      "assumptions",
      "core_constructs",
      "predictions",
      "relation_to_prior_frameworks",
      "empirical_support",
    ],
  },
  {
    key: "proof",
    name: "Proof / formal result",
    fields: ["statement", "assumptions", "proof_technique", "significance", "generalizes_or_improves"],
  },
  {
    key: "review",
    name: "Review / survey",
    fields: ["scope", "organization", "consensus_points", "controversies", "open_questions", "key_references"],
  },
  {
    key: "opinion",
    name: "Opinion / perspective",
    fields: ["thesis", "arguments", "evidence_cited", "counterarguments_addressed", "recommendations"],
  },
];

/** Color per default paper-type key (hex). */
export const PAPER_TYPE_COLORS: Record<string, string> = {
  observation: "#0ea5e9",
  experiment: "#22c55e",
  method: "#8b5cf6",
  theory: "#14b8a6",
  proof: "#6366f1",
  review: "#f59e0b",
  opinion: "#ec4899",
};

/** The color of a paper-type key: the palette entry, or the deterministic fallback. */
export function paperTypeColor(key: string): string {
  return PAPER_TYPE_COLORS[key] ?? fallbackTypeColor(key);
}

/** Display label for a paper type: the API's `name` when present, else a humanized key. */
export function paperTypeLabel(key: string, name?: string | null): string {
  if (name != null && name !== "") return name;
  const words = key.split("_");
  return words
    .map((part, index) => (index === 0 ? part.charAt(0).toUpperCase() + part.slice(1) : part))
    .join(" ");
}
