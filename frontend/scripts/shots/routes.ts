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
import { click, fill, hover, press, sleep, waitFor } from "./lib/actions.ts";
import type { FixtureRoute } from "./lib/fixture.ts";
import type { ScriptedEvent } from "./lib/sse.ts";
import {
  INVITE_TOKENS,
  inviteLinks,
  noTokensOrInvites,
  setupAlreadyDone,
  setupOpen,
  signedInAsMember,
  signedOut,
  wrongPassword,
} from "./fixtures/auth.ts";
import {
  emptyLibrary,
  largeLibrary,
  LIBRARY_ITEMS,
  LIVE_EVENTS,
  libraryWithLive,
  measureLibraryScroll,
} from "./fixtures/library.ts";
import {
  collapseIfOpen,
  ED_ID,
  failedRun,
  labelByName,
  NO_REVIEW_LABEL,
  openIfClosed,
  scheduleReviewBuild,
  scrollIntoView,
} from "./fixtures/labels.ts";
import { analyzingBert, ANALYZING_BERT_EVENTS, BERT_ID, FREEHAND_ID, NO_PDF_ID, REFERENCE_ID } from "./fixtures/papers.ts";
import { ATTENTION_ID, GRAPH_REFERENCE_SELECTED_FIXTURES, GRAPH_SELECTED_FIXTURES, REFERENCE_NODE_ID, selectGraphNode } from "./fixtures/graph.ts";
import { busyQueue, emptySourceUsage, pausedQueue } from "./fixtures/queue.ts";
import {
  brokenFreehand,
  holdReaderFile,
  measureReaderScroll,
  READER_READY,
  READER_TEXT,
  readerAnnotations,
  readerWheel,
  scannedFreehand,
  SELECTED_ANNOTATION_ID,
  selectReaderText,
} from "./fixtures/reader.ts";
import { emptyUsage, modelsWithWarning, promptSaveRejected } from "./fixtures/admin.ts";
import { PAPER_CONV_ID } from "./fixtures/chat.ts";

