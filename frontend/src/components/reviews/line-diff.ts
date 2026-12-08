/**
 * Scaled line-based diff for the review revision view. Review pages can be thousands of lines
 * (a full rebuild of a large label), so the plain O(n*m) LCS table is not safe on its own —
 * this module:
 *
 * 1. strips the common prefix and suffix lines first (the typical incremental diff becomes
 *    O(n + m)), and
 * 2. only builds the LCS table when `n*m` stays under {@link MAX_LCS_CELLS}; above that it falls
 *    back to a linear line-set (multiset) diff and reports `simplified: true`, so `DiffView` can
 *    show a notice instead of freezing the tab.
 *
 * The result shape matches `admin/diff.ts`'s `DiffLine` so the renderer is unchanged.
 */

export type DiffLineKind = "add" | "remove" | "same";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
}

export interface ReviewDiff {
  lines: DiffLine[];
  /** True when the exact LCS was skipped (input too large) and a line-set diff was used. */
  simplified: boolean;
}

/** Max LCS table cells (n*m) before falling back to the line-set diff: 2000 x 2000. */
export const MAX_LCS_CELLS = 4_000_000;

/** Exact LCS over line arrays (same algorithm as `admin/diff.ts`, array-based). */
function lcsDiff(a: string[], b: string[]): DiffLine[] {
  const n = a.length;
  const m = b.length;
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[i]![j] = a[i] === b[j] ? (dp[i + 1]?.[j + 1] ?? 0) + 1 : Math.max(dp[i + 1]?.[j] ?? 0, dp[i]?.[j + 1] ?? 0);
    }
  }
  const lines: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      lines.push({ kind: "same", text: a[i] ?? "" });
      i += 1;
      j += 1;
    } else if ((dp[i + 1]?.[j] ?? 0) >= (dp[i]?.[j + 1] ?? 0)) {
      lines.push({ kind: "remove", text: a[i] ?? "" });
      i += 1;
    } else {
      lines.push({ kind: "add", text: b[j] ?? "" });
      j += 1;
    }
  }
  while (i < n) {
    lines.push({ kind: "remove", text: a[i] ?? "" });
    i += 1;
  }
  while (j < m) {
    lines.push({ kind: "add", text: b[j] ?? "" });
    j += 1;
  }
  return lines;
}

/**
 * Linear fallback for oversized middles: multiset matching — lines present in both (by count)
 * are "same", the rest are removes (in `a` order) then adds (in `b` order). Not an LCS, but
 * O(n + m) and still shows exactly which lines are only in one side.
 */
function setDiff(a: string[], b: string[]): DiffLine[] {
  const remainingB = new Map<string, number>();
  for (const line of b) remainingB.set(line, (remainingB.get(line) ?? 0) + 1);
  const lines: DiffLine[] = [];
  for (const line of a) {
    const count = remainingB.get(line) ?? 0;
    if (count > 0) {
      remainingB.set(line, count - 1);
      lines.push({ kind: "same", text: line });
    } else {
      lines.push({ kind: "remove", text: line });
    }
  }
  const remainingA = new Map<string, number>();
  for (const line of a) remainingA.set(line, (remainingA.get(line) ?? 0) + 1);
  for (const line of b) {
    const count = remainingA.get(line) ?? 0;
    if (count > 0) {
      remainingA.set(line, count - 1);
    } else {
      lines.push({ kind: "add", text: line });
    }
  }
  return lines;
}

/** Diff two texts line-wise, scaled as described above. `""` is no lines, not one empty line. */
export function reviewDiff(before: string, after: string): ReviewDiff {
  const a = before === "" ? [] : before.split("\n");
  const b = after === "" ? [] : after.split("\n");
  // Common prefix / suffix (the suffix loop respects the prefix: endA/endB stay above start).
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start += 1;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA -= 1;
    endB -= 1;
  }
  const prefix: DiffLine[] = a.slice(0, start).map((text) => ({ kind: "same", text }));
  const suffix: DiffLine[] = a.slice(endA).map((text) => ({ kind: "same", text }));
  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  if (midA.length === 0 && midB.length === 0) {
    return { lines: prefix, simplified: false };
  }
  if (midA.length * midB.length > MAX_LCS_CELLS) {
    return { lines: [...prefix, ...setDiff(midA, midB), ...suffix], simplified: true };
  }
  return { lines: [...prefix, ...lcsDiff(midA, midB), ...suffix], simplified: false };
}

// --------------------------------------------------------------------------- folding

/** Unchanged lines kept on each side of a change. */
const CONTEXT = 2;
/** Shorter unchanged runs stay unfolded. */
const MIN_FOLD = 4;

export type DiffRow = { kind: "line"; line: DiffLine } | { kind: "fold"; start: number; lines: DiffLine[] };

/** The rows to show: changed lines with their context, longer unchanged runs folded (pure). */
export function foldUnchanged(lines: readonly DiffLine[], context = CONTEXT, minFold = MIN_FOLD): DiffRow[] {
  const changed = lines.map((line) => line.kind !== "same");
  if (!changed.some(Boolean)) return lines.map((line) => ({ kind: "line", line }));
  const near = lines.map((_, index) => {
    for (let offset = -context; offset <= context; offset += 1) if (changed[index + offset] === true) return true;
    return false;
  });
  const rows: DiffRow[] = [];
  let index = 0;
  while (index < lines.length) {
    if (near[index] === true) {
      rows.push({ kind: "line", line: lines[index]! });
      index += 1;
      continue;
    }
    let end = index;
    while (end < lines.length && near[end] !== true) end += 1;
    const run = lines.slice(index, end);
    if (run.length >= minFold) rows.push({ kind: "fold", start: index, lines: run });
    else for (const line of run) rows.push({ kind: "line", line });
    index = end;
  }
  return rows;
}
