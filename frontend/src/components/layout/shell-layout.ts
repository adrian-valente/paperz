/**
 * How the shell lays out the page under the sidebar.
 *
 * - `page` (every page but those below): the content area has the shell's padding, grows with the
 *   page and the window scrolls; the sidebar sticks to the window (so does the narrow window's
 *   top bar).
 * - `full-bleed` (the graph's canvas, A9, slide 06; the reader, A6, slide 08): no padding around
 *   the page, the content area fills the window's height (below the narrow window's top bar) and
 *   the window never scrolls; the page fills the area (`flex-1 min-h-0`) and handles its own
 *   panning and scrolling. With the sidebar folded (rail, drawer) the attribution sits in one line
 *   under the page, and sheets over the page keep clear of it (`--shell-bottom-inset`).
 *
 * `pageOwnsTopBar`: a full-bleed page whose own toolbar takes the narrow window's top bar's place,
 * so there is one bar instead of two (the reader, whose toolbar then starts with the sidebar
 * button, `SidebarButton`).
 */

export type ShellLayout = "page" | "full-bleed";

const FULL_BLEED_PATHS: ReadonlySet<string> = new Set(["/graph"]);

/** The reader, `/papers/$paperId/read`. */
const READER_PATH = /^\/papers\/[^/]+\/read\/?$/;

export function isReaderPath(pathname: string): boolean {
  return READER_PATH.test(pathname);
}

export function shellLayoutFor(pathname: string): ShellLayout {
  return FULL_BLEED_PATHS.has(pathname) || isReaderPath(pathname) ? "full-bleed" : "page";
}

export function pageOwnsTopBar(pathname: string): boolean {
  return isReaderPath(pathname);
}
