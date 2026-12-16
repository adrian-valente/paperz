/**
 * Sprint 7 chat end-to-end, on the mock LLM's scripted streaming scenarios (the markers are
 * documented at the top of `backend/paperz/devtools/mock_llm.py`).
 *
 * One shared synthetic OA paper is added and analyzed in `beforeAll` (serial mode, like sprint 5);
 * every test then drives the chat UI against it:
 *
 *   1. paper chat from the paper page's Ask button: the answer streams, the tool activity line
 *      shows and expands, the verified citation chip opens the reader at its page, the cost is
 *      under the answer, and the `chat` task appears in the usage (API and Activity's Usage view);
 *   2. library chat from the shell's Chat button: an answer citing a library paper, chip linking;
 *      a `[e2e:general]` answer renders the general-knowledge callout with no citation link;
 *   3. `[e2e:note]`: the proposal card — Confirm writes the paper's note, a second proposal Dismissed
 *      leaves it unchanged;
 *   4. `[e2e:slow]`: Stop mid-answer keeps the partial answer marked "Stopped"; a reload during a
 *      slow answer re-attaches and the answer completes;
 *   5. the conversation is listed on `/chat` and in the paper's panel; reopened, a second message
 *      continues the history; rename and delete on `/chat`;
 *   6. MCP over HTTP through Caddy: 401 without a token, `initialize`, `tools/list` (read-only —
 *      no `propose_note`), a `tools/call` of `search_library` returning a passage, and
 *      `get_figures` (skipped with a reason when the mock GROBID's synthetic TEI has no figures).
 *
 * All waits are event-based (UI text, API polls); no fixed sleeps.
 */

import { expect, test, type Browser, type Page } from "@playwright/test";

import {
  createApiToken,
  getChatConversation,
  getPaperDetail,
  getPaperNote,
  getUsage,
  listChatConversations,
  listPapers,
  revokeApiToken,
  setupAdmin,
  waitFor,
  waitForAnalyzed,
  type ChatMessageView,
} from "../helpers";

/** A synthetic DOI the mock sources deterministically treat as open access. */
const PAPER_DOI = "10.9999/paperz-sprint7-chat";

/**
 * A question whose non-stopword terms all occur in the synthetic paper's methods chunk, so the
 * full-text half of the mock search matches it (the mock model then cites the first passage).
 */
const QUESTION = "What do the synthetic mock paper methods discuss?";

test.describe.configure({ mode: "serial" });

let paperId = "";
let citationKey = "";

/** Adds the paper through the add-paper dialog, or opens it when an earlier run on the same stack
 * already added it (the dialog then links to the existing paper); returns its id. */
