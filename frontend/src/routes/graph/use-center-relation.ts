/**
 * How the selected paper relates to the ego centre, for the sheet's "How BERT cites it" block
 * (slide 06): the citation types come from the graph edge (no request); the first citation
 * context comes from the centre's citations (`GET /papers/{centre}/citations`, out for its
 * references, in for the papers citing it), under the same query key as the paper page's
 * References and Cited-by lists, so it is usually cached already.
 */

import { useQuery } from "@tanstack/react-query";

import {
  CITATIONS_PAGE_SIZE,
  unwrap,
  type CitationDirection,
  type CitationsResponse,
} from "@/components/papers/use-papers";
import type { GraphEdge } from "@/graph/mapping";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export interface CenterRelation {
  /** `reference`: the centre cites the paper; `citing`: the paper cites the centre. */
  kind: "reference" | "citing";
  /** Citation type keys of the edge (empty: not classified yet). */
  types: readonly string[];
}

/** The edge between the centre and `nodeId`, if any (the centre's own edge first). */
export function centerRelation(
  edges: readonly GraphEdge[],
  centerId: string | null,
  nodeId: string,
): CenterRelation | null {
  if (centerId == null || centerId === nodeId) return null;
  const reference = edges.find((edge) => edge.source === centerId && edge.target === nodeId);
  if (reference != null) return { kind: "reference", types: reference.types ?? [] };
  const citing = edges.find((edge) => edge.source === nodeId && edge.target === centerId);
  if (citing != null) return { kind: "citing", types: citing.types ?? [] };
  return null;
}

export interface RelationContext {
  sentence: string;
  page: number | null;
  /** The paper whose PDF contains the sentence (the citing one). */
  paperId: string;
}

/** The first citation context of the centre ↔ node edge, or null (none, or still loading). */
export function useRelationContext(
  centerId: string | null,
  nodeId: string,
  relation: CenterRelation | null,
): { context: RelationContext | null; isPending: boolean } {
  const direction: CitationDirection = relation?.kind === "citing" ? "in" : "out";
  const query = useQuery({
    queryKey: queryKeys.papers.citations(centerId ?? "none", direction),
    queryFn: () =>
      unwrap<CitationsResponse>(
        api.GET("/api/v1/papers/{paper_id}/citations", {
          params: { path: { paper_id: centerId ?? "" }, query: { direction, limit: CITATIONS_PAGE_SIZE } },
        }),
      ),
    enabled: centerId != null && relation != null,
  });
  if (relation == null || centerId == null) return { context: null, isPending: false };
  const edge = query.data?.items.find((item) =>
    relation.kind === "reference" ? item.cited?.id === nodeId : item.citing.id === nodeId,
  );
  const detail = edge?.context_details?.[0];
  const sentence = detail?.sentence ?? edge?.contexts?.[0] ?? null;
  return {
    context:
      sentence != null && sentence !== ""
        ? { sentence, page: detail?.page ?? null, paperId: relation.kind === "reference" ? centerId : nodeId }
        : null,
    isPending: query.isPending,
  };
}
