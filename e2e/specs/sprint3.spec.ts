/**
 * End-to-end scenario of label pools, LLM labelling, human overrides, the backfill, label
 * merge/rename, review pages, the library's label filter and the graph highlight.
 *
 * Runs against the isolated `docker-compose.e2e.yml` stack (mock sources in --synthetic mode,
 * mock GROBID + mock LLM answers for the labelling and review tasks on the same mock service,
 * two worker replicas). The scenario:
 *
 *   1. the admin creates a pool "Topics" (with guidance) in `/admin/labels`;
 *   2. a seed paper is added; it reaches `ready` and its paper page shows LLM label chips from
 *      the pool (the mock `label_paper` answer proposes Title-Case labels from the title words);
 *   3. a human adds a label and removes an LLM label on the paper page; reprocessing the paper's
 *      analyze step (which re-runs the labelling sub-step) keeps both choices;
 *   4. the pool's description is edited (version bump → its labellings go stale), then "Label
 *      existing papers" on the pool: the estimate dialog shows the counts, confirming enqueues
 *      the reprocess items (priority 80, label sub-step only), which appear in the queue and
 *      finish — and the human choices on the seed still survive the backfill relabel;
 *   5. `/labels`: the recently-created feed lists the LLM-created labels; one label is merged
 *      into another (the merged label's papers now carry the target) and the target is renamed
 *      (the old name stays as an alias);
 *   6. the label page: "Write review" (with the estimate; review pages are opt-in, nothing
 *      is built automatically) builds a review page whose `[@key]`
 *      citations render as links to the paper pages (the mock's invented key is stripped by the
 *      engine and never rendered); a human edit saves a new revision; the history shows the diff
 *      and restoring the LLM build works;
 *   7. the library: filter by label via the one combobox over all pools (no pool select);
 *      the list shows only labelled papers and the URL round-trips label_id; the free-form
 *      search box finds papers by label name;
 *   8. the graph: highlighting the label dims every node that does not carry it (canvas state
 *      cross-checked with the API's `label_ids`);
 *   9. throughout, the invariant watcher asserts never more than one `running` queue item (2
 *      workers) and no queue item deeper than `exploration.max_depth` = 2.
 *
 * All waits are condition-based (waitFor / expect polling / SSE events) with generous timeouts;
 * the only timeouts are upper bounds.
 */

import { expect, test, type Page } from "@playwright/test";

import {
  InvariantWatch,
  addPaperViaUi,
  getLabelDetail,
  getLocalGraph,
  getPaperDetail,
  getPoolLabels,
  getQueue,
  getRecentLabels,
  getReviewPage,
  getReviewRevisions,
  listLabelPools,
  listPapers,
  setupAdmin,
  waitFor,
  waitForAnalyzed,
  type LabelView,
} from "../helpers";

/**
 * A synthetic seed the mock sources deterministically treat as open access
 * (`synthetic_is_oa` in `paperz.devtools.mock_sources`), so it gets a PDF and goes through
 * parse + analyze (incl. the labelling sub-step) with the mocks.
 */
const SEED_DOI = "10.9999/paperz-sprint3-seed";

const POOL_NAME = "Topics";
const HUMAN_LABEL = "E2E Human Label";
const RENAMED_LABEL = "E2E Reviewed Topics";
/** The invented citation key the mock review answers emit; the engine must strip it. */
const INVENTED_KEY = "mock-invented-key";