async function addOrFindPaper(page: Page): Promise<string> {
  await page.getByRole("button", { name: "Add paper" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Identifier or URL").fill(PAPER_DOI);
  await dialog.getByRole("button", { name: "Add paper" }).click();
  const link = dialog.getByRole("link", { name: /^Open / });
  await expect(link).toBeVisible({ timeout: 30_000 });
  const href = await link.getAttribute("href");
  expect(href).toMatch(/^\/papers\//);
  await page.keyboard.press("Escape");
  return href!.split("/").pop()!;
}

test.beforeAll(async ({ browser }: { browser: Browser }) => {
  test.setTimeout(10 * 60 * 1000);
  const page = await browser.newPage();
  await setupAdmin(page);
  paperId = await addOrFindPaper(page);
  const detail = await waitForAnalyzed(page, paperId, {
    description: "the sprint-7 chat paper is analyzed (parse + analyze, chunks embedded)",
    timeoutMs: 420_000,
  });
  await waitFor(
    async () => (await getPaperDetail(page, paperId)).reader != null,
    { description: "the paper's PDF is stored (the reader opens it)", timeoutMs: 120_000 },
  );
  citationKey = detail.citation_key ?? "";
  expect(citationKey, "the analyzed paper has a citation key").not.toBe("");
  await page.close();
});

// --- UI helpers ---------------------------------------------------------------------------------

/** Open the paper page and the chat panel in that paper's scope (the Ask button). */
async function openPaperChatPanel(page: Page): Promise<void> {
  await page.goto(`/papers/${paperId}`);
  await expect(page.getByTestId("paper-stack")).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("ask-chat-button").click();
  const panel = page.getByTestId("chat-panel");
  await expect(panel).toBeVisible({ timeout: 15_000 });
  // The header's chip comes first; the panel's conversation rows (from earlier tests) carry
  // scope chips too.
  await expect(panel.getByTestId("scope-chip").first()).toHaveAttribute("data-scope", "paper");
}

/** Click the panel's New button (going back to the list view first when a thread is shown) and
 * return the new conversation's id (from the API list). */
async function createConversation(page: Page, scope: "paper" | "library"): Promise<string> {
  const query = scope === "paper" ? `&scope=paper&paper_id=${paperId}` : "&scope=library";
  const before = new Set((await listChatConversations(page, query)).items.map((item) => item.id));
  const back = page.getByTestId("chat-back-to-list");
  if (await back.isVisible().catch(() => false)) await back.click();
  const newButton = page.getByTestId("new-conversation");
  await expect(newButton).toBeVisible({ timeout: 15_000 });
  await newButton.click();
  await expect(page.getByTestId("chat-composer")).toBeVisible({ timeout: 15_000 });
  let created: string | null = null;
  await waitFor(
    async () => {
      const { items } = await listChatConversations(page, query);
      const fresh = items.find((item) => !before.has(item.id));
      if (fresh !== undefined) created = fresh.id;
      return created !== null;
    },
    { description: "the new conversation appears in the API list", timeoutMs: 15_000 },
  );
  return created!;
}

/** Type the message into the panel's/page's composer and send it. */
async function sendMessage(page: Page, text: string): Promise<void> {
  const composer = page.getByTestId("chat-composer");
  await composer.getByRole("textbox", { name: "Message", exact: true }).fill(text);
  await page.getByTestId("chat-send").click();
}

/** The last assistant message of the thread in the UI. */
function lastAssistantMessage(page: Page) {
  return page.locator('[data-message-role="assistant"]').last();
}

/** Poll the conversation detail until its last assistant message has `status`. */
async function waitForTurnStatus(
  page: Page,
  conversationId: string,
  status: "completed" | "cancelled",
  timeoutMs = 60_000,
): Promise<ChatMessageView> {
  let message: ChatMessageView | null = null;
  await waitFor(
    async () => {
      const detail = await getChatConversation(page, conversationId);
      const assistant = [...detail.messages].reverse().find((m) => m.role === "assistant");
      if (assistant !== undefined && assistant.status === status) {
        message = assistant;
        return true;
      }
      return false;
    },
    { description: `the turn reaches status ${status}`, timeoutMs },
  );
  return message!;
}

// --- 1. paper chat -------------------------------------------------------------------------------

test("sprint 7 paper chat: answer, tool activity, verified citation opens the reader, cost, chat usage", async ({
  page,
}) => {
  await setupAdmin(page);
  await openPaperChatPanel(page);
  const conversationId = await createConversation(page, "paper");

  await sendMessage(page, QUESTION);

  // The answer arrives in the live assistant message (streaming itself is covered by the
  // [e2e:slow] test below, where deltas arrive over seconds).
  const assistant = lastAssistantMessage(page);
  await expect(assistant).toContainText("According to your library", { timeout: 30_000 });

  // The tool activity line shows and expands.
  const activity = assistant.getByRole("button", { name: /Searched your library/ });
  await expect(activity).toBeVisible({ timeout: 30_000 });
  await activity.click();
  await expect(activity).toHaveAttribute("aria-expanded", "true");
  await expect(assistant.getByTestId("tool-activity-list")).toContainText("passages");

  // The citation chip is verified and links to the reader at its page.
  const chip = assistant.locator("a[data-citation-status='verified']").first();
  await expect(chip).toBeVisible({ timeout: 30_000 });
  const href = await chip.getAttribute("href");
  const match = /^\/papers\/([0-9a-f-]{36})\/read\?page=(\d+)$/.exec(href ?? "");
  expect(match, `the verified chip links to the reader at a page (href: ${href})`).not.toBeNull();
  expect(match![1], "the cited paper is the scope paper").toBe(paperId);
  const citedPage = Number(match![2]);
  expect(citedPage).toBeGreaterThanOrEqual(1);

  // The turn completes: the cost appears under the answer, and the stored message carries the
  // verified citation and the search tool call.
  const done = await waitForTurnStatus(page, conversationId, "completed");
  await expect(page.locator("[data-answer-meta]").last()).toContainText(/\$[0-9]/, { timeout: 30_000 });
  expect(done.cost_usd).toBeGreaterThan(0);
  expect(done.tool_activity.map((tool) => tool.name)).toContain("search_library");
  const citation = Object.values(done.citations)[0];
  expect(citation?.status).toBe("verified");
  expect(citation?.paper_id).toBe(paperId);
  expect(citation?.page_from).toBe(citedPage);

  // Clicking the chip opens the reader at that page.
  await chip.click();
  await expect(page).toHaveURL(new RegExp(`/papers/${paperId}/read\\?.*page=${citedPage}`));
  await expect(page.getByTestId("pdf-viewer")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("page-jump-input")).toHaveValue(String(citedPage), { timeout: 60_000 });

  // The `chat` task shows in the usage: the API bucket and Activity's Usage view.
  const usage = await getUsage(page, "task");
  const chatBucket = usage.buckets.find((bucket) => bucket.key === "chat");
  expect(chatBucket, "the usage has a `chat` task bucket").toBeDefined();
  expect(chatBucket!.calls).toBeGreaterThanOrEqual(1);
  await page.goto("/queue?view=usage");
  const byTask = page.getByRole("table", { name: "LLM usage by task" });
  await expect(byTask).toBeVisible({ timeout: 30_000 });
  await expect(byTask).toContainText(/chat/i);
});

// --- 2. library chat and the general-knowledge callout --------------------------------------------

test("sprint 7 library chat from the shell's Chat button, and the [e2e:general] callout", async ({ page }) => {
  await setupAdmin(page);
  await page.goto("/library");
  await expect(page.getByRole("heading", { name: "Library" })).toBeVisible();
  // The shell's Chat entry: the rail's icon button or the nav's row, both named "Chat".
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  const panel = page.getByTestId("chat-panel");
  await expect(panel).toBeVisible({ timeout: 15_000 });
  await expect(panel.getByTestId("scope-chip").first()).toHaveAttribute("data-scope", "library");

  const conversationId = await createConversation(page, "library");
  await sendMessage(page, QUESTION);
  const assistant = lastAssistantMessage(page);
  await expect(assistant).toContainText("According to your library", { timeout: 30_000 });

  // The answer cites a library paper: a verified chip that links into that paper.
  const chip = assistant.locator("a[data-citation-status='verified']").first();
  await expect(chip).toBeVisible({ timeout: 30_000 });
  const href = (await chip.getAttribute("href")) ?? "";
  const match = /^\/papers\/([0-9a-f-]{36})\/(read\?page=\d+|)$/.exec(href);
  expect(match, `the chip links to a paper (href: ${href})`).not.toBeNull();
  const citedPaperId = match![1]!;
  const libraryIds = new Set((await listPapers(page)).map((item) => item.id));
  expect(libraryIds.has(citedPaperId), "the cited paper is in the library").toBe(true);
  await waitForTurnStatus(page, conversationId, "completed");

  // A question outside the library gets the general-knowledge callout and no citation link.
  const generalConversationId = await createConversation(page, "library");
  await sendMessage(page, "Who invented backpropagation? [e2e:general]");
  const generalAnswer = lastAssistantMessage(page);
  await expect(generalAnswer.getByLabel("General knowledge, not from your papers")).toBeVisible({
    timeout: 30_000,
  });
  await expect(generalAnswer).toContainText("Backpropagation was popularized");
  await waitForTurnStatus(page, generalConversationId, "completed");
  expect(
    await generalAnswer.locator("a[data-citation-status]").count(),
    "the general-knowledge answer carries no citation link",
  ).toBe(0);
});

// --- 3. note proposals ---------------------------------------------------------------------------

test("sprint 7 [e2e:note]: Confirm writes the paper's note, Dismiss writes nothing", async ({ page }) => {
  await setupAdmin(page);
  await openPaperChatPanel(page);
  const conversationId = await createConversation(page, "paper");

  await sendMessage(page, "Please note the main finding. [e2e:note]");
  const card = page.getByTestId("proposal-card");
  await expect(card).toBeVisible({ timeout: 30_000 });
  await expect(card.getByLabel("Proposed note text")).toContainText("Mock note about:");
  await expect(card).toContainText("Appends to your note");

  // Read the note before confirming, so the check is not vacuous when the note already exists
  // (same stack re-used across runs): the confirm must change updated_at and append the block.
  const noteBefore = await getPaperNote(page, paperId);
  const proposalText = (
    await getChatConversation(page, conversationId)
  ).pending_proposals.find((proposal) => proposal.status === "pending")!.text;
  await card.getByTestId("proposal-confirm").click();
  await expect(card.getByTestId("proposal-decided")).toContainText("Note updated on");
  let noteAfterConfirm: { note_md: string | null; updated_at: string | null } | null = null;
  await waitFor(
    async () => {
      noteAfterConfirm = await getPaperNote(page, paperId);
      return (
        noteAfterConfirm.note_md !== null &&
        noteAfterConfirm.note_md.includes("Mock note about:") &&
        noteAfterConfirm.updated_at !== noteBefore.updated_at
      );
    },
    { description: "the confirmed proposal is written to the paper's note", timeoutMs: 15_000 },
  );
  const expectedNote =
    noteBefore.note_md !== null && noteBefore.note_md !== ""
      ? `${noteBefore.note_md}\n\n${proposalText}`
      : proposalText;
  expect(noteAfterConfirm!.note_md, "append mode: old note + the proposed block").toBe(expectedNote);
  expect(noteAfterConfirm!.updated_at, "the note's updated_at changed").not.toBe(noteBefore.updated_at);

  // A second proposal, dismissed: the note is unchanged.
  await sendMessage(page, "One more thing. [e2e:note]");
  const secondCard = page.getByTestId("proposal-card").last();
  await expect(secondCard).toBeVisible({ timeout: 30_000 });
  await expect(secondCard.getByLabel("Proposed note text")).toContainText("Mock note about: One more thing.");
  await secondCard.getByTestId("proposal-dismiss").click();
  await expect(secondCard.getByTestId("proposal-decided")).toContainText("Proposal dismissed");
  await waitFor(
    async () => {
      const detail = await getChatConversation(page, conversationId);
      return detail.pending_proposals.every((proposal) => proposal.status !== "pending");
    },
    { description: "no proposal stays pending", timeoutMs: 15_000 },
  );
  expect(
    (await getPaperNote(page, paperId)).note_md,
    "the dismissed proposal wrote nothing",
  ).toBe(noteAfterConfirm!.note_md);
});

// --- 4. Stop mid-answer and re-attach on reload ----------------------------------------------------

test("sprint 7 [e2e:slow]: Stop keeps the partial answer marked Stopped; a reload re-attaches and completes", async ({
  page,
}) => {
  await setupAdmin(page);
  await openPaperChatPanel(page);
  const conversationId = await createConversation(page, "paper");

  // Stop mid-answer: the partial answer is kept, marked "Stopped". The stopped turn's usage row
  // is still recorded (the client writes it in a finally), so the `chat` bucket gains a call.
  const usageBefore = await getUsage(page, "task");
  const chatCallsBefore = usageBefore.buckets.find((bucket) => bucket.key === "chat")?.calls ?? 0;
  await sendMessage(page, "Tell me slowly. [e2e:slow]");
  const assistant = lastAssistantMessage(page);
  // The stopped answer's meta line: "Stopped" and the cost of the cut step.
  const stoppedAnswerMeta = assistant.locator("[data-answer-meta]");
  await expect(assistant).toContainText("Delta 2", { timeout: 30_000 });
  const stopButton = page.getByTestId("chat-stop");
  await expect(stopButton).toBeVisible();
  await stopButton.click();
  const cancelled = await waitForTurnStatus(page, conversationId, "cancelled");
  expect(cancelled.content_md).toContain("Delta 1");
  expect(cancelled.content_md, "the partial answer stops before the last delta").not.toContain("Delta 20");
  expect(cancelled.cost_usd ?? 0, "the stopped answer keeps the cost of its cut step").toBeGreaterThan(0);
  await expect(stoppedAnswerMeta).toContainText("Stopped");
  await expect(stoppedAnswerMeta).toContainText(/\$0\.[0-9]/);
  await expect(assistant).toContainText("Delta 1");
  await expect(assistant).not.toContainText("Delta 20");
  const usageAfter = await getUsage(page, "task");
  const chatCallsAfter = usageAfter.buckets.find((bucket) => bucket.key === "chat")?.calls ?? 0;
  expect(chatCallsAfter, "the stopped turn still recorded a `chat` usage call").toBeGreaterThan(chatCallsBefore);

  // A reload during a slow answer re-attaches (running_turn_id) and the answer completes.
  await page.goto(`/chat/${conversationId}`);
  await expect(page.getByTestId("chat-composer")).toBeVisible({ timeout: 30_000 });
  await sendMessage(page, "Once more, slowly. [e2e:slow]");
  await expect(lastAssistantMessage(page)).toContainText("Delta 2", { timeout: 30_000 });
  // The turn is still running: grab its id for the re-attach assertion after the reload.
  let runningTurnId: string | null = null;
  await waitFor(
    async () => {
      runningTurnId = (await getChatConversation(page, conversationId)).running_turn_id;
      return runningTurnId !== null;
    },
    { description: "the slow turn is running", timeoutMs: 15_000 },
  );
  // Watch for the re-attach request the reloaded page sends.
  const reattachRequest = page.waitForRequest(
    (request) =>
      request.url().includes(`/api/v1/chat/turns/${runningTurnId}/events`) &&
      request.url().includes("after_seq="),
    { timeout: 60_000 },
  );
  await page.reload();
  await expect(page.getByTestId("chat-composer")).toBeVisible({ timeout: 30_000 });
  await reattachRequest; // the reloaded page re-attached to the still-running turn
  // While it streams on, an intermediate delta is shown and Stop is still offered — only then
  // does the answer reach its last delta.
  await expect(lastAssistantMessage(page)).toContainText("Delta 3", { timeout: 60_000 });
  await expect(page.getByTestId("chat-stop")).toBeVisible();
  await expect(lastAssistantMessage(page)).toContainText("Delta 20", { timeout: 60_000 });
  const completed = await waitForTurnStatus(page, conversationId, "completed", 60_000);
  expect(completed.content_md).toContain("Delta 20");
  await expect(page.locator("[data-answer-meta]").last()).toContainText(/\$[0-9]/);
  await expect(page.locator("[data-answer-meta]").last()).not.toContainText("Stopped");
});

// --- 5. lists, reopen and continue, rename and delete ---------------------------------------------

test("sprint 7: the conversation is listed on /chat and in the paper's panel; reopen continues it; rename and delete", async ({
  page,
}) => {
  await setupAdmin(page);

  // A conversation with one completed answer exists (an earlier test made one); make a fresh one
  // here so this test does not depend on the others' order.
  await openPaperChatPanel(page);
  const conversationId = await createConversation(page, "paper");
  await sendMessage(page, QUESTION);
  await waitForTurnStatus(page, conversationId, "completed");

  // Listed on /chat (All conversations), with the paper scope and the cost.
  await page.goto("/chat");
  await expect(page.getByRole("heading", { name: "Chat" })).toBeVisible();
  const row = page.locator(`[data-testid="conversation-row"][data-conversation-id="${conversationId}"]`);
  await expect(row).toBeVisible({ timeout: 30_000 });
  const apiRow = (await listChatConversations(page, `&scope=paper&paper_id=${paperId}`)).items.find(
    (item) => item.id === conversationId,
  );
  expect(apiRow, "the conversation is in the API list").toBeDefined();
  expect(apiRow!.total_cost_usd).toBeGreaterThan(0);
  expect(apiRow!.message_count).toBe(2);

  // Open it on /chat: the history shows; send a second message, the history carries over.
  await row.getByRole("button", { name: apiRow!.title, exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/chat/${conversationId}`));
  const thread = page.getByTestId("chat-thread");
  await expect(thread).toContainText(QUESTION);
  await expect(thread).toContainText("According to your library");
  await sendMessage(page, "And what do the results say?");
  await expect(lastAssistantMessage(page)).toContainText("According to your library", { timeout: 30_000 });
  await waitForTurnStatus(page, conversationId, "completed");
  const messages = (await getChatConversation(page, conversationId)).messages;
  expect(messages.filter((m) => m.role === "user").map((m) => m.content_md)).toEqual([
    QUESTION,
    "And what do the results say?",
  ]);
  expect(messages.filter((m) => m.role === "assistant")).toHaveLength(2);
  // Both answers are in the thread now.
  await expect(thread.locator('[data-message-role="user"]')).toHaveCount(2);
  await expect(thread.locator('[data-message-role="assistant"]')).toHaveCount(2);

  // The same conversation is listed in the paper page's panel; reopening it shows the history.
  await openPaperChatPanel(page);
  const back = page.getByTestId("chat-back-to-list");
  if (await back.isVisible().catch(() => false)) await back.click();
  const panelRow = page
    .getByTestId("chat-panel")
    .locator(`[data-testid="conversation-row"][data-conversation-id="${conversationId}"]`);
  await expect(panelRow).toBeVisible({ timeout: 30_000 });
  await panelRow.getByRole("button", { name: apiRow!.title, exact: true }).click();
  await expect(page.getByTestId("chat-composer")).toBeVisible({ timeout: 15_000 });
  const panelThread = page.getByTestId("chat-thread");
  await expect(panelThread.locator('[data-message-role="user"]')).toHaveCount(2);
  await expect(panelThread).toContainText("And what do the results say?");

  // Rename on /chat.
  await page.goto("/chat");
  const rowLocator = page.locator(`[data-testid="conversation-row"][data-conversation-id="${conversationId}"]`);
  const renameButton = rowLocator.getByRole("button", { name: /^Rename "/ });
  await expect(renameButton).toBeVisible({ timeout: 30_000 });
  await renameButton.click();
  const titleInput = page.getByLabel("Conversation title");
  await expect(titleInput).toBeVisible();
  await titleInput.fill("Sprint 7 chat");
  await titleInput.press("Enter");
  await waitFor(
    async () =>
      (await listChatConversations(page)).items.find((item) => item.id === conversationId)?.title ===
      "Sprint 7 chat",
    { description: "the rename is stored", timeoutMs: 15_000 },
  );
  await expect(rowLocator).toContainText("Sprint 7 chat");

  // Delete on /chat, through the confirm dialog.
  const deleteButton = rowLocator.getByRole("button", { name: /^Delete "/ });
  await deleteButton.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading", { name: "Delete this conversation?" })).toBeVisible();
  await dialog.getByRole("button", { name: "Delete", exact: true }).click();
  await waitFor(
    async () => !(await listChatConversations(page)).items.some((item) => item.id === conversationId),
    { description: "the conversation is gone from the list", timeoutMs: 15_000 },
  );
  await expect(
    page.locator(`[data-testid="conversation-row"][data-conversation-id="${conversationId}"]`),
  ).toHaveCount(0);
  const detailResponse = await page.request.get(`/api/v1/chat/conversations/${conversationId}`);
  expect(detailResponse.status(), "the deleted conversation answers 404").toBe(404);
});

// --- 6. MCP over HTTP through the E2E stack's Caddy ------------------------------------------------

const MCP_PATH = "/api/v1/mcp";

interface RpcPayload {
  id?: number;
  result?: Record<string, unknown>;
  error?: unknown;
}

/** One JSON-RPC POST to the MCP endpoint; returns the raw response. */
async function mcpRpc(
  page: Page,
  method: string,
  params: Record<string, unknown>,
  token: string | null,
  id = 1,
) {
  const headers: Record<string, string> = {
    Accept: "application/json, text/event-stream",
    "Content-Type": "application/json",
  };
  if (token !== null) headers.Authorization = `Bearer ${token}`;
  return page.request.post(MCP_PATH, {
    headers,
    data: { jsonrpc: "2.0", id, method, params },
  });
}

/** The JSON-RPC payloads of an SSE response body (one `data:` line each). */
function ssePayloads(response: { text(): Promise<string> }): Promise<RpcPayload[]> {
  return response.text().then((body) =>
    body
      .split("\n")
      .filter((line) => line.startsWith("data: "))
      .map((line) => JSON.parse(line.slice("data: ".length)) as RpcPayload),
  );
}

/** POST one RPC with a token and return its `result` (asserting 200 and no error). */
async function mcpResult(
  page: Page,
  method: string,
  params: Record<string, unknown>,
  token: string,
  id = 1,
): Promise<Record<string, unknown>> {
  const response = await mcpRpc(page, method, params, token, id);
  expect(response.status(), `MCP ${method} -> ${response.status()}: ${await response.text()}`).toBe(200);
  const payloads = await ssePayloads(response);
  const payload = payloads.find((p) => p.id === id && p.result !== undefined);
  expect(payload, `the SSE body carries the result of ${method}: ${(await response.text()).slice(0, 300)}`).toBeDefined();
  return payload!.result!;
}

test("sprint 7 MCP over HTTP: 401 without a token, initialize, read-only tools/list, a search_library call", async ({
  page,
}) => {
  await setupAdmin(page);

  // Without a token (the session cookie is not accepted there): 401 with WWW-Authenticate.
  const anonymous = await mcpRpc(page, "tools/list", {}, null);
  expect(anonymous.status()).toBe(401);
  expect(anonymous.headers()["www-authenticate"]).toBe("Bearer");
  // A bogus Bearer token is also 401.
  const bogus = await mcpRpc(page, "tools/list", {}, "pz_not-a-real-token-value");
  expect(bogus.status()).toBe(401);

  // A personal token created through the API (revoked in the finally below).
  const created = await createApiToken(page, "e2e-mcp");
  const token = created.token;
  try {
    // initialize.
    const init = await mcpResult(
      page,
      "initialize",
      {
        protocolVersion: "2025-11-25",
        capabilities: {},
        clientInfo: { name: "paperz-e2e", version: "0.0.0" },
      },
      token,
    );
    const serverInfo = init.serverInfo as { name?: string } | undefined;
    expect(serverInfo?.name).toBe("paperz");

    // tools/list: the read-only projection of the registry, no propose_note, flat schemas.
    const list = await mcpResult(page, "tools/list", {}, token);
    const tools =
      (list.tools as {
        name: string;
        inputSchema: Record<string, unknown>;
        annotations?: Record<string, unknown>;
      }[]) ?? [];
    const names = tools.map((tool) => tool.name);
    for (const expected of [
      "search_library",
      "get_paper",
      "get_outline",
      "read_paper",
      "get_references",
      "get_citing",
      "get_my_notes",
      "get_my_annotations",
      "get_figures",
    ]) {
      expect(names, `the MCP surface lists ${expected}`).toContain(expected);
    }
    expect(names).not.toContain("propose_note");
    for (const tool of tools) {
      expect(JSON.stringify(tool.inputSchema)).not.toContain('"$ref"');
      const annotations = tool.annotations as { readOnlyHint?: boolean } | undefined;
      expect(annotations?.readOnlyHint, `${tool.name} is annotated read-only`).toBe(true);
    }

    // tools/call search_library returns a passage of a library paper.
    const call = await mcpResult(
      page,
      "tools/call",
      { name: "search_library", arguments: { query: QUESTION, limit: 5 } },
      token,
      2,
    );
    expect(call.isError ?? false, `search_library answered an error: ${JSON.stringify(call).slice(0, 400)}`).toBe(false);
    const structured = call.structuredContent as { passages?: Record<string, unknown>[] } | undefined;
    const passages = structured?.passages ?? [];
    expect(passages.length, "search_library returned passages").toBeGreaterThanOrEqual(1);
    const passage = passages[0]!;
    expect(passage.citation_key, "the passage carries the citation key").toBeTruthy();
    expect(passage.page_from, "the passage carries its page").toBeGreaterThanOrEqual(1);
    expect(String(passage.text ?? "").length).toBeGreaterThan(0);
    const libraryIds = new Set((await listPapers(page)).map((item) => item.id));
    expect(libraryIds.has(String(passage.paper_id)), "the passage's paper is in the library").toBe(true);
  } finally {
    await revokeApiToken(page, created.id);
  }
});

test("sprint 7 MCP get_figures for the parsed paper (skipped when the mock TEI has no figures)", async ({
  page,
}) => {
  await setupAdmin(page);
  const created = await createApiToken(page, "e2e-mcp-figures");
  try {
    const call = await mcpResult(
      page,
      "tools/call",
      { name: "get_figures", arguments: { paper: citationKey } },
      created.token,
    );
    expect(call.isError ?? false).toBe(false);
    const structured = call.structuredContent as { figures?: Record<string, unknown>[] } | undefined;
    // The tool answered with a well-formed (possibly empty) list.
    expect(Array.isArray(structured?.figures), "get_figures answered with a figures array").toBe(true);
    const figures = structured!.figures!;
    if (figures.length === 0) {
      // The E2E mock GROBID's synthetic TEI has no <figure>/<figure type="table"> elements, so no
      // captions are stored for the synthetic paper (the empty list itself was asserted above).
      test.skip(
        true,
        "the mock GROBID's synthetic TEI contains no <figure> elements, so the parsed paper has no figure captions to return",
      );
    }
    for (const figure of figures) {
      expect(["figure", "table"]).toContain(figure.kind);
      expect(figure.label).toBeTruthy();
      expect(String(figure.caption ?? "").length).toBeGreaterThan(0);
      expect(figure.page).toBeGreaterThanOrEqual(1);
    }
  } finally {
    await revokeApiToken(page, created.id);
  }
});
