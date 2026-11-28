/**
 * Minimal line-based diff (LCS over lines) for the admin version-history views. Prompt templates
 * and taxonomy JSON are at most a few hundred lines, so the O(n*m) table is fine and keeps the
 * implementation dependency-free and deterministic.
 */

export type DiffLineKind = "add" | "remove" | "same";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
}

export function diffLines(before: string, after: string): DiffLine[] {
  // "" is no lines, not one empty line.
  const a = before === "" ? [] : before.split("\n");
  const b = after === "" ? [] : after.split("\n");
  // LCS lengths table.
  const n = a.length;
  const m = b.length;
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      const ai = a[i] ?? "";
      const bj = b[j] ?? "";
      dp[i]![j] = ai === bj ? (dp[i + 1]?.[j + 1] ?? 0) + 1 : Math.max(dp[i + 1]?.[j] ?? 0, dp[i]?.[j + 1] ?? 0);
    }
  }
  const lines: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    const ai = a[i] ?? "";
    const bj = b[j] ?? "";
    if (ai === bj) {
      lines.push({ kind: "same", text: ai });
      i++;
      j++;
    } else if ((dp[i + 1]?.[j] ?? 0) >= (dp[i]?.[j + 1] ?? 0)) {
      lines.push({ kind: "remove", text: ai });
      i++;
    } else {
      lines.push({ kind: "add", text: bj });
      j++;
    }
  }
  while (i < n) {
    lines.push({ kind: "remove", text: a[i] ?? "" });
    i++;
  }
  while (j < m) {
    lines.push({ kind: "add", text: b[j] ?? "" });
    j++;
  }
  return lines;
}

/** True when the two texts differ (used to label "no changes" in the history view). */
export function hasChanges(before: string, after: string): boolean {
  return before !== after;
}
