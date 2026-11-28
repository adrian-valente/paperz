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
 *   7. bump a queued item ("Run next") and verify it runs next (via the `queue.item` SSE events, so the
 *      check is robust to the bumped item running and parking again within one poll cycle);
 *   8. upload a PDF for a `needs_pdf` paper from the Needs-PDF page and verify it resumes to
 *      `ready`;
 *   9. throughout, poll `GET /api/v1/queue` and assert there is never more than one `running`
 *      item although 2 workers run, and never any depth-3 item.
 *
 * The stack runs with `exploration.max_depth = 2` pinned explicitly by `make e2e` (SQL on the
 * e2e postgres after migrations; the seeded default is 1 since C1, migration 0006), so the
 * suite keeps enough queued items to exercise pause/bump and keeps testing "no queue item
 * deeper than max depth".
 *
 * All waits are condition-based (waitFor / expect polling) with generous timeouts.
 */

import { expect, test, type Page } from "@playwright/test";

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
  // Find the Status column by its header (sprint 2 added a Type column before it).
  const headers = (await page.locator("thead th").allTextContents()).map((h) => h.trim());
  const statusColumn = headers.indexOf("Status");
  expect(statusColumn, "the library table has a Status column").toBeGreaterThanOrEqual(0);
  await expect(seedRow.locator("td").nth(statusColumn)).toContainText("Ready", { timeout: 180_000 });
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
  await pauseQueueViaUi(page);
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
  await resumeQueueViaUi(page);
  await waitFor(async () => (await getQueue(page)).running !== null, {
    description: "an item starts running after resume",
    timeoutMs: 60_000,
  });

  // 7. Bump a queued item: it must run next. Races handled explicitly:
  //    - the bumped item can run and park again within one poll cycle, so the assertion uses
  //      the live `queue.item` SSE events (which cannot be missed) instead of polling `running`;
  //    - the target is taken from the UI table itself (first row's paper link), so the row
  //      always exists when clicked; if it still vanishes mid-click (state changed between
  //      reading and clicking), the click is retried with the next row;
  //    - the queue is paused first, so no new claim can happen between the bump and the
  //      observation: after resume, the first item to start running (after any item that was
  //      already in flight at bump time) must be the bumped one.
  await pauseQueueViaUi(page);
  await waitFor(
    async () => {
      const overview = await getQueue(page);
      return overview.paused && overview.running === null;
    },
    { description: "the queue is paused and the running item drained (before the bump)", timeoutMs: 120_000 },
  );
  // Give a claim that was already in flight when the pause landed time to surface.
  await page.waitForTimeout(1_000);
  await waitFor(async () => (await getQueue(page)).running === null, {
    description: "still nothing running after the pause settled",
    timeoutMs: 30_000,
  });
  const runningBeforeBump = (await getQueue(page)).running?.id ?? null;
  await startItemEventLog(page);
  let targetItem: QueueItemView | undefined;
  let bumpBaseline = -1;
  for (let attempt = 0; attempt < 20; attempt++) {
    const firstRow = page.locator("table tbody tr").first();
    const href = await firstRow.locator("a[href*='/papers/']").first().getAttribute("href").catch(() => null);
    const paperId = href?.split("/papers/")[1];
    if (paperId === undefined) {
      await page.waitForTimeout(500);
      continue;
    }
    const overview = await getQueue(page);
    targetItem = overview.next_items.find((i) => i.paper.id === paperId && i.state === "queued");
    if (targetItem === undefined) {
      await page.waitForTimeout(500);
      continue;
    }
    const [bumpResponse] = await Promise.all([
      page
        .waitForResponse(
          (r) => r.request().method() === "PATCH" && r.url().includes("/api/v1/queue/items/"),
          { timeout: 5_000 },
        )
        .catch(() => null),
      firstRow.getByRole("button", { name: "Run next" }).click({ timeout: 5_000 }).catch(() => null),
    ]);
    if (bumpResponse !== null && bumpResponse.ok()) {
      bumpBaseline = (await itemEvents(page)).length; // events before the bump are not "next"
      break;
    }
    // The PATCH may have been applied even though its response was lost in transit — check the
    // item's priority before retrying with another row.
    const after = await getQueue(page);
    const bumpedItem = after.next_items.find((i) => i.id === targetItem!.id);
    if (bumpedItem !== undefined && bumpedItem.priority > 100) {
      bumpBaseline = (await itemEvents(page)).length;
      break;
    }
    // the row vanished or the click was blocked — retry with the (new) first row
  }
  expect(targetItem, "a queued item to bump").toBeDefined();
  expect(bumpBaseline, "the bump PATCH succeeded (retried up to 20 times)").toBeGreaterThanOrEqual(0);
  await resumeQueueViaUi(page);
  await waitFor(
    async () =>
      (await itemEvents(page)).slice(bumpBaseline).some((e) => e.item_id === targetItem!.id && e.state === "running"),
    { description: "the bumped item starts running after the resume", timeoutMs: 120_000 },
  );
  const firstNext = (await itemEvents(page))
    .slice(bumpBaseline)
    .filter((e) => e.state === "running" && e.item_id !== runningBeforeBump)
    .at(0);
  expect(
    firstNext?.item_id,
    `the bumped item (${targetItem!.paper.title}) must be the first to run after the bump`,
  ).toBe(targetItem!.id);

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


/** Pause the queue through the UI (button + confirm dialog) and wait for the paused banner. */
async function pauseQueueViaUi(page: Page): Promise<void> {
  const pauseButton = page.getByRole("button", { name: "Pause queue" });
  await expect(pauseButton).toBeEnabled({ timeout: 30_000 });
  await pauseButton.click();
  const pauseDialog = page.getByRole("dialog");
  await pauseDialog.getByRole("button", { name: "Confirm pause" }).click();
  // The banner is the source of truth: it appears via the SSE-driven refetch once the pause is
  // committed server-side. If the mutation's own response was lost in transit ("Failed to
  // fetch"), the dialog stays open and would block later clicks — close it in that case.
  await expect(page.getByText("Queue paused")).toBeVisible({ timeout: 30_000 });
  if (await pauseDialog.isVisible().catch(() => false)) {
    await pauseDialog.getByRole("button", { name: "Close" }).click({ timeout: 5_000 }).catch(() => {
      void page.keyboard.press("Escape");
    });
    await expect(pauseDialog).toBeHidden({ timeout: 5_000 }).catch(() => null);
  }
}

/** Resume the queue through the UI and wait for the paused banner to disappear. */
async function resumeQueueViaUi(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Resume queue" }).click();
  await expect(page.getByText("Queue paused")).toBeHidden({ timeout: 30_000 });
}

/** One `queue.item` SSE event as seen by the page: item id + new state. */
interface ItemEvent {
  item_id: string;
  state: string;
}

/**
 * Start recording `queue.item` events from the app's SSE stream (`/api/v1/events`, the same
 * channel the UI's `useEvents()` uses) into `window.__itemEvents`, so a step can assert on
 * the exact order in which items start running — including items that run and park again
 * within a single poll cycle.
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
