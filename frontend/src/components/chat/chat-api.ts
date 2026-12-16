/**
 * Data hooks for chat (sprint 7): conversations, their detail, and the mutations. Every call
 * goes through `api` from `@/lib/api` (CSRF + 401 handling) and every cache entry uses a key from
 * `queryKeys.chat`, so sending a turn, deciding a proposal or deleting a conversation refreshes
 * the panel and the Chat page alike.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { ApiRequestError, unwrap } from "@/components/papers/use-papers";
import { queryKeys } from "@/lib/query-keys";

export type ChatConversationOut = components["schemas"]["ChatConversationOut"];
export type ChatConversationDetail = components["schemas"]["ChatConversationDetail"];
export type ChatConversationListResponse = components["schemas"]["ChatConversationListResponse"];
export type ChatMessageOut = components["schemas"]["ChatMessageOut"];
export type ChatProposalOut = components["schemas"]["ChatProposalOut"];
export type ChatProposalDecision = components["schemas"]["ChatProposalDecision"];
export type ChatCitationOut = components["schemas"]["ChatCitationOut"];
export type ToolActivityOut = components["schemas"]["ToolActivityOut"];
export type ChatScope = components["schemas"]["ChatScope"];
export type ProposalConfirm = components["schemas"]["ProposalConfirm"];

/** Filters of `GET /chat/conversations`. */
export interface ChatConversationFilters {
  scope?: ChatScope;
  paper_id?: string;
  limit?: number;
}

/** Chat conversations, cursor-paginated (most recently updated first). */
export function useChatConversations(filters: ChatConversationFilters = {}) {
  return useInfiniteQuery({
    queryKey: queryKeys.chat.conversations({ ...filters } as Record<string, unknown>),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }): Promise<ChatConversationListResponse> =>
      unwrap(
        api.GET("/api/v1/chat/conversations", {
          params: { query: { ...filters, cursor: pageParam ?? undefined } },
        }),
      ),
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

/** One conversation with its messages, pending proposals and running turn. */
export function useChatConversation(conversationId: string | null) {
  return useQuery({
    queryKey: queryKeys.chat.detail(conversationId ?? ""),
    enabled: conversationId !== null,
    queryFn: async (): Promise<ChatConversationDetail> =>
      unwrap(api.GET("/api/v1/chat/conversations/{conversation_id}", { params: { path: { conversation_id: conversationId! } } })),
  });
}

/**
 * Invalidate every chat query (the panel's list, the page's list, every open detail) and the
 * Activity/usage LLM query: a finished chat turn spent usage under the `chat` task.
 */
export function useInvalidateChat() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.chat.all });
    void queryClient.invalidateQueries({ queryKey: ["admin", "usage"] });
  };
}

/** `POST /chat/conversations` — a new conversation in a scope. */
export function useCreateConversation() {
  const invalidate = useInvalidateChat();
  return useMutation({
    mutationFn: async (body: { scope: ChatScope; paper_id?: string }): Promise<ChatConversationOut> =>
      unwrap(api.POST("/api/v1/chat/conversations", { body })),
    onSuccess: () => invalidate(),
  });
}

/** `PATCH /chat/conversations/{id}` — rename. */
export function useRenameConversation(conversationId: string) {
  const queryClient = useQueryClient();
  const invalidate = useInvalidateChat();
  return useMutation({
    mutationFn: async (title: string): Promise<ChatConversationOut> =>
      unwrap(
        api.PATCH("/api/v1/chat/conversations/{conversation_id}", {
          params: { path: { conversation_id: conversationId } },
          body: { title },
        }),
      ),
    onSuccess: (conversation) => {
      queryClient.setQueryData(queryKeys.chat.detail(conversationId), (previous: ChatConversationDetail | undefined) =>
        previous === undefined ? previous : { ...previous, conversation },
      );
      invalidate();
    },
  });
}

