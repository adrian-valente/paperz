/**
 * End-to-end scenario of the analysis pipeline (parse + analyze with the mocks), the paper page,
 * a type override and a reprocess, the graph and the admin pages.
 *
 * Runs against the isolated `docker-compose.e2e.yml` stack (mock sources in --synthetic mode,
 * mock GROBID + mock LLM on the same mock service, two worker replicas). The scenario:
 *
 *   1. bootstrap the admin and add a paper (a synthetic DOI that the mock
 *      deterministically treats as open access, so it gets a PDF and goes through parse +
 *      analyze);
 *   2. wait for the paper to reach `ready` with `analysis_status = done` (parse + analyze with
 *      the mocks), polling the API — no fixed sleeps;
 *   3. on the paper page, assert the type badge, the analysis badge, the summary card (tldr,
 *      contributions, the type-schema fields in order), the references list with citation-type
 *      chips and a context hover card, and the grouped artifacts;
 *   4. override the paper type through the UI select; assert it persists (API: source=human)
 *      and the UI shows "LLM suggests ...";
 *   5. reprocess via the UI menu ("Analyze (LLM)") and wait for that queue item's terminal
 *      `queue.item` SSE event; assert the human type survived and the LLM suggestion is still
 *      shown;
 *   6. open the graph centered on the paper; assert the DOM node/edge counts match
 *      `GET /api/v1/graph/local`, the canvas is mounted, and the layout/filter controls work
 *      (DOM assertions, not canvas pixels);
 *   7. the admin usage page shows non-zero LLM calls (cross-checked with the API), and the
 *      admin models page lists every LLM task with its model;
 *   8. throughout, the invariant watcher asserts never more than one `running` queue item
 *      (2 workers) and no queue item for a paper that is not in the library.
 *
 * All waits are condition-based (waitFor / expect polling / SSE events) with generous
 * timeouts; the only timeouts are upper bounds.
 */

import { expect, test, type Page } from "@playwright/test";

import {
  InvariantWatch,
  addPaperViaUi,
  getCitations,
  getLocalGraph,
  getModels,
  getPaperDetail,
  getUsage,
  setupAdmin,
  waitFor,
  waitForAnalyzed,
} from "../helpers";

/**
 * A synthetic DOI the mock sources deterministically treat as open access
 * (`synthetic_is_oa` in `paperz.devtools.mock_sources`), with 4 references, so the paper gets
 * a PDF, is parsed by the mock GROBID (synthetic TEI) and analyzed by the mock LLM.
 */
const PAPER_DOI = "10.9999/paperz-sprint2-paper-1";

/** Display labels of the six default paper types (design §6.5(a)), as the override select shows them. */
const PAPER_TYPE_LABELS: Record<string, string> = {
  observation: "Observation / new data",
  method: "Method / tool / algorithm",
  theory: "Theory / framework",
  proof: "Proof / formal result",
  review: "Review / survey",
  opinion: "Opinion / perspective",
};

/** The artifact-group headings of the paper page (`ARTIFACT_GROUPS` in artifact-groups.ts). */
const ARTIFACT_GROUP_LABELS: Record<string, string> = {
  pdf: "PDF",
  landing_url: "Landing page",
  dataset: "Datasets",
  code: "Code",
  supplementary: "Supplementary material",
  other: "Other",
};

/** The LLM tasks the models page lists (`LlmTask`). */
const LLM_TASKS = [
  "classify_type",
  "summarize",
  "summarize_section_notes",
  "classify_citations",
  "extract_artifacts",
  "embed",
  "label_paper",
  "label_dedup",
  "review_update",
  "review_notes",
  "review_rebuild",
  "check_references",
  "chat",
];

test("sprint 2 end-to-end: parse + analyze with mocks, paper page, override + reprocess, graph, admin", async ({
  page,
}) => {
  const watch = new InvariantWatch(page);
  const polling = watch.run();
  try {
    await runScenario(page, watch);
  } finally {
    // Always stop the poller, also on failure, so the worker process can exit.
    watch.stop();
    await polling;
  }
});

