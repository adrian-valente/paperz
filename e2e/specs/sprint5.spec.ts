/**
 * Sprint 5 (planning/2026-12-07-sprint-5.md): the Reading Room interface on the production build.
 *
 * Objective 8 (quality gates) and the W2 suggestions:
 *   - theme: Dark from the user menu persists across reloads and is on <html> before the body is
 *     parsed (no flash of the wrong theme); Light and Auto too; Auto follows the system live;
 *   - disclosure: a paper-page row opened stays open after a reload; Esc inside it collapses it
 *     and puts the focus back on its header;
 *   - library: a Type filter pill is written to the URL, survives a reload, × clears it;
 *   - narrow window (760 and 720 px): the drawer opens from the top bar, a place navigates and
 *     closes it, Esc closes it, and no page overflows horizontally;
 *   - keyboard: `/` focuses the search, `?` opens the keyboard help, J / K walk the library list
 *     on a paper page;
 *   - the reader has one bar (no shell top bar) at 760 px; the top bar stays at the top of a
 *     scrolled page.
 *
 * Objective 7 (performance), measured here and printed as `[sprint5] …` lines:
 *   - CLS below 0.02 on the library and the paper page, through load, live updates (a reprocess
 *     of the seed, its exploration running) and opening and closing two rows (asserted);
 *   - opening a disclosure row: click to its first frame, median of five rows (asserted < 100 ms);
 *   - scrolling the whole library: frame times and long tasks (reported).
 *
 * Objective 1 (contrast): the text token pairs meet WCAG AA in both themes, computed from the
 * resolved CSS values in the browser (asserted, and printed).
 *
 * Follow-up F1 (seeds-first library, "Make seed"):
 *   - the library lists the seeds by default (an explored paper is absent); Origin › All papers
 *     lists it, is written to the URL as `seed=all`, survives a reload, and its × returns to the
 *     seeds;
 *   - Make seed on an explored paper: the confirm states its unprocessed references, the paper
 *     becomes a seed, and its references are queued (Activity's exploration run counts them).
 *   The J / K, CLS and scroll checks walk every origin (`/library?seed=all`).
 *
 * One seed of its own (synthetic, open access: it gets a PDF for the reader, references that are
 * explored into the library, an abstract and a summary), so the spec also runs alone.
 */

import { expect, test, type Browser, type Page } from "@playwright/test";

import { getPaperDetail, listPapers, setupAdmin, waitFor, waitForAnalyzed } from "../helpers";

const SEED_DOI = "10.9999/paperz-sprint5-seed";

test.describe.configure({ mode: "serial" });

let seedId = "";
let seedTitle = "";
let seedTypeKey = "";

/** Adds the seed through the add-paper dialog, or opens it when an earlier run on the same stack
 * already added it (the dialog then links to the existing paper); returns its id. */
async function addOrFindSeed(page: Page): Promise<string> {
  await page.getByRole("button", { name: "Add paper" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Identifier or URL").fill(SEED_DOI);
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
  seedId = await addOrFindSeed(page);
  const detail = await waitForAnalyzed(page, seedId, {
    description: "the sprint-5 seed is analyzed",
    timeoutMs: 420_000,
  });
  await waitFor(
    async () => (await getPaperDetail(page, seedId)).reader != null,
    { description: "the sprint-5 seed's PDF is stored (the reader opens it)", timeoutMs: 120_000 },
  );
  seedTitle = detail.title ?? "";
  seedTypeKey = detail.classification?.primary.key ?? "";
  expect(seedTitle, "the seed has a title").not.toBe("");
  expect(seedTypeKey, "the seed is classified").not.toBe("");
  await page.close();
});

// --- Objective 8: theme -------------------------------------------------------------------------

/** Records, on every navigation, whether <html> is dark when <body> is first parsed: before any of
 * the page can paint and before the app's module script runs, so only the pre-paint script can
 * have set it. */
async function recordThemeAtFirstParse(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const target = window as unknown as { __darkAtBody?: boolean | null };
    target.__darkAtBody = null;
    const observer = new MutationObserver(() => {
      if (document.body == null) return;
      target.__darkAtBody = document.documentElement.classList.contains("dark");
      observer.disconnect();
    });
    observer.observe(document, { childList: true, subtree: true });
  });
}

async function darkAtFirstParse(page: Page): Promise<boolean | null | undefined> {
  return page.evaluate(() => (window as unknown as { __darkAtBody?: boolean | null }).__darkAtBody);
}

/** Picks Light, Dark or Auto in the user menu (the menu stays open on a pick), then closes it. */
async function chooseTheme(page: Page, theme: "Light" | "Dark" | "Auto"): Promise<void> {
  await page.getByRole("button", { name: /account menu$/ }).click();
  const menu = page.getByRole("menu");
  await menu.getByRole("menuitemradio", { name: theme }).click();
  await expect(menu.getByRole("menuitemradio", { name: theme })).toHaveAttribute("aria-checked", "true");
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
}

