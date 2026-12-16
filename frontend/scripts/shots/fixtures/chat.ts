/**
 * Chat fixtures (sprint 7): the conversations of the sample user — one about BERT (paper scope,
 * with a streamed answer: tool activity, verified / page-unverified / unknown citations, a
 * general-knowledge callout, cost, and a pending note proposal) and one about the library —
 * plus the SSE frames of the running turn (re-attach), the proposal decisions and the steps.
 *
 * The paper conversation's turn is served as a running turn first (`running_turn_id` set, only
 * the user message stored): the panel re-attaches through `GET /chat/turns/{id}/events`, the
 * frames stream in, and once the turn is done the detail answers with the finished message. A
 * module-level flag makes that deterministic across the harness's shots.
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, post, patch, delete_, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { BERT_ID, FREEHAND_ID } from "./papers.ts";

type PaperListItem = components["schemas"]["PaperListItem"];
type ChatConversationOut = components["schemas"]["ChatConversationOut"];
type ChatConversationDetail = components["schemas"]["ChatConversationDetail"];
type ChatMessageOut = components["schemas"]["ChatMessageOut"];
type ChatProposalOut = components["schemas"]["ChatProposalOut"];

export const PAPER_CONV_ID = uuid(0xe5, 1);
export const LIBRARY_CONV_ID = uuid(0xe5, 2);
export const TURN_ID = uuid(0xe5, 3);
const USER_MSG_ID = uuid(0xe5, 4);
const ASSISTANT_MSG_ID = uuid(0xe5, 5);
const PROPOSAL_ID = uuid(0xe5, 6);

const bertPaper: PaperListItem = {
  id: BERT_ID,
  title: "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
  authors: [
    { id: uuid(0xc6, 1), name: "J. Devlin" },
    { id: uuid(0xc6, 2), name: "Ming-Wei Chang" },
    { id: uuid(0xc6, 3), name: "Kenton Lee" },
  ],
  year: 2019,
  venue: "NAACL",
  citation_key: "devlin2019bert",
  in_library: true,
  status: "ready",
  pdf_status: "found",
  primary_type: { key: "method", name: "Method / tool / algorithm" },
  citing_count: 49,
  created_at: daysAgo(9),
};

const ANSWER_MD = [
  "BERT masks **15%** of the input tokens at random and predicts them from the unmasked context",
  "[@devlin2019bert, p. 4]; the 80/10/10 replacement limits the mismatch with fine-tuning, where",
  "[MASK] never appears. Freehand cites it as a simple objective that scales",
  "[@sutton2025freehand, pp. 3–5]; the training method itself goes back further",
  "[@rumelhart1986learning].",
  "",
  "> [!GENERAL]",
  "> Backpropagation was popularized by Rumelhart, Hinton and Williams in 1986.",
].join("\n");

const CITATIONS = {
  "@devlin2019bert, p. 4": {
    citation_key: "devlin2019bert",
    paper_id: BERT_ID,
    page_from: 4,
    page_to: 4,
    status: "verified",
  },
  "@sutton2025freehand, pp. 3–5": {
    citation_key: "sutton2025freehand",
    paper_id: FREEHAND_ID,
    page_from: 3,
    page_to: 5,
    status: "page_unverified",
  },
  "@rumelhart1986learning": {
    citation_key: "rumelhart1986learning",
    paper_id: null,
    page_from: null,
    page_to: null,
    status: "unknown",
  },
} as const;

const TOOL_ACTIVITY = [
  {
    call_id: "call-1",
    name: "search_library",
    label: "Searched your library for 'masking ratio'",
    summary: "8 passages",
    is_error: false,
    duration_ms: 210,
  },
  {
    call_id: "call-2",
    name: "read_paper",
    label: "Read @devlin2019bert pp. 3–6",
    summary: "4 pages",
    is_error: false,
    duration_ms: 480,
  },
];

function message(id: string, role: "user" | "assistant", overrides: Partial<ChatMessageOut> = {}): ChatMessageOut {
  return {
    id,
    turn_id: TURN_ID,
    role,
    content_md: role === "user" ? "What masking ratio does BERT use, and why?" : ANSWER_MD,
    status: role === "assistant" ? "completed" : null,
    citations: role === "assistant" ? ({ ...CITATIONS } as ChatMessageOut["citations"]) : {},
    tool_activity: role === "assistant" ? TOOL_ACTIVITY : [],
    cost_usd: role === "assistant" ? 0.012 : null,
    input_tokens: role === "assistant" ? 4211 : null,
    output_tokens: role === "assistant" ? 388 : null,
    created_at: daysAgo(0.2),
    ...overrides,
  };
}

const proposal: ChatProposalOut = {
  id: PROPOSAL_ID,
  paper: bertPaper,
  mode: "append",
  text: "BERT masks 15% of tokens (80/10/10 rule) — the masking ratio is a pre-training detail, not an architectural choice.",
  status: "pending",
  created_at: daysAgo(0.2),
};

function paperConversation(): ChatConversationOut {
  return {
    id: PAPER_CONV_ID,
    scope: "paper",
    paper: bertPaper,
    title: "What masking ratio does BERT use, and…",
    created_at: daysAgo(0.3),
    updated_at: daysAgo(0.2),
    last_message_preview: "BERT masks 15% of the input tokens…",
    total_cost_usd: 0.012,
    message_count: 2,
  };
}

function libraryConversation(): ChatConversationOut {
  return {
    id: LIBRARY_CONV_ID,
    scope: "library",
    paper: null,
    title: "Which of my papers use low-rank RNNs?",
    created_at: daysAgo(1),
    updated_at: daysAgo(1),
    last_message_preview: "Two papers use low-rank…",
    total_cost_usd: 0.031,
    message_count: 4,
  };
}

/** Whether the running turn's frames were already served (the detail then answers finished). */
let turnFinished = false;