test("sprint 3 end-to-end: pools, labelling, overrides, backfill, merge/rename, review page, library filter, graph highlight", async ({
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
  // 1. The admin creates the pool "Topics" (with guidance) in /admin/labels.
  await setupAdmin(page);
  await page.goto("/admin/labels");
  await expect(page.getByRole("heading", { name: "Label pools" })).toBeVisible();
  await page.getByRole("button", { name: "Create pool" }).click();
  const createDialog = page.getByRole("dialog");
  await expect(createDialog.getByRole("heading", { name: "Create label pool" })).toBeVisible();
  await createDialog.getByLabel("Name").fill(POOL_NAME);
  await createDialog.getByLabel("Description").fill("Main topics of the papers in this library.");
  await createDialog
    .getByLabel("Guidance for the LLM")
    .fill("Short, reusable, Title Case names; prefer existing labels over new ones.");
  await createDialog.getByRole("button", { name: "Create pool" }).click();
  await waitFor(async () => (await listLabelPools(page)).some((p) => p.name === POOL_NAME), {
    description: "the pool Topics is created (GET /label-pools)",
  });
  const pool = (await listLabelPools(page)).find((p) => p.name === POOL_NAME)!;
  expect(pool.version).toBe(1);
  await expect(page.locator("table tbody tr", { hasText: POOL_NAME }).first()).toBeVisible();

  // 2. Add a seed paper; it reaches `ready` and carries LLM labels from the pool.
  await page.goto("/library");
  const seedId = await addPaperViaUi(page, SEED_DOI);
  await waitForAnalyzed(page, seedId, {
    description: "the sprint-3 seed reaches ready with analysis done (incl. labelling)",
    timeoutMs: 300_000,
  });
  let detail = await getPaperDetail(page, seedId);
  await waitFor(
    async () => {
      detail = await getPaperDetail(page, seedId);
      const group = detail.labels.find((g) => g.pool_id === pool.id);
      return group != null && group.labels.some((l) => l.source === "llm" && !l.rejected);
    },
    { description: "the seed carries LLM labels from the Topics pool", timeoutMs: 60_000 },
  );
  const seedGroup = detail.labels.find((g) => g.pool_id === pool.id)!;
  const llmLabels = seedGroup.labels.filter((l) => l.source === "llm" && !l.rejected);
  expect(llmLabels.length, "the mock LLM proposed at least one label").toBeGreaterThan(0);
  const removedLabel = llmLabels[0];

  // The paper page shows the LLM chips of the pool.
  await page.goto(`/papers/${seedId}`);
  await expect(page.locator(`[data-label-id="${removedLabel.label_id}"][data-source="llm"]`)).toBeVisible();

  // 3. Human adds a label (created new) and removes an LLM label on the paper page.
  const poolRow = page.locator(`[data-testid="pool-row-${pool.id}"]`);
  await page.getByRole("button", { name: "Add label" }).click();
  const addPop = page.locator("[data-slot='popover-content']").last();
  await addPop.getByRole("radio", { name: POOL_NAME }).click();
  await addPop.getByLabel(`Search labels in ${POOL_NAME}`).fill(HUMAN_LABEL);
  await addPop.getByRole("button", { name: `Create “${HUMAN_LABEL}”` }).click();
  await waitFor(
    async () => {
      const d = await getPaperDetail(page, seedId);
      const group = d.labels.find((g) => g.pool_id === pool.id);
      return (
        group?.labels.some((l) => l.name === HUMAN_LABEL && l.source === "human" && !l.rejected) ?? false
      );
    },
    { description: "the human-created label is on the seed (source=human)", timeoutMs: 30_000 },
  );
  const humanLabel = (await getPoolLabels(page, pool.id)).find((l) => l.name === HUMAN_LABEL);
  expect(humanLabel, "the human label exists in the pool").toBeDefined();
  await expect(page.locator(`[data-label-id="${humanLabel!.id}"][data-source="human"]`)).toBeVisible();

  await poolRow.getByRole("button", { name: `Remove label ${removedLabel.name}`, exact: true }).click();
  await waitFor(
    async () => {
      const d = await getPaperDetail(page, seedId);
      const group = d.labels.find((g) => g.pool_id === pool.id);
      return group?.labels.some((l) => l.label_id === removedLabel.label_id && l.rejected) ?? false;
    },
    { description: "the LLM label is marked removed (rejected) on the seed", timeoutMs: 30_000 },
  );
  await expect(page.locator("[data-testid='removed-labels']")).toContainText(removedLabel.name);

  // Reprocess the paper's analyze step (which re-runs the labelling sub-step): both human
  // choices must survive.
  await startItemEventLog(page);
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Reprocess one step" }).click();
  const [reprocessResponse] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === "POST" && r.url().includes(`/api/v1/papers/${seedId}/reprocess`),
    ),
    page.getByRole("menuitem", { name: "Analyze (LLM)" }).click(),
  ]);
  expect(reprocessResponse.ok(), "the reprocess POST succeeded").toBe(true);
  const reprocessBody = (await reprocessResponse.json()) as { queue: { item_id: string } | null };
  const reprocessItemId = reprocessBody.queue?.item_id;
  expect(reprocessItemId, "the reprocess response carries the new queue item").toBeDefined();
  await waitFor(
    async () =>
      (await itemEvents(page)).some(
        (event) => event.item_id === reprocessItemId && (event.state === "done" || event.state === "failed"),
      ),
    { description: "the reprocess (analyze) queue item reaches a terminal state", timeoutMs: 300_000 },
  );
  await waitFor(
    async () => {
      const d = await getPaperDetail(page, seedId);
      const group = d.labels.find((g) => g.pool_id === pool.id);
      if (group == null) return false;
      const human = group.labels.find((l) => l.name === HUMAN_LABEL);
      const removed = group.labels.find((l) => l.label_id === removedLabel.label_id);
      return (
        human != null && human.source === "human" && !human.rejected &&
        removed != null && removed.rejected
      );
    },
    { description: "the human add and the human removal survive the relabel", timeoutMs: 60_000 },
  );
  await expect(page.locator(`[data-label-id="${humanLabel!.id}"]`)).toBeVisible();

  // 4. Edit the pool's description (bumps its version, marks its labellings stale), then run
  //    "Label existing papers": the estimate dialog shows the counts, confirming enqueues the
  //    reprocess items (label sub-step only), which appear in the queue and finish.
  await page.goto("/admin/labels");
  const adminPoolRow = page.locator("table tbody tr", { hasText: POOL_NAME }).first();
  await adminPoolRow.getByRole("button", { name: "Edit", exact: true }).click();
  const editDialog = page.getByRole("dialog");
  await expect(editDialog.getByRole("heading", { name: `Edit pool “${POOL_NAME}”` })).toBeVisible();
  await editDialog.getByLabel("Description").fill("Main topics of the papers in this library (v2).");
  await expect(editDialog.getByText("Labellings become stale")).toBeVisible();
  await editDialog.getByRole("button", { name: "Save pool" }).click();
  await waitFor(
    async () => (await listLabelPools(page)).find((p) => p.id === pool.id)?.version === 2,
    { description: "editing the pool description bumps its version to 2 (labellings go stale)" },
  );

  await adminPoolRow.getByRole("button", { name: `More actions for ${POOL_NAME}` }).click();
  await page.getByRole("menuitem", { name: "Label existing papers…" }).click();
  const backfillDialog = page.getByRole("dialog");
  await expect(
    backfillDialog.getByRole("heading", { name: `Label existing papers — “${POOL_NAME}”` }),
  ).toBeVisible();
  await expect(backfillDialog.getByText(/will be labelled/)).toBeVisible({ timeout: 30_000 });
  const confirmButton = backfillDialog.getByRole("button", { name: /^Label \d+ papers?$/ });
  const confirmText = await confirmButton.textContent();
  const enqueuedMatch = /(\d+) paper/.exec(confirmText ?? "");
  expect(enqueuedMatch, `the confirm button names the paper count (${confirmText})`).not.toBeNull();
  const enqueuedCount = Number(enqueuedMatch![1]);
  expect(enqueuedCount).toBeGreaterThan(0);
  await confirmButton.click();
  await expect(backfillDialog.getByText("Enqueued", { exact: true })).toBeVisible({ timeout: 30_000 });
  await backfillDialog.locator("[data-slot='dialog-footer']").getByRole("button", { name: "Close" }).click();
  await waitFor(
    async () => {
      const q = await getQueue(page);
      return q.next_items.some((i) => i.priority >= 80) || (q.running?.priority ?? -1) >= 80;
    },
    { description: "the backfill reprocess items (priority 80) appear in the queue", timeoutMs: 30_000 },
  );
  await waitFor(
    async () => {
      const q = await getQueue(page);
      const backfillLeft =
        q.next_items.filter((i) => i.priority >= 80).length + ((q.running?.priority ?? -1) >= 80 ? 1 : 0);
      const labelled = (await listPapers(page)).filter((p) =>
        (p.labels ?? []).some((c) => c.pool_id === pool.id),
      ).length;
      return backfillLeft === 0 && labelled >= enqueuedCount;
    },
    {
      description: "the backfill items finish and the papers carry pool labels",
      timeoutMs: 420_000,
      intervalMs: 1_000,
    },
  );
  // The backfill relabelled the seed as well: both human choices still survive.
  await waitFor(
    async () => {
      const d = await getPaperDetail(page, seedId);
      const group = d.labels.find((g) => g.pool_id === pool.id);
      if (group == null) return false;
      const human = group.labels.find((l) => l.name === HUMAN_LABEL);
      const removed = group.labels.find((l) => l.label_id === removedLabel.label_id);
      return (
        human != null && human.source === "human" && !human.rejected &&
        removed != null && removed.rejected
      );
    },
    { description: "the human add and removal also survive the backfill relabel", timeoutMs: 60_000 },
  );

  // 5. /labels: the recently-created feed lists LLM-created labels; merge one label into the
  //    human one; rename the target (the old name stays as an alias).
  await page.goto("/labels");
  await expect(page.getByRole("heading", { name: "Labels", exact: true })).toBeVisible();
  const recent = await getRecentLabels(page);
  const llmCreated = recent.filter((l) => l.created_by === "llm" && l.pool_id === pool.id);
  expect(llmCreated.length, "the feed lists LLM-created labels of the pool").toBeGreaterThan(0);
  const recentFeed = page.locator("section[aria-label='Recently created labels']");
  await expect(recentFeed).toBeVisible();
  const firstFeedItem = recentFeed.locator("li", { hasText: llmCreated[0].name }).first();
  await expect(firstFeedItem.getByRole("link", { name: llmCreated[0].name, exact: true })).toBeVisible();
  await expect(firstFeedItem).toContainText("LLM");

  const poolLabels = await getPoolLabels(page, pool.id);
  const human = poolLabels.find((l) => l.id === humanLabel!.id);
  expect(human).toBeDefined();
  const mergeSource = poolLabels
    .filter((l) => l.created_by === "llm" && l.merged_into == null && l.id !== human!.id && l.paper_count > 0)
    .sort((a, b) => b.paper_count - a.paper_count)[0];
  expect(mergeSource, "an LLM label with papers exists to merge").toBeDefined();
  const sourcePapers = (await getLabelDetail(page, mergeSource!.id)).papers.map((p) => p.paper.id);
  expect(sourcePapers.length).toBeGreaterThan(0);

  const poolSection = page.locator(`section[aria-label="Pool ${POOL_NAME}"]`);
  await poolSection.getByRole("link", { name: mergeSource!.name, exact: true }).click();
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Merge into…" }).click();
  const mergeDialog = page.getByRole("dialog");
  await expect(
    mergeDialog.getByRole("heading", { name: `Merge “${mergeSource!.name}” into…` }),
  ).toBeVisible();
  await mergeDialog.getByLabel("Merge into (same pool)").click();
  await page.getByRole("option", { name: new RegExp(`${escapeRegExp(HUMAN_LABEL)} \\(`) }).click();
  await mergeDialog.getByRole("button", { name: `Merge into ${HUMAN_LABEL}` }).click();
  await waitFor(
    async () => {
      const labels = await getPoolLabels(page, pool.id);
      const target = labels.find((l) => l.id === human!.id);
      const source = labels.find((l) => l.id === mergeSource!.id);
      return target != null && source == null && target.paper_count >= sourcePapers.length;
    },
    { description: "the merge repoints the source label's papers to the target", timeoutMs: 30_000 },
  );
  const targetDetail = await getLabelDetail(page, human!.id);
  const targetPaperIds = new Set(targetDetail.papers.map((p) => p.paper.id));
  for (const paperId of sourcePapers) {
    expect(targetPaperIds.has(paperId), `paper ${paperId} now carries the target label`).toBe(true);
  }

  await expect(page.getByRole("heading", { name: HUMAN_LABEL, level: 1, exact: true })).toBeVisible();
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Rename / describe…" }).click();
  const renameDialog = page.getByRole("dialog");
  await expect(
    renameDialog.getByRole("heading", { name: `Rename / describe “${HUMAN_LABEL}”` }),
  ).toBeVisible();
  await renameDialog.getByLabel("Name").fill(RENAMED_LABEL);
  await renameDialog.getByRole("button", { name: "Save" }).click();
  let renamed: LabelView | undefined;
  await waitFor(
    async () => {
      renamed = (await getPoolLabels(page, pool.id)).find((l) => l.id === human!.id);
      return renamed != null && renamed.name === RENAMED_LABEL && renamed.aliases.includes(HUMAN_LABEL);
    },
    { description: "the rename keeps the old name as an alias", timeoutMs: 30_000 },
  );
  expect(renamed!.aliases).toContain(mergeSource!.name); // the merge added the source's name as an alias

  // 6. The label page: "Write review" (the label has no page yet, and nothing builds one
  //    automatically) — with the estimate — builds the review page; its citations link to
  //    the papers; the invented key is not rendered. Then edit → revision, diff, restore.
  const labelId = human!.id;
  await page.goto(`/labels/${labelId}`);
  await expect(page.getByRole("heading", { name: RENAMED_LABEL, level: 1, exact: true })).toBeVisible();
  // The label page spreads the review over its action bar, the review article and the
  // revisions row; each check is scoped to the part that carries it.
  const labelActions = page.getByTestId("label-actions");
  const reviewArticle = page.getByRole("article", { name: "Review", exact: true });
  const revisionsRow = page.locator("[data-disclosure-row='revisions']");
  await expect(labelActions.getByRole("button", { name: "Write review" })).toBeVisible();
  await expect(page.getByRole("main").getByRole("button", { name: /Update now/ })).toHaveCount(0);

  await labelActions.getByRole("button", { name: "Write review" }).click();
  const rebuildDialog = page.getByRole("dialog");
  await expect(rebuildDialog.getByRole("heading", { name: "Write review" })).toBeVisible();
  await expect(rebuildDialog.getByText(/LLM calls?/)).toBeVisible({ timeout: 30_000 });
  await rebuildDialog.getByRole("button", { name: "Write review" }).click();
  await expect(rebuildDialog.getByText("Build enqueued", { exact: true })).toBeVisible({ timeout: 30_000 });
  await rebuildDialog.locator("[data-slot='dialog-footer']").getByRole("button", { name: "Close" }).click();

  let builtContent = "";
  await waitFor(
    async () => {
      const rp = await getReviewPage(page, labelId);
      builtContent = rp.content_md;
      return rp.last_built_at != null && builtContent.includes("## Overview");
    },
    { description: "the manual build (create page) lands on the review page", timeoutMs: 300_000, intervalMs: 1_000 },
  );
  expect(builtContent).toContain("## Main threads");
  expect(builtContent).not.toContain(INVENTED_KEY); // stripped by the engine's key validation

  const labelPapers = (await getLabelDetail(page, labelId)).papers;
  expect(labelPapers.length).toBeGreaterThan(0);
  const paperIdByKey = new Map(
    labelPapers.map((p) => [p.paper.citation_key, p.paper.id] as const),
  );

  await page.reload();
  await expect(page.getByRole("heading", { name: RENAMED_LABEL, level: 1, exact: true })).toBeVisible();
  await expect(reviewArticle.getByRole("heading", { name: "Overview", level: 2 })).toBeVisible({
    timeout: 30_000,
  });
  // The citations render as links to the paper pages.
  const citedKeys = [...builtContent.matchAll(/\[@([^\]\s,;]+)\]/g)].map((m) => m[1]);
  expect(citedKeys.length, "the built page cites papers").toBeGreaterThan(0);
  const firstKey = citedKeys[0];
  const linkedPaperId = paperIdByKey.get(firstKey);
  expect(linkedPaperId, `cited key ${firstKey} belongs to one of the label's papers`).toBeDefined();
  const citationLink = reviewArticle.locator(`a[href="/papers/${linkedPaperId}"]`).first();
  await expect(citationLink).toBeVisible();
  await expect(citationLink).toHaveAttribute("data-citation-key", firstKey);
  await expect(page.getByText(INVENTED_KEY)).toHaveCount(0);

  // Edit the page: a human save creates a new revision.
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Edit review" }).click();
  const humanEdit = `${builtContent}\n\n## Human note\n\nEdited by the sprint-3 e2e suite.\n`;
  await reviewArticle.getByLabel("Review page Markdown").fill(humanEdit);
  await reviewArticle.getByRole("button", { name: "Save", exact: true }).click();
  await waitFor(
    async () => {
      const rp = await getReviewPage(page, labelId);
      return rp.updated_by === "user" && rp.content_md === humanEdit;
    },
    { description: "the human edit is saved as a new revision", timeoutMs: 30_000 },
  );

  // History: the build (Manual) and the edit are listed; diff the build against the current page;
  // restore the build.
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Revision history" }).click();
  const revisionsList = revisionsRow.locator("ul[aria-label='Revisions']");
  await expect(revisionsList.locator("li").first()).toBeVisible({ timeout: 30_000 });
  const revisionsBefore = await getReviewRevisions(page, labelId);
  expect(revisionsBefore.map((r) => r.trigger)).toEqual(expect.arrayContaining(["manual", "edit"]));
  const buildRow = revisionsList.locator("li", { hasText: "Manual" }).first();
  await buildRow.getByRole("button", { name: "Diff", exact: true }).click();
  const diffView = revisionsRow.locator("[aria-label='Diff']");
  await expect(diffView).toBeVisible();
  await expect(diffView).toContainText("Edited by the sprint-3 e2e suite");
  await buildRow.getByRole("button", { name: "Restore" }).click();
  await waitFor(
    async () => (await getReviewPage(page, labelId)).content_md === builtContent,
    { description: "restoring the LLM build makes its content the page again", timeoutMs: 30_000 },
  );
  const revisionsAfter = await getReviewRevisions(page, labelId);
  expect(revisionsAfter[0].trigger).toBe("restore");
  expect(revisionsAfter.map((r) => r.trigger).sort()).toEqual(
    [...revisionsBefore.map((r) => r.trigger), "restore"].sort(),
  );

  // 7. Library: filter by label through the one combobox over every active pool (no pool
  // select; the pool name is shown next to the label); only labelled papers are listed; the
  // URL round-trips label_id (and no pool_id). Then the free-form search box finds the label
  // by name.
  await page.goto("/library");
  await expect(page.getByRole("heading", { name: "Library" })).toBeVisible();
  // The library has no pool, status, needs-PDF or unexplored-references controls.
  await expect(page.getByLabel("Pool")).toHaveCount(0);
  await expect(page.getByLabel("Status")).toHaveCount(0);
  await expect(page.getByLabel("Needs PDF only")).toHaveCount(0);
  await expect(page.getByLabel("Show unexplored references")).toHaveCount(0);
  const labelFilterButton = page.getByRole("button", { name: /^Label(:|$)/ });
  await labelFilterButton.click();
  const labelPop = page.getByRole("listbox", { name: "Labels" });
  // The option sits under its pool's name (the combobox covers every active pool).
  const labelOption = labelPop
    .getByRole("group", { name: POOL_NAME })
    .getByRole("option", { name: new RegExp(escapeRegExp(RENAMED_LABEL)) });
  await expect(labelOption).toBeVisible();
  await labelOption.click();
  await expect(page).toHaveURL(new RegExp(`[?&]label_id=${labelId}(&|$)`));
  await expect(page).not.toHaveURL(/[?&]pool_id=/);

  const filtered = await listPapers(page, `&label_id=${labelId}`);
  expect(filtered.length, "the label has papers").toBeGreaterThan(0);
  for (const item of filtered) {
    expect(item.labels.some((c) => c.label_id === labelId), `${item.id} carries the label`).toBe(true);
  }
  const rows = page.getByRole("list", { name: "Papers" }).locator("[role='listitem'][data-status]");
  await expect(rows.first()).toBeVisible({ timeout: 30_000 });
  const chipTexts = await rows.locator("[data-testid='label-chips']").allTextContents();
  expect(chipTexts.length).toBeGreaterThan(0);
  for (const text of chipTexts) expect(text).toContain(RENAMED_LABEL);

  // The filter round-trips through the URL.
  await page.reload();
  await expect(page).toHaveURL(/[?&]label_id=/);
  await expect(page).not.toHaveURL(/[?&]pool_id=/);
  await expect(labelFilterButton).toHaveText(new RegExp(escapeRegExp(RENAMED_LABEL)));
  await expect(page.getByRole("group", { name: "Label filter" })).toBeVisible();

  // The free-form search box: searching the label's name finds the labelled papers —
  // every term matches the title, an author, the year or an effective label name/alias.
  await page.goto("/library");
  await expect(page.getByRole("heading", { name: "Library" })).toBeVisible();
  const searchBox = page.getByLabel("Library search");
  await searchBox.fill(RENAMED_LABEL);
  await expect(page).toHaveURL(/[?&]q=/);
  expect(new URL(page.url()).searchParams.get("q")).toBe(RENAMED_LABEL);
  const byLabelName = await listPapers(page, `&q=${encodeURIComponent(RENAMED_LABEL)}`);
  expect(byLabelName.length, "the label name is searchable").toBeGreaterThan(0);
  expect(byLabelName.map((item) => item.id)).toContain(seedId);
  for (const item of byLabelName) {
    expect(
      (item.labels ?? []).some((c) => c.name === RENAMED_LABEL) ||
        (item.title ?? "").toLowerCase().includes(RENAMED_LABEL.toLowerCase()),
      `${item.id} matches the label-name query`,
    ).toBe(true);
  }
  // A nonsense query finds nothing.
  expect((await listPapers(page, "&q=zzqxwvut")).length).toBe(0);

  // 8. Graph: highlight the label; nodes carrying it stay undimmed, the others are dimmed.
  await page.goto(`/graph?center=${seedId}&hops=1`);
  await expect(page.getByRole("heading", { name: "Graph" })).toBeVisible();
  const canvas = page.locator("[data-testid='graph-canvas']");
  await expect(canvas).toBeVisible();
  const graph = await getLocalGraph(page, `scope=ego&center=${seedId}&hops=1`);
  const highlightedIds = graph.nodes
    .filter((n) => (n.label_ids ?? []).includes(labelId))
    .map((n) => n.id);
  expect(highlightedIds.length, "the ego graph has nodes carrying the label").toBeGreaterThan(0);
  expect(highlightedIds).toContain(seedId);

  await page.getByRole("button", { name: "Highlight", exact: true }).click();
  await page.getByLabel("Highlight pool").click();
  await page.getByRole("option", { name: POOL_NAME }).click();
  const highlightButton = page.getByRole("button", { name: "Highlight label" });
  await highlightButton.click();
  const highlightPop = page.locator("[data-slot='popover-content']").last();
  await highlightPop.getByRole("button", { name: new RegExp(escapeRegExp(RENAMED_LABEL)) }).click();
  await expect(highlightButton).toHaveAttribute("aria-pressed", "true");

  await waitFor(
    async () => {
      const states = await readCanvasNodeStates(page);
      return states != null && states.some((s) => s.highlighted);
    },
    { description: "the canvas marks the highlighted nodes", timeoutMs: 30_000 },
  );
  const states = (await readCanvasNodeStates(page))!;
  const highlighted = states.filter((s) => s.highlighted);
  expect(new Set(highlighted.map((s) => s.id))).toEqual(new Set(highlightedIds));
  expect(states.some((s) => s.dimmed), "some nodes are dimmed").toBe(true);
  for (const state of states) {
    expect(state.dimmed).toBe(!state.highlighted);
  }

  // 9. Invariants held for the whole run: at most one `running` item (2 workers), no depth-3
  //    queue items.
  expect(watch.violations).toEqual([]);
  expect(watch.maxRunning).toBeLessThanOrEqual(1);
  expect(watch.maxItemDepth).toBeLessThanOrEqual(2);
}

