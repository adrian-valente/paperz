/**
 * Sprint 6 follow-up R2: reference resolution in the UI. Runs against the isolated
 * `docker-compose.e2e.yml` stack (mock sources in synthetic mode, 2 worker replicas, so the
 * per-minute `reference-search` job runs on the `references` lane).
 *
 * The seed paper is the demo seed of the mock GROBID: DOI `10.9999/paperz-r1-demo-1`, whose
 * synthetic bibliography starts with three demo references:
 *
 *   - an arXiv-link-only reference (`https://arxiv.org/abs/2401.12345`), which the mock S2 batch
 *     knows by that id — linked **by the identifier stage at parse time**;
 *   - a web reference (a GitHub URL, an engineering-blog title) — `kind=web` right after parse,
 *     never searched;
 *   - a title-only reference — `pending` at parse, linked by the background job's S2 title
 *     search within its every-minute cadence.
 *
 * The scenario:
 *
 *   1. add the seed paper through the UI and wait until it is `ready` with its analysis done;
 *   2. through the API: the web edge is `web` with its raw URL and written title, the arXiv-link
 *      edge is linked;
 *   3. in the UI, open the paper's References: the "Web" segment is there with its count, and the
 *      web row shows the title as written (not italic), the domain `github.com` and an Open link
 *      — with no "unresolved" tag;
 *   4. within the job's cadence (up to 150 s), the title-only reference is linked too and no edge
 *      is `search_pending` any more; in the UI, no row is left "Looking it up…" and the
 *      title-only reference now links to its paper page.
 */

import { expect, test, type Page } from "@playwright/test";

import {
  addPaperViaUi,
  getCitations,
  getPaperDetail,
  setupAdmin,
  waitFor,
  type CitationEdgeView,
} from "../helpers";

/** The demo seed paper: deterministic OA, and its synthetic bibliography carries the demo references. */
const DEMO_DOI = "10.9999/paperz-r1-demo-1";

// The three demo references as the mock GROBID writes them (backend/paperz/devtools/mock_grobid.py).
const DEMO_ARXIV_URL = "https://arxiv.org/abs/2401.12345";
const DEMO_GITHUB_URL = "https://github.com/example-org/paperz-mock-refs";
const DEMO_WEB_TITLE = "Notes on deterministic mock references (engineering blog)";
const DEMO_TITLE_ONLY_TITLE = "A title-only synthetic reference about retrieval evaluation";

function findTitleOnly(edges: CitationEdgeView[]): CitationEdgeView | undefined {
  return edges.find(
    (edge) => edge.raw_title === DEMO_TITLE_ONLY_TITLE || edge.display_title === DEMO_TITLE_ONLY_TITLE,
  );
}

/** Open the paper page's References disclosure row (it remembers its state, so click only when closed). */
async function openReferencesRow(page: Page): Promise<void> {
  const row = page.locator("[data-disclosure-row='references']");
  const button = row.getByRole("button", { name: "References", exact: true });
  if ((await button.getAttribute("aria-expanded")) !== "true") await button.click();
}