test("sprint 5 theme: Dark persists before first paint, Light and Auto too, Auto follows the system live", async ({
  page,
}) => {
  await recordThemeAtFirstParse(page);
  await page.emulateMedia({ colorScheme: "light" });
  await setupAdmin(page);
  const html = page.locator("html");
  await expect(html).not.toHaveClass(/(^|\s)dark(\s|$)/);

  // Dark from the user menu: applied at once, stored, and on <html> before the body on a reload.
  await chooseTheme(page, "Dark");
  await expect(html).toHaveClass(/(^|\s)dark(\s|$)/);
  await expect(html).toHaveCSS("color-scheme", "dark");
  expect(await page.evaluate(() => window.localStorage.getItem("paperz.theme"))).toBe("dark");
  await page.reload({ waitUntil: "domcontentloaded" });
  expect(await darkAtFirstParse(page), "dark before the body is parsed (no flash)").toBe(true);
  await expect(html).toHaveClass(/(^|\s)dark(\s|$)/);
  // A cold load of another page (a pasted URL) too.
  await page.goto(`/papers/${seedId}`, { waitUntil: "domcontentloaded" });
  expect(await darkAtFirstParse(page)).toBe(true);
  await expect(page.locator("h1")).toContainText(seedTitle);

  // Light wins over a dark system.
  await page.emulateMedia({ colorScheme: "dark" });
  await chooseTheme(page, "Light");
  await expect(html).not.toHaveClass(/(^|\s)dark(\s|$)/);
  await page.reload({ waitUntil: "domcontentloaded" });
  expect(await darkAtFirstParse(page), "light before the body is parsed").toBe(false);
  await expect(html).not.toHaveClass(/(^|\s)dark(\s|$)/);

  // Auto follows the system, live (no reload), and before first paint.
  await chooseTheme(page, "Auto");
  await expect(html).toHaveClass(/(^|\s)dark(\s|$)/);
  await page.emulateMedia({ colorScheme: "light" });
  await expect(html).not.toHaveClass(/(^|\s)dark(\s|$)/);
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(html).toHaveClass(/(^|\s)dark(\s|$)/);
  await page.reload({ waitUntil: "domcontentloaded" });
  expect(await darkAtFirstParse(page)).toBe(true);
  await page.getByRole("button", { name: /account menu$/ }).click();
  await expect(page.getByRole("menu").getByText("System: Dark")).toBeVisible();
  await page.keyboard.press("Escape");
});

// --- Objective 8: disclosure rows ---------------------------------------------------------------

test("sprint 5 disclosure: an open row is remembered across a reload; Esc collapses it and returns focus", async ({
  page,
}) => {
  await setupAdmin(page);
  await page.goto(`/papers/${seedId}`);
  await expect(page.locator("h1")).toContainText(seedTitle);

  const abstractRow = page.locator("[data-disclosure-row='abstract']");
  const abstractHeader = abstractRow.getByRole("button", { name: "Abstract", exact: true });
  await expect(abstractRow).toHaveAttribute("data-state", "closed");
  await abstractHeader.click();
  await expect(abstractRow).toHaveAttribute("data-state", "open");
  await expect(abstractHeader).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByTestId("abstract-panel")).toBeVisible();

  await page.reload();
  await expect(page.locator("h1")).toContainText(seedTitle);
  await expect(abstractRow).toHaveAttribute("data-state", "open");
  await expect(page.getByTestId("abstract-panel")).toBeVisible();

  // Esc from inside an open panel (a control in References) collapses that row and focuses its
  // header.
  const referencesRow = page.locator("[data-disclosure-row='references']");
  const referencesHeader = referencesRow.getByRole("button", { name: "References", exact: true });
  await referencesHeader.click();
  const referencesPanel = page.getByTestId("references-panel");
  await expect(referencesPanel).toBeVisible();
  const inner = referencesPanel.locator("a[href]:visible, button:not([disabled]):visible").first();
  await expect(inner).toBeVisible({ timeout: 30_000 });
  await inner.focus();
  await page.keyboard.press("Escape");
  await expect(referencesRow).toHaveAttribute("data-state", "closed");
  await expect(referencesHeader).toBeFocused();
  // Esc on an open row's header collapses it too, and the closed state is remembered.
  await abstractHeader.focus();
  await page.keyboard.press("Escape");
  await expect(abstractRow).toHaveAttribute("data-state", "closed");
  await expect(abstractHeader).toBeFocused();
  await page.reload();
  await expect(page.locator("h1")).toContainText(seedTitle);
  await expect(abstractRow).toHaveAttribute("data-state", "closed");
  await expect(referencesRow).toHaveAttribute("data-state", "closed");
});

// --- Objective 8: library filter pill -----------------------------------------------------------

test("sprint 5 library: a Type filter pill is written to the URL, survives a reload, and × clears it", async ({
  page,
}) => {
  await setupAdmin(page);
  const list = page.getByRole("list", { name: "Papers" });
  await expect(list.locator("[role='listitem'][data-status]").first()).toBeVisible({ timeout: 60_000 });

  await page.getByRole("button", { name: "Type", exact: true }).click();
  const listbox = page.getByRole("listbox", { name: "Type" });
  await listbox
    .getByRole("option")
    .filter({ has: page.locator(`[data-type-key="${seedTypeKey}"]`) })
    .click();
  await expect(page).toHaveURL(new RegExp(`[?&]type=${seedTypeKey}(&|$)`));
  const pill = page.getByRole("group", { name: "Type filter" });
  await expect(pill).toBeVisible();
  // Every listed paper has that type (the seed at least).
  await expect(list.locator(`[data-type-key="${seedTypeKey}"]`).first()).toBeVisible({ timeout: 30_000 });
  await expect(list.locator(`[data-type-key]:not([data-type-key="${seedTypeKey}"])`)).toHaveCount(0);

  await page.reload();
  await expect(page).toHaveURL(new RegExp(`[?&]type=${seedTypeKey}(&|$)`));
  await expect(pill).toBeVisible();
  await expect(list.locator(`[data-type-key="${seedTypeKey}"]`).first()).toBeVisible({ timeout: 30_000 });

  await pill.getByRole("button", { name: "Remove Type filter" }).click();
  await expect(page).not.toHaveURL(/[?&]type=/);
  await expect(pill).toBeHidden();
  await expect(page.getByRole("button", { name: "Type", exact: true })).toBeVisible();
});