/** `DELETE /chat/conversations/{id}`. */
export function useDeleteConversation(conversationId: string) {
  const queryClient = useQueryClient();
  const invalidate = useInvalidateChat();
  return useMutation({
    mutationFn: async (): Promise<void> => {
      const { error, response } = await api.DELETE("/api/v1/chat/conversations/{conversation_id}", {
        params: { path: { conversation_id: conversationId } },
      });
      if (response.status !== 204 || error !== undefined) throw new ApiRequestError(error, response.status);
    },
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: queryKeys.chat.detail(conversationId) });
      invalidate();
    },
  });
}

/**
 * A 409 from `POST /chat/proposals/{id}/confirm` with `note_changed_since_proposal`: the note
 * changed since the proposal. Carries the current `note_md` (null = the note is empty). C3's
 * exact body: `{"detail": {"error": "note_changed_since_proposal", "note": {"note_md": …,
 * "updated_at": …}}}` — a PaperNote.
 */
export class ProposalConflictError extends Error {
  /**
   * The caller's current note text: a string, null when the note is empty, undefined when the
   * 409 body carried no note at all (unknown — not shown as if it were the note).
   */
  readonly note: string | null | undefined;

  constructor(note: string | null | undefined) {
    super("Your note changed since this proposal was made.");
    this.name = "ProposalConflictError";
    this.note = note;
  }
}

/**
 * The `note_md` of a `note_changed_since_proposal` 409 body: a string, null when the note is
 * empty, undefined when the body carries no note (unknown). Null only when not that body... —
 * use `isNoteChanged409` to tell the bodies apart.
 */
export function conflictNoteFromError(error: unknown): string | null | undefined {
  if (!isNoteChanged409(error)) return undefined;
  const detail = (error as { detail: Record<string, unknown> }).detail;
  const note = detail.note;
  if (note == null || typeof note !== "object") return undefined;
  const noteMd = (note as { note_md?: unknown }).note_md;
  if (noteMd === null) return null;
  return typeof noteMd === "string" && noteMd !== "" ? noteMd : noteMd === "" ? null : undefined;
}

/** True when the 409 body is C3's `note_changed_since_proposal`. */
export function isNoteChanged409(error: unknown): boolean {
  if (error == null || typeof error !== "object") return false;
  const detail = (error as { detail?: unknown }).detail;
  return (
    detail != null &&
    typeof detail === "object" &&
    (detail as { error?: unknown }).error === "note_changed_since_proposal"
  );
}

/** `POST /chat/proposals/{id}/confirm` — writes the proposed (or edited) text to the note. */
export function useConfirmProposal(conversationId: string) {
  const queryClient = useQueryClient();
  const invalidate = useInvalidateChat();
  return useMutation({
    mutationFn: async ({ proposalId, text }: { proposalId: string; text?: string }): Promise<ChatProposalDecision> => {
      const { data, error, response } = await api.POST("/api/v1/chat/proposals/{proposal_id}/confirm", {
        params: { path: { proposal_id: proposalId } },
        body: { text: text ?? null } satisfies ProposalConfirm,
      });
      if (response.status === 409) {
        if (isNoteChanged409(error)) throw new ProposalConflictError(conflictNoteFromError(error));
        throw new ApiRequestError(error, response.status);
      }
      if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
      return data;
    },
    onSuccess: (decision) => {
      // The note changed: refresh the paper's note query and its detail (the paper page's Notes
      // row reads the note preview from the detail), plus the chat.
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.notes(decision.proposal.paper.id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(decision.proposal.paper.id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.chat.detail(conversationId) });
      invalidate();
    },
    onError: (error) => {
      if (error instanceof ProposalConflictError) return;
      // Any other failure (another 409: already decided): refetch for the proposal's real status.
      void queryClient.invalidateQueries({ queryKey: queryKeys.chat.detail(conversationId) });
      invalidate();
    },
  });
}

/** `POST /chat/proposals/{id}/reject` — dismiss the proposal, nothing is written. */
export function useRejectProposal() {
  const invalidate = useInvalidateChat();
  return useMutation({
    mutationFn: async (proposalId: string): Promise<ChatProposalDecision> =>
      unwrap(api.POST("/api/v1/chat/proposals/{proposal_id}/reject", { params: { path: { proposal_id: proposalId } } })),
    onSuccess: () => invalidate(),
  });
}