export interface ShotRoute {
  /** PNG prefix and `--routes` name. */
  name: string;
  /** App URL path (with query). */
  path: string;
  /** What this shot shows (printed by `--list`). */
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

/** Scrolls the chat panel's thread back to its top (it follows the streamed answer down), so
 * the shot starts at the question. */
const scrollChatThreadToTop: Action = async (page) => {
  await page
    .getByRole("dialog", { name: "Chat" })
    .locator('[data-testid="chat-thread"] > div.overflow-y-auto')
    .evaluate((element) => {
      element.scrollTop = 0;
    });
  await page.waitForTimeout(100);
};

/** The paper page has loaded (its loading state has an off-screen "Paper" heading). */
const PAPER_READY = '[data-testid="paper-stack"]';

/** The Usage view has loaded (lazily) and both of its sections are on screen. */
const USAGE_READY = 'role=table[name="External API usage by source"]';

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

/** Settings shots start with every row closed (the rows remember their state per browser). */
const settingsRowsClosed: Action = async (page) => {
  const had = await page.evaluate(() => {
    const key = "paperz.disclosure.v1";
    const present = window.localStorage.getItem(key) !== null;
    window.localStorage.removeItem(key);
    return present;
  });
  if (!had) return;
  await page.reload();
  await page.locator('role=heading[name="Settings"]').waitFor();
};

export const ROUTES: ShotRoute[] = [
  {
    name: "library",
    path: "/library",
    description: "The library's default view: today's two live papers, then the sample's library papers",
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
      click('role=button[name=/Jane Doe/]'),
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
      click('role=button[name=/Jane Doe/]'),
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
    path: "/library",
    description: "The library, a row selected with the keyboard (slide 03, note 4)",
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
    path: "/library",
    description: "The library with the Label filter open: one searchable combobox over the whole vocabulary (slide 03, note 2)",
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
    description: "No library paper matches the free-form filter: Clear filters",
    ready: 'text="No library paper matches these filters."',
  },
  {
    name: "library-empty",
    path: "/library",
    description: "A library with no paper yet",
    ready: 'text="No papers yet."',
    fixtures: emptyLibrary,
  },
  {
    name: "library-perf",
    path: "/library",
    description: "452 rows: wheels through the whole reading list and prints frame times and long tasks",
    fixtures: largeLibrary,
    actions: [measureLibraryScroll],
    optIn: true,
  },
  {
    name: "library-sort-menu",
    path: "/library",
    description: "The sort menu open: Recently added, Year (newest / oldest first), Title, First author",
    ready: 'role=list[name="Papers"]',
    actions: [click('role=button[name="Sort: Recently added"]'), waitFor('role=menuitemradio[name=/First author/]')],
  },
  {
    name: "library-sort-year",
    path: "/library?sort=year_desc",
    description: "The library by year, newest first, under year headings",
    ready: 'role=list[name="Papers"]',
  },
  {
    name: "library-sort-year-asc",
    path: "/library?sort=year_asc",
    description: "The library by year, oldest first",
    ready: 'role=list[name="Papers"]',
  },
  {
    name: "library-sort-title",
    path: "/library?sort=title",
    description: "The library by title, A to Z, under letter headings",
    ready: 'role=list[name="Papers"]',
  },
  {
    name: "library-sort-author",
    path: "/library?sort=author",
    description: "The library by the first author's family name, under letter headings",
    ready: 'role=list[name="Papers"]',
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
    description: "Freehand: in the library, two labels, a note, two annotations, web and unresolved references",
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
    name: "paper-freehand-references-web",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand with References open on the Web segment (title as written, domain, Open link)",
    actions: [
      closedRows,
      click('role=button[name=/^References/]'),
      click('role=radio[name=/^Web/]'),
      scrollToRow("references", -24),
    ],
  },
  {
    name: "paper-freehand-references-author",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand's references sorted by first author (linked, web and unresolved rows alike)",
    actions: [
      closedRows,
      click('role=button[name=/^References/]'),
      click('role=button[name="Sort the list"]'),
      click('role=menuitemradio[name="First author (A–Z)"]'),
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
    name: "paper-freehand-delete-dialog",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand with the delete-paper confirm dialog open (impact: labels, note, annotations, citers)",
    actions: [
      closedRows,
      click('role=button[name="More actions"]'),
      click('role=menuitem[name="Delete paper…"]'),
      waitFor('[data-testid="delete-paper-dialog"]'),
      waitFor('[data-testid="delete-paper-impact"] li'),
    ],
  },
  {
    name: "paper-deleted",
    path: `/papers/${BERT_ID}`,
    ready: '[data-testid="paper-deleted"]',
    description: "A tab on a paper deleted elsewhere: the calm 'This paper was deleted' state (scripted SSE)",
    events: [{ afterMs: 600, type: "paper.deleted", data: { type: "paper.deleted", paper_id: BERT_ID } }],
  },
  {
    name: "paper-bert-analyzing",
    path: `/papers/${BERT_ID}`,
    ready: PAPER_READY,
    description: "BERT while its analysis runs: the status line follows the live sub-step (scripted SSE)",
    // The queue is busy meanwhile: the sidebar's Activity ring turns.
    fixtures: [...analyzingBert, ...busyQueue],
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
  {
    name: "paper-freehand-note-edit",
    path: `/papers/${FREEHAND_ID}`,
    ready: PAPER_READY,
    description: "Freehand's note in edit mode (the shared TextArea, Write / Preview, Save)",
    actions: [
      closedRows,
      click('role=button[name=/^Notes/]'),
      click('role=button[name="Edit"]'),
      waitFor('role=textbox[name="Note (Markdown)"]'),
      scrollToRow("notes", -24),
    ],
  },
  {
    name: "reference-page",
    path: `/papers/${REFERENCE_ID}`,
    ready: 'role=heading[name=/GeoTransolver/]',
    description: "A reference page: the Reference eyebrow, Add to library, external links, the abstract, Cited by in your library",
  },
  {
    name: "reference-page-cited-by",
    path: `/papers/${REFERENCE_ID}`,
    ready: 'role=heading[name=/GeoTransolver/]',
    description: "A reference page scrolled to Cited by in your library, a context card open",
    actions: [
      scrollIntoView('role=heading[name="Cited by in your library"]'),
      click('[data-testid="cited-by-panel"] li >> nth=0 >> role=button[name=/citation context/]'),
      waitFor('[data-testid="citation-context-card"]'),
    ],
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
    name: "settings-open",
    path: "/settings",
    description: "Settings as the admin with API tokens and Invites open",
    actions: [
      settingsRowsClosed,
      click('role=button[name="API tokens"]'),
      click('role=button[name="Invites"]'),
      waitFor('role=list[name="Invites"]'),
      hover('role=heading[name="Settings"]'),
    ],
  },
  {
    name: "settings-account-users",
    path: "/settings",
    description: "Settings with Account and Users open",
    actions: [
      settingsRowsClosed,
      click('role=button[name="Account"]'),
      click('role=button[name="Users"]'),
      waitFor('role=list[name="Users"]'),
      hover('role=heading[name="Settings"]'),
    ],
  },
  {
    name: "settings-member",
    path: "/settings",
    description: "Settings as a member: no People group, no Administration list",
    fixtures: signedInAsMember,
    actions: [settingsRowsClosed],
  },
  {
    name: "settings-empty",
    path: "/settings",
    description: "Settings with no API token and no invite: the empty panels",
    fixtures: noTokensOrInvites,
    actions: [
      settingsRowsClosed,
      click('role=button[name="API tokens"]'),
      click('role=button[name="Invites"]'),
      waitFor("text=No invites yet."),
      hover('role=heading[name="Settings"]'),
    ],
  },
  {
    name: "settings-revoke",
    path: "/settings",
    description: "Revoking an API token asks first (the destructive button in the dialog)",
    actions: [
      settingsRowsClosed,
      click('role=button[name="API tokens"]'),
      click('role=list[name="API tokens"] >> role=button[name="Revoke"]'),
      waitFor("role=dialog"),
    ],
  },
  {
    name: "queue",
    path: "/queue",
    description: "Activity at work: the running item's step track, the numbers, up next",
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
    description: "Activity at work, the whole page (failed row, paused source)",
    fixtures: busyQueue,
    ready: 'role=heading[name="Activity"]',
    actions: [hover('role=listitem[name=/Mid-Harness/]')],
    fullPage: true,
  },
  {
    name: "queue-counts",
    path: "/queue",
    description: "Activity: the counts by state behind the first number",
    fixtures: busyQueue,
    ready: 'role=heading[name="Activity"]',
    actions: [click('role=button[name=/up next: counts/]'), waitFor("text=By state")],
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
  {
    name: "queue-failed-error",
    path: "/queue",
    description: "Activity: a failed row's error, one line in the row, in full in the card it opens",
    fixtures: busyQueue,
    ready: 'role=heading[name="Activity"]',
    actions: [scrollIntoView("role=button[name=/^Error:/]"), click("role=button[name=/^Error:/]"), waitFor("text=Last error")],
  },
  {
    name: "activity-usage",
    path: "/queue?view=usage",
    description: "Activity's Usage view (admins): the last 30 days of LLM usage, then the external APIs",
    ready: USAGE_READY,
  },
  {
    name: "activity-usage-full",
    path: "/queue?view=usage",
    description: "The Usage view, the whole page: cost per day, breakdown by task, one row per external API",
    ready: USAGE_READY,
    fullPage: true,
  },
  {
    name: "activity-usage-sources",
    path: "/queue?view=usage",
    description: "Usage: the external APIs (amber errors and rate limits, Unpaywall paused, sparklines)",
    ready: USAGE_READY,
    actions: [scrollIntoView('role=heading[name="External APIs"]')],
  },
  {
    name: "activity-usage-source-details",
    path: "/queue?view=usage",
    description: "Usage: a source's outcomes and its open breaker, one click from its row",
    ready: USAGE_READY,
    actions: [
      scrollIntoView('role=heading[name="External APIs"]'),
      click('role=button[name="Unpaywall paused"]'),
      waitFor("text=Circuit breaker"),
    ],
  },
  {
    name: "activity-usage-model",
    path: "/queue?view=usage",
    description: "Usage: the LLM breakdown by model",
    ready: USAGE_READY,
    actions: [
      click('role=radio[name="By model"]'),
      waitFor("text=mistral/mistral-embed"),
      scrollIntoView('role=heading[name="Breakdown"]'),
    ],
  },
  {
    name: "activity-usage-day",
    path: "/queue?view=usage",
    description: "Usage: the LLM breakdown by day (the former page's by-day table)",
    ready: USAGE_READY,
    actions: [
      click('role=radio[name="By day"]'),
      waitFor('role=columnheader[name="Day"]'),
      scrollIntoView('role=heading[name="Breakdown"]'),
    ],
  },
  {
    name: "activity-usage-custom",
    path: "/queue?view=usage",
    description: "Usage: a custom range, the From / to days filled in from the last 7 days",
    ready: USAGE_READY,
    actions: [click('role=radio[name="Last 7 days"]'), click('role=radio[name="Custom"]'), waitFor("#usage-from")],
  },
  {
    name: "activity-usage-empty",
    path: "/queue?view=usage",
    description: "Usage on a fresh install: no LLM call, no external API request",
    fixtures: [...emptyUsage, ...emptySourceUsage],
    ready: "text=No requests to external APIs in the last 30 days",
  },
  { name: "needs-pdf", path: "/needs-pdf", description: "Papers without a PDF" },
  { name: "labels", path: "/labels", description: "The whole label vocabulary: one filterable, sortable, windowed list" },
  {
    name: "labels-filter",
    path: "/labels",
    description: "Labels overview filtered (names, aliases, descriptions)",
    actions: [fill('role=searchbox[name="Filter labels"]', "crash")],
  },
  {
    name: "label-review",
    path: `/labels/${ED_ID}`,
    description: "Slide 09: Explicit Dynamics, its review as an article (2 papers pending, contents in the margin)",
    ready: 'role=heading[name="Explicit Dynamics"]',
  },
  {
    name: "label-review-full",
    path: `/labels/${ED_ID}`,
    description: "The whole long review, then the Papers and Revision history rows",
    ready: 'role=heading[name="Explicit Dynamics"]',
    fullPage: true,
    optIn: true,
  },
  {
    name: "label-citation-card",
    path: `/labels/${ED_ID}`,
    description: "A citation's card open (Olovsson et al., 2005)",
    ready: 'role=heading[name="Explicit Dynamics"]',
    actions: [hover('role=link[name="Olovsson et al., 2005"]'), waitFor('role=dialog[name=/About Selective mass/]')],
  },
  {
    name: "label-more-menu",
    path: `/labels/${ED_ID}`,
    description: "The label's tools in the More menu",
    ready: 'role=heading[name="Explicit Dynamics"]',
    actions: [click('role=button[name="More actions"]'), waitFor("role=menu")],
  },
  {
    name: "label-papers",
    path: `/labels/${ED_ID}`,
    description: "The Papers row open: the library's rows with how each paper got the label",
    ready: 'role=heading[name="Explicit Dynamics"]',
    actions: [
      openIfClosed("Papers"),
      waitFor('role=list[name="Papers labelled Explicit Dynamics"]'),
      scrollIntoView("css=#disclosure-papers"),
    ],
  },
  {
    name: "label-history-diff",
    path: `/labels/${ED_ID}`,
    description: "Revision history open, the previous revision diffed against the current review",
    ready: 'role=heading[name="Explicit Dynamics"]',
    actions: [
      collapseIfOpen("Papers"),
      openIfClosed("Revision history"),
      waitFor('role=list[name="Revisions"]'),
      click('css=ul[aria-label="Revisions"] > li:nth-child(2) >> role=button[name="Diff"]'),
      waitFor('css=[aria-label="Diff"]'),
      scrollIntoView("css=#disclosure-revisions"),
    ],
  },
  {
    name: "label-edit",
    path: `/labels/${ED_ID}`,
    description: "Edit review: the Markdown editor in place of the article",
    ready: 'role=heading[name="Explicit Dynamics"]',
    actions: [click('role=button[name="More actions"]'), click('role=menuitem[name="Edit review"]'), waitFor('role=textbox[name="Review page Markdown"]')],
  },
  {
    name: "label-no-review",
    path: `/labels/${NO_REVIEW_LABEL.id}`,
    description: "A label without a review: Write review is the primary action",
    ready: 'role=heading[name="Structural Crashworthiness"]',
  },
  {
    name: "label-first-build",
    path: `/labels/${NO_REVIEW_LABEL.id}`,
    description: "The first review being written (queued)",
    ready: 'role=heading[name="Structural Crashworthiness"]',
    actions: [scheduleReviewBuild(NO_REVIEW_LABEL.id, { kind: "write", phase: "queued" })],
  },
  {
    name: "label-rebuilding",
    path: `/labels/${ED_ID}`,
    description: "An update in progress: the quiet status line under the action row",
    ready: 'role=heading[name="Explicit Dynamics"]',
    actions: [scheduleReviewBuild(ED_ID, { kind: "update", phase: "running" })],
  },
  {
    name: "label-build-failed",
    path: `/labels/${ED_ID}`,
    description: "The build failed: the error and Retry",
    ready: 'role=heading[name="Explicit Dynamics"]',
    fixtures: failedRun,
    actions: [scheduleReviewBuild(ED_ID, { kind: "update", phase: "failed" })],
  },
  {
    name: "labels-new-label",
    path: "/labels",
    description: "The New label dialog (the shared TextArea for the description)",
    ready: 'role=heading[name="Labels"]',
    actions: [click('role=button[name="New label"]'), waitFor("role=dialog")],
  },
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
    name: "graph-bert-reference-selected",
    path: `/graph?center=${BERT_ID}&hops=1`,
    description: "BERT's ego graph with a reference node selected: the quiet sheet (Open, Add to library)",
    ready: "css=canvas",
    fixtures: GRAPH_REFERENCE_SELECTED_FIXTURES,
    actions: [selectGraphNode(REFERENCE_NODE_ID), waitFor("text=Not in your library")],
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
    name: "graph-bert-year",
    path: `/graph?center=${BERT_ID}&hops=1`,
    description: "BERT's ego graph by year, nothing selected: the whole timeline fitted, readable labels",
    ready: "css=canvas",
    actions: [click('role=radio[name="By year"]'), sleep(600)],
  },
  {
    name: "reader-freehand",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "The reader on Freehand's 30-page PDF, 20 annotations: margin notes from 1100 px of viewer, the list toggle below",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [waitFor(READER_TEXT)],
  },
  {
    name: "reader-freehand-scrolled",
    path: `/papers/${FREEHAND_ID}/read?page=2`,
    description: "Mid-scroll (wheel): the toolbar has slid away",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [waitFor(READER_TEXT), readerWheel(500), sleep(400)],
  },
  {
    name: "reader-freehand-selected",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "A note selected (its highlight ringed, its actions shown; the note under it below 1100 px)",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [waitFor(READER_TEXT), click(`css=[data-testid="annotation-handle-${SELECTED_ANNOTATION_ID}"]`), sleep(300)],
  },
  {
    name: "reader-freehand-outline",
    path: `/papers/${FREEHAND_ID}/read?page=4`,
    description: "The outline open, the section being read marked",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [waitFor(READER_TEXT), click('css=[data-testid="outline-toggle"]'), waitFor('css=[data-testid="outline-panel"]'), sleep(200)],
  },
  {
    name: "reader-freehand-search",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "Search in the PDF: the hits with their page, the second one jumped to and flashed",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [
      waitFor(READER_TEXT),
      press("/"),
      fill('css=[data-testid="pdf-search-input"]', "harness"),
      waitFor('css=[data-testid="pdf-search-hit"]'),
      press("Enter"),
      press("Enter"),
      sleep(500),
    ],
  },
  {
    name: "reader-freehand-list",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "The per-page annotation list open (All 20 beside the margin, Annotations below 1100 px)",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [waitFor(READER_TEXT), click('css=[data-testid="annotations-toggle"]'), waitFor('css=[data-testid="annotation-list"]'), sleep(300)],
  },
  {
    name: "reader-freehand-selection",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "Text selected on page 1: the selection popover (colours, Highlight, Add note)",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [waitFor(READER_TEXT), selectReaderText(1, "Mainstream harnesses"), waitFor('css=[data-testid="annotation-popover"]')],
  },
  {
    name: "reader-perf",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "Scrolls Freehand's 30 pages (20 annotations) with the wheel and prints frame times and long tasks",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [waitFor(READER_TEXT), measureReaderScroll],
    optIn: true,
  },
  {
    name: "reader-bert",
    path: `/papers/${BERT_ID}/read`,
    description: "A paper without annotations: the margin's hint",
    ready: READER_READY,
    actions: [waitFor(READER_TEXT)],
  },
  {
    name: "reader-no-pdf",
    path: `/papers/${NO_PDF_ID}/read`,
    description: "A paper waiting for its PDF: why, upload, search again, the Needs-PDF list",
    ready: "text=This paper needs a PDF",
  },
  {
    name: "reader-loading",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "The PDF still loading: skeleton pages where the real ones will be",
    ready: READER_READY,
    fixtures: readerAnnotations,
    actions: [holdReaderFile, waitFor('css=[data-testid="reader-skeleton"]')],
  },
  {
    name: "reader-scan",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "A scanned PDF (no text layer): said once, quietly",
    ready: READER_READY,
    fixtures: [...scannedFreehand, ...readerAnnotations],
    actions: [waitFor('css=[data-testid="reader-no-text"]')],
  },
  {
    name: "reader-error",
    path: `/papers/${FREEHAND_ID}/read`,
    description: "A file that is not a PDF: the load error with the download link",
    ready: 'role=heading[name="Could not load the PDF"]',
    fixtures: [...brokenFreehand, ...readerAnnotations],
    expectedConsoleErrors: [/PDF|Invalid/i],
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
  {
    name: "login-error",
    path: "/login",
    description: "Log in with a wrong password: the error under the password field",
    fixtures: wrongPassword,
    actions: [
      fill('role=textbox[name="Email"]', "jane@example.org"),
      fill("css=#password", "not-my-password"),
      click('role=button[name="Log in"]'),
      waitFor("text=Wrong email or password."),
    ],
    expectedConsoleErrors: [...SIGNED_OUT_401],
  },
  {
    name: "setup-done",
    path: "/setup",
    description: "Setup submitted once an admin exists (403): the form-level error with Log in instead",
    fixtures: setupAlreadyDone,
    actions: [
      fill('role=textbox[name="Name"]', "Jane Doe"),
      fill('role=textbox[name="Email"]', "jane@example.org"),
      fill("css=#password", "correct horse battery staple"),
      fill("css=#confirm", "correct horse battery staple"),
      click('role=button[name="Create admin account"]'),
      waitFor("text=An admin account already exists."),
    ],
    expectedConsoleErrors: [...SIGNED_OUT_401, /status of 403 \(Forbidden\)/],
  },
  {
    name: "invite",
    path: `/invite/${INVITE_TOKENS.valid}`,
    description: "Accept a valid invite: name and password",
    fixtures: inviteLinks,
    expectedConsoleErrors: SIGNED_OUT_401,
  },
  {
    name: "invite-expired",
    path: `/invite/${INVITE_TOKENS.expired}`,
    description: "An expired invite: why, and no form",
    fixtures: inviteLinks,
    expectedConsoleErrors: SIGNED_OUT_401,
  },
  {
    name: "invite-unknown",
    path: `/invite/${INVITE_TOKENS.unknown}`,
    description: "An unknown, used or revoked invite (404)",
    fixtures: inviteLinks,
    expectedConsoleErrors: [...SIGNED_OUT_401, /status of 404 \(Not Found\)/],
  },
  { name: "admin-taxonomy", path: "/admin/taxonomy", description: "Paper and citation types" },
  { name: "admin-prompts", path: "/admin/prompts", description: "Prompt templates" },
  { name: "admin-models", path: "/admin/models", description: "Models per task" },
  {
    name: "admin-taxonomy-invalid",
    path: "/admin/taxonomy",
    description: "Taxonomy: a new schema field with an invalid name, the error under the field",
    actions: [
      click('role=button[name="Add field"]'),
      fill('role=textbox[name="Field 9 name"]', "Key Idea"),
      fill('role=textbox[name="Field 9 description"]', "The core idea, again"),
      click('role=button[name=/Save \\(creates a new version\\)/]'),
      waitFor("text=Field 9: name"),
      scrollIntoView('role=textbox[name="Field 9 name"]'),
    ],
  },
  {
    name: "admin-taxonomy-citation",
    path: "/admin/taxonomy",
    description: "Taxonomy: the citation types tab",
    actions: [click('role=tab[name="Citation types"]'), waitFor('role=list[name="Citation types"]')],
  },
  {
    name: "admin-prompts-history",
    path: "/admin/prompts",
    description: "Prompts: summarize's history (three versions) with the diff v2 → v3",
    actions: [
      click('role=list[name="Prompt tasks"] >> role=button[name=/^summarize v/]'),
      waitFor('[aria-label="Diff of v2 to v3"]'),
      scrollIntoView('[aria-label="Version history"]'),
    ],
  },
  {
    name: "admin-prompts-error",
    path: "/admin/prompts",
    description: "Prompts: the API rejects a save (422), the error in the save bar",
    fixtures: promptSaveRejected,
    actions: [
      click('role=list[name="Prompt tasks"] >> role=button[name=/^summarize v/]'),
      fill('role=textbox[name="User prompt"]', "Paper: {{ title }\n\n{{ abstract }}"),
      click('role=button[name=/Save \\(creates a new version\\)/]'),
      waitFor("text=template syntax error"),
      scrollIntoView("text=template syntax error"),
    ],
    expectedConsoleErrors: [/status of 422/],
  },
  {
    name: "admin-models-warning",
    path: "/admin/models",
    description: "Models with a warning from the API",
    fixtures: modelsWithWarning,
  },
  {
    name: "admin-models-estimate",
    path: "/admin/models",
    description: "Bulk reprocess: the dialog with the cost estimate",
    actions: [
      click('role=button[name="Bulk reprocess…"]'),
      click('role=button[name="Estimate cost"]'),
      waitFor('role=region[name="Estimate"]'),
    ],
  },
  {
    name: "admin-models-reprocess",
    path: "/admin/models",
    description: "Bulk reprocess enqueued: the line under the button, a link to Activity",
    actions: [
      click('role=button[name="Bulk reprocess…"]'),
      click('role=button[name="Estimate cost"]'),
      click('role=button[name=/^Reprocess 37 papers/]'),
      waitFor("text=Enqueued"),
      press("Escape"),
      waitFor("text=Follow on Activity"),
    ],
  },
  {
    name: "admin-labels",
    path: "/admin/labels",
    description: "Labelling (guidance, budget, coverage, backfill) and the review builds (admin)",
    ready: 'role=heading[name="Labelling"]',
  },
  {
    name: "admin-labels-backfill",
    path: "/admin/labels",
    description: "Labelling: the \"Label existing papers\" dialog with the cost estimate",
    ready: 'role=heading[name="Labelling"]',
    actions: [
      click('role=button[name="Label existing papers…"]'),
      waitFor("text=will be labelled"),
    ],
  },
  {
    name: "primitives",
    path: "/scripts/shots/gallery/",
    description: "The design-system primitives and the shadcn components on the tokens (not an app route)",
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
  {
    name: "chat-panel-paper",
    path: `/papers/${BERT_ID}`,
    description: "The chat panel opened from the paper page (Ask / Chat), with the streamed answer re-attached: chips, tool activity, cost",
    ready: PAPER_READY,
    actions: [
      ifPresent('role=button[name="Open sidebar"]', [waitFor('role=button[name="Chat"]')]),
      click('role=button[name="Chat"]'),
      waitFor('role=dialog[name="Chat"]'),
      click('role=button[name=/What masking ratio does BERT use/]'),
      waitFor("text=15%"),
      waitFor('role=link[name="@devlin2019bert, p. 4"]'),
      scrollChatThreadToTop,
    ],
  },
  {
    name: "chat-panel-reader",
    path: `/papers/${BERT_ID}/read`,
    description: "Chat beside the reader: the panel opened with Ask in BERT's reader, the conversation from its top",
    ready: READER_READY,
    actions: [
      waitFor(READER_TEXT),
      click('[data-testid="ask-chat-button"]'),
      waitFor('role=dialog[name="Chat"]'),
      click('role=button[name=/What masking ratio does BERT use/]'),
      waitFor("text=15%"),
      waitFor('role=link[name="@devlin2019bert, p. 4"]'),
      scrollChatThreadToTop,
    ],
  },
  {
    name: "chat-page",
    path: "/chat",
    description: "The Chat page: the list of conversations (paper and library scope, date, cost)",
    ready: 'role=heading[name="Chat"]',
    actions: [waitFor("text=What masking ratio does BERT use")],
  },
  {
    name: "chat-conversation",
    path: `/chat/${PAPER_CONV_ID}`,
    description: "A conversation on the Chat page: the answer with verified / unverified / unknown chips, the general-knowledge callout, tool activity, cost, the proposal card",
    ready: 'role=heading[name="Chat"]',
    actions: [waitFor("text=15%"), waitFor('role=link[name="@devlin2019bert, p. 4"]'), waitFor("text=General knowledge")],
  },
];
