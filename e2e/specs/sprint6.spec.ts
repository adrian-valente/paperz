/**
 * Sprint 6 end-to-end: the library model — a paper the user adds is the only paper that gets
 * processed; its references are reference pages with an Add to library button.
 *
 * Runs against the isolated `docker-compose.e2e.yml` stack (mock sources in --synthetic mode).
 * The scenario:
 *
 *   1. bootstrap the admin, add a paper through the UI (a synthetic OA DOI);
 *   2. while it processes, poll the queue: every queue item seen is for that paper only —
 *      references never get a queue item (also asserted by the InvariantWatch throughout);
 *   3. once it is `ready`, open one of its linked references: the strict reference page
 *      (eyebrow "Reference", Add to library, the abstract, Cited by in your library) — and the
 *      reference is not in the library list;
 *   4. press Add to library (twice, quickly: it must submit once): the page switches to the
 *      library paper page in place, the status line shows the processing, and the item appears
 *      in Activity; the paper is now in the library list.
 */

import { expect, test, type Page } from "@playwright/test";

import {
  InvariantWatch,
  addPaperViaUi,
  getCitations,
  getPaperDetail,
  getQueue,
  listPapers,
  setupAdmin,
  waitFor,
} from "../helpers";

/** A synthetic DOI the mock sources deterministically treat as open access. */
const PAPER_DOI = "10.9999/paperz-sprint6-2";

/** A second synthetic OA DOI, for the delete scenario. */
const DELETE_DOI = "10.9999/paperz-sprint6-delete";

test("sprint 6: add a paper, its reference page, Add to library", async ({ page }) => {
  const watch = new InvariantWatch(page);
  const polling = watch.run();
  try {
    await runScenario(page, watch);
  } finally {
    watch.stop();
    await polling;
  }
});

