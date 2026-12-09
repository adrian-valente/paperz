/**
 * Data hook for the local graph view: `GET /api/v1/graph/local` (design §9.2) via the generated
 * client. `scope=ego` with `center`+`hops` is the ego graph of one paper; `scope=library` is the
 * whole library.
 */

import { useQuery } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { unwrap } from "@/components/papers/use-papers";

type GraphScope = components["schemas"]["GraphScope"];
type LocalGraphResponse = components["schemas"]["LocalGraphResponse"];

export interface LocalGraphParams {
  scope: GraphScope;
  center?: string;
  hops: 1 | 2;
}

/** Query key factories for the graph view. */
const graphQueryKeys = {
  local: (params: LocalGraphParams) => ["graph", "local", params] as const,
};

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
