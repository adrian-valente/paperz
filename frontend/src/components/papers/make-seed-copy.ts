/** The words of "Make seed" (follow-up F1), kept apart from the component (fast refresh). */

/** What confirming does, with the server's count of unprocessed references. */
export function makeSeedConsequence(unprocessed: number): string {
  if (unprocessed === 0) {
    return "It is processed like a paper you add. Its references are already processed, and outputs already up to date are not recomputed.";
  }
  const references = unprocessed === 1 ? "unprocessed reference" : "unprocessed references";
  return `Its ${unprocessed} ${references} will be processed at depth 1, like a paper you add; outputs already up to date are not recomputed.`;
}
