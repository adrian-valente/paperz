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
import { click, fill, press, waitFor } from "./lib/actions.ts";
import type { FixtureRoute } from "./lib/fixture.ts";
import type { ScriptedEvent } from "./lib/sse.ts";
import { setupOpen, signedOut } from "./fixtures/auth.ts";
import { LIBRARY_ITEMS } from "./fixtures/library.ts";
import { BERT_ID, FREEHAND_ID } from "./fixtures/papers.ts";
import { busyQueue } from "./fixtures/queue.ts";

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

export const ROUTES: ShotRoute[] = [
  { name: "library", path: "/library", description: "The library list (30 real rows)" },
  {
    name: "library-user-menu",
    path: "/library",
    description: "The user menu open: Appearance (Light / Dark / Auto)",
    actions: [click('role=button[name=/Adrian Valente/]'), waitFor('role=group[name="Appearance"]')],
  },
  { name: "paper-bert", path: `/papers/${BERT_ID}`, description: "BERT: ready, no labels, citation types stale" },
  {
    name: "paper-freehand",
    path: `/papers/${FREEHAND_ID}`,
    description: "Freehand: seed, two labels, a note, two annotations, unresolved references",
  },
  { name: "settings", path: "/settings", description: "Settings as the admin (account, tokens, invites, users)" },
  { name: "queue", path: "/queue", description: "The queue at work", fixtures: busyQueue },
  { name: "needs-pdf", path: "/needs-pdf", description: "Papers without a PDF" },
  { name: "labels", path: "/labels", description: "Label pools and labels" },
  {
    name: "search",
    path: "/search?q=attention",
    description: "Search results with passages",
  },
  { name: "graph", path: "/graph", description: "The library graph", ready: "css=canvas" },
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
