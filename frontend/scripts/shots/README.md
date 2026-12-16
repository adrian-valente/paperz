# Screenshot harness

See any screen of the app, in light and dark, at any width, without a backend, a database or the
Docker stack: Vite serves the real frontend, Playwright's Chromium loads it, and every
`/api/v1/*` request is answered from typed fixtures. About 1 s per shot.

```sh
node frontend/scripts/shots/shoot.mjs --port 5191 --out /tmp/paperz-shots/<name> \
     [--routes library,paper-bert] [--themes light,dark] [--widths 1440,760] [--height 900] [--scale 1]
node frontend/scripts/shots/shoot.mjs --list        # the routes and what they show
```

Output: `<out>/<route>-<theme>-<width>.png`. The run prints one line per shot (`ok` or `FAIL`
with the reasons) and exits 0 only when every shot is clean: **a console error, a page error, a
failed request or a request without a fixture fails the shot** (the PNG is still written). Look
at the PNGs (your image viewer, or read them as images).

Requirements: `make install` (Node >= 22.18 runs the TypeScript files directly; Playwright's
Chromium is in the user's Playwright cache). Pick a free `--port` per agent; 5173, 8000, 8080 and
18080 are refused (dev servers, live stack, E2E stack).

## What a shot does

1. Starts Vite (`frontend/node_modules/.bin/vite --port <port>`; `vite.config.ts` untouched) with
   `PAPERZ_API_URL` pointing at a tiny local server that keeps `GET /api/v1/events` open and idle
   (`lib/sse.ts`), so the app's live stream is connected and quiet.
2. One browser context per theme: `localStorage["paperz.theme"]` set to the theme, matching
   `prefers-color-scheme`, `prefers-reduced-motion: reduce` (no travel, short fades), locale
   en-GB, Europe/Paris, the clock frozen at `NOW` (`lib/fixture.ts`, 2026-12-07 10:30 UTC) so
   "2 days ago" and "Today" are stable.
3. For each route and width: opens the page, answers `/api/v1/*` from the route's fixtures then
   the base set, waits for `ready` (default: a visible `<h1>`), for every fixture request to be
   answered and for fonts, runs the route's `actions`, waits again, and saves the screenshot
   (animations finished, caret hidden).

## Routes — `routes.ts`

```ts
{
  name: "paper-freehand-references",          // PNG prefix and --routes name
  path: `/papers/${FREEHAND_ID}`,
  description: "Freehand with References open",
  ready: 'role=heading[name=/Freehand/]',      // Playwright selector; default css=h1
  fixtures: [...],                             // handlers tried before the base set
  actions: [click('role=button[name="References"]'), waitFor("text=Show all")],
  events: [{ afterMs: 500, type: "queue.item", data: { type: "queue.item", ... } }],
  fullPage: false,
  optIn: false,                                // true: only when named in --routes
  expectedConsoleErrors: [/status of 401/],    // errors the screen logs by design
}
```

Actions (`lib/actions.ts`): `click`, `hover`, `press`, `fill`, `waitFor`, `sleep`, or any
`async (page) => { … }`. `primitives` and `primitives-sheet` shoot the dev-only gallery
(`gallery/`, served by Vite at `/scripts/shots/gallery/`, not an app route): the primitives of
`src/components/primitives` and the shadcn components on the tokens.

## Fixtures — `fixtures/`

One module per area, each exporting `routes: FixtureRoute[]` (plus overrides), collected in
`fixtures/index.ts`:

| Module | Serves |
|---|---|
| `auth.ts` | `/auth/me` (admin Jane Doe), setup-required, tokens, invites, users; overrides `signedOut`, `setupOpen`, `signedInAsMember`, `noTokensOrInvites`, `wrongPassword`, `setupAlreadyDone`, `inviteLinks` |
| `library.ts` | `GET /papers` over the 30 real sample rows with the list filters, sort and cursor paging, `/papers/counts`; overrides `libraryWithLive`, `emptyLibrary`, `largeLibrary` (452 rows, for scale) |
| `papers.ts` | `BERT_ID` (ready, no labels, stale citation types), `FREEHAND_ID` (labelled, a note, two annotations, unresolved and web references), `NO_PDF_ID` (waiting for its PDF), `REFERENCE_ID` (a reference: the strict reference page), a plain detail for every library row; citations both ways, notes, annotations, PATCH, reprocess, deletion impact and DELETE (Freehand), Add to library; override `analyzingBert` (with `ANALYZING_BERT_EVENTS`) |
| `labels.ts` | the one label vocabulary (`/labels` with search, sort by name or usage, paging), the recent feed, label detail with its papers, review pages and revisions, rebuild (estimate and start), review status, the labelling settings and backfill (`/labelling`, `/labelling/label-papers`); override `failedRun`, action `scheduleReviewBuild` (a build in flight or failed) |
| `queue.ts` | idle queue; overrides `busyQueue` (running item + waiting list), `pausedQueue`; external API usage (`/usage/sources`, 30 days per source), override `emptySourceUsage` |
| `search.ts` | `/search` results with highlighted passages |
| `graph.ts` | `/graph/local` nodes and typed edges; override `GRAPH_SELECTED_FIXTURES` |
| `reader.ts` | `/files/{id}`: a generated PDF per paper (Freehand 30 pages, BERT 8; pdf.js renders real text); overrides `readerAnnotations` (Freehand's 20 annotations placed on that text), `scannedFreehand`, `brokenFreehand` |
| `admin.ts` | taxonomy, prompts, models, usage, bulk reprocess; overrides `emptyUsage`, `modelsWithWarning`, `promptSaveRejected` |
| `chat.ts` | `/chat/conversations` (a BERT paper conversation and a library one; create, rename, delete); the BERT conversation's detail, served first with its turn running so the panel re-attaches through `GET /chat/turns/{id}/events` and streams the answer — tool activity, verified / page-not-verified / unknown citations, the general-knowledge callout, the cost and a note proposal (the same frames answer `POST …/messages`); cancel, the message's steps, proposal confirm/reject |
| `sample-data.ts` | the real library sample of 2026-12-07, trimmed (BERT, Freehand, 30 rows, vocabularies) |

A handler is typed by its path in the API contract (`src/api/schema.d.ts`): the path must exist,
`params` has its `{names}`, and the returned body must match the success schema. Return a `Reply`
for anything else, or `undefined` to fall through to the next matching route:

```ts
import { get, post, reply, type FixtureRoute } from "../lib/fixture.ts";

export const routes: FixtureRoute[] = [
  get("/api/v1/papers/{paper_id}", ({ params }) => DETAILS.get(params.paper_id) ?? reply.status(404)),
  post("/api/v1/papers/{paper_id}/reprocess", () => reply.json(202, { queued: true })),
];
```

Routes are tried in order (the route's own `fixtures` first), so put a specific handler before a
generic one for the same path.

**Adding a screen:** add your fixtures to your area's module (or a new `fixtures/<area>.ts`
registered in `fixtures/index.ts`), add a route in `routes.ts`, run `--routes <name>`, look at the
PNGs. A handler's path must be in the contract: after a backend change, `make openapi` brings the
endpoint into `schema.d.ts`.

**Typecheck the harness**: it is its own TypeScript project (`scripts/shots/tsconfig.json`),
referenced from the root `tsconfig.json`, so `make lint` typechecks it (and runs ESLint on it). On
its own:

```sh
cd frontend && pnpm exec tsc -p scripts/shots    # schema drift in a fixture fails here
```

Fixture rules: deterministic (`uuid(group, n)`, `daysAgo(n)` from the frozen `NOW`), real data
from `sample-data.ts` where it exists, small files (generate repeated rows), no network.

## Live events

The stream stays idle by default. A route's `events` are sent on it after their `afterMs` (the
harness passes them to the SSE server in a request header), e.g. a `queue.step` event to shoot
a status line mid-update. Event shapes: `src/lib/events.ts`.

## Troubleshooting

- `unmocked request: GET /api/v1/…`: add a fixture for it (the shot answered 404).
- `port … is in use`: another agent's harness; pick another `--port`.
- `vite did not start`: run `make install`; the log is printed.
- A shot waits for `ready` up to 20 s: if your page has no `<h1>` yet, give the route a `ready`.
- Fonts: system fonts only (no web fonts), so shots match the user's Mac.