// --- Objective 8: narrow window -------------------------------------------------------------------

/** The pages every narrow-window check visits, with what shows they are ready. */
function narrowPages(): { path: string; ready: (page: Page) => Promise<void> }[] {
  const heading = (name: string | RegExp) => async (page: Page) => {
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible({ timeout: 30_000 });
  };
  return [
    { path: "/library", ready: heading("Library") },
    { path: `/papers/${seedId}`, ready: heading(seedTitle) },
    {
      path: `/search?q=${encodeURIComponent(seedTitle)}`,
      ready: async (page) => {
        await expect(page.getByTestId("search-result").first()).toBeVisible({ timeout: 60_000 });
      },
    },
    { path: "/labels", ready: heading("Labels") },
    { path: "/settings", ready: heading("Settings") },
    { path: "/queue", ready: heading("Activity") },
    {
      path: `/papers/${seedId}/read`,
      ready: async (page) => {
        await expect(page.getByTestId("pdf-viewer").locator("canvas").first()).toBeVisible({ timeout: 60_000 });
      },
    },
  ];
}

async function horizontalOverflow(page: Page): Promise<{ scrollWidth: number; clientWidth: number }> {
  return page.evaluate(() => ({
    scrollWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
    clientWidth: document.documentElement.clientWidth,
  }));
}

for (const width of [760, 720]) {
  test(`sprint 5 narrow window (${width} px): the drawer, and no horizontal overflow`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await setupAdmin(page);
    const topBar = page.getByTestId("shell-top-bar");
    const drawer = page.getByRole("dialog", { name: "Sidebar" });

    // The drawer opens from the top bar; a place navigates and closes it.
    await topBar.getByRole("button", { name: "Open sidebar" }).click();
    await expect(drawer).toBeVisible();
    await drawer.getByRole("link", { name: "Activity", exact: true }).click();
    await expect(page).toHaveURL(/\/queue$/);
    await expect(drawer).toBeHidden();
    await expect(page.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();
    // Esc closes it, the focus back on the sidebar button.
    await topBar.getByRole("button", { name: "Open sidebar" }).click();
    await expect(drawer).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(drawer).toBeHidden();
    await expect(topBar.getByRole("button", { name: "Open sidebar" })).toBeFocused();

    for (const { path, ready } of narrowPages()) {
      await page.goto(path);
      await ready(page);
      const { scrollWidth, clientWidth } = await horizontalOverflow(page);
      expect(scrollWidth, `${path} at ${width} px: no horizontal overflow`).toBeLessThanOrEqual(clientWidth);
    }
    // The paper page with its heaviest rows open.
    await page.goto(`/papers/${seedId}`);
    await expect(page.locator("h1")).toContainText(seedTitle);
    for (const row of ["Summary", "References", "Details", "Analysis"]) {
      await page.getByRole("button", { name: row, exact: true }).click();
    }
    await expect(page.getByTestId("references-panel")).toBeVisible();
    const open = await horizontalOverflow(page);
    expect(open.scrollWidth, `the paper page with four rows open at ${width} px`).toBeLessThanOrEqual(open.clientWidth);
  });
}

