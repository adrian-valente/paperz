/**
 * Data hook for the local graph view: `GET /api/v1/graph/local` (design §9.2) via the generated
 * client. `scope=ego` with `center`+`hops` is the ego graph of one paper; `scope=library` is the
 * whole library. Query keys live here (not in `lib/query-keys.ts`, which is not T24's lane).
 */

import { useQuery } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { ApiRequestError } from "@/components/papers/use-papers";

export type GraphScope = components["schemas"]["GraphScope"];
export type LocalGraphResponse = components["schemas"]["LocalGraphResponse"];

export interface LocalGraphParams {
  scope: GraphScope;
  center?: string;
  hops: 1 | 2;
}

/** Query key factories for the graph view. */
export const graphQueryKeys = {
  local: (params: LocalGraphParams) => ["graph", "local", params] as const,
};

async function unwrap<T>(result: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data, error, response } = await result;
  if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
  return data;
}

/** `GET /api/v1/graph/local?scope=…&center=…&hops=…`. */
export function useLocalGraph(params: LocalGraphParams) {
  return useQuery({
    queryKey: graphQueryKeys.local(params),
    queryFn: () =>
      unwrap<LocalGraphResponse>(
        api.GET("/api/v1/graph/local", {
          params: {
            query: {
              scope: params.scope,
              center: params.scope === "ego" ? (params.center ?? null) : null,
              hops: params.hops,
            },
          },
        }),
      ),
  });
}
