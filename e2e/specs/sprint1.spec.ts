/**
 * End-to-end scenario of the core loop (add a paper, queue controls, needs_pdf resume) in one
 * Playwright test, against mocked external sources.
 *
 * Runs against the isolated `docker-compose.e2e.yml` stack (mock sources in --synthetic mode,
 * two worker replicas). The scenario:
 *
 *   1. bootstrap the admin through /setup;
 *   2. add a paper through the UI (a recorded-fixture paper, DOI 10.1038/nature12373);
 *   3. watch it reach `ready` in the library UI — live via SSE, no page reloads — and check
 *      that only that paper was ever queued, and that its references got their metadata
 *      (linked, with abstracts) while staying out of the library;
 *   4. add two more papers so the queue holds several items, then pause the queue and verify
 *      nothing new starts while items remain queued;
 *   5. resume;
 *   6. bump a queued item ("Run next") and verify it runs next (via the `queue.item` SSE events,
 *      so the check is robust to the bumped item running and parking again within one poll cycle);
 *   7. upload a PDF for the `needs_pdf` paper from the Needs-PDF page and verify it resumes to
 *      `ready`;
 *   8. throughout, poll `GET /api/v1/queue` and assert there is never more than one `running`
 *      item although 2 workers run, and never a queue item for a paper that is not in the
 *      library (references are never processed).
 *
 * All waits are condition-based (waitFor / expect polling) with generous timeouts.
 */

import { expect, test, type Page } from "@playwright/test";

import {
  InvariantWatch,
  addPaperViaUi,
  getCitations,
  getPaper,
  getPaperDetail,
  getQueue,
  listPapers,
  makePdfBuffer,
  setupAdmin,
  waitFor,
  type QueueItemView,
} from "../helpers";

/** A recorded-fixture paper (DOI + arXiv + PubMed/PMC): fixtures win over synthetic. */
const PAPER_IDENTIFIER = "10.1038/nature12373";
const PAPER_TITLE = "Nanometer scale thermometry in a living cell";
/** A synthetic DOI the mock sources treat as open access (deterministic). */
const EXTRA_DOI_A = "10.9999/paperz-e2e-a";
/** A synthetic DOI the mock sources deterministically treat as paywalled (no OA candidate). */
const PAYWALLED_DOI = "10.9999/paperz-e2e-paywalled-1";

