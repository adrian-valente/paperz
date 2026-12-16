# paperz

paperz is a self-hosted research-paper library for a small team. You add papers by DOI, arXiv ID
or URL; only the papers you add are processed — each is resolved, its PDF fetched and stored,
parsed with GROBID, and analyzed by an LLM (classified, summarized, auto-labelled). Their
references get their metadata and an abstract on a quiet reference page with an "Add to library"
button, and a typed citation graph ties the library together. A visible, pausable queue keeps track
of what is being processed, what it costs and how long it will take. Everything runs in one
Docker Compose stack with Postgres, no external services except the metadata sources and the
LLM provider you configure.

![Library, light theme](docs/screenshots/library-light.png)
![Library, dark theme](docs/screenshots/library-dark.png)

## Screenshots

| | |
|---|---|
| ![Paper page, light](docs/screenshots/paper-light.png) | ![Paper page, dark](docs/screenshots/paper-dark.png) |
| ![Reader with margin notes, light](docs/screenshots/reader-light.png) | ![Citation graph around BERT, dark](docs/screenshots/graph-dark.png) |
| ![Label review page, light](docs/screenshots/label-review-light.png) | ![Activity (queue and usage), light](docs/screenshots/activity-light.png) |
| ![Chat beside the reader: an answer about BERT with checked citations, light](docs/screenshots/chat-reader-light.png) | ![The chat panel on a paper page, dark](docs/screenshots/chat-panel-dark.png) |

