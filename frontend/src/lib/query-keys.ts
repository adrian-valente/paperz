/**
 * TanStack Query key factories. One place owns the key structure so SSE invalidation
 * (`lib/events.ts`) and the pages agree on prefixes: invalidating `queryKeys.papers.all`
 * refetches every list and detail under `["papers"]`.
 */

export const queryKeys = {
  session: () => ["auth", "session"] as const,
  setupRequired: () => ["auth", "setup-required"] as const,
  invite: (token: string) => ["auth", "invite", token] as const,
  invites: () => ["auth", "invites"] as const,
  tokens: () => ["auth", "tokens"] as const,
  users: () => ["users"] as const,
  papers: {
    all: ["papers"] as const,
    lists: () => ["papers", "list"] as const,
    list: (filters: Record<string, unknown>) => ["papers", "list", filters] as const,
    detail: (paperId: string) => ["papers", "detail", paperId] as const,
    citations: (paperId: string, direction: string) =>
      ["papers", "citations", paperId, direction] as const,
    /** The caller's private human note on the paper (design §4.6). */
    notes: (paperId: string) => ["papers", "notes", paperId] as const,
    /** `GET /papers/{paper_id}/deletion-impact` — the delete confirm dialog's content. */
    deletionImpact: (paperId: string) => ["papers", "deletion-impact", paperId] as const,
    /** Library preset and per-label counts; refreshed with every paper event. */
    counts: () => ["papers", "counts"] as const,
  },
  queue: () => ["queue"] as const,
  /** Source circuit-breaker state (events of type `source.paused`). */
  sources: () => ["sources"] as const,
  /** The label vocabulary and the recently-created feed (design §4.5, §9.5). */
  labels: {
    all: ["labels"] as const,
    list: (params: Record<string, unknown>) => ["labels", "list", params] as const,
    detail: (labelId: string) => ["labels", "detail", labelId] as const,
    recent: () => ["labels", "recent"] as const,
  },
  /** The labelling settings (`GET/PATCH /labelling`): guidance, budget, version, coverage. */
  labelling: () => ["labelling"] as const,
  /** Live review pages, their revisions and the review build status (design §6.8). */
  reviews: {
    page: (labelId: string) => ["reviews", "page", labelId] as const,
    revisions: (labelId: string) => ["reviews", "revisions", labelId] as const,
    status: () => ["reviews", "status"] as const,
  },
  /** A paper's PDF annotations (design §4.6, §9.3). */
  annotations: {
    all: ["annotations"] as const,
    paper: (paperId: string) => ["annotations", "paper", paperId] as const,
  },
  /** Hybrid search results (design §7); `params` are the request's query params. */
  search: {
    all: ["search"] as const,
    results: (params: Record<string, unknown>) => ["search", "results", params] as const,
  },
  /** Chat conversations (sprint 7): lists per filter, details per conversation. */
  chat: {
    all: ["chat"] as const,
    conversations: (params: Record<string, unknown>) => ["chat", "conversations", params] as const,
    detail: (conversationId: string) => ["chat", "detail", conversationId] as const,
  },
};
