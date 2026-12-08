/**
 * Steps a route can run before its screenshot (`actions: [...]` in routes.ts). Each is a plain
 * `(page) => Promise<void>`; write your own inline when these do not fit. Locators take
 * Playwright selectors, e.g. `role=button[name="References"]`, `text=Show all`, `css=.foo`.
 */

import type { Page } from "@playwright/test";

export type Action = (page: Page) => Promise<void>;

/** Clicks the first element matching `selector`. */
export const click =
  (selector: string): Action =>
  async (page) => {
    await page.locator(selector).first().click();
  };

/** Hovers the first element matching `selector`. */
export const hover =
  (selector: string): Action =>
  async (page) => {
    await page.locator(selector).first().hover();
  };

/** Presses a key on the focused element ("Escape", "Shift+Tab", "/"). */
export const press =
  (key: string): Action =>
  async (page) => {
    await page.keyboard.press(key);
  };

/** Types text into the first element matching `selector`. */
export const fill =
  (selector: string, text: string): Action =>
  async (page) => {
    await page.locator(selector).first().fill(text);
  };

/** Waits until `selector` is visible. */
export const waitFor =
  (selector: string): Action =>
  async (page) => {
    await page.locator(selector).first().waitFor({ state: "visible" });
  };

/** Scrolls the element matching `selector` (or the page) to `top` px. */
export const scrollTo =
  (top: number, selector?: string): Action =>
  async (page) => {
    if (selector === undefined) {
      await page.evaluate((y) => window.scrollTo(0, y), top);
      return;
    }
    await page.locator(selector).first().evaluate((element, y) => {
      element.scrollTop = y;
    }, top);
  };

/** Waits a fixed time (prefer `waitFor`). */
export const sleep =
  (ms: number): Action =>
  async (page) => {
    await page.waitForTimeout(ms);
  };