/** `text` with the RegExp metacharacters escaped. */
function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** One `queue.item` SSE event as seen by the page: item id + new state. */
interface ItemEvent {
  item_id: string;
  state: string;
}

/** Start recording `queue.item` events from `/api/v1/events` into `window.__itemEvents`. */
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

async function itemEvents(page: Page): Promise<ItemEvent[]> {
  return page.evaluate(
    () => (window as unknown as { __itemEvents?: ItemEvent[] }).__itemEvents ?? [],
  );
}

/**
 * The graph canvas' node states, read from the Cytoscape instance Cytoscape registers on its
 * container element (`container._cyreg.cy`) — a state check like sprint2.spec.ts's DOM counts,
 * since the dimming itself is canvas pixels.
 */
async function readCanvasNodeStates(
  page: Page,
): Promise<{ id: string; dimmed: boolean; highlighted: boolean }[] | null> {
  return page.evaluate(() => {
    const el = document.querySelector("[data-testid='graph-canvas']") as unknown as {
      _cyreg?: { cy?: { nodes: () => { id: () => string; data: (k: string) => unknown }[] } };
    } | null;
    const cy = el?._cyreg?.cy;
    if (cy == null) return null;
    return cy.nodes().map((n) => ({
      id: n.id(),
      dimmed: !!n.data("dimmed"),
      highlighted: !!n.data("highlighted"),
    }));
  });
}