test("sprint 5 narrow window: the reader has one bar; the top bar stays at the top of a scrolled page", async ({
  page,
}) => {
  await page.setViewportSize({ width: 760, height: 900 });
  await setupAdmin(page);

  // The reader: its own toolbar (with the sidebar button) replaces the shell's top bar.
  await page.goto(`/papers/${seedId}/read`);
  const toolbar = page.getByTestId("reader-toolbar");
  await expect(toolbar).toBeVisible();
  await expect(page.getByTestId("pdf-viewer").locator("canvas").first()).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("shell-top-bar")).toHaveCount(0);
  await expect(toolbar.getByRole("button", { name: "Open sidebar" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Open sidebar" })).toHaveCount(1);
  const toolbarBox = await toolbar.boundingBox();
  expect(toolbarBox?.y ?? -1, "the reader's bar is the window's top bar").toBeLessThanOrEqual(1);

  // A long page: the top bar sticks to the top once scrolled, with its hairline.
  await page.goto(`/papers/${seedId}`);
  await expect(page.locator("h1")).toContainText(seedTitle);
  const topBar = page.getByTestId("shell-top-bar");
  await expect(topBar).not.toHaveAttribute("data-scrolled", "");
  for (const row of ["Summary", "Abstract", "References", "Details"]) {
    await page.getByRole("button", { name: row, exact: true }).click();
  }
  await expect(page.getByTestId("references-panel")).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(topBar).not.toHaveAttribute("data-scrolled", "");
  const scrollable = await page.evaluate(() => document.documentElement.scrollHeight - window.innerHeight);
  expect(scrollable, "the paper page with four rows open scrolls").toBeGreaterThan(600);
  await page.mouse.move(380, 600);
  await page.mouse.wheel(0, 1200);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(600);
  await expect(topBar).toHaveAttribute("data-scrolled", "");
  const box = await topBar.boundingBox();
  expect(box?.y, "the top bar is still at the top of the window").toBe(0);
  await expect(topBar.getByRole("button", { name: "Open sidebar" })).toBeInViewport();
});

// --- Objective 8: keyboard ------------------------------------------------------------------------

test("sprint 5 keyboard: / focuses the search, ? opens the help, J / K walk the library list", async ({ page }) => {
  await setupAdmin(page);
  // F1: the default view lists the seeds only; every origin gives a list long enough to walk.
  await page.goto("/library?seed=all");
  const list = page.getByRole("list", { name: "Papers" });
  const rows = list.locator("[role='listitem'][data-status]");
  await expect(rows.nth(2)).toBeVisible({ timeout: 60_000 });

  await page.keyboard.press("/");
  await expect(page.getByRole("searchbox", { name: "Search", exact: true })).toBeFocused();
  await page.keyboard.press("Escape");
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());

  await page.keyboard.press("?");
  const help = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(help).toBeVisible();
  await expect(help.getByRole("region", { name: "Paper" })).toContainText(
    "Next or previous paper in the list you came from",
  );
  await page.keyboard.press("Escape");
  await expect(help).toBeHidden();

  // J / K on a paper page opened from the library walk the library's order.
  const paperLink = (index: number) => rows.nth(index).locator("a[href^='/papers/']:not([href$='/read'])").first();
  const ids = await Promise.all(
    [0, 1, 2].map(async (index) => (await paperLink(index).getAttribute("href"))!.split("/").pop()!),
  );
  await paperLink(1).click();
  await expect(page).toHaveURL(new RegExp(`/papers/${ids[1]}$`));
  await expect(page.locator("h1")).toBeVisible();
  await page.keyboard.press("j");
  await expect(page).toHaveURL(new RegExp(`/papers/${ids[2]}$`));
  await page.keyboard.press("k");
  await expect(page).toHaveURL(new RegExp(`/papers/${ids[1]}$`));
  await page.keyboard.press("k");
  await expect(page).toHaveURL(new RegExp(`/papers/${ids[0]}$`));
  // `/` focuses the search on the paper page too.
  await page.locator("h1").click();
  await page.keyboard.press("/");
  await expect(page.getByRole("searchbox", { name: "Search", exact: true })).toBeFocused();
});

// --- Objective 7: performance -----------------------------------------------------------------------

interface ShiftRecord {
  value: number;
  input: boolean;
  at: number;
  sources: string[];
}

/** Records every layout shift (with `hadRecentInput` and the shifted nodes) from the first parse. */
async function recordLayoutShifts(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const target = window as unknown as { __shifts: ShiftRecord[] };
    target.__shifts = [];
    const describe = (node: Node | null | undefined): string => {
      if (!(node instanceof Element)) return String(node?.nodeName ?? "?");
      const testId = node.getAttribute("data-testid");
      return `${node.tagName.toLowerCase()}${testId ? `[${testId}]` : ""}.${String(node.className).split(" ").slice(0, 3).join(".")}`;
    };
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        const shift = entry as unknown as {
          value: number;
          hadRecentInput: boolean;
          startTime: number;
          sources?: { node?: Node | null }[];
        };
        target.__shifts.push({
          value: shift.value,
          input: shift.hadRecentInput,
          at: Math.round(shift.startTime),
          sources: (shift.sources ?? []).slice(0, 3).map((source) => describe(source.node)),
        });
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
}

/** CLS as the Web Vitals define it (largest session window: gaps < 1 s, windows ≤ 5 s, shifts
 * after input excluded), the plain sum of those shifts, and the sum including input-driven ones. */
async function layoutShiftScore(page: Page): Promise<{ cls: number; total: number; withInput: number; shifts: ShiftRecord[] }> {
  const shifts = await page.evaluate(() => (window as unknown as { __shifts: ShiftRecord[] }).__shifts);
  let cls = 0;
  let session = 0;
  let sessionStart = -Infinity;
  let last = -Infinity;
  for (const shift of shifts.filter((entry) => !entry.input)) {
    if (shift.at - last > 1000 || shift.at - sessionStart > 5000) {
      session = 0;
      sessionStart = shift.at;
    }
    session += shift.value;
    last = shift.at;
    cls = Math.max(cls, session);
  }
  const round = (value: number) => Math.round(value * 10000) / 10000;
  return {
    cls: round(cls),
    total: round(shifts.filter((entry) => !entry.input).reduce((sum, entry) => sum + entry.value, 0)),
    withInput: round(shifts.reduce((sum, entry) => sum + entry.value, 0)),
    shifts: shifts.filter((entry) => entry.value >= 0.001),
  };
}

/** A session-authenticated write echoes the CSRF cookie (double submit). */
async function csrfHeaders(page: Page): Promise<Record<string, string>> {
  const csrf = (await page.context().cookies()).find((cookie) => cookie.name === "csrftoken")?.value ?? "";
  return { "X-CSRF-Token": csrf };
}

/** Re-runs the seed's resolve step: queue events stream in, the paper page shows its status line
 * while the item waits and runs, the library row updates in place. Waits for it to finish. */
async function reprocessSeed(page: Page, onQueued: () => Promise<void>): Promise<void> {
  // One open queue item per paper: wait for the seed's own to finish first.
  await waitFor(async () => (await getPaperDetail(page, seedId)).queue == null, {
    description: "the seed has no open queue item",
    timeoutMs: 300_000,
  });
  const response = await page.request.post(`/api/v1/papers/${seedId}/reprocess`, {
    data: { steps: ["resolve"] },
    headers: await csrfHeaders(page),
  });
  expect(response.ok(), `the reprocess POST succeeded (HTTP ${response.status()}: ${await response.text()})`).toBe(true);
  await onQueued();
  await waitFor(async () => (await getPaperDetail(page, seedId)).queue == null, {
    description: "the seed's reprocess item finished",
    timeoutMs: 300_000,
  });
}

test("sprint 5 performance: CLS under 0.02 on the library and the paper page", async ({ page }) => {
  test.setTimeout(12 * 60 * 1000);
  await recordLayoutShifts(page);
  await setupAdmin(page);

  // The library: load, live updates (the seed reprocessed; exploration still adding papers), and a
  // paper arriving live: added now, it lands at the top of Today once resolved, above the rows on
  // screen. F1: every origin, so the explored papers arriving live are in view too.
  await page.goto("/library?seed=all");
  const list = page.getByRole("list", { name: "Papers" });
  await expect(list.locator("[role='listitem'][data-status]").first()).toBeVisible({ timeout: 60_000 });
  const added = await page.request.post("/api/v1/papers", {
    data: { identifier: `10.9999/paperz-sprint5-arrival-${Date.now()}` },
    headers: await csrfHeaders(page),
  });
  expect(added.ok(), `the arrival was added (HTTP ${added.status()})`).toBe(true);
  const arrivalId = ((await added.json()) as { paper: { id: string } }).paper.id;
  await expect(list.locator(`a[href="/papers/${arrivalId}"]`).first()).toBeVisible({ timeout: 180_000 });
  await reprocessSeed(page, async () => undefined);
  await page.waitForTimeout(1500);
  const library = await layoutShiftScore(page);
  console.log(`[sprint5] CLS library: ${JSON.stringify(library)}`);

  // The paper page: load, open and close two rows, a live update (the status line comes and goes).
  await page.goto(`/papers/${seedId}`);
  await expect(page.locator("h1")).toContainText(seedTitle);
  await expect(page.getByTestId("summary-tldr")).toBeVisible();
  for (const row of ["Abstract", "Details"]) {
    const header = page.getByRole("button", { name: row, exact: true });
    await header.click();
    await expect(header).toHaveAttribute("aria-expanded", "true");
    await page.waitForTimeout(400);
    await header.click();
    await expect(header).toHaveAttribute("aria-expanded", "false");
    await page.waitForTimeout(400);
  }
  await reprocessSeed(page, async () => {
    await expect(page.getByTestId("paper-status-line")).toBeVisible({ timeout: 60_000 });
  });
  await expect(page.getByTestId("paper-status-line")).toBeHidden({ timeout: 60_000 });
  await page.waitForTimeout(1500);
  const paper = await layoutShiftScore(page);
  console.log(`[sprint5] CLS paper page: ${JSON.stringify(paper)}`);

  expect(library.cls, "library CLS").toBeLessThan(0.02);
  expect(paper.cls, "paper page CLS").toBeLessThan(0.02);
});

test("sprint 5 performance: a disclosure row reaches its first frame within 100 ms", async ({ page }) => {
  await setupAdmin(page);
  await page.goto(`/papers/${seedId}`);
  await expect(page.locator("h1")).toContainText(seedTitle);
  await expect(page.getByTestId("summary-tldr")).toBeVisible();
  // First opens (the panel renders then), each a different row, five in all.
  const rows = ["summary", "abstract", "references", "cited-by", "details"];
  const timings: { row: string; frameMs: number; paintedMs: number }[] = [];
  for (const row of rows) {
    const timing = await page.evaluate(async (rowId) => {
      const header = document.querySelector<HTMLButtonElement>(`[data-disclosure-row="${rowId}"] button[aria-expanded]`);
      if (header == null) throw new Error(`no header for row ${rowId}`);
      header.scrollIntoView({ block: "center" });
      await new Promise<void>((resolve) => requestAnimationFrame(() => setTimeout(resolve, 50)));
      const started = performance.now();
      header.click();
      // The next frame's callbacks run before it paints: the panel must be laid out by then.
      await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
      const frame = performance.now();
      const panel = document.getElementById(header.getAttribute("aria-controls") ?? "");
      const laidOut = panel != null && !panel.hidden && panel.getBoundingClientRect().height > 0;
      // A task queued from the frame callback runs once that frame is painted.
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
      const painted = performance.now();
      return { laidOut, frameMs: frame - started, paintedMs: painted - started };
    }, row);
    expect(timing.laidOut, `${row}: the panel is laid out in the first frame`).toBe(true);
    timings.push({ row, frameMs: Math.round(timing.frameMs * 10) / 10, paintedMs: Math.round(timing.paintedMs * 10) / 10 });
    await page.waitForTimeout(400);
  }
  const painted = timings.map((timing) => timing.paintedMs).sort((a, b) => a - b);
  const median = painted[Math.floor(painted.length / 2)];
  console.log(`[sprint5] disclosure open: median ${median} ms, ${JSON.stringify(timings)}`);
  expect(median, "median click → first painted frame").toBeLessThan(100);
});

test("sprint 5 performance: scrolling the whole library (frame times, long tasks)", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await setupAdmin(page);
  // F1: the whole library is every origin (the default view lists the seeds only).
  await page.goto("/library?seed=all");
  const list = page.getByRole("list", { name: "Papers" });
  await expect(list.locator("[role='listitem'][data-status]").first()).toBeVisible({ timeout: 60_000 });
  const counts = (await (await page.request.get("/api/v1/papers/counts")).json()) as { all: number };
  await page.evaluate(() => {
    const perf = { longTasks: [] as number[], frames: [] as number[], running: true };
    (window as unknown as { __scrollPerf: typeof perf }).__scrollPerf = perf;
    new PerformanceObserver((entries) => {
      for (const entry of entries.getEntries()) perf.longTasks.push(entry.duration);
    }).observe({ type: "longtask" });
    let last = performance.now();
    const tick = (now: number): void => {
      perf.frames.push(now - last);
      last = now;
      if (perf.running) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  await page.mouse.move(800, 500);
  const started = Date.now();
  let previous = -1;
  let still = 0;
  // Wheel down until the end of the list stops moving (the next pages load on the way).
  for (let step = 0; step < 1500 && still < 40; step += 1) {
    await page.mouse.wheel(0, 240);
    await page.waitForTimeout(16);
    const y = await page.evaluate(() => window.scrollY);
    still = y === previous ? still + 1 : 0;
    previous = y;
  }
  const elapsed = Date.now() - started;
  const result = await page.evaluate(() => {
    const perf = (window as unknown as { __scrollPerf: { longTasks: number[]; frames: number[]; running: boolean } }).__scrollPerf;
    perf.running = false;
    const frames = perf.frames.slice(1).sort((a, b) => a - b);
    const at = (q: number): number => Math.round((frames[Math.min(frames.length - 1, Math.floor(frames.length * q))] ?? 0) * 10) / 10;
    return {
      frames: frames.length,
      p50: at(0.5),
      p95: at(0.95),
      max: Math.round(frames.at(-1) ?? 0),
      over50ms: frames.filter((frame) => frame > 50).length,
      longTasks: perf.longTasks.length,
      longestTaskMs: Math.round(Math.max(0, ...perf.longTasks)),
      rowsInDom: document.querySelectorAll("[role='listitem'][data-status]").length,
      scrollHeight: document.documentElement.scrollHeight,
    };
  });
  console.log(`[sprint5] library scroll (${counts.all} papers, ${elapsed} ms): ${JSON.stringify(result)}`);
  await expect(page.locator("[aria-label='Loading more papers']")).toHaveCount(0);
  expect(result.rowsInDom, "the list stays windowed").toBeLessThan(80);
});

// --- Objective 1: contrast ------------------------------------------------------------------------

interface ContrastPair {
  name: string;
  /** "text" needs 4.5:1, "large" (≥ 24 px or ≥ 18.66 px bold) and "ui" (icons, dots) need 3:1. */
  kind: "text" | "large" | "ui";
  ratio: number;
  fg: string;
  bg: string;
}

/** Builds probes from the theme's variables (and the shadcn classes for the filled buttons) under
 * <body>, and computes each pair's contrast from the resolved colours (alpha composited over what
 * lies under it). */
async function measureContrast(page: Page): Promise<ContrastPair[]> {
  return page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 1;
    canvas.height = 1;
    const context = canvas.getContext("2d", { willReadFrequently: true })!;
    const rgba = (color: string): [number, number, number, number] => {
      context.clearRect(0, 0, 1, 1);
      context.fillStyle = "#000";
      context.fillStyle = color;
      context.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
      return [r, g, b, a / 255];
    };
    const over = (top: [number, number, number, number], under: [number, number, number, number]) =>
      [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1) as [number, number, number, number];
    const luminance = ([r, g, b]: number[]) => {
      const channel = (value: number) => {
        const s = value / 255;
        return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      };
      return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
    };
    const hex = (color: number[]) => `#${color.slice(0, 3).map((value) => Math.round(value).toString(16).padStart(2, "0")).join("")}`;
    /** The opaque colour under `element`: its own background composited over its ancestors'. */
    const backgroundOf = (element: Element): [number, number, number, number] => {
      const layers: [number, number, number, number][] = [];
      for (let node: Element | null = element; node != null; node = node.parentElement) {
        layers.push(rgba(getComputedStyle(node).backgroundColor));
      }
      return layers.reverse().reduce((under, layer) => over(layer, under), [255, 255, 255, 1] as [number, number, number, number]);
    };

    const root = document.createElement("div");
    root.setAttribute("aria-hidden", "true");
    root.style.cssText = "position:fixed;left:0;top:0;opacity:1;pointer-events:none;z-index:-1";
    document.body.append(root);
    const results: { name: string; kind: "text" | "large" | "ui"; ratio: number; fg: string; bg: string }[] = [];
    const probe = (
      name: string,
      kind: "text" | "large" | "ui",
      surface: { style?: string; className?: string; inside?: string },
      text: { style?: string; className?: string; dataSlot?: string },
    ) => {
      let parent: HTMLElement = root;
      if (surface.inside != null) {
        const wrapper = document.createElement("div");
        wrapper.className = surface.inside;
        parent.append(wrapper);
        parent = wrapper;
      }
      const box = document.createElement("div");
      if (surface.className != null) box.className = surface.className;
      box.style.cssText = surface.style ?? "";
      const element = document.createElement(text.dataSlot != null ? "button" : "span");
      if (text.className != null) element.className = text.className;
      if (text.dataSlot != null) element.setAttribute("data-slot", text.dataSlot);
      element.style.cssText = text.style ?? "";
      element.textContent = "Aa";
      box.append(element);
      parent.append(box);
      const bg = backgroundOf(element);
      const fg = over(rgba(getComputedStyle(element).color), bg);
      const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
      results.push({ name, kind, ratio: Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100, fg: hex(fg), bg: hex(bg) });
    };
    const on = (variable: string) => ({ style: `background-color: var(${variable})` });
    const ink = (variable: string) => ({ style: `color: var(${variable})` });
    const surfaces: [string, { style?: string; className?: string; inside?: string }][] = [
      ["bg", on("--color-bg")],
      ["sidebar", on("--color-sidebar")],
      ["surface", on("--color-surface")],
      ["surface-2", on("--color-surface-2")],
      ["popover", { style: "background-color: var(--popover)", className: "bg-popover" }],
      // A hovered item or raised segment inside a popover (raised again in dark).
      ["surface-2 in popover", { inside: "bg-popover", style: "background-color: var(--color-surface-2)" }],
    ];
    for (const [surfaceName, surface] of surfaces) {
      probe(`ink on ${surfaceName}`, "text", surface, ink("--color-ink"));
      probe(`ink-2 on ${surfaceName}`, "text", surface, ink("--color-ink-2"));
      probe(`accent-text on ${surfaceName}`, "text", surface, ink("--color-accent-text"));
      probe(`amber-ink on ${surfaceName}`, "text", surface, ink("--color-amber-ink"));
      probe(`danger on ${surfaceName}`, "text", surface, ink("--color-danger"));
      probe(`ink-3 (icons) on ${surfaceName}`, "ui", surface, ink("--color-ink-3"));
    }
    probe("ink-2 on surface-sunk (segment tracks)", "text", on("--color-surface-sunk"), ink("--color-ink-2"));
    probe("ink on surface-sunk", "text", on("--color-surface-sunk"), ink("--color-ink"));
    probe("accent-ink on accent-soft (active pills)", "text", on("--color-accent-soft"), ink("--color-accent-ink"));
    probe("amber-ink on amber-soft", "text", on("--color-amber-soft"), ink("--color-amber-ink"));
    probe("danger on danger-soft", "text", on("--color-danger-soft"), ink("--color-danger"));
    probe("on-accent on primary (filled button)", "text", on("--primary"), ink("--primary-foreground"));
    probe("on-accent on accent-hover (filled button, hover)", "text", on("--color-accent-hover"), ink("--color-on-accent"));
    probe("amber stale dot on surface", "ui", on("--color-surface"), ink("--color-amber"));
    probe("amber stale dot on bg", "ui", on("--color-bg"), ink("--color-amber"));
    // The shadcn destructive button and badge (their own classes; a translucent fill in dark).
    for (const [surfaceName, surface] of surfaces.slice(0, 3).concat([surfaces[4]])) {
      probe(`destructive button on ${surfaceName}`, "text", surface, {
        dataSlot: "button",
        className: "bg-destructive text-white dark:bg-destructive/60",
      });
    }
    root.remove();
    return results;
  });
}

test("sprint 5 contrast: the text token pairs meet WCAG AA in light and dark", async ({ page }) => {
  await setupAdmin(page);
  const failures: string[] = [];
  for (const theme of ["light", "dark"] as const) {
    await page.evaluate((dark) => {
      document.documentElement.classList.toggle("dark", dark);
    }, theme === "dark");
    const pairs = await measureContrast(page);
    const report = pairs.map((pair) => `${pair.name} ${pair.ratio} (${pair.fg} on ${pair.bg})`);
    console.log(`[sprint5] contrast ${theme}: ${report.join("; ")}`);
    for (const pair of pairs) {
      const needed = pair.kind === "text" ? 4.5 : 3;
      if (pair.ratio < needed) failures.push(`${theme}: ${pair.name} ${pair.ratio} < ${needed} (${pair.fg} on ${pair.bg})`);
    }
  }
  expect(failures, "every pair meets AA").toEqual([]);
});

// --- Follow-up F1: seeds-first library and Make seed ------------------------------------------------

test("F1 library: seeds by default; Origin › All papers lists an explored paper, in the URL, across a reload", async ({
  page,
}) => {
  await setupAdmin(page);
  // An explored paper of the library (the seed's references are explored into it), whose title
  // can be searched as one quoted phrase.
  let explored: { id: string; title: string } | undefined;
  await waitFor(
    async () => {
      const item = (await listPapers(page, "&is_seed=false")).find((paper) => {
        const title = (paper.title ?? "").trim();
        return title.length > 0 && title.length < 150 && !title.includes('"');
      });
      explored = item === undefined ? undefined : { id: item.id, title: (item.title ?? "").trim() };
      return explored !== undefined;
    },
    { description: "an explored paper is in the library", timeoutMs: 300_000 },
  );
  const list = page.getByRole("list", { name: "Papers" });
  const exploredRow = list.locator(`a[href="/papers/${explored!.id}"]`).first();
  const origin = page.getByRole("group", { name: "Origin filter" });

  // The default view lists the seeds: filtered to the explored paper's title, nothing matches.
  await page.goto(`/library?q=${encodeURIComponent(`"${explored!.title}"`)}`);
  await expect(page.getByRole("heading", { level: 2, name: "Seeds" })).toBeVisible();
  await expect(origin.getByRole("button", { name: "Origin: Seeds" })).toBeVisible();
  await expect(origin.getByRole("button", { name: "Remove Origin filter" })).toHaveCount(0);
  await expect(page.getByText("No seeds match these filters.")).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(`a[href="/papers/${explored!.id}"]`)).toHaveCount(0);

  // Origin › All papers: written to the URL as seed=all; the explored paper is listed.
  await origin.getByRole("button", { name: "Origin: Seeds" }).click();
  await page.getByRole("listbox", { name: "Origin" }).getByRole("option", { name: /All papers/ }).click();
  await expect(page).toHaveURL(/[?&]seed=all(&|$)/);
  await expect(exploredRow).toBeVisible({ timeout: 30_000 });

  // It survives a reload.
  await page.reload();
  await expect(page).toHaveURL(/[?&]seed=all(&|$)/);
  await expect(origin.getByRole("button", { name: "Origin: All papers" })).toBeVisible();
  await expect(exploredRow).toBeVisible({ timeout: 30_000 });

  // Its × returns to the seeds (no seed param).
  await origin.getByRole("button", { name: "Remove Origin filter" }).click();
  await expect(page).not.toHaveURL(/[?&]seed=/);
  await expect(page.getByText("No seeds match these filters.")).toBeVisible();
});