The paper page shows the TL;DR, labels and disclosure rows (summary, references with their
citation types, notes, annotations, artifacts, analysis state); a paper that is only a reference
of the library has a quieter page — title, authors, links, abstract, the library papers citing it
and an "Add to library" button. The reader renders the PDF with pdf.js and shared margin notes.
The graph is the local ego graph (Cytoscape) with reference nodes faded. The review page is
an LLM-maintained Markdown essay per label with hover-card citations and full revision history.
Activity shows the running item as a step track (Resolve, Find PDF, Parse, Analyze,
References), the queue with ETA and estimated LLM cost, and per-source API usage. The chat
answers from your papers through tools, beside the reader or on any page, with each citation
checked against what the tools returned ([Chat with your library](#chat-with-your-library)).

## Features

- **Capture**: paste a DOI / arXiv ID / URL; attach a PDF to any paper. Open-access PDFs are fetched
  automatically (arXiv, bioRxiv/medRxiv, Europe PMC, Semantic Scholar, Unpaywall); paywalled
  papers park in a Needs-PDF list sorted by citation impact until you upload a PDF.
- **Library and reference pages**: the library is exactly the papers you added — nothing is
  processed automatically. Each added paper's references get their metadata and abstract and stay
  out of the library, as reference pages (reachable from the paper's References, Cited by and the
  graph) with an "Add to library" button that processes them like any added paper. References are
  resolved by the identifiers written in them first (arXiv id, DOI); the rest are looked up in
  Semantic Scholar and Crossref by a background job, and web pages (blogs, GitHub, press) are
  shown as web references with their domain and an Open link.
- **Typed citation graph**: every edge is classified by the LLM (uses data / uses method /
  builds on / compares against / supports / contradicts / background), human-overridable; local
  ego-graph visualization.
- **LLM analysis**: paper-type classification (7 types), type-directed structured summaries with
  TL;DR, citation-type classification, artifact extraction (datasets, code, accessions). Human
  overrides always win; outputs carry model + prompt/taxonomy versions and are marked stale when
  those change (bulk reprocess from the admin).
- **Labels and review pages**: one label vocabulary, assigned by the LLM as papers are analyzed
  (embedding + LLM dedup for new names) and editable by hand (add, remove, rename, merge) —
  human choices always win and a removed label is never re-added. Each label has an on-demand
  LLM review page with revisions.
- **Reading**: in-app PDF reader with team-shared highlights and margin notes, private per-paper
  notes.
- **Search**: hybrid full-text + vector search over papers, PDF passages and annotations, with
  filters and scopes.
- **Chat**: ask questions about your library — the model reaches your papers (their text,
  references, figure and table captions, your notes and annotations) only through read-only
  tools, answers with citations checked against what the tools actually returned, shows its cost
  per answer, and can propose a note for you to confirm. The same tools are exposed to external
  agents over MCP (below).
- **Operations**: the queue is a first-class object — priorities, pause/resume, run-next/drop,
  retries with backoff, ETA and cost estimates, per-source rate limiting with a shared cache and
  circuit breakers, usage dashboards, live updates over SSE. Local accounts with invites;
  first user becomes admin; API tokens for scripts.
- Light and dark themes, keyboard-driven UI, responsive down to narrow windows.

## Quick start

Requirements: a Docker engine (on macOS: [Colima](https://github.com/abiosoft/colima), started as
`colima start --vm-type vz --vz-rosetta --cpu 4 --memory 8` — not Docker Desktop), `uv`, `pnpm`,
GNU make.

```bash
cp .env.example .env   # fill in the keys below
make dev               # full stack on http://localhost:8080 (builds images, runs migrations)
```

Open http://localhost:8080 — the setup screen creates the first (admin) account; afterwards new
users sign up through invite links (Settings → People).

`.env` keys (all `PAPERZ_*`, read server-side only — never sent to the browser, never committed):

| Key | Required? | What it is for |
|---|---|---|
| `PAPERZ_CONTACT_EMAIL` | yes in practice | Contact email sent to Crossref (polite pool), Unpaywall and NCBI, and included in the User-Agent |
| `PAPERZ_MISTRAL_API_KEY` | yes for LLM features | Mistral API key for classification, summaries, labels, reviews, embeddings and chat. Models per task are chosen in the app (Settings → Administration → Models) |
| `PAPERZ_S2_API_KEY` | recommended | Semantic Scholar Graph API key. The S2 license forbids sharing it outside your deployment; without a key the shared unauthenticated limits apply (paperz never falls back to keyless requests when a key is set) |
| `PAPERZ_NCBI_API_KEY` | optional | NCBI E-utilities key, raises PubMed lookups from 3 to 10 requests/s |
| `PAPERZ_MCP_ALLOWED_HOSTS` | optional | Hosts allowed on the MCP endpoint `/api/v1/mcp` (DNS-rebinding protection): a JSON or comma-separated list of `"host"` or `"host:*"` (any port). Default: `localhost`, `127.0.0.1`, `[::1]`, any port. A value replaces the default: list your host name to reach paperz under another name (plus the local hosts if you still need them) |
| `PAPERZ_DB_PASSWORD` | optional | Password of the stack's Postgres; empty means the development default. Set it before the first start: Postgres applies it only when its data volume is created (to change it later, run `ALTER USER paperz PASSWORD '…'` in the database, then update `.env`) |

`PAPERZ_DB_PORT` / `PAPERZ_WEB_PORT` change the host ports Postgres and the web app are published
on (on 127.0.0.1, default 5432 / 8080), and `PAPERZ_LOG_LEVEL` sets the API and worker log level
(default `INFO`). `docker-compose.yml` sets `PAPERZ_DATABASE_URL` (built from
`PAPERZ_DB_PASSWORD`), `PAPERZ_BLOB_DIR` and `PAPERZ_GROBID_URL` for its containers, so setting
these three in `.env` does not change the Docker stack; they only matter when the backend runs
outside Docker.

### Upgrading

Run `make dev` again after pulling a new version: the `api` container applies the database
migrations when it starts. Papers parsed before figure and table extraction existed have no
figure or table captions yet; fill them in from the stored TEI (no GROBID, network or LLM calls)
with:

```bash
docker compose exec worker python -m paperz.devtools.backfill_figures --apply
```

Without `--apply` it is a dry run: it prints what it would change and writes nothing.

## Use paperz from an agent

paperz runs an [MCP](https://modelcontextprotocol.io) server at `POST /api/v1/mcp` (Streamable
HTTP): the same read-only tools the in-app chat uses over your library — `search_library`,
`get_paper`, `get_outline`, `read_paper`, `get_references`, `get_citing`, `get_my_notes`,
`get_my_annotations`, `get_figures` — each returning bounded, paginated results. Authentication is
a personal API token (Settings → You → API tokens) sent as a Bearer header; the session cookie is
not accepted on this endpoint. Writes are not exposed over MCP (`propose_note` stays in the app,
where you confirm it). The rate limit is 120 tool calls per minute **per user** — all of a user's
tokens share it — and per API process. The hosts allowed on the endpoint come from
`PAPERZ_MCP_ALLOWED_HOSTS` (see above).

**Mistral Vibe** — `~/.vibe/config.toml`:

```toml
[[mcp_servers]]
name = "paperz"
transport = "streamable-http"
url = "http://localhost:8080/api/v1/mcp"

[mcp_servers.auth]
type = "static"
api_key_env = "PAPERZ_API_TOKEN"
api_key_header = "Authorization"
api_key_format = "Bearer {token}"
```

with `PAPERZ_API_TOKEN` set to your token in the environment (a legacy `headers` key, e.g.
`headers = { "Authorization" = "Bearer <your-token>" }`, also works).

Any other MCP client that supports streamable HTTP with a static `Authorization` header can
connect the same way — check your client's documentation for its configuration format.

Replace `http://localhost:8080` with your paperz origin, and `<your-token>` with a token created in
Settings → You → API tokens (the Settings page shows the MCP URL with a copy button under
"Connect an agent"). The server speaks standard Streamable HTTP with a static
`Authorization: Bearer <token>` header.

## Chat with your library

Ask questions about your papers: **Ask** on a paper's page (or in its reader) opens the chat about
that one paper; the **Chat** entry in the sidebar opens the panel in the current page's scope — that
paper on a paper or reader page, the whole library elsewhere. Both open a side panel, and
**Open in full page** (or `/chat`) gives the Chat page with all your conversations — reopen and
continue them, rename or delete them.

The model reaches your library **only through tools** — search, read a paper's sections or pages,
its references and citers, your own notes and annotations, its figures and tables. Answers stream
in, and each citation `[@key, p. N]` is checked against what those tools actually returned and
rendered in one of three states: **verified** (the page was returned — the chip opens the reader at
that page), **page not verified** (a paper paperz knows — including a reference that is not in your
library — but no tool returned that page: links to the paper, marked), and **unknown** (a key
paperz does not know at all — shown unverified, never a link). Anything from the model's own
knowledge is visibly marked as a "General knowledge, not from your papers" callout.

![A conversation on the Chat page: a verified citation, a page not verified (marked) and an unknown key (struck through), the general-knowledge callout, the tool activity line, the cost and a note proposal, light](docs/screenshots/chat-conversation-light.png)

Under each answer: the tools it used (one quiet, expandable line), and its cost — LLM usage also
appears under the `chat` task on the Activity page. **Stop** keeps the partial answer (marked
"Stopped"). When you ask the chat to save something, it proposes text for the paper's note as a
card: nothing is written until you **Confirm** (or edit the text, then confirm) or **Dismiss** it —
and a note you changed meanwhile is never overwritten. Per answer there are budgets (steps, tool
calls, cost, time); when one is hit, the answer says it was cut short.

The same read-only tools are what the [MCP server](#use-paperz-from-an-agent) above exposes to
external agents — `propose_note` stays in the app, where you confirm it.

## Development

```bash
make install            # backend (uv) and frontend (pnpm) deps from the lockfiles
make lint test          # what CI runs (ruff + mypy, eslint + tsc, pytest, vitest)
make dev-api            # API with autoreload on :8000 (starts Postgres first, runs migrations)
make dev-web            # Vite on :5173, proxies /api to :8000
make openapi            # after changing an API route/schema: regenerates backend/openapi.json
                        # and frontend/src/api/schema.d.ts (commit both)
make e2e                # isolated E2E stack (own compose project, web on :18080, mocked
                        # sources/GROBID/LLM, 2 workers) + the Playwright suite in e2e/
make leaks              # leak check of tracked files (also in CI)
```

Screenshots of any screen without a backend (typed fixtures, light/dark, any width):

```bash
node frontend/scripts/shots/shoot.mjs --port 5281 --out /tmp/paperz-shots --routes library,graph --widths 1440
node frontend/scripts/shots/shoot.mjs --list
```

See `frontend/scripts/shots/README.md`. `CONTRIBUTING.md` describes the repository layout and
conventions; `docs/architecture.md` is the reference for the code as built.

## Architecture

`docs/architecture.md` is the reference: the component diagram, backend packages, the paper
lifecycle and queue, external sources (rate limiting, cache, circuit breakers, usage), the LLM
layer, search, labels/reviews, annotations, auth, the data model, the API contract, the chat
harness and the MCP server, SSE events, the frontend, testing and deployment. `docs/design.md` is
the original pre-implementation design and is marked where the implementation superseded it.

## Data sources and attribution

Paper metadata and reference graphs come from the [Semantic Scholar Graph
API](https://www.semanticscholar.org/product/api/license) (key in `.env`, server-side only — the
license forbids disclosing it beyond your deployment; paperz shows per-field provenance and the
app footer carries "Paper data from Semantic Scholar"), [Crossref](https://www.crossref.org)
(polite pool via the contact email), [arXiv](https://arxiv.org) (1 request/3 s — "Thank you to
arXiv for use of its open access interoperability", also in the footer), bioRxiv/medRxiv,
[PubMed](https://pubmed.ncbi.nlm.nih.gov) (NCBI E-utilities), Europe PMC (open-access PDF renders),
[Unpaywall](https://unpaywall.org) (open-access PDF locator only, requires the contact email) and
[DataCite](https://datacite.org) (CC0; the last source asked for a DOI, covering repositories and
preprint servers the others do not index — when no catalogue knows a pasted paper's page, paperz
also fills it from the page's own metadata). PDF parsing uses
[GROBID](https://grobid.readthedocs.io). LLM calls go through
[LiteLLM](https://docs.litellm.ai) to the provider you configure (Mistral by default).

## Project status

Sprints 1–7 are complete: foundation, parsing/queue/graph, LLM analysis, labels and review
pages, reader/annotations/search, and the Reading Room interface redesign (sprints 1–5); sprint 6
replaced automatic exploration with the library model (only added papers are processed;
references get reference pages); sprint 7 added chat over the library — the in-app agent harness
with checked citations, the MCP server for external agents, and figure and table captions.
CI (backend, frontend, API-contract drift, leak checks, E2E) is green on every merge. Not (yet)
built: BibTeX/Zotero import and export, the browser extension, and the global WebGL graph —
`docs/design.md` §16 lists the original milestones.

## License

paperz is released under the [MIT License](LICENSE). Data fetched from the sources above stays
under each source's own terms.
