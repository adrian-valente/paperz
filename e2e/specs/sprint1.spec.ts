/**
 * T12b sprint-1 end-to-end scenario (planning/2026-11-26-sprint.md, objective 9: one Playwright
 * test covering objectives 3-7 against mocked external sources).
 *
 * Runs against the isolated `docker-compose.e2e.yml` stack (mock sources in --synthetic mode,
 * two worker replicas). The scenario:
 *
 *   1. bootstrap the admin through /setup;
 *   2. add a seed paper through the UI (a recorded-fixture paper, DOI 10.1038/nature12373);
 *   3. watch it reach `ready` in the library UI — live via SSE, no page reloads;
 *   4. check depth-1 items appear in the queue view;
 *   5. pause the queue and verify nothing new starts while items remain queued;
 *   6. resume;
 *   7. bump a queued item and verify it runs next;
 *   8. upload a PDF for a `needs_pdf` paper from the Needs-PDF page and verify it resumes to
 *      `ready`;
 *   9. throughout, poll `GET /api/v1/queue` and assert there is never more than one `running`
 *      item although 2 workers run, and never any depth-3 item.
 *
 * All waits are condition-based (waitFor / expect polling) with generous timeouts.
 */

import { expect, test } from "@playwright/test";

import {
  InvariantWatch,
  getPaper,
  getQueue,
  listPapers,
  makePdfBuffer,
  waitFor,
  type QueueItemView,
} from "../helpers";

/** A recorded-fixture seed paper (DOI + arXiv + PubMed/PMC): fixtures win over synthetic. */
const SEED_IDENTIFIER = "10.1038/nature12373";
const SEED_TITLE = "Nanometer scale thermometry in a living cell";

const ADMIN = {
  name: "E2E Admin",
  email: "admin@e2e.test",
  password: "correct-horse-battery-staple",
};