async function runScenario(page: Page, watch: InvariantWatch): Promise<void> {
  // 1. Bootstrap the admin and add the paper through the add-paper dialog.
  await setupAdmin(page);
  const paperId = await addPaperViaUi(page, PAPER_DOI);

  // 2. The paper reaches `ready` through parse + analyze (mock GROBID + mock LLM): poll the
  //    paper detail until the analysis is done.
  const analyzed = await waitForAnalyzed(page, paperId, {
    description: "the paper reaches ready with analysis done (parse + analyze via the mocks)",
    timeoutMs: 300_000,
  });
  expect(analyzed.pdf_status).toBe("found");
  const classification = analyzed.classification;
  expect(classification, "the analyzed paper has a classification").not.toBeNull();
  expect(classification!.source).toBe("llm");
  const llmTypeKey = classification!.primary.key;
  expect(analyzed.summary, "the analyzed paper has a summary").not.toBeNull();
  expect(analyzed.summary!.fields.length).toBeGreaterThan(0);

  // 3. The paper page: type badge, analysis badge, summary card, references with citation-type
  //    chips + context hover, grouped artifacts.
  await page.goto(`/papers/${paperId}`);
  await expect(page.locator("h1")).toContainText(analyzed.title ?? "");
  await expect(page.locator(`[data-analysis-status="done"]`)).toBeVisible();
  // The type badge carries the effective primary type key in a data attribute.
  await expect(page.locator("[data-type-key]")).toHaveAttribute("data-type-key", llmTypeKey);

  // Summary: the tldr in the header; contributions and the type-schema fields in the Summary row.
  await page.getByRole("button", { name: /^Summary/ }).click();
  const summaryCard = page.locator("[data-testid='summary-panel']");
  await expect(page.locator("[data-testid='summary-tldr']")).toBeVisible();
  const tldr = await page.locator("[data-testid='summary-tldr']").textContent();
  expect(tldr?.trim().length).toBeGreaterThan(10);
  // Top-level fields only: object fields (e.g. an experiment's design) nest their own <dl>.
  const fieldLabels = await summaryCard.evaluate((card) =>
    Array.from(card.querySelectorAll("dl dt"))
      .filter((dt) => {
        const enclosingDd = dt.parentElement?.closest("dd");
        return enclosingDd == null || !card.contains(enclosingDd);
      })
      .map((dt) => dt.textContent ?? ""),
  );
  expect(fieldLabels.map((label) => label.split(" — ")[0].trim())).toEqual(
    analyzed.summary!.fields.map((field) => field.label),
  );
  const contributions = analyzed.summary!.contributions;
  expect(contributions.length).toBeGreaterThanOrEqual(1);
  await expect(summaryCard).toContainText(contributions[0]);

  // References: citation-type chips on the edges, and a context hover card on an edge that has
  // in-text citation contexts.
  const outEdges = await getCitations(page, paperId, "out");
  expect(outEdges.length, "the paper has outgoing citations").toBeGreaterThanOrEqual(1);
  const typedEdges = outEdges.filter((edge) => edge.types.length > 0);
  expect(typedEdges.length, "some references carry citation-type chips").toBeGreaterThanOrEqual(1);
  await page.getByRole("button", { name: /^References/ }).click();
  const referencesCard = page.locator("[data-testid='references-panel']");
  await expect(referencesCard.locator("[data-citation-type]").first()).toBeVisible();
  const edgeWithContexts = outEdges.find(
    (edge) => edge.context_details.length > 0 || edge.contexts.length > 0,
  );
  expect(edgeWithContexts, "some reference has citation contexts").toBeDefined();
  const contextButton = referencesCard
    .getByRole("button", { name: /citation context/ })
    .first();
  await contextButton.click();
  const hoverCard = page.locator("[data-testid='citation-context-card']");
  await expect(hoverCard.locator("blockquote").first()).toBeVisible({ timeout: 15_000 });
  const hoverText = await hoverCard.locator("blockquote").first().textContent();
  expect(hoverText?.trim().length).toBeGreaterThan(10);

  // Artifacts: grouped sections matching the API's artifacts_by_kind (the paper always has the
  // PDF and the landing page, plus whatever the mock LLM extracted).
  const artifactKinds = Object.keys(analyzed.artifacts_by_kind).filter(
    (kind) => (analyzed.artifacts_by_kind[kind]?.length ?? 0) > 0,
  );
  expect(artifactKinds.length).toBeGreaterThan(0);
  await page.getByRole("button", { name: /^Links & files/ }).click();
  const artifactsCard = page.locator("[data-testid='links-panel']");
  await expect(artifactsCard.getByText("No artifacts yet.")).toBeHidden();
  for (const kind of artifactKinds) {
    await expect(
      artifactsCard.getByRole("heading", { level: 4, name: ARTIFACT_GROUP_LABELS[kind] ?? kind, exact: true }),
    ).toBeVisible();
  }

  // 4. Override the paper type through the UI select: pick a default type different from the
  //    LLM's classification, so "LLM suggests ..." has something to show.
  const overrideKey = Object.keys(PAPER_TYPE_LABELS).find((key) => key !== llmTypeKey)!;
  await page.getByRole("button", { name: /^Analysis/ }).click();
  await page.getByLabel("Override paper type").click();
  await page.getByRole("option", { name: PAPER_TYPE_LABELS[overrideKey] }).click();
  await waitFor(
    async () => {
      const detail = await getPaperDetail(page, paperId);
      return (
        detail.classification?.source === "human" && detail.classification.primary.key === overrideKey
      );
    },
    { description: "the type override persists (source=human, primary=override)", timeoutMs: 30_000 },
  );
  await expect(page.locator(`[data-type-key="${overrideKey}"]`).first()).toBeVisible();
  // Every type mark (the header's tag and the Analysis row's badge) shows the override.
  await expect(page.locator(`[data-type-key]:not([data-type-key="${overrideKey}"])`)).toHaveCount(0);
  const suggestion = page.locator("[data-testid='llm-suggestion']");
  await expect(suggestion).toBeVisible();
  await expect(suggestion).toContainText("LLM suggests");

  // 5. Reprocess the analyze step through the UI menu, and wait for that exact queue item's
  //    terminal SSE event (the POST response carries the new reprocess item id).
  await startItemEventLog(page);
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Reprocess one step" }).click();
  const [reprocessResponse] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === "POST" && r.url().includes(`/api/v1/papers/${paperId}/reprocess`),
    ),
    page.getByRole("menuitem", { name: "Analyze (LLM)" }).click(),
  ]);
  expect(reprocessResponse.ok(), "the reprocess POST succeeded").toBe(true);
  const reprocessBody = (await reprocessResponse.json()) as {
    queue: { item_id: string } | null;
  };
  const reprocessItemId = reprocessBody.queue?.item_id;
  expect(reprocessItemId, "the reprocess response carries the new queue item").toBeDefined();
  await waitFor(
    async () =>
      (await itemEvents(page)).some(
        (event) =>
          event.item_id === reprocessItemId && (event.state === "done" || event.state === "failed"),
      ),
    {
      description: "the reprocess (analyze) queue item reaches a terminal state",
      timeoutMs: 300_000,
    },
  );
  const reprocessed = await getPaperDetail(page, paperId);
  expect(reprocessed.queue).toBeNull();
  expect(reprocessed.analysis_status).toBe("done");
  expect(reprocessed.classification?.source).toBe("human");
  expect(reprocessed.classification?.primary.key).toBe(overrideKey);
  expect(reprocessed.classification?.llm_suggestion?.primary.key).toBe(llmTypeKey);
  // The page still shows the human type with the LLM suggestion next to it.
  await expect(page.locator(`[data-type-key="${overrideKey}"]`).first()).toBeVisible();
  // Every type mark (the header's tag and the Analysis row's badge) shows the override.
  await expect(page.locator(`[data-type-key]:not([data-type-key="${overrideKey}"])`)).toHaveCount(0);
  await expect(page.locator("[data-testid='llm-suggestion']")).toContainText("LLM suggests");

  // 6. The graph view, centered on the paper paper (the paper's Graph link uses hops=1).
  await page.getByRole("link", { name: "Graph of this paper" }).click();
  await expect(page).toHaveURL(/\/graph\?center=/);
  await expect(page.getByRole("heading", { name: "Graph" })).toBeVisible();
  const graph = await getLocalGraph(page, `scope=ego&center=${paperId}&hops=1`);
  expect(graph.nodes.length, "the ego graph has the paper and its references").toBeGreaterThanOrEqual(2);
  // The counts line's "N nodes, M edges" is DOM, not canvas pixels: it must match the API response.
  const countText = page.getByTestId("graph-stats");
  await expect(countText).toContainText(`${graph.nodes.length} nodes, ${graph.edges.length} edges`, {
    timeout: 30_000,
  });
  // The canvas container is mounted and has a real size.
  const canvas = page.locator("[data-testid='graph-canvas']");
  await expect(canvas).toBeVisible();
  const canvasBox = await canvas.boundingBox();
  expect(canvasBox?.width).toBeGreaterThan(200);
  expect(canvasBox?.height).toBeGreaterThan(200);
  // Controls are DOM: scope links, both layouts, and the edge-type filter switches (in Legend).
  await expect(page.getByRole("radiogroup", { name: "Layout" }).getByRole("radio", { name: "By year" })).toBeVisible();
  await expect(page.getByRole("radiogroup", { name: "Layout" }).getByRole("radio", { name: "Force" })).toBeVisible();
  await page.getByRole("button", { name: "Legend" }).click();
  const edgeFilters = page.getByRole("group", { name: "Edge type filters" });
  const edgeTypeKeys = [...new Set(graph.edges.flatMap((edge) => edge.types))];
  for (const key of edgeTypeKeys) {
    await expect(edgeFilters.getByRole("switch", { name: citationTypeLabel(key) })).toBeVisible();
  }
  // Switching the layout and toggling one edge type off are DOM-observable: the edge count
  // drops to the number of edges that still pass the filter (nodes are always kept).
  await page.getByRole("radiogroup", { name: "Layout" }).getByRole("radio", { name: "By year" }).click();
  if (edgeTypeKeys.length > 0) {
    const hidden = edgeTypeKeys[0];
    await page.getByRole("button", { name: "Legend" }).click();
    await edgeFilters.getByRole("switch", { name: citationTypeLabel(hidden) }).click();
    const remaining = graph.edges.filter(
      (edge) => edge.types.length === 0 || edge.types.some((type) => type !== hidden),
    ).length;
    await expect(countText).toContainText(`${graph.nodes.length} nodes, ${remaining} edges`, {
      timeout: 30_000,
    });
  }

  // 7. Admin usage page: non-zero LLM calls, cross-checked with the API.
  const usage = await getUsage(page, "task");
  expect(usage.totals.calls, "the mock LLM was called during the run").toBeGreaterThan(0);
  const classifyTypeBucket = usage.buckets.find((bucket) => bucket.key === "classify_type");
  expect(classifyTypeBucket?.calls).toBeGreaterThan(0);
  // The admin pages are listed in Settings (Administration), not in the sidebar; Usage opens
  // Activity's Usage view, whose default range (the last 30 days) covers this run.
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await page.getByRole("link", { name: "Usage", exact: true }).click();
  await expect(page).toHaveURL(/\/queue\?view=usage$/);
  await expect(page.getByRole("radiogroup", { name: "Activity view" }).getByRole("radio", { name: "Usage" })).toBeChecked();
  // The totals are four numbers; the first is the calls. The worker may still be
  // processing neighbours in the background, so the page's counts are bounded by the snapshot
  // taken above and a fresh read taken after the page rendered.
  const parseCount = (text: string | null) => Number((text ?? "").replace(/[^0-9]/g, ""));
  const callsTitle = page.getByTestId("usage-total-calls");
  await expect(callsTitle).toHaveText(/^[0-9,]+$/, { timeout: 30_000 });
  // The buckets table lists the tasks with their call counts.
  const bucketRow = page.locator("table tbody tr", { hasText: "classify_type" }).first();
  await expect(bucketRow).toBeVisible();
  const shownCalls = parseCount(await callsTitle.textContent());
  const shownClassifyType = parseCount(await bucketRow.locator("td").nth(1).textContent());
  const usageAfter = await getUsage(page, "task");
  const classifyTypeAfter = usageAfter.buckets.find((bucket) => bucket.key === "classify_type")!;
  expect(shownCalls).toBeGreaterThanOrEqual(usage.totals.calls);
  expect(shownCalls).toBeLessThanOrEqual(usageAfter.totals.calls);
  expect(shownClassifyType).toBeGreaterThanOrEqual(classifyTypeBucket!.calls);
  expect(shownClassifyType).toBeLessThanOrEqual(classifyTypeAfter.calls);

  // Admin models page: one row per LLM task with its model id.
  const models = await getModels(page);
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await page.getByRole("link", { name: "Models", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Models" })).toBeVisible();
  const modelRows = page.locator("table tbody tr");
  await expect(modelRows).toHaveCount(LLM_TASKS.length, { timeout: 30_000 });
  for (const task of LLM_TASKS) {
    const row = page.locator("table tbody tr", { hasText: task }).first();
    await expect(row.locator("td").first()).toHaveText(task);
    await expect(row).toContainText(models[task]);
  }

  // 8. Invariants held for the whole run: at most one `running` item (2 workers), and no queue
  //    item for a paper that is not in the library.
  expect(watch.violations).toEqual([]);
  expect(watch.maxRunning).toBeLessThanOrEqual(1);
}

/** "background" -> "Background" (the chip/filter label, `citationTypeLabel`). */
function citationTypeLabel(key: string): string {
  return key
    .split("_")
    .map((part, index) => (index === 0 ? part.charAt(0).toUpperCase() + part.slice(1) : part))
    .join(" ");
}

/** One `queue.item` SSE event as seen by the page: item id + new state. */
interface ItemEvent {
  item_id: string;
  state: string;
}

/**
 * Start recording `queue.item` events from the app's SSE stream (`/api/v1/events`, the same
 * channel the UI's `useEvents()` uses) into `window.__itemEvents` — the same technique as
 * sprint1.spec.ts, so a terminal event of a specific item cannot be missed by a poll cycle.
 */
async function startItemEventLog(page: Page): Promise<void> {
  await page.evaluate(() => {
    const w = window as unknown as { __itemEvents?: ItemEvent[] };
    w.__itemEvents = [];
    const source = new EventSource("/api/v1/events");
    source.addEventListener("queue.item", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as ItemEvent;
      w.__itemEvents!.push({ item_id: data.item_id, state: data.state });
    });
  });
}

/** The `queue.item` events recorded since {@link startItemEventLog}. */
async function itemEvents(page: Page): Promise<ItemEvent[]> {
  return page.evaluate(
    () => (window as unknown as { __itemEvents?: ItemEvent[] }).__itemEvents ?? [],
  );
}