function detail(): ChatConversationDetail {
  return {
    conversation: paperConversation(),
    messages: turnFinished
      ? [message(USER_MSG_ID, "user"), message(ASSISTANT_MSG_ID, "assistant")]
      : [message(USER_MSG_ID, "user")],
    pending_proposals: turnFinished ? [proposal] : [],
    running_turn_id: turnFinished ? null : TURN_ID,
  };
}

/** One SSE frame as the API sends it (`event:` type, `id:` seq, `data:` the frame). */
function frame(seq: number, data: Record<string, unknown>): string {
  return `event: ${String(data.type)}\nid: ${seq}\ndata: ${JSON.stringify({ seq, turn_id: TURN_ID, ...data })}\n\n`;
}

/** The buffered frames of the running turn, replayed on re-attach. */
function turnEvents(): string {
  const frames: Record<string, unknown>[] = [
    {
      type: "turn.started",
      conversation_id: PAPER_CONV_ID,
      user_message_id: USER_MSG_ID,
      assistant_message_id: ASSISTANT_MSG_ID,
    },
    { type: "tool.started", call_id: "call-1", name: "search_library", label: "Searched your library for 'masking ratio'" },
    { type: "text.delta", text: "BERT masks **15%** of the input tokens at random and predicts them" },
    { type: "text.delta", text: " from the unmasked context [@devlin2019bert, p. 4]; the 80/10/10 replacement" },
    { type: "text.delta", text: " limits the mismatch with fine-tuning, where [MASK] never appears. Freehand cites it" },
    { type: "text.delta", text: " as a simple objective that scales [@sutton2025freehand, pp. 3–5]; the training method" },
    { type: "text.delta", text: " itself goes back further [@rumelhart1986learning].\n\n> [!GENERAL]\n> Backpropagation was popularized by Rumelhart," },
    { type: "text.delta", text: " Hinton and Williams in 1986.\n" },
    { type: "tool.started", call_id: "call-2", name: "read_paper", label: "Read @devlin2019bert pp. 3–6" },
    { type: "tool.finished", call_id: "call-1", name: "search_library", summary: "8 passages", is_error: false, duration_ms: 210 },
    { type: "tool.finished", call_id: "call-2", name: "read_paper", summary: "4 pages", is_error: false, duration_ms: 480 },
    { type: "citations", citations: CITATIONS },
    {
      type: "turn.done",
      status: "completed",
      input_tokens: 4211,
      output_tokens: 388,
      cost_usd: 0.012,
      steps: 2,
      tool_calls: 2,
    },
  ];
  return frames.map((data, index) => frame(index + 1, data)).join("");
}

export const routes: FixtureRoute[] = [
  get("/api/v1/chat/conversations", ({ query }) => {
    const scope = query.get("scope");
    const paperId = query.get("paper_id");
    const all = [paperConversation(), libraryConversation()];
    const items = all.filter((conversation) => {
      if (scope !== null && conversation.scope !== scope) return false;
      if (paperId !== null && conversation.paper?.id !== paperId) return false;
      return true;
    });
    return { items, next_cursor: null };
  }),
  post("/api/v1/chat/conversations", ({ body }) => {
    const created = body as { scope: "paper" | "library"; paper_id?: string | null };
    return reply.json(201, {
      id: uuid(0xe5, 9),
      scope: created.scope,
      paper: created.scope === "paper" ? bertPaper : null,
      title: "New conversation",
      created_at: daysAgo(0),
      updated_at: daysAgo(0),
      last_message_preview: null,
      total_cost_usd: 0,
      message_count: 0,
    });
  }),
  get("/api/v1/chat/conversations/{conversation_id}", ({ params }) =>
    params.conversation_id === PAPER_CONV_ID ? detail() : reply.status(404),
  ),
  patch("/api/v1/chat/conversations/{conversation_id}", ({ body }) => ({
    ...paperConversation(),
    title: (body as { title: string }).title,
  })),
  delete_("/api/v1/chat/conversations/{conversation_id}", () => reply.noContent()),
  post("/api/v1/chat/conversations/{conversation_id}/messages", () => reply.raw(turnEvents(), "text/event-stream")),
  get("/api/v1/chat/turns/{turn_id}/events", () => {
    turnFinished = true;
    return reply.raw(turnEvents(), "text/event-stream");
  }),
  post("/api/v1/chat/turns/{turn_id}/cancel", () => reply.json(202, {})),
  get("/api/v1/chat/messages/{message_id}/steps", () => ({
    message_id: ASSISTANT_MSG_ID,
    tool_calls: TOOL_ACTIVITY.map((tool, index) => ({
      step: index + 1,
      call_id: tool.call_id,
      name: tool.name,
      arguments: tool.name === "search_library" ? { query: "masking ratio" } : { paper: "devlin2019bert", pages: "3-6" },
      result: { passages: 8 },
      is_error: false,
      duration_ms: tool.duration_ms,
    })),
  })),
  post("/api/v1/chat/proposals/{proposal_id}/confirm", () => reply.json(200, { proposal: { ...proposal, status: "confirmed" }, note: { text: "existing note\n" + proposal.text, updated_at: daysAgo(0) } })),
  post("/api/v1/chat/proposals/{proposal_id}/reject", () => reply.json(200, { proposal: { ...proposal, status: "rejected" }, note: null })),
];
