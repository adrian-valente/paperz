/**
 * Playwright config for the T12b end-to-end suite (planning/2026-11-26-sprint.md).
 *
 * Run it from `frontend/` (where @playwright/test is installed):
 *
 *     pnpm exec playwright test -c ../e2e/playwright.config.ts
 *
 * The stack under test is the isolated `docker-compose.e2e.yml` — `make e2e` brings it up
 * (project `paperz-e2e`, web on http://127.0.0.1:18080, mock sources in synthetic mode, two
 * worker replicas) and runs this suite against it.
 *
 * The config is a plain object (no imports) on purpose: `e2e/` has no node_modules of its own,
 * and Playwright resolves `@playwright/test` for the spec files itself.
 */

const baseURL = process.env.E2E_BASE_URL ?? "http://127.0.0.1:18080";

export default {
  testDir: "./specs",
  outputDir: "./test-results",
  // The whole scenario must stay well under 10 minutes; individual waits are event-based.
  timeout: 8 * 60 * 1000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [
    ["list"],
    ["html", { open: "never", outputFolder: "./playwright-report" }],
  ],
  use: {
    baseURL,
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
};
