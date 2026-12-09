/**
 * Data for Activity's Usage view (sprint 5 S2): `GET /usage/sources?group=source&from=&to=`, the
 * external metadata APIs per source (requests, cache hits, errors, rate limits, mean latency,
 * the days of the range and the breaker state). Admin only, like `GET /admin/usage`; errors are
 * `AdminApiError`s so a 403 renders the "not allowed" panel. The key sits under the admin
 * prefix next to `adminKeys.usage` (the LLM side of the same view).
 */

import { useQuery } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { AdminApiError, apiErrorMessage } from "@/components/admin/use-admin";
import type { UsageRange } from "@/components/admin/usage-range";
import { api } from "@/lib/api";

export type SourceUsageResponse = components["schemas"]["SourceUsageResponse"];
export type SourceUsageBucket = components["schemas"]["SourceUsageBucket"];
export type SourceUsageDay = components["schemas"]["SourceUsageDay"];
export type SourceOutcomeCounts = components["schemas"]["SourceOutcomeCounts"];

export const sourceUsageKey = (range: UsageRange) => ["admin", "usage", "sources", range] as const;

export function useSourceUsage(range: UsageRange) {
  return useQuery({
    queryKey: sourceUsageKey(range),
    queryFn: async (): Promise<SourceUsageResponse> => {
      const { data, error, response } = await api.GET("/api/v1/usage/sources", {
        params: { query: { group: "source", from: range.from ?? undefined, to: range.to ?? undefined } },
      });
      if (error !== undefined || data === undefined) {
        throw new AdminApiError(
          apiErrorMessage(error, `Could not load the API usage (HTTP ${response.status}).`),
          response.status,
        );
      }
      return data;
    },
  });
}
