/**
 * Sprint 4 (planning/2026-12-04-sprint-4.md).
 *
 * T39 smoke: the pdf.js plumbing works on the production build behind Caddy. A synthetic
 * open-access seed gets its mock PDF stored; the reader placeholder renders page 1 with pdf.js
 * (worker from our bundle, text layer filled), and the pdf.js data files under /pdfjs/ are real
 * files with usable content types (not the SPA's index.html fallback).
 *
 * T49 extends this file into the sprint-4 scenario (reader, annotations, search).
 */

import { expect, test } from "@playwright/test";

import { addPaperViaUi, getPaperDetail, setupAdmin, waitFor } from "../helpers";

/** Open access in synthetic mode (`synthetic_is_oa`), so its mock PDF is downloaded and stored. */
const SEED_DOI = "10.9999/paperz-sprint4-seed";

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
  const paperId = await addPaperViaUi(page, SEED_DOI);
  await waitFor(
    async () =>
      (await getPaperDetail(page, paperId)).artifacts.some(
        (artifact) => artifact.kind === "pdf" && artifact.storage_key != null,
      ),
    { description: "the seed's open-access PDF is stored", timeoutMs: 180_000 },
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
  await expect(viewer).toHaveAttribute("data-page-count", "1", { timeout: 60_000 });
  await expect(viewer.locator("canvas").first()).toBeVisible();
  await expect(viewer.locator(".textLayer")).toContainText("paperz mock sources PDF");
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
