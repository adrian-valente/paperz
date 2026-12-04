/**
 * Search params of the reader (`/papers/$paperId/read?page=N&q=<passage>&annotation=<id>`).
 * Validated here so the frozen route table stays typed. Created by T39; T43 owns this file
 * (T47 reads `annotation`).
 */

export interface ReaderSearch {
  /** 1-based page to scroll to. */
  page?: number;
  /** Passage text to flash on `page` (from a search result or a citation context). */
  q?: string;
  /** Annotation to scroll to and select. */
  annotation?: string;
}

function positiveInt(value: unknown): number | undefined {
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  return Number.isInteger(n) && n >= 1 ? n : undefined;
}

function nonEmpty(value: unknown): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

export function validateReaderSearch(search: Record<string, unknown>): ReaderSearch {
  return {
    page: positiveInt(search.page),
    q: nonEmpty(search.q),
    annotation: nonEmpty(search.annotation),
  };
}
