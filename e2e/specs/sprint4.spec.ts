/**
 * The PDF reader, annotations and search.
 *
 * Smoke test: the pdf.js plumbing works on the production build behind Caddy. A synthetic
 * open-access paper gets its mock PDF stored; the reader renders page 1 with pdf.js (worker from
 * our bundle, text layer filled), and the pdf.js data files under /pdfjs/ are real files with
 * usable content types (not the SPA's index.html fallback).
 *
 * Scenario: after `setupAdmin` and adding the synthetic OA paper, once it is analyzed (chunks
 * embedded):
 *
 *   1. paper page "Read" button → the reader: page 1 renders (canvas + text layer), the page
 *      indicator shows N pages (the synthetic mock PDF has ≥ 3), zoom in/out keeps the page,
 *      the page jump and the outline work;
 *   2. select text in the text layer → pick a color → add a note → save: the highlight overlay is
 *      drawn, the sidebar lists it with the note, a reload keeps both, and the paper page shows
 *      "1 note" on its Annotations row;
 *   3. full-text search for the paper's unique token (one chunk): the paper is the result with a
 *      passage snippet containing a `<mark>`; clicking the passage opens the reader at that page
 *      and the passage flashes (`mark.passage-flash` in the text layer);
 *   4. semantic search (`mode=semantic`, the "Meaning" tab) with the exact text of that chunk —
 *      the mock LLM's embeddings are hash-based, so only the identical text shares the chunk's
 *      vector — the paper is found, and is the first result when scoped to papers citing one of
 *      its references (`cites`);
 *   5. search the annotation's note text: an annotation passage appears; clicking it opens the
 *      reader with that annotation selected in the sidebar and drawn in the overlay;
 *   6. the global search box: `/` focuses it, Enter navigates to `/search?q=…`.
 *
 * All waits are condition-based (waitFor / expect polling); the pipeline waits are generous only
 * where the queue runs.
 */

import { expect, test, type Page } from "@playwright/test";

import {
  addPaperViaUi,
  fetchPdfTextLines,
  getCitations,
  getPaperAnnotations,
  getPaperDetail,
  searchApi,
  setupAdmin,
  waitFor,
  waitForAnalyzed,
} from "../helpers";

/** Open access in synthetic mode (`synthetic_is_oa`), so its mock PDF is downloaded and stored. */
const PAPER_DOI = "10.9999/paperz-sprint4-paper-2";

/** The scenario's own paper (also deterministically OA), so the two tests never share a paper. */
const SCENARIO_DOI = "10.9999/paperz-sprint4-e2e";

const PDFJS_FILES: { path: string; contentType?: string }[] = [
  { path: "/pdfjs/cmaps/78-H.bcmap" },
  { path: "/pdfjs/standard_fonts/LiberationSans-Regular.ttf" },
  { path: "/pdfjs/wasm/openjpeg.wasm", contentType: "application/wasm" },
  { path: "/pdfjs/iccs/CGATS001Compat-v2-micro.icc" },
];

test("sprint 4 smoke: a stored PDF renders in the reader with pdf.js served by Caddy", async ({
  page,
}) => {
  await setupAdmin(page);
  const paperId = await addPaperViaUi(page, PAPER_DOI);
  await waitFor(
    async () =>
      (await getPaperDetail(page, paperId)).artifacts.some(
        (artifact) => artifact.kind === "pdf" && artifact.storage_key != null,
      ),
    { description: "the paper's open-access PDF is stored", timeoutMs: 180_000 },
  );

  const workerResponses: { status: number; contentType: string }[] = [];
  page.on("response", (response) => {
    if (response.url().includes("pdf.worker")) {
      workerResponses.push({
        status: response.status(),
        contentType: response.headers()["content-type"] ?? "",
      });
    }
  });

  await page.goto(`/papers/${paperId}/read`);
  await expect(page.getByRole("heading", { name: "Reader" })).toBeVisible();
  const viewer = page.getByTestId("pdf-viewer");
  // The synthetic mock PDF has several pages.
  await expect(viewer).toHaveAttribute("data-page-count", /^[3-9]\d*$/, { timeout: 60_000 });
  await expect(viewer.locator("canvas").first()).toBeVisible();
  await expect(viewer.locator(".textLayer").first()).toContainText("paperz mock sources PDF");
  expect(
    workerResponses.some((r) => r.status === 200 && r.contentType.includes("javascript")),
    `the pdf.js worker is served as JavaScript (${JSON.stringify(workerResponses)})`,
  ).toBe(true);

  for (const file of PDFJS_FILES) {
    const response = await page.request.get(file.path);
    expect(response.status(), file.path).toBe(200);
    const contentType = response.headers()["content-type"] ?? "";
    expect(contentType, `${file.path} is not the SPA fallback`).not.toContain("text/html");
    if (file.contentType !== undefined) expect(contentType, file.path).toContain(file.contentType);
    expect((await response.body()).length, file.path).toBeGreaterThan(0);
  }
});

