/**
 * R4: the labels of **every active pool** in one query, for the Library's label filter
 * combobox (which no longer needs a pool select). Each entry pairs the label with its pool,
 * so the combobox can show the pool name next to each label. Keyed under `["labels", …]` so
 * the SSE `label.created` / label-change events invalidate it like the other label queries.
 *
 * Fetches `GET /api/v1/label-pools/{pool_id}/labels` per active pool (there is no all-pools
 * labels endpoint; that route returns the whole pool unpaginated).
 */

import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { unwrap } from "@/components/papers/use-papers";
import type {
  LabelListResponse,
  LabelOut,
  LabelPoolOut,
} from "@/components/papers/use-paper-labels";
import { useLabelPools } from "@/components/papers/use-paper-labels";

export interface PoolLabelEntry {
  label: LabelOut;
  pool: LabelPoolOut;
}

async function fetchPoolLabels(poolId: string): Promise<LabelOut[]> {
  const body: LabelListResponse = await unwrap(
    api.GET("/api/v1/label-pools/{pool_id}/labels", {
      params: { path: { pool_id: poolId } },
    }),
  );
  return body.items;
}

/** The labels of every non-archived pool, each with its pool, ordered by pool then label name.
 * `enabled: false` skips the per-pool requests (the library names a filtered label with it, and
 * only needs it then). */
export function useAllPoolLabels({ enabled = true }: { enabled?: boolean } = {}) {
  const poolsQuery = useLabelPools();
  const activePools = useMemo(
    () =>
      (poolsQuery.data?.items ?? [])
        .filter((pool) => pool.archived_at == null)
        .sort((a, b) => a.name.localeCompare(b.name)),
    [poolsQuery.data],
  );
  const poolKey = activePools.map((pool) => pool.id).join(",");
  return useQuery({
    queryKey: ["labels", "library-all-pool-labels", poolKey],
    queryFn: async (): Promise<PoolLabelEntry[]> => {
      const entries = await Promise.all(
        activePools.map(async (pool) => {
          const labels = await fetchPoolLabels(pool.id);
          return labels
            .filter((label) => label.merged_into == null)
            .map((label) => ({ label, pool }));
        }),
      );
      return entries
        .flat()
        .sort(
          (a, b) =>
            a.pool.name.localeCompare(b.pool.name) || a.label.name.localeCompare(b.label.name),
        );
    },
    enabled: enabled && poolsQuery.data !== undefined,
  });
}
