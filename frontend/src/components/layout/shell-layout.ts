/**
 * How the shell lays out the page under the sidebar.
 *
 * - `page` (every page but those below): the content area has the shell's padding, grows with the
 *   page and the window scrolls; the sidebar sticks to the window.
 * - `full-bleed` (the graph's canvas, A9, slide 06): no padding around the page, the content area
 *   fills the window's height (below the narrow window's top bar) and the window never scrolls;
 *   the page fills the area (`flex-1 min-h-0`) and handles its own panning and scrolling. With
 *   the sidebar folded (rail, drawer) the attribution sits in one line under the page.
 */

export type ShellLayout = "page" | "full-bleed";

const FULL_BLEED_PATHS: ReadonlySet<string> = new Set(["/graph"]);

export function shellLayoutFor(pathname: string): ShellLayout {
  return FULL_BLEED_PATHS.has(pathname) ? "full-bleed" : "page";
}