test("sprint 1 end-to-end: seed to ready, exploration, queue controls, needs_pdf resume", async ({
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

async function runScenario(page: import("@playwright/test").Page, watch: InvariantWatch): Promise<void> {
  // 1. Bootstrap the admin through /setup (first signup becomes admin).
  await page.goto("/setup");
  await page.getByLabel("Name").fill(ADMIN.name);
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password", { exact: true }).fill(ADMIN.password);
  await page.getByLabel("Repeat password").fill(ADMIN.password);
  await page.getByRole("button", { name: "Create admin account" }).click();
  await expect(page).toHaveURL(/\/library$/);
  await expect(page.getByRole("heading", { name: "Library" })).toBeVisible();

  // Marker proving later UI updates are live (SSE) and not full page reloads.
  await page.evaluate(() => {
    (window as unknown as { __e2eMarker?: string }).__e2eMarker = "alive";
  });

  // 2. Add the seed through the add-paper dialog.
  await page.getByRole("button", { name: "Add paper" }).click();
  const addDialog = page.getByRole("dialog");
  await addDialog.getByLabel("Identifier or URL").fill(SEED_IDENTIFIER);
  await addDialog.getByRole("button", { name: "Add paper" }).click();
  const resultLink = addDialog.getByRole("link", { name: /^Open / });
  await expect(resultLink).toBeVisible({ timeout: 30_000 });
  await expect(addDialog.getByText("Added to your library")).toBeVisible();
  const seedHref = await resultLink.getAttribute("href");
  expect(seedHref).toMatch(/^\/papers\//);
  const seedId = seedHref!.split("/").pop()!;
  await page.keyboard.press("Escape");

  // 3. Watch the seed reach `ready` in the library UI (live updates, no reloads).
  const seedRow = page.locator("tbody tr", { hasText: SEED_TITLE });
  await expect(seedRow).toBeVisible({ timeout: 30_000 });
  // Status is the 5th column (Title, First author, Year, Venue, Status, ...).
  await expect(seedRow.locator("td").nth(4)).toContainText("Ready", { timeout: 180_000 });
  // Objective 4: the OA seed got its PDF downloaded and stored.
  await expect
    .poll(async () => (await getPaper(page, seedId)).pdf_status, { timeout: 30_000 })
    .toBe("found");
  // Objective 5: the seed's references were discovered as an exploration run.
  await expect
    .poll(
      async () => {
        const response = await page.request.get("/api/v1/exploration-runs?limit=50");
        if (!response.ok()) return -1;
        const body = (await response.json()) as {
          items: Array<{ counts: { discovered: number } }>;
        };
        return body.items.length === 1 ? body.items[0].counts.discovered : -1;
      },
      { timeout: 60_000 },
    )
    .toBeGreaterThanOrEqual(3);

  // 4. Depth-1 items appear in the queue view (Up next table, Depth column = 5th cell).
  await page.getByRole("link", { name: "Queue" }).click();
  await expect(page.getByRole("heading", { name: "Queue" })).toBeVisible();
  await waitFor(
    async () => (await getQueue(page)).next_items.some((i) => i.depth === 1 && i.state === "queued"),
    { description: "depth-1 items queued after the seed", timeoutMs: 120_000 },
  );
  await expect(async () => {
    const depthCells = await page.locator("table tbody tr td:nth-child(5)").allTextContents();
    expect(depthCells).toContain("1");
  }).toPass({ timeout: 60_000 });

  // 5. Pause: the running item finishes its step, then nothing new starts while items remain.
  const pauseButton = page.getByRole("button", { name: "Pause queue" });
  await expect(pauseButton).toBeEnabled({ timeout: 30_000 });
  await pauseButton.click();
  const pauseDialog = page.getByRole("dialog");
  await pauseDialog.getByRole("button", { name: "Confirm pause" }).click();
  await expect(page.getByText("Queue paused")).toBeVisible({ timeout: 30_000 });
  await waitFor(async () => (await getQueue(page)).running === null, {
    description: "the running item drains after pausing",
    timeoutMs: 120_000,
  });
  const queuedWhilePaused = (await getQueue(page)).counts.by_state["queued"] ?? 0;
  expect(queuedWhilePaused).toBeGreaterThan(0); // the check below is not vacuous
  const sampleUntil = Date.now() + 12_000;
  while (Date.now() < sampleUntil) {
    const overview = await getQueue(page);
    expect(overview.running, "no new item may start while paused").toBeNull();
    await page.waitForTimeout(500);
  }

  // 6. Resume: claiming continues.
  await page.getByRole("button", { name: "Resume queue" }).click();
  await expect(page.getByText("Queue paused")).toBeHidden({ timeout: 30_000 });
  await waitFor(async () => (await getQueue(page)).running !== null, {
    description: "an item starts running after resume",
    timeoutMs: 60_000,
  });

  // 7. Bump a queued item: it must run next (after the current one finishes its step).
  const target = (await getQueue(page)).next_items.find((i) => i.state === "queued");
  expect(target, "a queued item to bump").toBeDefined();
  const targetItem: QueueItemView = target!;
  const targetRow = page.locator("table tbody tr", { hasText: targetItem.paper.title ?? "" });
  await targetRow.getByRole("button", { name: "Bump" }).click();
  await waitFor(async () => (await getQueue(page)).running?.paper.id === targetItem.paper.id, {
    description: `bumped item ${targetItem.paper.title} runs next`,
    timeoutMs: 120_000,
  });

  // 8. A paywalled reference ends up `needs_pdf`; upload a PDF from the Needs-PDF page and
  //    check the paper resumes to `ready`.
  await waitFor(async () => (await listPapers(page, "&status=needs_pdf")).length > 0, {
    description: "a needs_pdf paper appears",
    timeoutMs: 240_000,
  });
  const needsPdf = (await listPapers(page, "&status=needs_pdf"))[0];
  await page.getByRole("link", { name: "Needs PDF" }).click();
  await expect(page.getByRole("heading", { name: "Needs PDF" })).toBeVisible();
  const needsRow = page.locator(`tbody tr:has(a[href*="${needsPdf.id}"])`);
  await expect(needsRow).toBeVisible({ timeout: 60_000 });
  await needsRow.locator('input[type="file"]').setInputFiles({
    name: "uploaded.pdf",
    mimeType: "application/pdf",
    buffer: makePdfBuffer(),
  });
  await expect(needsRow.getByText("uploaded — the paper resumes processing")).toBeVisible({
    timeout: 60_000,
  });
  await waitFor(async () => (await getPaper(page, needsPdf.id)).status !== "needs_pdf", {
    description: "the uploaded paper leaves needs_pdf",
    timeoutMs: 60_000,
  });
  await waitFor(async () => (await getPaper(page, needsPdf.id)).status === "ready", {
    description: "the uploaded paper reaches ready",
    timeoutMs: 240_000,
  });

  // 9. Invariants held for the whole run: at most one `running` item (2 workers), no depth-3
  //    queue items.
  expect(watch.violations).toEqual([]);
  expect(watch.maxRunning).toBeLessThanOrEqual(1);
  expect(watch.maxItemDepth).toBeLessThanOrEqual(2);
  // The UI updated live the whole time: no full page reload wiped the marker.
  expect(await page.evaluate(() => (window as unknown as { __e2eMarker?: string }).__e2eMarker)).toBe(
    "alive",
  );
}