test("sprint 1 end-to-end: add to ready, library-only queue, queue controls, needs_pdf resume", async ({
  page,
}) => {
  // Three papers are added and processed one at a time through the mocks.
  test.setTimeout(16 * 60 * 1000);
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
  // 1. Bootstrap the admin through /setup (first signup becomes admin).
  await setupAdmin(page);

  // Marker proving later UI updates are live (SSE) and not full page reloads.
  await page.evaluate(() => {
    (window as unknown as { __e2eMarker?: string }).__e2eMarker = "alive";
  });

  // 2. Add the paper through the add-paper dialog.
  const paperId = await addPaperViaUi(page, PAPER_IDENTIFIER);

  // 3. While it processes, only its own queue item exists: sample the queue together with the
  //    detail until the paper is ready, recording every paper id ever seen in the queue.
  //    The invariant watcher (polling every 400 ms for the whole run) additionally asserts no
  //    queue item is ever for a paper outside the library.
  const seenInLibrary = new Map<string, boolean>();
  await waitFor(
    async () => {
      const queue = await getQueue(page);
      for (const item of [queue.running, ...queue.next_items]) {
        if (item !== null) seenInLibrary.set(item.paper.id, item.paper.in_library);
      }
      const detail = await getPaperDetail(page, paperId);
      return detail.status === "ready";
    },
    { description: "the added paper reaches ready (queue sampled meanwhile)", timeoutMs: 300_000 },
  );
  expect(seenInLibrary.get(paperId), "the added paper was queued").toBe(true);
  expect(
    [...seenInLibrary.values()].every((inLibrary) => inLibrary),
    "every queued paper is in the library (references are never queued)",
  ).toBe(true);

  // The library row reached `ready` too, live via SSE (no reloads): the reading list only shows
  // unusual statuses, and every row carries its status in data-status.
  const paperRow = page.getByRole("listitem", { name: PAPER_TITLE });
  await expect(paperRow).toBeVisible({ timeout: 60_000 });
  await expect(paperRow).toHaveAttribute("data-status", "ready", { timeout: 60_000 });
  // The OA paper got its PDF downloaded and stored.
  await expect
    .poll(async () => (await getPaper(page, paperId)).pdf_status, { timeout: 30_000 })
    .toBe("found");

  // The paper's references got their metadata (linked, with abstracts) but stayed out of the
  // library: the library list is library-only, and the reference rows are not in it.
  const outEdges = await getCitations(page, paperId, "out");
  const linked = outEdges.filter((edge) => edge.cited != null);
  expect(linked.length, "the paper's references are linked").toBeGreaterThanOrEqual(3);
  const libraryIds = new Set((await listPapers(page)).map((item) => item.id));
  for (const edge of linked.slice(0, 3)) {
    const citedId = edge.cited!.id;
    expect(libraryIds.has(citedId), "a reference is not in the library list").toBe(false);
    const citedDetail = await getPaperDetail(page, citedId);
    expect(citedDetail.in_library).toBe(false);
    expect(citedDetail.abstract, "the references step fetched the reference's abstract").toBeTruthy();
  }

  // 4. Add an open-access paper and a paywalled one, so the queue holds several items (one
  //    runs, one waits), then pause: the running item finishes its step, then nothing new
  //    starts while items remain.
  const extraIdA = await addPaperViaUi(page, EXTRA_DOI_A);
  const paywalledId = await addPaperViaUi(page, PAYWALLED_DOI);
  await waitFor(
    async () => {
      const queue = await getQueue(page);
      const open = [queue.running, ...queue.next_items].filter((item) => item !== null);
      // Both added papers have an open item (one may already run), and at least one waits in
      // the Up next list for the pause/bump steps below.
      return (
        open.some((item) => item.paper.id === extraIdA) &&
        open.some((item) => item.paper.id === paywalledId) &&
        open.filter((item) => item.state === "queued").length >= 1
      );
    },
    { description: "the two added papers hold open queue items", timeoutMs: 60_000 },
  );
  await page.getByRole("link", { name: "Activity", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Activity" })).toBeVisible();

  await pauseQueueViaUi(page);
  await waitFor(async () => (await getQueue(page)).running === null, {
    description: "the running item drains after pausing",
    timeoutMs: 120_000,
  });
  const queuedWhilePaused = (await getQueue(page)).counts.by_state["queued"] ?? 0;
  expect(queuedWhilePaused).toBeGreaterThan(0); // the check below is not vacuous
  // Observe a 12 s window while paused by polling the queue (no fixed sleeps): record any claim
  // that starts during the window.
  const sampleUntil = Date.now() + 12_000;
  const pausedViolations: string[] = [];
  await waitFor(
    async () => {
      const overview = await getQueue(page);
      if (overview.running !== null) {
        pausedViolations.push(`an item started while paused: ${overview.running.paper.id}`);
      }
      return Date.now() >= sampleUntil;
    },
    { description: "the 12 s paused observation window elapsed", timeoutMs: 30_000 },
  );
  expect(pausedViolations, "no new item may start while paused").toEqual([]);

  // 5. Resume: claiming continues.
  await resumeQueueViaUi(page);
  await waitFor(async () => (await getQueue(page)).running !== null, {
    description: "an item starts running after resume",
    timeoutMs: 60_000,
  });

  // 6. Bump a queued item: it must run next. Races handled explicitly:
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
  // Wait until the queue reads paused-and-idle on two consecutive polls: a claim that was already
  // in flight when the pause landed surfaces within one poll cycle, so polling (not a fixed
  // sleep) is what tells "settled" from "not yet".
  await waitFor(
    async () => {
      const first = await getQueue(page);
      if (!first.paused || first.running !== null) return false;
      const second = await getQueue(page);
      return second.paused && second.running === null;
    },
    { description: "the queue is paused and idle on consecutive polls (before the bump)", timeoutMs: 30_000 },
  );
  const runningBeforeBump = (await getQueue(page)).running?.id ?? null;
  await startItemEventLog(page);
  let targetItem: QueueItemView | undefined;
  let bumpBaseline = -1;
  for (let attempt = 0; attempt < 20; attempt++) {
    const firstRow = page.locator("[data-queue-item]").first();
    // Poll for the Up next list to offer a row with a paper link instead of sleeping a fixed time.
    await page
      .waitForSelector("[data-queue-item] a[href*='/papers/']", { timeout: 5_000 })
      .catch(() => null);
    const href = await firstRow.locator("a[href*='/papers/']").first().getAttribute("href").catch(() => null);
    const rowPaperId = href?.split("/papers/")[1];
    if (rowPaperId === undefined) {
      continue;
    }
    const overview = await getQueue(page);
    targetItem = overview.next_items.find((i) => i.paper.id === rowPaperId && i.state === "queued");
    if (targetItem === undefined) {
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

  // 7. The paywalled paper the user added ends up `needs_pdf`; upload a PDF from the Needs-PDF
  //    page and check the paper resumes processing.
  await waitFor(async () => (await getPaper(page, paywalledId)).status === "needs_pdf", {
    description: "the paywalled paper parks at needs_pdf",
    timeoutMs: 240_000,
  });
  await page.getByRole("link", { name: "Needs PDF", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Needs PDF" })).toBeVisible();
  const needsRow = page.locator(`[role="listitem"]:has(a[href*="${paywalledId}"])`);
  await expect(needsRow).toBeVisible({ timeout: 60_000 });
  await needsRow.locator('input[type="file"]').setInputFiles({
    name: "uploaded.pdf",
    mimeType: "application/pdf",
    buffer: makePdfBuffer(),
  });
  await expect(needsRow.getByText("uploaded — the paper resumes processing")).toBeVisible({
    timeout: 60_000,
  });
  await waitFor(async () => (await getPaper(page, paywalledId)).status !== "needs_pdf", {
    description: "the uploaded paper leaves needs_pdf",
    timeoutMs: 60_000,
  });
  await waitFor(async () => (await getPaper(page, paywalledId)).status === "ready", {
    description: "the uploaded paper reaches ready",
    timeoutMs: 300_000,
  });

  // 8. Invariants held for the whole run: at most one `running` item (2 workers), and no queue
  //    item for a reference (a paper not in the library).
  expect(watch.violations).toEqual([]);
  expect(watch.maxRunning).toBeLessThanOrEqual(1);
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