test("sprint 4 scenario: read, annotate, and search an added paper end to end", async ({
  page,
}) => {
  test.setTimeout(12 * 60 * 1000);
  await setupAdmin(page);
  const paperId = await addPaperViaUi(page, SCENARIO_DOI);
  await waitFor(
    async () =>
      (await getPaperDetail(page, paperId)).artifacts.some(
        (artifact) => artifact.kind === "pdf" && artifact.storage_key != null,
      ),
    { description: "the scenario paper's open-access PDF is stored", timeoutMs: 180_000 },
  );
  const detail = await waitForAnalyzed(page, paperId, {
    description: "the scenario paper is analyzed (parse + analyze, chunks embedded)",
    timeoutMs: 420_000,
  });
  const title = detail.title ?? "(untitled)";
  const artifactId =
    detail.reader?.artifact_id ??
    detail.artifacts.find((artifact) => artifact.kind === "pdf")!.id;

  // The query texts come from the stored PDF itself: the synthetic mock PDF draws one text line
  // per Tj, and exactly one line carries a standalone 8-hex token — the full-text query word
  // (it occurs in exactly one chunk) and, verbatim, the semantic query (the mock LLM's
  // hash-based embeddings match a chunk's vector only for identical text).
  const pdfLines = await fetchPdfTextLines(page, artifactId);
  const hexTokens = pdfLines.flatMap((line) => line.match(/\b[0-9a-f]{8}\b/g) ?? []);
  expect(hexTokens, "the synthetic PDF has exactly one standalone hex token").toHaveLength(1);
  const token = hexTokens[0];
  const chunkLine = pdfLines.find((line) => line.includes(token))!;

  // --- 1. the reader, from the paper page's Read button --------------------------------
  await page.goto(`/papers/${paperId}`);
  await page.getByTestId("read-button").click();
  await expect(page).toHaveURL(new RegExp(`/papers/${paperId}/read`));
  await expect(page.getByRole("heading", { name: "Reader" })).toBeVisible();
  const viewer = page.getByTestId("pdf-viewer");
  await expect(viewer).toHaveAttribute("data-page-count", /^[3-9]\d*$/, { timeout: 60_000 });
  const pageCount = Number(await viewer.getAttribute("data-page-count"));
  await expect(viewer.locator("canvas").first()).toBeVisible();
  await expect(viewer.locator(".textLayer").first()).toContainText("paperz mock sources PDF");
  const jump = page.getByTestId("page-jump-input");
  await expect(jump).toHaveValue("1");
  // Zoom in/out keeps the current page; the zoom readout changes.
  const zoomReadout = page.getByTestId("zoom-readout");
  await expect(zoomReadout).toHaveText("100%");
  await page.getByRole("button", { name: "Zoom in" }).click();
  await expect(zoomReadout).toHaveText("125%");
  await expect(jump).toHaveValue("1");
  await page.getByRole("button", { name: "Zoom out" }).click();
  await expect(zoomReadout).toHaveText("100%");
  await expect(jump).toHaveValue("1");
  // The page jump works and the URL follows (the reader syncs ?page=).
  await jump.fill("3");
  await jump.press("Enter");
  await expect(jump).toHaveValue("3");
  await expect(page).toHaveURL(/[?&]page=3/, { timeout: 15_000 });
  expect(pageCount).toBeGreaterThanOrEqual(3);
  // The outline (table of contents): the synthetic PDF has one entry per section; clicking one
  // navigates to its page.
  await page.getByTestId("outline-toggle").click();
  const outlinePanel = page.getByTestId("outline-panel");
  await expect(outlinePanel).toBeVisible();
  await expect(outlinePanel).toContainText("5 Data Availability");
  await outlinePanel.getByRole("button", { name: "5 Data Availability" }).click();
  await expect(jump).toHaveValue("6");
  await page.getByTestId("outline-toggle").click();
  await expect(outlinePanel).toBeHidden();

  // --- 2. annotate a selection: color + note, drawn, listed, persistent ------------------
  await page.goto(`/papers/${paperId}/read`);
  await expect(viewer.locator(".textLayer").first()).toContainText("synthetic abstract", {
    timeout: 60_000,
  });
  await selectTextSpan(page, 1, "synthetic abstract");
  const popover = page.getByTestId("annotation-popover");
  await expect(popover).toBeVisible();
  await page.getByTestId("popover-color-blue").click();
  await page.getByTestId("popover-add-note").click();
  const note = "Zeppelin manifest for the mock data availability claim.";
  await page.getByTestId("popover-note-input").fill(note);
  await page.getByTestId("popover-save-note").click();
  await expect(popover).toBeHidden({ timeout: 30_000 });

  const annotations = await getPaperAnnotations(page, paperId);
  expect(annotations.current).toHaveLength(1);
  const annotation = annotations.current[0];
  expect(annotation.page).toBe(1);
  expect(annotation.color).toBe("blue");
  expect(annotation.note_md).toBe(note);
  expect(annotation.quote).toContain("synthetic abstract");
  // The highlight overlay is drawn on page 1 and the sidebar lists the annotation with its note.
  await expect(page.getByTestId(`annotation-rect-${annotation.id}-0`)).toBeVisible({
    timeout: 30_000,
  });
  const sidebarItem = page.getByTestId(`margin-note-${annotation.id}`);
  await expect(sidebarItem).toBeVisible();
  await expect(sidebarItem).toContainText("Zeppelin");
  // A reload keeps both (the highlight is drawn from the stored normalized rects).
  await page.reload();
  await expect(page.getByTestId(`annotation-rect-${annotation.id}-0`)).toBeVisible({
    timeout: 60_000,
  });
  await expect(page.getByTestId(`margin-note-${annotation.id}`)).toBeVisible();
  // The paper page shows the annotation count.
  await page.goto(`/papers/${paperId}`);
  // The row's description is "<preview> · <count>": one note, on page 1, one annotation.
  await expect(
    page.locator("[data-disclosure-row='annotations']").getByRole("button", { name: "Annotations", exact: true }),
  ).toHaveAccessibleDescription("1 note · page 1 · 1");

  // --- 3. full-text search for the unique token: a passage with a <mark>, click → flash ---
  const fulltext = await searchApi(page, { q: token, mode: "fulltext", limit: 5 });
  expect(fulltext.results[0]?.paper.id).toBe(paperId);
  const chunkPassage = fulltext.results[0].passages.find((p) => p.kind === "chunk");
  expect(chunkPassage, "the paper's result carries a chunk passage").toBeDefined();
  expect(chunkPassage!.page_from).toBe(6);
  expect(chunkPassage!.snippet.some((segment) => segment.match)).toBe(true);

  await page.goto(`/search?q=${encodeURIComponent(token)}`);
  const firstCard = page.getByTestId("search-result").first();
  await expect(firstCard).toContainText(title, { timeout: 60_000 });
  const passage = firstCard.locator('li[data-testid="passage"][data-kind="chunk"]').first();
  await expect(passage.locator("mark").first()).toBeVisible();
  await passage.locator("a").first().click();
  await expect(page).toHaveURL(new RegExp(`/papers/${paperId}/read\\?.*page=6`));
  await expect(page.locator("mark.passage-flash").first()).toBeVisible({ timeout: 30_000 });

  // --- 4. semantic search with the exact chunk text: the paper found, first when scoped -----
  // The mock LLM's embeddings are hash-based, so the exact chunk text embeds to that chunk's
  // vector (cosine 1, rank 1 of the chunk list) — the paper is matched by "semantic" in any case.
  const semantic = await searchApi(page, { q: chunkLine, mode: "semantic", limit: 20 });
  const semanticHit = semantic.results.find((result) => result.paper.id === paperId);
  expect(semanticHit, "the paper is found by the semantic list").toBeDefined();
  expect(semanticHit!.matched_by).toContain("semantic");
  // Scoped to papers citing one of the paper's own references (its synthetic reference list is
  // unique to it), the paper is the only paper in scope, so it is the first result — the ranking
  // itself stays deterministic under the mock's random-looking embeddings.
  const outEdges = await getCitations(page, paperId, "out");
  const citedRef = outEdges.find((edge) => edge.cited != null)?.cited;
  expect(citedRef, "the paper has a resolved reference to scope the semantic search to").toBeDefined();
  const scoped = await searchApi(page, { q: chunkLine, mode: "semantic", limit: 5, cites: citedRef!.id });
  expect(scoped.results[0]?.paper.id).toBe(paperId);
  await page.goto(
    `/search?q=${encodeURIComponent(chunkLine)}&mode=semantic&cites=${citedRef!.id}`,
  );
  await expect(page.getByTestId("refine-summary")).toContainText("Meaning", { timeout: 60_000 });
  const semanticCard = page.getByTestId("search-result").first();
  await expect(semanticCard).toContainText(title, { timeout: 60_000 });
  await expect(semanticCard.getByTestId("matched-by")).toContainText("meaning");

  // --- 5. the annotation's note is searchable; its passage deep-links into the reader ------
  await page.goto(`/search?q=zeppelin`);
  const annotationCard = page.getByTestId("search-result").first();
  await expect(annotationCard).toContainText(title, { timeout: 60_000 });
  const annotationPassage = annotationCard.locator(
    'li[data-testid="passage"][data-kind="annotation"]',
  );
  await expect(annotationPassage).toHaveCount(1);
  await annotationPassage.locator("a").first().click();
  await expect(page).toHaveURL(new RegExp(`/papers/${paperId}/read\\?.*annotation=${annotation.id}`));
  await expect(page.getByTestId(`margin-note-${annotation.id}`)).toHaveAttribute(
    "data-selected",
    "true",
    { timeout: 60_000 },
  );
  await expect(page.getByTestId(`annotation-${annotation.id}`)).toBeVisible({ timeout: 60_000 });

  // --- 6. the global search box: "/" focuses it, Enter navigates to /search?q=… -----------
  await page.goto("/library");
  await page.keyboard.press("/");
  // The library page has its own search box, so the global field (in the sidebar) is found by
  // its exact name.
  const globalSearchBox = page.getByRole("searchbox", { name: "Search", exact: true });
  await expect(globalSearchBox).toBeFocused();
  await globalSearchBox.fill("zeppelin");
  await globalSearchBox.press("Enter");
  await expect(page).toHaveURL(/\/search\?q=zeppelin/);
  await expect(page.getByTestId("search-results")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("search-result").first()).toContainText(title);
});

/**
 * Select the text of one span of a rendered page's text layer (found by a substring of its
 * text) and fire the `mouseup` the reader's selection handler listens for, so the annotation
 * popover opens exactly as it does for a real mouse drag.
 */
async function selectTextSpan(page: Page, pageNumber: number, textFragment: string): Promise<void> {
  await page.evaluate(
    ({ pageNumber, textFragment }) => {
      const pageEl = document.querySelector(`[data-reader-page="${pageNumber}"]`);
      const layer = pageEl?.querySelector(".textLayer");
      if (layer == null) throw new Error(`page ${pageNumber}'s text layer is not rendered`);
      const span = Array.from(layer.querySelectorAll("span")).find((candidate) =>
        (candidate.textContent ?? "").includes(textFragment),
      );
      if (span == null) throw new Error(`no text span contains ${JSON.stringify(textFragment)}`);
      const range = document.createRange();
      range.selectNodeContents(span);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      document
        .querySelector('[data-testid="reader-scroll"]')
        ?.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    },
    { pageNumber, textFragment },
  );
}