test("sprint 6 R2: web, pending and background-resolved references in the References panel", async ({ page }) => {
  await setupAdmin(page);

  // 1. Add the demo seed paper and wait until it is processed.
  const paperId = await addPaperViaUi(page, DEMO_DOI);
  await waitFor(
    async () => {
      const detail = await getPaperDetail(page, paperId);
      return detail.status === "ready" && detail.analysis_status === "done";
    },
    { description: "the demo seed paper reaches ready with analysis done", timeoutMs: 300_000 },
  );

  // 2. Right after the parse: the web reference is classified web (never searched), and the
  //    arXiv-link reference is already linked by its identifier at parse time.
  const edges = await getCitations(page, paperId, "out");
  const webEdges = edges.filter((edge) => edge.kind === "web");
  expect(webEdges, "the demo seed paper has exactly one web reference").toHaveLength(1);
  expect(webEdges[0]!.raw_url).toBe(DEMO_GITHUB_URL);
  expect(webEdges[0]!.display_title).toBe(DEMO_WEB_TITLE);
  expect(webEdges[0]!.search_pending).toBe(false);

  const arxivEdge = edges.find((edge) => edge.raw_url === DEMO_ARXIV_URL);
  expect(arxivEdge, "the arXiv-link reference is in the list").toBeDefined();
  expect(arxivEdge!.cited, "linked by its arXiv id at parse time").not.toBeNull();

  const titleOnly = findTitleOnly(edges);
  expect(titleOnly, "the title-only reference is in the list").toBeDefined();

  // The detail's counts agree: web counted separately, the rest linked or unresolved.
  const detail = await getPaperDetail(page, paperId);
  expect(detail.reference_counts?.web).toBe(1);
  expect(detail.reference_counts?.total).toBe(
    (detail.reference_counts?.linked ?? 0) + (detail.reference_counts?.web ?? 0) + (detail.reference_counts?.unresolved ?? 0),
  );

  // 3. In the UI: open the References row — the Web segment is there with its count, and the web
  //    row shows the written title (not italic), the domain and the Open link, no tag.
  await page.goto(`/papers/${paperId}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 30_000 });
  await openReferencesRow(page);
  const panel = page.locator("[data-testid='references-panel']");
  await expect(panel).toBeVisible({ timeout: 30_000 });

  const webSegment = panel.getByRole("radio", { name: /Web/ });
  await expect(webSegment).toBeVisible();
  await expect(webSegment).toHaveText(/1/);
  await webSegment.click();

  const webTitle = panel.getByText(DEMO_WEB_TITLE);
  await expect(webTitle).toBeVisible();
  await expect(webTitle).not.toHaveClass(/italic/);
  await expect(panel.getByText("github.com")).toBeVisible();
  const openLink = panel.getByRole("link", { name: "Open link" });
  await expect(openLink).toHaveAttribute("href", DEMO_GITHUB_URL);
  await expect(panel.getByText("unresolved", { exact: true })).toHaveCount(0);
  await expect(panel.getByText("Looking it up…")).toHaveCount(0);
  // "Show raw" still works on a web row.
  await expect(panel.getByRole("button", { name: "Show raw" })).toBeVisible();

  // 4. Within the job's cadence (cron every minute; allow up to 150 s): the title-only reference
  //    is linked by the background title search, and no row is left pending.
  await waitFor(
    async () => {
      const current = await getCitations(page, paperId, "out");
      const titleOnlyNow = findTitleOnly(current);
      return titleOnlyNow?.cited != null && current.every((edge) => !edge.search_pending);
    },
    {
      description: "the background reference-search job links the title-only reference and clears every pending row",
      timeoutMs: 150_000,
    },
  );

  const finalEdges = await getCitations(page, paperId, "out");
  const titleOnlyFinal = findTitleOnly(finalEdges);
  expect(titleOnlyFinal?.cited, "the title-only reference is linked now").not.toBeNull();
  const arxivFinal = finalEdges.find((edge) => edge.raw_url === DEMO_ARXIV_URL);
  expect(arxivFinal?.cited, "the arXiv-link reference stays linked").not.toBeNull();
  expect(finalEdges.filter((edge) => edge.kind === "web")).toHaveLength(1);
  expect(finalEdges.some((edge) => edge.search_pending), "no row is left looking it up").toBe(false);
  const finalDetail = await getPaperDetail(page, paperId);
  expect(finalDetail.reference_counts?.searching).toBe(0);
  expect(finalDetail.reference_counts?.unresolved).toBe(0);
  expect(finalDetail.reference_counts?.web).toBe(1);

  // 5. The UI reflects the resolved state: no "Looking it up…" row remains, the title-only
  //    reference links to its paper page, the Web segment still shows the web reference, and the
  //    References row's preview counts the web reference.
  await page.goto(`/papers/${paperId}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible({ timeout: 30_000 });
  const referencesButtonAfter = page
    .locator("[data-disclosure-row='references']")
    .getByRole("button", { name: "References", exact: true });
  await expect(referencesButtonAfter).toContainText("1 web");
  await openReferencesRow(page);
  const panelAfter = page.locator("[data-testid='references-panel']");
  await expect(panelAfter).toBeVisible({ timeout: 30_000 });
  await expect(panelAfter.getByText("Looking it up…")).toHaveCount(0);
  await expect(panelAfter.getByText("unresolved", { exact: true })).toHaveCount(0);
  // The panel lists its first ten rows, and in reference order the linked title-only row can
  // fall after them (edges stored in one transaction tie on creation time). Sorted by title, it
  // comes first ("A title-only…" before every "Synthetic…" demo title).
  await panelAfter.getByRole("button", { name: "Sort the list" }).click();
  await page.getByRole("menuitemradio", { name: "Title" }).click();
  const titleLink = panelAfter.getByRole("link", { name: DEMO_TITLE_ONLY_TITLE });
  await expect(titleLink).toHaveAttribute("href", `/papers/${titleOnlyFinal!.cited!.id}`);
  await expect(panelAfter.getByRole("radio", { name: /Web/ })).toBeVisible();
});