interface SeedCandidate {
  id: string;
  title: string | null;
  is_seed: boolean;
  min_depth: number;
  reference_counts?: { unprocessed?: number } | null;
  queue: { state: string } | null;
}

interface RunListView {
  items: { seed_paper: { id: string }; counts: { discovered: number; unexplored: number } | null }[];
}

test("F1 Make seed: an explored paper becomes a seed and its references are queued (Activity shows them)", async ({
  page,
}) => {
  test.setTimeout(12 * 60 * 1000);
  await setupAdmin(page);

  // An explored, processed paper with unprocessed references and no open queue item: a paper at
  // the max depth is processed but not expanded, so its references stay unprocessed.
  let candidate: SeedCandidate | undefined;
  await waitFor(
    async () => {
      const items = (await listPapers(page, "&is_seed=false&status=ready"))
        .filter((item) => (item.title ?? "") !== "")
        .sort((a, b) => b.min_depth - a.min_depth)
        .slice(0, 40);
      for (const item of items) {
        const response = await page.request.get(`/api/v1/papers/${item.id}`);
        if (!response.ok()) continue;
        const detail = (await response.json()) as SeedCandidate;
        const open = detail.queue !== null && ["queued", "running", "parked"].includes(detail.queue.state);
        if (!detail.is_seed && !open && (detail.reference_counts?.unprocessed ?? 0) > 0) {
          candidate = detail;
          return true;
        }
      }
      return false;
    },
    { description: "an explored paper with unprocessed references", timeoutMs: 480_000 },
  );
  const paperId = candidate!.id;

  await page.goto(`/papers/${paperId}`);
  const actions = page.getByTestId("paper-actions");
  const seedMark = page.getByTitle("A seed: added to the library by hand");
  await expect(actions.getByRole("button", { name: "Make seed" })).toBeVisible({ timeout: 30_000 });
  await expect(seedMark).toHaveCount(0);

  // The confirm says what happens, with the server's count.
  await actions.getByRole("button", { name: "Make seed" }).click();
  const dialog = page.getByRole("dialog", { name: "Make this paper a seed?" });
  await expect(dialog).toContainText(/Its \d+ unprocessed references? will be processed at depth 1, like a paper you add/);
  await dialog.getByRole("button", { name: "Make seed" }).click();

  // The paper is a seed: the mark in the eyebrow, no button, a toast linking to Activity.
  await expect(dialog).toBeHidden();
  await expect(seedMark).toBeVisible();
  await expect(actions.getByRole("button", { name: "Make seed" })).toHaveCount(0);
  const toast = page.getByRole("status").filter({ hasText: "Now a seed" });
  await expect(toast).toContainText(/Now a seed · \d+ references? queued · Follow on Activity/);
  const queued = Number(/· (\d+) references? queued/.exec((await toast.textContent()) ?? "")?.[1] ?? "0");
  expect(queued, "references to process").toBeGreaterThan(0);
  const detail = await getPaperDetail(page, paperId);
  expect(detail.is_seed).toBe(true);
  expect(detail.min_depth).toBe(0);

  // Activity: the paper's exploration run, whose references get queued once its explore step ran.
  await toast.getByRole("link", { name: "Follow on Activity" }).click();
  await expect(page).toHaveURL(/\/queue$/);
  await expect(page.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();
  await waitFor(
    async () => {
      const response = await page.request.get("/api/v1/exploration-runs?limit=50");
      if (!response.ok()) return false;
      const run = ((await response.json()) as RunListView).items.find((item) => item.seed_paper.id === paperId);
      // The run's explorable papers (Activity's "of N references"): the new seed and the
      // references its explore step queued — before that they are stubs beyond the max depth.
      const explorable = (run?.counts?.discovered ?? 0) - (run?.counts?.unexplored ?? 0);
      return explorable > queued;
    },
    { description: "the new seed's references are queued in its exploration run", timeoutMs: 360_000 },
  );
  const runRow = page.locator(`li[data-run]:has(a[href="/papers/${paperId}"])`);
  await expect(runRow).toBeVisible({ timeout: 30_000 });
  await expect
    .poll(
      async () => Number(/of (\d+) references/.exec((await runRow.textContent()) ?? "")?.[1] ?? "0"),
      { timeout: 60_000 },
    )
    .toBeGreaterThan(queued);
});
