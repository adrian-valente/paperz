/**
 * The screens the harness can shoot. Each entry: a name (the PNG prefix), the app path, optional
 * fixtures put in front of the base set (fixtures/index.ts), steps to run before the shot, and
 * scripted live events. `shoot.mjs --routes a,b` picks entries by name; without it, every entry
 * not marked `optIn` is shot.
 *
 * A shot waits for `ready` (default: a visible `<h1>`), for every fixture request to be answered
 * and for fonts, then runs `actions`, waits again, and takes the screenshot.
 */

import type { Action } from "./lib/actions.ts";
import { click, fill, hover, press, waitFor } from "./lib/actions.ts";
import type { FixtureRoute } from "./lib/fixture.ts";
import type { ScriptedEvent } from "./lib/sse.ts";
import { setupOpen, signedOut } from "./fixtures/auth.ts";
import { emptyLibrary, LIBRARY_ITEMS, LIVE_EVENTS, libraryWithLive } from "./fixtures/library.ts";
import { labelByName } from "./fixtures/labels.ts";
import { analyzingBert, ANALYZING_BERT_EVENTS, BERT_ID, FREEHAND_ID, NO_PDF_ID } from "./fixtures/papers.ts";
import { ATTENTION_ID, GRAPH_SELECTED_FIXTURES, selectGraphNode } from "./fixtures/graph.ts";
import { busyQueue, pausedQueue } from "./fixtures/queue.ts";

export interface ShotRoute {
  /** PNG prefix and `--routes` name. */
  name: string;
  /** App URL path (with query). */
  path: string;
  /** What this shot shows, for the README and the run log. */
  description: string;
  /** A Playwright selector visible once the page is ready; default `css=h1`. */
  ready?: string;
  /** Handlers tried before the base fixtures (overrides, extra endpoints). */
  fixtures?: FixtureRoute[];
  /** Steps after the page is ready (open a row, a menu…). */
  actions?: Action[];
  /** Live events sent on the SSE stream after the page connects. */
  events?: ScriptedEvent[];
  /** Capture the whole scroll height instead of the viewport. */
  fullPage?: boolean;
  /** Only shot when named in `--routes`. */
  optIn?: boolean;
  /** Console errors this screen logs by design (e.g. the 401 of `/auth/me` when signed out). */
  expectedConsoleErrors?: RegExp[];
}

/** The browser logs every 401 response; signed-out screens get one from `/auth/me`. */
const SIGNED_OUT_401 = [/status of 401 \(Unauthorized\)/];

const firstPaper = LIBRARY_ITEMS[0]!;

/** Clicks `selector` when it is on screen, then runs `then` (shell shots that differ by width:
 * the collapse button exists at 1440 px, the drawer button at 760 px). */
const ifPresent =
  (selector: string, then: Action[] = []): Action =>
  async (page) => {
    const target = page.locator(selector).first();
    if ((await target.count()) === 0) return;
    await target.click();
    for (const action of then) await action(page);
  };

/** The paper page has loaded (its loading state has an off-screen "Paper" heading). */
const PAPER_READY = '[data-testid="paper-stack"]';

/** Paper shots start with every disclosure row closed: the harness keeps one `localStorage` per
 * theme, and the rows remember their open state per paper. */
const closedRows: Action = async (page) => {
  const had = await page.evaluate(() => {
    const key = "paperz.disclosure.v1";
    const present = window.localStorage.getItem(key) !== null;
    window.localStorage.removeItem(key);
    return present;
  });
  if (!had) return;
  await page.reload();
  await page.locator(PAPER_READY).waitFor();
};

/** Scrolls a disclosure row of the paper page to the top of the view (minus `offset` px). */
const scrollToRow =
  (id: string, offset = 0): Action =>
  async (page) => {
    await page.locator(`#disclosure-${id}`).evaluate((element, by) => {
      element.scrollIntoView({ block: "start" });
      const scroller = document.scrollingElement;
      let node: HTMLElement | null = element.parentElement;
      while (node !== null && node !== document.body) {
        const overflow = getComputedStyle(node).overflowY;
        if (overflow === "auto" || overflow === "scroll") {
          node.scrollTop += by;
          return;
        }
        node = node.parentElement;
      }
      if (scroller !== null) scroller.scrollTop += by;
    }, offset);
  };

