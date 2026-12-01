/**
 * Deterministic per-pool color for label chips (paper page, library column, pickers), derived
 * from the pool id so a label's chip keeps its color across views without a lookup table.
 */

export function poolColor(poolId: string): string {
  let hash = 0;
  for (let index = 0; index < poolId.length; index += 1) {
    hash = (hash * 31 + poolId.charCodeAt(index)) >>> 0;
  }
  return `hsl(${hash % 360} 60% 42%)`;
}