async function runScenario(page: Page, watch: InvariantWatch): Promise<void> {
  await setupAdmin(page);

  // 1. Add the paper through the UI.
  const paperId = await addPaperViaUi(page, PAPER_DOI);

  // 2. While it processes, its own queue item appears, and no queue item is ever for a paper
  //    outside the library (references are never queued): poll the queue together with the
  //    detail until the paper is ready, recording every paper seen in the queue with its
  //    in_library flag. The invariant watcher (polling every 400 ms for the whole run) asserts
  //    the same for the whole test. Other specs add papers to the same stack, so the queue may
  //    legitimately hold other library papers meanwhile.
  const seenInLibrary = new Map<string, boolean>();
  const deadline = Date.now() + 300_000;
  let done = false;
  while (Date.now() < deadline && !done) {
    const queue = await getQueue(page);
    for (const item of [queue.running, ...queue.next_items]) {
      if (item !== null) seenInLibrary.set(item.paper.id, item.paper.in_library);
    }
    const detail = await getPaperDetail(page, paperId);
    done = detail.status === "ready" && detail.analysis_status === "done";
    if (!done) await new Promise((resolve) => setTimeout(resolve, 1_000));
  }
  expect(done, "the added paper reaches ready with analysis done").toBe(true);
  expect(watch.violations, "no queue item for a paper not in the library").toEqual([]);
  expect(watch.maxRunning).toBeLessThanOrEqual(1);
  expect(seenInLibrary.get(paperId), "the added paper was queued").toBe(true);
  expect(
    [...seenInLibrary.values()].every((inLibrary) => inLibrary),
    "every queued paper is in the library (references are never queued)",
  ).toBe(true);

  // 3. Open one of its linked references: the strict reference page.
  const outEdges = await getCitations(page, paperId, "out");
  const linked = outEdges.filter((edge) => edge.cited != null);
  expect(linked.length, "the added paper has linked references").toBeGreaterThanOrEqual(1);
  const referenceId = linked[0]!.cited!.id;
  // The reference is not in the library list before it is added.
  const libraryIdsBefore = new Set((await listPapers(page)).map((item) => item.id));
  expect(libraryIdsBefore.has(referenceId), "the reference is not in the library list yet").toBe(false);

  await page.goto(`/papers/${referenceId}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 30_000 });
  // The strict reference page: the eyebrow, Add to library, the abstract (or its absence), and
  // Cited by in your library — and none of the library page's sections.
  await expect(page.getByText("Reference", { exact: true })).toBeVisible({ timeout: 30_000 });
  const actions = page.getByTestId("reference-actions");
  const addButton = actions.getByRole("button", { name: "Add to library" });
  await expect(addButton).toBeVisible();
  await expect(page.getByRole("heading", { name: "Cited by in your library" })).toBeVisible();
  await expect(page.getByTestId("paper-stack")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Read" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Note" })).toHaveCount(0);

  // 4. Add to library — pressed twice quickly, it submits once.
  let libraryPosts = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().includes(`/api/v1/papers/${referenceId}/library`)) {
      libraryPosts += 1;
    }
  });
  await addButton.click();
  await addButton.click({ timeout: 5_000 }).catch(() => null);
  await expect
    .poll(() => libraryPosts, { timeout: 30_000 })
    .toBe(1);

  // The page becomes the library paper page in place: the stack appears, the status line shows
  // the processing, and the button is gone.
  await expect(page.getByTestId("paper-stack")).toBeVisible({ timeout: 30_000 });
  await expect(actions).toHaveCount(0);
  await expect(page.getByTestId("paper-status-line")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("status").filter({ hasText: "Now in your library" })).toBeVisible({ timeout: 30_000 });
  const detail = await getPaperDetail(page, referenceId);
  expect(detail.in_library, "the reference is in the library now").toBe(true);

  // The paper is in the library list now, and its queue item appears in Activity.
  await waitFor(
    async () => (await listPapers(page)).some((item) => item.id === referenceId),
    { description: "the added reference appears in the library list", timeoutMs: 60_000 },
  );
  await waitFor(
    async () => {
      const queue = await getQueue(page);
      return [queue.running, ...queue.next_items].some((item) => item !== null && item.paper.id === referenceId);
    },
    { description: "the added reference has a queue item", timeoutMs: 60_000 },
  );
  // The sidebar's Activity entry (the paper page's status line has an Activity link too).
  await page.getByRole("complementary").getByRole("link", { name: "Activity", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Activity" })).toBeVisible();
  // The added reference's queue item shows in Activity while it is open (processing through the
  // mocks is fast, so it may already be done by the time we look).
  await expect
    .poll(async () => {
      const queue = await getQueue(page);
      const open = [queue.running, ...queue.next_items].some(
        (item) => item !== null && item.paper.id === referenceId,
      );
      const rowVisible = await page
        .locator(`[data-queue-item]:has(a[href="/papers/${referenceId}"])`)
        .first()
        .isVisible()
        .catch(() => false);
      return open || rowVisible || (await getPaperDetail(page, referenceId)).status === "ready";
    }, { timeout: 30_000 })
    .toBe(true);

  // The reference processes like any added paper. Which reference `linked[0]` is varies between
  // runs (references are linked in one transaction), and the mock world has no open-access PDF
  // for some of them: such a paper parks in `needs_pdf` and joins the library's Needs PDF list,
  // exactly like an added paywalled paper; any other reaches ready with its analysis done.
  await waitFor(
    async () => {
      const current = await getPaperDetail(page, referenceId);
      return (
        (current.status === "ready" && current.analysis_status === "done") ||
        (current.status === "needs_pdf" && current.queue?.state === "parked")
      );
    },
    { description: "the added reference is processed (ready and analysed, or parked in needs_pdf)", timeoutMs: 300_000 },
  );
  if ((await getPaperDetail(page, referenceId)).status === "needs_pdf") {
    const needsPdf = await listPapers(page, "&status=needs_pdf");
    expect(needsPdf.some((item) => item.id === referenceId), "the parked reference is in Needs PDF").toBe(true);
  }
  expect(watch.violations).toEqual([]);
}

/**
 * Sprint 6 follow-up D2: delete a library paper from its page. Add a paper (mock sources,
 * synthetic mode), wait until it is processed, then delete it from the More menu through the
 * confirm dialog. Afterwards it is gone from the library list and the counts, its URL shows the
 * deleted state, and a reference only it cited is gone too (its page answers 404, which renders
 * the same deleted state).
 */
test("sprint 6 D2: delete a library paper from its page", async ({ page }) => {
  await setupAdmin(page);

  // 1. Add a paper and wait until it is processed (ready with analysis done).
  const paperId = await addPaperViaUi(page, DELETE_DOI);
  await waitFor(
    async () => {
      const detail = await getPaperDetail(page, paperId);
      return detail.status === "ready" && detail.analysis_status === "done";
    },
    { description: "the added paper reaches ready with analysis done", timeoutMs: 300_000 },
  );

  // A reference only this paper cites (no other library paper cites it): it must go with the
  // delete (orphan reference).
  const outEdges = await getCitations(page, paperId, "out");
  const linked = outEdges.filter((edge) => edge.cited != null);
  expect(linked.length, "the added paper has linked references").toBeGreaterThanOrEqual(1);
  let orphanRefId: string | null = null;
  for (const edge of linked) {
    const citers = await getCitations(page, edge.cited!.id, "in");
    if (citers.every((citer) => citer.citing.id === paperId)) {
      orphanRefId = edge.cited!.id;
      break;
    }
  }
  expect(orphanRefId, "one linked reference is cited by this paper only").not.toBeNull();

  const countsBefore = await page.request
    .get("/api/v1/papers/counts")
    .then((r) => r.json() as Promise<{ all: number }>);
  expect((await listPapers(page)).some((item) => item.id === paperId)).toBe(true);

  // 2. Delete it from the paper page's More menu through the confirm dialog.
  await page.goto(`/papers/${paperId}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Delete paper…" }).click();
  const dialog = page.getByTestId("delete-paper-dialog");
  await expect(dialog).toBeVisible({ timeout: 30_000 });
  await expect(dialog.getByTestId("delete-paper-impact")).toContainText("its PDF and analysis");
  const deleteResponse = page.waitForResponse(
    (response) => response.url().includes(`/api/v1/papers/${paperId}`) && response.request().method() === "DELETE",
  );
  await dialog.getByTestId("delete-paper-confirm").click();
  expect((await deleteResponse).status(), "the DELETE answered 204").toBe(204);

  // The page navigates back to the library (no recorded list on a direct URL).
  await expect(page).toHaveURL(/\/library$/);

  // 3. It is gone from the library list and the counts, and its URL shows the deleted state.
  await waitFor(
    async () => !(await listPapers(page)).some((item) => item.id === paperId),
    { description: "the deleted paper is gone from the library list", timeoutMs: 30_000 },
  );
  const countsAfter = await page.request
    .get("/api/v1/papers/counts")
    .then((r) => r.json() as Promise<{ all: number }>);
  expect(countsAfter.all).toBe(countsBefore.all - 1);
  await page.goto(`/papers/${paperId}`);
  await expect(page.getByTestId("paper-deleted")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("heading", { name: "This paper was deleted" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to the library" })).toHaveAttribute("href", "/library");

  // 4. The reference only it cited is gone too: its page answers 404 (same deleted state).
  await page.goto(`/papers/${orphanRefId!}`);
  await expect(page.getByTestId("paper-deleted")).toBeVisible({ timeout: 30_000 });
  const referenceResponse = await page.request.get(`/api/v1/papers/${orphanRefId}`);
  expect(referenceResponse.status()).toBe(404);
});