export const ROUTES: ShotRoute[] = [
  {
    name: "library",
    path: "/library",
    description: "The library reading list (slide 02): today's two live rows, then the 30 real rows",
    ready: 'role=listitem >> text="Analyzing · summary"',
    fixtures: libraryWithLive,
    events: LIVE_EVENTS,
  },
  {
    name: "library-user-menu",
    path: "/library",
    description: "The user menu open: Appearance (Light / Dark / Auto); at 760 inside the drawer",
    actions: [
      ifPresent('role=button[name="Open sidebar"]', [waitFor('role=dialog[name="Sidebar"]')]),
      click('role=button[name=/Adrian Valente/]'),
      waitFor('role=group[name="Appearance"]'),
    ],
  },
  {
    name: "shell-rail",
    path: "/library",
    description: "The sidebar folded to the 56 px rail (1440; at 760 the window shows the drawer button)",
    actions: [
      ifPresent('role=button[name="Collapse sidebar"]', [waitFor('role=button[name="Expand sidebar"]')]),
      // The choice is remembered per browser: forget it so the next shots open expanded.
      async (page) => page.evaluate(() => window.localStorage.removeItem("paperz.sidebar")),
    ],
  },
  {
    name: "shell-drawer",
    path: "/needs-pdf",
    description: "Narrow window: the drawer open over Needs PDF (760; at 1440 the expanded sidebar)",
    actions: [ifPresent('role=button[name="Open sidebar"]', [waitFor('role=dialog[name="Sidebar"]')])],
  },
  {
    name: "shell-drawer-menu",
    path: "/needs-pdf",
    description: "Slide 13 right: the drawer and its user menu open (at 1440 the sidebar's user menu)",
    actions: [
      ifPresent('role=button[name="Open sidebar"]', [waitFor('role=dialog[name="Sidebar"]')]),
      click('role=button[name=/Adrian Valente/]'),
      waitFor('role=group[name="Appearance"]'),
    ],
  },
  {
    name: "shell-keyboard-help",
    path: "/library",
    description: "The keyboard help (?)",
    actions: [press("?"), waitFor('role=dialog[name="Keyboard shortcuts"]')],
  },
  {
    name: "shell-activity-busy",
    path: "/library",
    description: "The sidebar while the queue works: Activity's live ring",
    fixtures: busyQueue,
  },
  {
    name: "library-hover",
    path: "/library",
    description: "A row hovered: Read and Graph appear over its right side (slide 02, note 7)",
    ready: "role=list[name=\"Papers\"]",
    actions: [hover("role=listitem[name=/^Freehand/]")],
  },
  {
    name: "library-keyboard",
    path: "/library?seed=seed",
    description: "Seeds, a row selected with the keyboard (slide 03, note 4)",
    ready: "role=list[name=\"Papers\"]",
    actions: [
      async (page) => {
        await page.locator('role=listitem[name=/Crashtral/]').focus();
      },
      press("ArrowDown"),
      press("ArrowDown"),
    ],
  },
  {
    name: "library-label-picker",
    path: "/library?seed=seed",
    description: "Seeds with the Label filter open: one combobox over every pool (slide 03, note 2)",
    ready: "role=list[name=\"Papers\"]",
    actions: [click('role=button[name="Label"]'), waitFor('role=listbox[name="Labels"] >> role=option')],
  },
  {
    name: "library-label",
    path: `/library?label_id=${labelByName("Agent Harness").id}`,
    description: "Filtered by a label: the label's name as the title, its pill green and removable",
    ready: "role=list[name=\"Papers\"]",
  },
  {
    name: "library-type-picker",
    path: "/library?type=method&year_from=2016&year_to=2026",
    description: "Type and Year active; the Type picker open",
    ready: "role=list[name=\"Papers\"]",
    actions: [click('role=button[name="Type: Method"]'), waitFor('role=listbox[name="Type"]')],
  },
  {
    name: "library-no-match",
    path: "/library?q=zeppelin",
    description: "No paper matches the filters: Clear filters",
    ready: 'text="No papers match these filters."',
  },
  {
    name: "library-empty",
    path: "/library",
    description: "A library with no paper yet",
    ready: 'text="No papers yet."',
    fixtures: emptyLibrary,
  },
  {
    name: "paper-bert",
    path: `/papers/${BERT_ID}`,
    ready: PAPER_READY,
    description: "BERT: ready, no labels, citation types stale",
    actions: [closedRows],
  },
  {
    name: "paper-freehand",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand: seed, two labels, a note, two annotations, unresolved references",
    actions: [closedRows],
  },
  {
    name: "paper-bert-analysis",
    path: `/papers/${BERT_ID}`,
    ready: PAPER_READY,
    description: "BERT with the Analysis row open (type, override, outputs, the stale citation types)",
    actions: [closedRows, click('role=button[name=/^Analysis/]'), waitFor('[data-testid="analysis-panel"]'), scrollToRow("analysis", -120)],
  },
  {
    name: "paper-freehand-summary",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand with the Summary row open (contributions first, long fields clamped)",
    actions: [closedRows, click('role=button[name="Summary"]'), waitFor('[data-testid="summary-panel"]'), scrollToRow("summary", -24)],
  },
  {
    name: "paper-freehand-references",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand with References open on the Unresolved segment",
    actions: [
      closedRows,
      click('role=button[name=/^References/]'),
      click('role=radio[name=/^Unresolved/]'),
      scrollToRow("references", -24),
    ],
  },
  {
    name: "paper-freehand-context",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand's references with a context card open (citing sentence, Read at p. N, Change type)",
    actions: [
      closedRows,
      click('role=button[name=/^References/]'),
      waitFor('[data-testid="references-panel"] li'),
      scrollToRow("references", -24),
      click('[data-testid="references-panel"] li >> nth=2 >> role=button[name=/citation context/]'),
      waitFor('[data-testid="citation-context-card"]'),
    ],
  },
  {
    name: "paper-freehand-more",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand with the More menu open (reprocess, upload, citation key, external pages)",
    actions: [closedRows, click('role=button[name="More actions"]'), waitFor("role=menu")],
  },
  {
    name: "paper-bert-analyzing",
    path: `/papers/${BERT_ID}`,
    ready: PAPER_READY,
    description: "BERT while its analysis runs: the status line follows the live sub-step (scripted SSE)",
    fixtures: analyzingBert,
    events: ANALYZING_BERT_EVENTS,
    actions: [closedRows, waitFor("text=summary, step 2 of 7")],
  },
  {
    name: "paper-no-pdf",
    path: `/papers/${NO_PDF_ID}`,
    ready: PAPER_READY,
    description: "A paper without a PDF: Read disabled, waiting for a PDF",
    actions: [closedRows],
  },
  { name: "settings", path: "/settings", description: "Settings as the admin (account, tokens, invites, users)" },
  {
    name: "settings-admin",
    path: "/settings#administration",
    description: "Settings: the Administration list (admins only), the way into the admin pages",
    actions: [waitFor('role=heading[name="Administration"]')],
    fullPage: true,
  },
  {
    name: "queue",
    path: "/queue",
    description: "Activity at work: the running item's step track, the numbers, up next, runs",
    fixtures: busyQueue,
    ready: 'role=heading[name="Activity"]',
    events: [
      {
        afterMs: 300,
        type: "analysis.substep",
        data: {
          type: "analysis.substep",
          item_id: "00000090-0000-4000-8000-000000000001",
          paper_id: "00000093-0000-4000-8000-000000000001",
          substep: "summarize",
        },
      },
    ],
    actions: [waitFor("text=/summarize, step 2 of 7/")],
  },
  {
    name: "queue-full",
    path: "/queue",
    description: "Activity at work, the whole page (failed row, runs, paused source)",
    fixtures: busyQueue,
    ready: 'role=heading[name="Activity"]',
    actions: [hover('role=listitem[name=/Mid-Harness/]')],
    fullPage: true,
  },
  {
    name: "queue-counts",
    path: "/queue",
    description: "Activity: the counts by state and depth behind the first number",
    fixtures: busyQueue,
    ready: 'role=heading[name="Activity"]',
    actions: [click('role=button[name=/up next: counts/]'), waitFor("text=By depth")],
  },
  {
    name: "queue-paused",
    path: "/queue",
    description: "Activity paused by hand: the notice and Resume",
    fixtures: pausedQueue,
    ready: 'role=heading[name="Activity"]',
  },
  {
    name: "queue-idle",
    path: "/queue",
    description: "Activity with nothing to do",
    ready: 'role=heading[name="Activity"]',
  },
  { name: "needs-pdf", path: "/needs-pdf", description: "Papers without a PDF" },
  { name: "labels", path: "/labels", description: "Label pools and labels" },
  {
    name: "search",
    path: "/search?q=attention",
    description: "Search results with passages",
    ready: "css=#search-query",
  },
  {
    name: "search-harness",
    path: "/search?q=harness&scope=all",
    description: "Slide 07: Freehand with three passages (one highlight), then references beyond the library",
    ready: "css=#search-query",
  },
  {
    name: "search-refine",
    path: "/search?q=harness&scope=all&type=method&yearFrom=2020",
    description: "Refine open: Match, Scope, Filters with two active pills",
    ready: "css=#search-query",
    actions: [click('role=button[name="Refine"]'), waitFor('role=radiogroup[name="Match"]')],
  },
  {
    name: "search-no-results",
    path: "/search?q=zzqxwvut",
    description: "No paper matches, with ways to widen the search",
    ready: "css=#search-query",
  },
  {
    name: "search-start",
    path: "/search",
    description: "No query yet: the syntax",
    ready: "css=#search-query",
  },
  {
    name: "search-degraded",
    path: "/search?q=degraded",
    description: "The meaning part was unavailable: the quiet degraded line",
    ready: "css=#search-query",
  },
  { name: "graph", path: "/graph", description: "The library graph", ready: "css=canvas" },
  {
    name: "graph-bert",
    path: `/graph?center=${BERT_ID}&hops=1`,
    description: "BERT's ego graph (68 nodes), force layout",
    ready: "css=canvas",
  },
  {
    name: "graph-bert-year-selected",
    path: `/graph?center=${BERT_ID}&hops=1`,
    description: "BERT's ego graph by year, Attention Is All You Need selected (sheet with context)",
    ready: "css=canvas",
    fixtures: GRAPH_SELECTED_FIXTURES,
    actions: [click('role=radio[name="By year"]'), selectGraphNode(ATTENTION_ID), waitFor("text=How BERT cites it")],
  },
  {
    name: "graph-bert-legend",
    path: `/graph?center=${BERT_ID}&hops=1`,
    description: "BERT's ego graph with the capsule's Legend open (edge switches, node legend)",
    ready: "css=canvas",
    actions: [click('role=button[name="Legend"]'), waitFor('role=group[name="Edge type filters"]')],
  },
  {
    name: "reader-freehand",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "The reader on Freehand's PDF with two annotations",
    ready: "css=.react-pdf__Page canvas",
  },
  {
    name: "login",
    path: "/login",
    description: "Log in (signed out)",
    fixtures: signedOut,
    expectedConsoleErrors: SIGNED_OUT_401,
  },
  {
    name: "setup",
    path: "/setup",
    description: "First-run admin setup",
    fixtures: setupOpen,
    expectedConsoleErrors: SIGNED_OUT_401,
  },
  { name: "admin-taxonomy", path: "/admin/taxonomy", description: "Paper and citation types" },
  { name: "admin-prompts", path: "/admin/prompts", description: "Prompt templates" },
  { name: "admin-models", path: "/admin/models", description: "Models per task" },
  { name: "admin-usage", path: "/admin/usage", description: "LLM usage" },
  { name: "admin-labels", path: "/admin/labels", description: "Label pools (admin)" },
  {
    name: "primitives",
    path: "/scripts/shots/gallery/",
    description: "Sprint-5 primitives and the shadcn components on the tokens (not an app route)",
    ready: 'role=heading[name="Primitives"]',
    fullPage: true,
  },
  {
    name: "primitives-sheet",
    path: "/scripts/shots/gallery/",
    description: "The floating side sheet open over the gallery",
    ready: 'role=heading[name="Primitives"]',
    actions: [click('role=button[name="Open the floating sheet"]'), waitFor("role=dialog")],
  },
  {
    name: "library-filtered",
    path: `/library?q=${encodeURIComponent(firstPaper.title?.split(" ")[0] ?? "")}`,
    description: "The library filtered by text (example of a URL-state shot)",
    optIn: true,
  },
  {
    name: "search-typed",
    path: "/search",
    description: "Typing a query (example of input actions)",
    actions: [fill("role=searchbox", "contrastive learning"), press("Enter")],
    optIn: true,
  },
];
