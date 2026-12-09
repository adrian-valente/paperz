// Real content for the mockups, from the owner's live library export (2026-12-07).
// The export itself is not committed; set SAMPLE_DATA to its path if it is not at the default
// location (../paperz-worktrees/_orchestration/design/sample_data.json next to the repo; not committed).
//
//   import { sample, bert, freehand, esc, authorsShort, METHOD_FIELDS } from "../_shared/sample.mjs";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const path =
  process.env.SAMPLE_DATA ?? resolve(here, "../../../../../paperz-worktrees/_orchestration/design/sample_data.json");

export const sample = JSON.parse(readFileSync(path, "utf8"));

/** counts: { papers_total: 10195, library_resolved: 452, citations: 19740, labels: 111 } */
export const counts = sample.counts;
export const paperTypes = sample.paper_types; // [{key, name}] x7
export const citationTypes = sample.citation_types; // [{key, name}] x7
export const labelPools = sample.label_pools; // [{pool, sample_labels[]}] Topics, Methods, My labels
/**
 * Rows of the export that do not ship (the library owner's own papers), by position: each is
 * replaced by a well-known public paper of the same kind; type, seed, status and day added stay.
 */
const STAND_INS = new Map([
  [9, {
    title: "Learning long-term dependencies with gradient descent is difficult",
    year: 1994,
    venue: "IEEE Transactions on Neural Networks",
    authors3: ["Y. Bengio", "P. Simard", "P. Frasconi"],
    n_authors: 3,
  }],
]);
export const library = sample.library_sample.map((row, i) => (STAND_INS.has(i) ? { ...row, ...STAND_INS.get(i) } : row)); // 30 rows

export const bert = sample.paper_pages.find((p) => p.citation_key === "devlin2019bert");
export const freehand = sample.paper_pages.find((p) => p.citation_key === "zeng2026freehand");

/** Order of the summary fields for method papers (frontend paper-type-colors.ts). */
export const METHOD_FIELDS = [
  ["problem", "Problem"],
  ["prior_limitations", "Prior limitations"],
  ["key_idea", "Key idea"],
  ["approach", "Approach"],
  ["evaluation", "Evaluation"],
  ["results", "Results"],
  ["limitations", "Limitations"],
  ["code_availability", "Code availability"],
];

/**
 * Freehand has 30 references, 21 resolved: 9 are unresolved. The export only carries resolved
 * references, so these raw strings are ILLUSTRATIVE stand-ins of the kind the product shows for
 * unresolved references (R1/R6: raw title, authors · year · venue, link = raw URL or a Google
 * Scholar search). Say so in the slide footnote when you show them.
 */
export const freehandUnresolved = [
  {
    raw_title: "The Bitter Lesson",
    raw_authors: "R. Sutton",
    raw_year: 2019,
    raw_venue: null,
    raw_url: "http://www.incompleteideas.net/IncIdeas/BitterLesson.html",
    raw: "[1] R. Sutton. The Bitter Lesson. http://www.incompleteideas.net/IncIdeas/BitterLesson.html, 2019.",
  },
  {
    raw_title: "Claude Code: agentic coding in your terminal",
    raw_authors: "Anthropic",
    raw_year: 2025,
    raw_venue: null,
    raw_url: "https://docs.anthropic.com/en/docs/claude-code",
    raw: "[5] Anthropic. Claude Code: agentic coding in your terminal. https://docs.anthropic.com/en/docs/claude-code, 2025.",
  },
  {
    raw_title: "Codex CLI",
    raw_authors: "OpenAI",
    raw_year: 2025,
    raw_venue: "GitHub repository",
    raw_url: "https://github.com/openai/codex",
    raw: "[6] OpenAI. Codex CLI. GitHub repository, https://github.com/openai/codex, 2025.",
  },
  {
    raw_title: "Terminus 2: the Terminal-Bench reference agent",
    raw_authors: "Terminal-Bench Team",
    raw_year: 2025,
    raw_venue: null,
    raw_url: null,
    raw: "[8] Terminal-Bench Team. Terminus 2: the Terminal-Bench reference agent, 2025.",
  },
];
export const FREEHAND_UNRESOLVED_COUNT = freehand.n_refs - freehand.n_refs_linked; // 9
export const BERT_UNRESOLVED_COUNT = bert.n_refs - bert.n_refs_linked; // 4

/** HTML-escape a string for interpolation into static HTML. */
export function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/** "A, B, C +N" (or "A, B, C et al.") from a list of names. */
export function authorsShort(names, n = 3, total = names.length, style = "plus") {
  const head = names.slice(0, n).join(", ");
  if (total <= n) return head;
  return style === "etal" ? `${head} et al.` : `${head} +${total - n}`;
}

/** Truncate on a word boundary with an ellipsis. */
export function clip(text, max) {
  const s = String(text ?? "");
  if (s.length <= max) return s;
  return s.slice(0, s.lastIndexOf(" ", max)).replace(/[,;:.]$/, "") + "…";
}
