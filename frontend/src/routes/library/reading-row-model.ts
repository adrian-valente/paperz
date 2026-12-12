/**
 * The rules of an A5 reading-list row, kept apart from the components: the authors line, the
 * "exceptions only" status (slide 02, note 5) and the element ids the row and its list share.
 */

import type { PaperListItem } from "@/components/papers/use-papers";
import { substepNoun } from "@/routes/library/use-live-substeps";

/** Authors shown before "+N". */
const AUTHORS_SHOWN = 3;
/** Labels shown before "+N" on the meta line. */
export const LABELS_SHOWN = 2;

/** "Ze-Zi Zeng, Yu-Ke Zhao, Mu-Zhao Tian +7"; empty when the paper has no authors. */
export function authorsLine(authors: readonly { name: string }[], shown = AUTHORS_SHOWN): string {
  const names = authors.slice(0, shown).map((author) => author.name);
  const rest = authors.length - names.length;
  return rest > 0 ? `${names.join(", ")} +${rest}` : names.join(", ");
}

/** Whether the paper has a stored PDF the reader can open. */
export function hasPdf(item: Pick<PaperListItem, "pdf_status">): boolean {
  return item.pdf_status === "found" || item.pdf_status === "uploaded";
}

export type ExceptionTone = "live" | "waiting" | "amber" | "danger" | "muted";

export interface RowException {
  tone: ExceptionTone;
  text: string;
}

/**
 * The one unusual thing about a paper, or null when there is nothing to say (A5: a ready paper
 * with a PDF shows nothing). `substep` is the live analysis sub-step, when known.
 */
export function rowException(
  item: Pick<PaperListItem, "status" | "pdf_status">,
  substep: string | null = null,
): RowException | null {
  switch (item.status) {
    case "analyzing":
      return { tone: "live", text: substep === null ? "Analyzing" : `Analyzing · ${substepNoun(substep)}` };
    case "pdf_search":
      return { tone: "live", text: "Searching PDF" };
    case "resolving":
      return { tone: "live", text: "Resolving" };
    case "parsing":
      return { tone: "live", text: "Parsing PDF" };
    case "fetching_references":
      return { tone: "live", text: "Fetching references" };
    case "unprocessed":
      return { tone: "muted", text: "Reference" };
    case "queued":
      return { tone: "waiting", text: "Queued" };
    case "needs_pdf":
      return { tone: "amber", text: "Needs PDF" };
    case "failed":
      return { tone: "danger", text: "Failed" };
    case "ready":
      return hasPdf(item) ? null : { tone: "muted", text: "No PDF" };
  }
}

/** The id of a row's title (the row's accessible name). */
export function rowTitleId(paperId: string): string {
  return `reading-row-${paperId}-title`;
}

/** The id of a row's meta line (the row's description). */
export function rowMetaId(paperId: string): string {
  return `reading-row-${paperId}-meta`;
}
