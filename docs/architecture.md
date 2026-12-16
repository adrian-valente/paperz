# paperz — Architecture

This document describes the code as it is today (December 2026). It was written against
the code, not the plan: where `docs/design.md` (the pre-implementation design) and this file
disagree, this file wins. Paths are relative to the repository root.

## Overview

```
Browser ──► web (Caddy :80, published on 127.0.0.1:8080)
              │  /api/*  reverse proxy, flush_interval -1 so SSE streams unbuffered
              ▼
            api (FastAPI, uvicorn :8000, `paperz.main:app`)
              │ REST + SSE (GET /api/v1/events)
              │ SQL (async SQLAlchemy 2)        ┌──────────────────────┐
              ├───────────────┬───────────────►│ postgres             │
              │               │                │ pgvector/pgvector:pg16│
              │               │                │ data, queue, FTS,    │
              │               │◄───────────────│ vectors, LISTEN/NOTIFY│
              │               │ NOTIFY paperz_events └──────────┬───────┘
              │ enqueue       │                                 │ pg_advisory locks,
              ▼               │                                 │ FOR UPDATE SKIP LOCKED
            worker (`python -m paperz.worker`)                    │
              ├─ Dispatcher: claims queue_items one at a time ─────┤
              └─ Procrastinate worker, `maintenance` lane, concurrency 1
                    ├─ blob-gc (daily 03:00 UTC)
                    ├─ evict-expired-cache (daily 04:00 UTC)
                    ├─ review-build (deferred on demand, per button press)
                    └─ pdf_research (daily 05:00 UTC, off by default)
              │
              ├─► GROBID (grobid:8070, not published)  — TEI full text
              ├─► sources: S2 / Crossref / arXiv / bioRxiv / PubMed / Unpaywall / DataCite
              │     one shared httpx client: cache → rate limit → retry → circuit breaker
              ├─► LLM providers via LiteLLM (Mistral)  — analysis, labels, reviews, embeddings;
              │     from the api: chat turns and the search query's embedding
              └─► blob store: local volume `blobs` (/data/blobs) — PDFs, TEI
```

Two processes share one database and one blob volume: the **api** serves requests (and runs
Alembic migrations on startup) and calls an external service in only two places — the search
query's embedding (one `embed()` call bounded by a timeout, also made by the `search_library`
tool of the chat and MCP) and the chat turns, which stream from the LLM in a task of the API
process; the **worker** runs everything slow. Deployment is the single `docker-compose.yml`
stack; `docker-compose.e2e.yml` is a separate, isolated stack for tests.

## Backend packages

All under `backend/paperz/`.

| Package | Responsibility | Key modules |
|---|---|---|
| `core` | Process config from `PAPERZ_*` env vars (`.env`), SQLAlchemy engine/session, local blob store (+ its garbage collector), the shared HTTP layer for sources (cache, rate limit, retry, circuit breaker, usage), Postgres-backed repos for those | `core/settings.py`, `core/db.py`, `core/blobstore.py`, `core/blob_gc.py`, `core/http.py`, `core/ratelimit.py`, `core/source_repos.py`, `core/source_usage.py` |
| `contracts` | Frozen cross-task interfaces (domain types, source/LLM/GROBID/pipeline protocols, repos, events) plus in-memory fakes used by tests | `contracts/*.py`, `contracts/fakes.py` |
| `models` / `schemas` | SQLAlchemy 2 models (`Base` with the naming convention in `models/__init__.py`) and Pydantic v2 API schemas. The schemas **are** the API contract | `models/*.py`, `schemas/*.py` |
| `api` | 18 FastAPI routers, all pre-registered in `api/__init__.py`, mounted under `/api/v1` by `main.py` | see "The API" below |
| `chat` | The agent harness over the library: the turn runner and frame buffers, the loop with budgets, the context builder, the evidence ledger and citation check, the system prompt; the tool registry and the library tools; the Postgres store | `chat/harness/` (`runner.py`, `loop.py`, `context.py`, `ledger.py`, `citations.py`, `prompt.py`), `chat/tools/` (`registry.py`, `library.py`, `figures.py`), `chat/store.py`, `chat/queries.py` |
| `mcp` | The MCP server at `/api/v1/mcp`: the tool-registry projection, the Bearer-token auth wrapper, transport security, the per-user rate limit | `mcp/server.py`, `mcp/auth.py`, `mcp/rate_limit.py` |
| `auth` | argon2id password hashes, HTTP-only session cookies + double-submit CSRF on mutating requests, invites, hashed personal API tokens, login throttling, an advisory lock guarding the admin set | `auth/service.py`, `auth/sessions.py`, `auth/csrf.py`, `auth/passwords.py`, `auth/throttle.py` |
| `sources` | Seven external metadata clients on one shared `httpx.AsyncClient`, plus the OA-PDF candidate provider | `sources/semantic_scholar.py`, `crossref.py`, `arxiv.py`, `biorxiv.py`, `pubmed.py`, `unpaywall.py`, `datacite.py`, `pdf_candidates.py`, `build_sources()` in `sources/__init__.py` |
| `pipeline` | Identifier normalization/URL resolution, dedup & upsert, PDF fetch/research, raw-citation staging (junk filter, local dedup, identifier stage, classification) and the job's title search, regex artifact pass, chunking, citation keys, and the five queue steps | `pipeline/steps/` (`resolve`, `pdf_search`, `parse`, `analyze`, `references`), `pipeline/base.py` (the `Pipeline` runner), `pipeline/dedup.py`, `pipeline/upsert.py`, … |
| `queue` | The paper queue: atomic enqueue (upsert), the dispatcher loop, the overview/ETA service, Postgres NOTIFY event publishing, and the periodic `reference-search` job | `queue/dispatcher.py`, `queue/enqueue.py`, `queue/service.py`, `queue/events.py`, `queue/registry.py`, `queue/reference_search.py` |
| `parsing` | GROBID client and the TEI parser: sections (with `kind` heuristics), references, in-text citation contexts, figure and table captions | `parsing/client.py`, `parsing/tei.py`, `parsing/sections.py` |
| `llm` | LiteLLM-backed client with structured outputs, cache, single-flight, repair retry, key scrubbing; cost from LiteLLM's price map; usage rows; versioned prompt rendering; shipped default taxonomies/templates as data; Postgres repos; per-provider throttle | `llm/client.py`, `llm/cache.py`, `llm/cost.py`, `llm/prompts.py`, `llm/defaults/`, `llm/pg_repos.py`, `llm/throttle.py`, `llm/redaction.py` |
| `labels` | One-vocabulary labelling application, the candidate union for large vocabularies, new-label dedup (embedding + LLM), the `labels.labelling` settings, merge/rename/aliases, effective labels | `labels/service.py`, `labels/settings.py`, `labels/apply.py`, `labels/candidates.py`, `labels/dedup.py`, `labels/effective.py` |
| `reviews` | On-demand review-page builds (incremental update / full rebuild), greedy embedding clustering for rebuilds, `[@citation_key]` validation, revisions, the Procrastinate task | `reviews/engine.py`, `reviews/jobs.py`, `reviews/cluster.py`, `reviews/citations.py`, `reviews/store.py` |
| `search` | Hybrid engine: five ranked lists fused with RRF, scopes and filters, snippets/passages, admin embedding backfill | `search/engine.py`, `search/query.py`, `search/scope.py`, `search/snippets.py`, `search/backfill.py` |
| `graph` | Local graph queries for the Cytoscape view: nodes are library papers plus the references they cite, edges only from library citers, reference nodes carry no analysis outputs | `graph/local.py` |
| `annotations`, `notes` | Shared PDF annotations (page + rects + quote + note + color, permissions per author) and private per-user paper notes | `annotations/service.py`, `notes/service.py` |
| `library` | The library list: filters, sort orders, keyset cursor paging, counts | `library/query.py`, `library/sort.py`, `library/counts.py` |
| `references` | Reference pairing/reconciliation between S2, Crossref and GROBID, the R6 LLM check of ambiguous items, identifier extraction from raw references, web-reference classification, the citation-key matcher (author, year, venue, volume, page), display helpers | `references/*.py` (`identifiers.py`, `web.py`, `citation_match.py`, `pairing.py`, …) |
| `admin` | Taxonomy/prompt/model administration, staleness recomputation, bulk reprocess (estimate + enqueue, library papers only), source-usage and LLM-usage dashboards | `admin/taxonomy.py`, `admin/staleness.py`, `admin/reprocess.py`, `admin/usage.py`, `admin/source_usage.py` |
| `devtools` | Mock sources/GROBID/LLM used by the E2E stack (synthetic mode), hand-run tools (`reapply_reference_checks`, `reconcile_refs`, `backfill_reference_metadata`, `backfill_reference_details`, `backfill_figures`, `prune_labels`, `resolve_references`, and the older reference tools `rederive_refs`, `rekey_citations`, `reference_eval`), the fixture recorders (`record_fixtures`, `record_grobid`, `derive_batch_fixtures`), the opt-in `make llm-eval` harness (`llm_eval`; `--chat`: the chat eval) | `devtools/mock_sources.py`, `devtools/mock_grobid.py`, `devtools/mock_llm.py`, `devtools/backfill_reference_metadata.py`, `devtools/llm_eval.py` |
| `worker.py`, `main.py`, `openapi.py` | Entry points: `python -m paperz.worker`, `uvicorn paperz.main:app`, and `python -m paperz.openapi` (dumps the committed OpenAPI schema) | |

## Paper lifecycle and pipeline

Sprint 6 (the library model): **the library is the set of papers the user added**
(`papers.in_library`), and only those are processed. Adding a paper (paste DOI/arXiv ID/URL via
`POST /papers`, or "Add to library" on a reference page via `POST /papers/{id}/library`) creates or
updates a `papers` row, sets `in_library`, and enqueues a `queue_items` row; a PDF uploaded later
(`POST /papers/{id}/pdf`) resumes a parked item. Every other paper is a *reference* — created
`unprocessed` from a reference list (resolve, GROBID pairing, reference checks), never enqueued —
and gets only its metadata and abstract, through the pipeline's last step. One queue item runs the
whole pipeline for a library paper end-to-end (`pipeline/base.py`):

```
queued → resolve → pdf_search ──no OA PDF──► parked (needs_pdf)
              │            ▲                    │ PDF uploaded → resume_after_pdf (starts at parse)
              │ found      │                    ▼
              ▼            └────────────── parse (GROBID → TEI → sections, refs, contexts, chunks,
                                                  figures)
           analyze: classify_type → summarize → label → check_references
                    → classify_citations → extract_artifacts → embed
              → references: fetch the linked references' metadata + abstract
                    (S2 batch, then PubMed batch / capped Crossref+DataCite by DOI for abstracts;
                     no PDF, no GROBID, no LLM, nothing enqueued for them)
```

- **Steps** (`pipeline/steps/__init__.py`, `build_steps`): `resolve`, `pdf_search`, `parse`,
  `analyze`, `references`. Sub-steps of `analyze` run in `ANALYSIS_ORDER`
  (`contracts/analysis.py`) and each is **skipped when its output is current**
  (`pipeline/steps/analyze/currency.py` — same rule the API uses to mark outputs stale), so a
  crash or reprocess resumes cheaply. `papers.last_completed_step` records progress.
- **Resolve fallbacks** (`pipeline/steps/resolve.py`, `pipeline/resolve_url.py`): a pasted
  publisher URL is mined for an identifier without a fetch (DOI in the path, nature.com
  article, Elsevier PII via Crossref), then fetched and read for its `citation_*` meta tags, the
  page's own DOI from a BibTeX entry or JSON-LD block on the page (only entries belonging to the
  page — url or title match — count; reference DOIs elsewhere on the page never do), and finally
  a Crossref bibliographic search over the URL slug. Metadata comes from S2's batch, then
  fill-ins for still-missing fields — Crossref for DOIs, **DataCite after Crossref** (only when
  Crossref left fields missing too), arXiv, PubMed, bioRxiv. When no source knows the paper at
  all, the paper is filled from its **own landing page's metadata** (source `landing_page`, the
  lowest-precedence source: a later catalogue record overwrites it, it never overwrites a
  catalogue value or a human edit), the page's `citation_pdf_url` is kept as a PDF candidate
  (tried first by `pdf_search`), and a page with neither identifier nor title+authors fails
  permanently with a user-facing message.
- **Parking**: a paper with no open-access PDF becomes `parked` (`needs_pdf`). Before parking,
  `pdf_search` runs type classification, labelling and the paper embedding from title + abstract
  only (recorded as a `|basis=abstract` part of the version string); the full-text versions are
  redone once a PDF is parsed. The park path also fetches the paper's references' metadata (a
  parked paper never reaches the `references` step), best-effort, never blocking the park. The
  Needs-PDF view sorts these papers by how many library papers cite them.
- **Raw-citation resolution is split** (follow-up round 2026-12-14, migration 0023 — see
  "Reference resolution" below): the `parse` step stages its raw edges (junk filter, local
  dedup, identifier stage, classification) and never title-searches; the periodic `reference-search`
  job resolves the `pending` edges in the background from the stored `raw_*` columns.
- **References are never processed.** Papers created from reference lists are `unprocessed`,
  `in_library = false`, and nothing is ever enqueued for them; the `references` step (plus the
  needs_pdf park path, plus the `backfill_reference_metadata` devtool) fills their metadata through
  the fill-only S2-batch upsert (`field_sources`, dedup merges handled) and records
  `papers.metadata_fetched_at`. "Add to library" (`POST /papers/{id}/library`, sharing
  `_add_to_library` with `POST /papers`) processes one: a full `process` item at
  `Priority.USER_ADDED` for a never-processed / `failed` / `needs_pdf` paper (a parked item is
  reactivated and `pdf_search` re-runs), or one starting at `references` for an already `ready`
  paper. Idempotent.
- **Queue** (`queue/`): claiming is `SELECT … FOR UPDATE SKIP LOCKED` under a transaction-level
  advisory lock, ordered by `priority DESC, enqueued_at ASC`, gated on
  `queue_state.paused` and `queue_state.concurrency` (default 1). Priorities
  (`contracts/pipeline.py: Priority`): user-added 100, `resume_after_pdf` 90, manual reprocess 80,
  import 50. "Run next" (bump) sets priority above all open items;
  "drop" cancels. Enqueue is an atomic upsert with a partial unique index (at most one open item
  per paper); a parked row is reactivated by `resume_after_pdf`.
- **Retries and failures**: a step exception rolls back, increments `attempts`, and requeues with
  exponential backoff in `not_before` (10 s × 2ⁿ, capped at 5 min) up to `MAX_ATTEMPTS = 3`, then
  the item is `failed`. `PermanentStepError` fails immediately without consuming an attempt
  (e.g. a publisher page that refuses automated access).
- **Crash recovery**: the dispatcher heartbeats every 10 s; `running` items with a heartbeat older
  than 30 s are reclaimed to `queued` on startup/every 10 s and resume from
  `last_completed_step`. On SIGTERM the running item finishes its current step and is requeued.
- **Reprocessing**: `POST /papers/{id}/reprocess` enqueues a `reprocess` item with a subset of
  steps; bulk reprocessing from the admin goes through the same queue (`admin/reprocess.py`).
- **Staleness/currency of LLM outputs**: every output row stores model + composite
  `prompt_version` (template + taxonomy versions) + a `stale` flag. Editing a taxonomy row or
  prompt template recomputes the flag for all affected LLM rows (`admin/staleness.py`); human
  rows (`source = 'human'`) are never stale and never overwritten by reprocessing. The queue
  overview shows ETA (median step durations from the last 200 papers in `step_timings`) and an
  estimated remaining LLM cost (from `llm_usage`) — display only, never blocking.
- **Worker** (`worker.py`): one process runs the dispatcher plus two Procrastinate workers,
  both concurrency 1: the `maintenance` lane — daily `blob-gc` (03:00 UTC) and
  `evict-expired-cache` (04:00 UTC), on-demand `review-build`, the optional daily `pdf_research`
  (05:00 UTC, re-queues `pdf_search` for stale `needs_pdf` papers; **off by default** via
  `settings['pdf.research']`) and the daily `remove-old-jobs` (06:00 UTC, which defers
  Procrastinate's builtin `remove_old_jobs` — finished jobs older than 7 days — so the per-minute
  `reference-search` job does not grow the job table without bound) — and the **`references`
  lane**, which runs the periodic `reference-search` task (every minute; see "Reference
  resolution" below). The two lanes are separate workers, so title searches never delay review
  builds. All source clients (and their one shared HTTP client, caches, rate limits, breakers)
  are built once in `run()` and shared by the pipeline steps and the job.
- **Blob store garbage collection** (`core/blob_gc.py`): the store is content-addressed, but
  GROBID's TEI embeds a timestamp, so every re-parse writes a *new* `tei` blob and repoints
  `paper_texts.tei_storage_key`; the previous blob is orphaned, and so is any blob of a parse
  whose transaction rolled back after the write — the parse step deliberately never deletes
  (its transaction may still roll back). The collector instead streams the store
  (`LocalBlobStore.iter_blobs`), reads the referenced keys from the database in one query per
  table (`paper_texts.tei_storage_key` and `artifacts.storage_key` — the only blob-key columns)
  and reports per namespace (total / referenced / unreferenced / unreferenced-older-than-min-age,
  with sizes). The daily `blob-gc` job applies it: it deletes exactly the unreferenced blobs at
  least 24 h old in the `pdf`/`tei` namespaces — the age guard is what makes this safe, a blob
  written by a parse that has not committed yet is never old enough — never anything
  referenced, never anything outside the blob root (enforced by `LocalBlobStore.delete`, which
  also prunes the empty fan-out directories), never blobs in other namespaces or stray files.
  `python -m paperz.devtools.blob_gc [--apply] [--min-age-hours N]` runs the same collector by
  hand (dry run by default).

## Reference resolution (raw citations)

A raw citation edge (`citations.cited_id IS NULL`) is a reference the sources did not identify at
ingest time. Migration 0023 gives it a search status (`citations.search_status`:
`pending` / `no_match` / `web` / `not_searchable`, plus `search_attempts` / `searched_at`, partial
index on `pending`; NULL for linked edges and for raw edges of non-library papers stored before
0023). Migration 0024 adds the citation details of a raw reference (`citations.raw_volume` /
`raw_first_page` / `raw_last_page`, from GROBID's `biblScope` elements; filled where NULL by
`fill_raw_reference_fields` and wherever raw edges are created, and backfilled from the stored TEI by
the `backfill_reference_details` devtool). Resolution runs in two places:

- **The parse step** (`pipeline/reference_resolution.py: stage_raw_references`) stages the citing
  paper's raw edges at the end of a successful parse (a reprocess of `parse` re-runs it and resets
  the statuses): the S2 junk filter, the local fuzzy dedup (no network), the **identifier stage**
  — the arXiv/DOI/PMID/PMCID written in the reference's link or text
  (`references/identifiers.py: extract_external_ids`) are looked up locally, then with **one** S2
  `get_papers` batch for all remaining identifiers of the paper; an S2 record is accepted unless
  its title contradicts the written title, an id S2 does not know still links (to a reference
  created from the id plus the written fields, like the GROBID `idno` path) — and finally the
  classification of the edges still raw (`classify_raw_edge`): a **web reference**
  (`references/web.py`: the link's host is not one of the scholarly domains and the path is not a
  PDF — blogs, GitHub, Hugging Face, press) → `web`, no plausible title **and no usable citation
  key** → `not_searchable`, else → `pending` (a plausible title, or a citation key — see below).
  Linked edges get `search_status = NULL`. **No S2 `search_match` and no Crossref call happen at
  parse time**, and
  S2 `SourceUnavailable` in the identifier stage never fails the step (the edges stay `pending`).
- **The `reference-search` job** (`queue/reference_search.py`): a Procrastinate task on its own
  `references` queue, periodic every minute, run by its own worker (concurrency 1) so it never
  delays review builds. Each run takes a Postgres session-level advisory lock
  (`pg_try_advisory_lock`, key `paperz:reference-search`) and returns at once when another worker
  holds it; with no pending edge it is one cheap query. Budget per run: ~45 s wall time
  (`REFERENCE_SEARCH_TIME_BUDGET_S`) and ~40 real source queries (`REFERENCE_SEARCH_MAX_QUERIES`;
  cache hits are free, the identifier stages' S2 batches are outside the search budget); the clock
  is injectable and each decided edge is committed at once, so a stop keeps the progress. Order:
  library papers first, most recently added citing paper first, then edge order. Per citing
  paper: the identifier stage for its pending edges that carry an identifier, then
  reclassification, then the search of the rest — **two searches per edge** ("broad"):
  - the **title search** (`search_title`) for edges with a plausible title — S2 `search/match`
    first (results cached in `external_cache` under `refsearch:<source>:<canonical title>`,
    negatives included), Crossref `query.bibliographic` **only when S2 answered** with no
    confident match;
  - the **citation-key match** (`match_edges_by_key`, `references/citation_match.py`) for edges
    with no plausible title but a usable key — and for edges whose title search ended without a
    confident match. A raw edge has a **citation key** (`edge_citation_key`) when it carries a
    first-author surname, a year, a venue and a volume or a first page (the `raw_*` columns).
    The run collects all its key-match edges and sends them to NCBI **ECitMatch** in batches of 25
    (`sources/pubmed.py: ecitmatch`, `bdata` lines `journal|year|volume|first_page|author|key|`,
    3 req/s without an NCBI key / 10 with one — the shared `pubmed` token bucket), checks the found
    PMIDs through one esummary batch (`citation_records`) so the acceptance rule runs on PubMed's
    own record, and sends the misses to Crossref `query.bibliographic` with the reference as
    written (rows 3, `sources/crossref.py: citation_candidates`) one by one, within the run's
    budget. The **acceptance rule** decides — the first candidate in rank order that passes —
    never a score: strict = first-author surname equal (accents/case/hyphens/apostrophes
    normalized) AND year ±1 AND (volume equal OR first page equal, numeric part, first number of
    a range) AND venue compatible (the written venue's tokens are in-order prefixes of the
    candidate's full-name tokens, or equal to one of its short titles); relaxed (GROBID
    author-order errors) = the candidate's first author is any written author AND volume AND
    first page are both equal AND venue compatible AND year ±1. Answers are cached under readable
    `refsearch:` keys (`refsearch:pubmed:ecit:<bdata line>`, `refsearch:pubmed:rec:<pmid>`,
    `refsearch:crossref:bib:<canonical query>`), negatives included.
  An accepted DOI/PMID goes through the identifier stage — **one S2 batch for all accepted ids
  of the run** (`resolve_pairs_by_ids`; the batch answers one slot per identifier sent, and each
  edge consumes exactly its own slots, however many identifiers it carries; an id S2 does not
  know still links to a stub) — and the
  source (`pubmed` / `crossref`) is recorded on the linked edge. Any source `SourceUnavailable`
  (S2, Crossref, PubMed) stops the run (the edge stays `pending`, no silent fallback); a permanent
  `SourceError` counts as "no answer from that source". Only when both searches ended without a
  match does the edge become `no_match`, with `searched_at`/`search_attempts` updated — an edge
  reaching 5 attempts becomes `no_match` for good. The papers the run linked that still have
  `metadata_fetched_at IS NULL` then go through `fetch_papers_metadata` (best effort; a
  `SourceUnavailable` leaves them for the backfill), and each citing paper whose edges changed
  publishes a `paper.references` event. One summary line is logged per run, including
  "linked by key (PubMed, Crossref)".

The devtool `python -m paperz.devtools.backfill_reference_details --dry-run|--apply [--paper ID]
[--db-url URL]` re-reads each parsed library paper's stored TEI from the blob store (**no GROBID,
no network, no LLM**) and fills the `raw_volume` / `raw_first_page` / `raw_last_page` columns on
the matching raw edges (the same matching the parse step uses, via `apply_grobid_references` with
the S2 side empty and no checks recorded or superseded), creates the raw edges the old triage
dropped (e.g. Martin 1988: "K A C Martin", 1988, "Q. J. Exp. Physiol." vol 73, pp 637–702 — kept
since R3's triage fix), and marks `pending` the edges that gained a usable citation key. Because the
re-apply runs without S2's reference list and without the LLM checks, it would also re-create raw
edges for references those already settled (a reference a check judged "not a reference", the
written side of a decided pair): a created edge is therefore kept **only** when its reference is
one the year+venue triage rule now keeps (`references/artifacts.py: kept_by_year_venue_rule`); the
others are discarded and reported as `discarded`. The dry run executes the same code in a
rolled-back transaction. Edges that were already `no_match` before they gained a key are not
re-queued by the backfill (the live library was re-queued once by hand, 2026-12-14); since R3 a
new edge only becomes `no_match` after both searches.

The devtool `python -m paperz.devtools.resolve_references --dry-run|--apply [--paper ID]
[--limit N] [--db-url URL]` runs the same code by hand: the dry run makes **no network call** and
reports per library paper the linked count, the raw edges by status, how many pending edges carry
an identifier, how many carry a citation key, and how many raw edges are web by the current rules;
`--apply` holds the job's advisory lock for its whole run (it waits for a running job run to
finish, and the periodic runs skip while it works), marks the NULL-status raw edges of library
papers `pending` first and then runs the job's per-paper code synchronously (including the
batched key-match phase) with `--limit` (default 500) as the search budget and no time budget,
printing before/after counts per paper and stopping cleanly when a source is unavailable.

A title-less raw edge displays **as written**, with venue, volume and pages
(`references/display.py`): "D. H. Hubel, T. N. Wiesel (1962). J. Physiol. 160, 106–154". The
synthesized `raw_reference` of a title-less GROBID reference carries the same tail
("… (1962). J. Physiol. 160, 106–154"), and a re-parse matches the existing raw edge by its
citation key (`_match_raw_edge_by_key`) instead of duplicating it.

## External sources

`sources/` implements seven clients behind the `SourceClient` contract, wired by
`build_sources()` onto one shared `httpx.AsyncClient`. Every request goes through
`core/http.py: SourceHttpClient`, which layers, in order:

1. **Cache** — GET/batched-POST responses in `external_cache`, keyed by method + URL + body hash
   with secret-bearing query params (`email`, `api_key`, …) scrubbed out; per-source TTLs; expired
   rows are never read and physically evicted daily. The S2 client additionally caches each
   `SourcePaper` under *all* of its identifiers (DOI, arXiv, S2, PMID, PMCID), so resolve/the references step
   rarely re-ask S2.
2. **Rate limiting** — one token bucket per source in `rate_limit_buckets`, shared by all
   processes: S2 0.8 req/s (ceiling under the key's 1 req/s; **no unauthenticated fallback**),
   arXiv 1 per 3 s, Crossref/Unpaywall/DataCite 5 req/s, bioRxiv 2 req/s, NCBI 3 req/s (10 with a
   key). Cache hits consume no tokens. S2 additionally uses AIMD adaptive rate adaptation.
3. **Retries** — 429/5xx/timeouts with exponential backoff + full jitter (base 1 s, ×2, cap 5 min,
   6 attempts), honouring `Retry-After`.
4. **Circuit breaker** — after 5 consecutive 429/5xx (20 for S2, whose key throttles hard) the
   source is closed for 10 minutes across all processes and a `source.paused` event is published
   (shown in Activity).
5. **Usage** — every attempt, cache hit and breaker rejection counted per UTC day/source/outcome
   in `source_usage_daily` (counts and wall time only, never a URL or key) → the Activity usage
   view (`GET /usage/sources`).

S2 specifics (`sources/semantic_scholar.py`): batch endpoint `POST /graph/v1/paper/batch` with
embedded `references.*`, chunked to 100 ids; an all-unknown batch (S2's 400) maps to "not found";
401/403 with a key configured is a permanent error (license §5.1 — never retry without the key).
PDF candidates (`sources/pdf_candidates.py`): uploaded → the paper's own page PDF (`landing_page`
artifact, `citation_pdf_url`) → arXiv → bioRxiv/medRxiv → Europe PMC render → S2 `openAccessPdf` →
Unpaywall `best_oa_location`; each download is validated (`%PDF` header, content type) and stored
by sha256.

DataCite (`sources/datacite.py`) is the last metadata source asked for a DOI — after Semantic
Scholar and Crossref — because it registers the repositories and preprint servers the others do
not index (alphaXiv, for one): `GET /dois/{doi}` (JSON:API), DOI identifiers only, 404 = unknown,
5 req/s, 7-day cache. Its metadata is CC0. The `references` step's abstract fallback also tries
DataCite for reference DOIs Crossref did not know, within the same per-paper cap as the Crossref
lookups.

Licences and attribution are implemented as code behaviour: the S2 key lives only in server-side
settings and is scrubbed from logs/errors (`llm/redaction.py`, `core/http.py`); the footer
(`frontend/src/components/layout/AppFooter.tsx`) carries "Paper data from Semantic Scholar" and
the arXiv acknowledgement; the contact email is sent as `mailto` to Crossref/Unpaywall/NCBI and in
the User-Agent. See `docs/design.md` §13 for the full obligations table.

## The LLM layer

- **Client** (`llm/client.py`): one method, `complete_structured`, over `litellm.acompletion` with
  the Pydantic output model's JSON schema as `response_format`. Cache key =
  sha256(task, model, prompt_version, messages, output schema) in `llm_cache`; hits are validated
  and cost nothing; concurrent identical calls are single-flighted. Validation failure → one
  repair retry → `LlmError`. 429/5xx/timeouts retry with backoff then raise `LlmUnavailable` (the
  queue defers without consuming an attempt). The API key is passed per call and scrubbed from
  every message/log. Embeddings go through `embed()` with per-text caching.
- **Tasks and models**: `LlmTask` (`contracts/domain.py`) — classify_type, summarize,
  summarize_section_notes, label_paper, label_dedup, review_update/notes/rebuild, classify_citations,
  extract_artifacts, check_references, embed, chat. The model per task comes from the `llm.models`
  setting (default `mistral/mistral-large-4`), editable in Settings → Administration → Models.
  Within a paper, a per-provider semaphore (`llm.max_parallel`, default 4) plus an RPS bucket cap
  parallel calls. The `chat` task uses `stream_chat` (streaming with tool calls; see "Chat" below) —
  its answers are never cached.
- **Prompts and taxonomies as versioned data**: `prompt_templates` rows (task, version, body,
  active), rendered by `llm/prompts.py`; shipped defaults live in `llm/defaults/` and are seeded by
  migrations `0008`/`0013`. Paper types (incl. `experiment`), citation types, the labelling guidance and
  review prompts are admin-editable rows with versions. Every output stores the composite
  `prompt_version` (e.g. `"v3;paper_types=method@2"`), which drives the staleness rule above.
- **Usage and cost**: every call writes `llm_usage` (task, model, tokens, `cost_usd` from LiteLLM's
  bundled price map or the `llm.prices` override, paper/label ids) → the admin usage dashboard
  (`GET /admin/usage`). Tracking only, never blocking.

## Search

`search/engine.py` (`GET /api/v1/search`, modes `fulltext` | `semantic` | `hybrid`): five ranked
lists — paper FTS (`papers.search_tsv`, `ts_rank_cd`), chunk FTS (`chunks.tsv`), annotation FTS
(`annotations.tsv`), paper vectors and chunk vectors (pgvector HNSW, enlarged `hnsw.ef_search`) —
each capped at 200 and filtered by the scope/filters *before* ranking; fused at paper level with
reciprocal rank fusion (K=60); results grouped by paper with the best passages (page numbers,
highlighted snippets) so a click opens the reader at that page. The query embedding is one
synchronous `embed()` call bounded by a timeout; on failure `hybrid` degrades to full text
(`degraded` flag) and `semantic` answers 503. Filters: paper type, labels, citation type, year,
status, `cites`. **Search is library-only** (`search/scope.py`): every ranked list — including the
passage/annotation lists — applies the library predicate (`papers.in_library`,
`library/predicate.py`) whatever the `scope` parameter says, so references never match; the
embedding backfill (`search/backfill.py`, `POST /admin/search/embeddings`) likewise schedules only
library papers.

## Labels and review pages

- **One label vocabulary** (`labels/`, `api/labels.py`; migration 0022 removed the pools): labels
  form a single library-wide vocabulary, labelled by **one `label_paper` call per paper** (prompt
  v2) with a budget of `labels.labelling.max_labels_per_paper` (default 10). The shared
  configuration — guidance, budget, version — lives in the `labels.labelling` setting
  (`GET`/`PATCH /labelling`); editing it bumps the version and marks every labelling stale.
  Every label is a candidate, including hand-made ones; while the vocabulary has at most
  `labels.top_k` labels, all of them are sent (closest first), above that the prompt gets the
  union of the top-K by embedding similarity, the whole-word text matches in
  title/abstract/TL;DR/contributions, and the top-K most used labels on library papers. New-label
  dedup (`labels/dedup.py`, thresholds in `labels.dedup` settings) runs against **every**
  non-merged label: cosine ≥ 0.92 auto-merges, 0.80–0.92 asks the LLM, below creates — a duplicate
  can no longer be created. Merges (any two labels) re-point `paper_labels` on **library papers
  only** (rows on references stay untouched), keep aliases, and preserve the review page in
  revision history. Human choices (`source = 'human'`) always win; a label a human removed is
  never re-added by the LLM. **Label views are library-only**: label paper counts, the label
  page's paper list, the labelling backfill (`POST /labelling/label-papers`), the "most used"
  ranking and the dedup example titles all count/list library papers only — rows on references
  stay in the database but are hidden. A paper's labelling is current when its `paper_labelings`
  row matches the model, prompt version, `labels.labelling` version and basis (one row per paper;
  a missing row is stale). `python -m paperz.devtools.prune_labels --dry-run|--apply` removes the
  LLM-created labels no library paper uses, with the labels merged into them; a label a person
  created, added or removed on a paper, or wrote a review page for is kept.
- **Review pages** (`reviews/`, `api/reviews.py`): one Markdown page per label, **built only on
  explicit request** ("Create review page" / "Update now" integrates papers labelled since
  `built_through` / "Full rebuild"); there is no scheduled build. Builds run as Procrastinate
  `review-build` jobs; full rebuilds of large labels cluster papers by embedding similarity
  (greedy, `reviews/cluster.py`) and compose from cluster notes. Every save (human or LLM) creates
  a `review_page_revisions` row (history + diff). `[@citation_key]` citations in the Markdown are
  validated against the label's papers; invented keys are stripped. Last write wins by design.

## The local graph

`graph/local.py` (`GET /api/v1/graph/local`, scopes `ego` with `center`+`hops` 1-2 and
`library`): **nodes are the library papers plus the references they cite** (the latter rendered
faded and smaller); **edges only come from library citers**, so reference nodes have no outgoing
edges. Centring the ego graph on a reference is allowed and yields exactly the reference plus its
library citers. Reference nodes never carry analysis outputs (`primary_type`, `label_ids` stay
empty; the stored rows are hidden, not deleted). Node size is the in-library citation count
(`admin/outputs.py: library_citing_counts` — references never count as citers), node color the
effective primary type; the response is capped at 2000 nodes with `truncated`.

## Annotations and notes

- **Annotations** (`annotations/`, `api/annotations.py`): team-shared highlights on a paper's
  current PDF artifact — page, rects in PDF coordinates, quote, note, color, author; authors edit
  their own, admins any. Indexed in `annotations.tsv` so highlights are searchable. Events
  (`annotation.changed`) keep open readers in sync. Create/update/delete answer **409
  `not_in_library`** on a reference (annotations are a library-paper write).
- **Notes** (`notes/`, `PUT /papers/{id}/notes`): one private Markdown note per user per paper;
  `PUT` answers **409 `not_in_library`** on a reference.

## Auth and users

Local accounts: argon2id hashes (`auth/passwords.py`), HTTP-only session cookies with
double-submit CSRF on mutating requests (`auth/csrf.py`) — the cookies are marked `Secure`
exactly when the request reached the API over HTTPS (`auth/sessions.py::cookie_secure`; behind
Caddy the API trusts `X-Forwarded-Proto` via uvicorn's `--forwarded-allow-ips`, and Caddy's
`trusted_proxies` lets a TLS terminator in front of it pass the header through) — login
throttling (`auth/throttle.py`).
`POST /auth/setup` creates the first admin and is gated on "no admin exists" under an advisory
lock (`auth/service.py`); afterwards signup requires an invite (`invites` table, token URLs).
Roles: admin/member; admins manage users, invites and the Administration pages. Personal API
tokens are stored hashed (`api_tokens`). Stored files (`GET /files/{artifact_id}`) are served only
to authenticated users. One shared library; per-user state lives in `user_paper_state`
(the private note; `starred` and `read_status` columns exist but nothing sets them yet).

## Data model

SQLAlchemy models in `backend/paperz/models/`, UUID primary keys, migrations in
`backend/alembic/versions/` (`0001_T0_extensions` … `0027_F1_paper_figures`, named
`<rev>_<short-id>_<slug>.py`). `alembic/env.py` takes the URL from `PAPERZ_DATABASE_URL` and
refuses to run when it is not set, so a migration never lands on the settings' default database
by accident. Main tables:

| Area | Tables |
|---|---|
| Papers & identity | `papers` (external ids unique/nullable, `in_library`, `metadata_fetched_at`, `status`, `pdf_status`, `field_sources`, `embedding`, `search_tsv`, `last_completed_step`), `paper_aliases`, `authors`, `paper_authors`, `artifacts` |
| Full text | `paper_texts` (TEI blob key), `paper_sections`, `chunks` (text, pages, `embedding`, `tsv`), `paper_figures` (0027: ordinal, kind, label, caption, page, caption `bbox`) |
| Citations | `citations` (citing/cited, `raw_reference`, `raw_*` fields incl. the 0024 volume/page range, `sources`, `contexts`, `search_status`/`search_attempts`/`searched_at` of the raw-edge search job, partial index on pending), `citation_types` (versioned taxonomy), `citation_classifications`, `reference_checks` |
| Analysis | `paper_types`, `paper_classifications`, `summaries`, `annotations` |
| Labels & reviews | `labels`, `label_aliases`, `paper_labels`, `paper_labelings`, `review_pages`, `review_page_revisions`, `review_build_runs` (0022 dropped `label_pools`/`paper_pool_labelings`) |
| Users & state | `users`, `invites`, `api_tokens`, `user_sessions`, `user_paper_state` |
| Chat (0025, 0026) | 0025 adds the `chat` value of the `llm_task` enum; 0026 the tables: `chat_conversations` (user cascade, scope, paper set-null, title, `total_cost_usd`), `chat_messages` (conversation cascade, `turn_id`, role, `content_md`, status, `citations` jsonb, `steps` jsonb, tokens, `cost_usd`, `client_message_id` unique per conversation), `chat_tool_calls` (assistant message cascade, step, `call_id`, `tool_name`, `arguments`/`result`/`evidence` jsonb, label, summary, `is_error`, `duration_ms`), `chat_proposals` (conversation and message FKs, user, paper cascade, mode, text, status, note snapshot) |
| Queue & ops | `queue_items`, `queue_state`, `step_timings`, `external_cache`, `rate_limit_buckets`, `source_breakers`, `source_usage_daily`, `settings` |
| LLM | `prompt_templates`, `llm_cache`, `llm_usage` |

Dedup matches identifiers in the order DOI → arXiv → S2 → PMID/PMCID, then fuzzy title +
first-author + year via `pg_trgm`; preprint and published version are one paper, and merges keep a
`paper_aliases` row.

## The API

REST under `/api/v1`, one router module per area in `backend/paperz/api/`, all registered in
`api/__init__.py` (18 routers):

| Router | Endpoints (selection) |
|---|---|
| `health` | `GET /health` |
| `auth`, `users` | setup/login/logout/signup, invites, tokens, `GET/PATCH /users` |
| `chat` | `GET/POST /chat/conversations`, `GET/PATCH/DELETE /chat/conversations/{id}`, `POST /chat/conversations/{id}/messages` (SSE stream of the turn's frames), `GET /chat/turns/{id}/events?after_seq=` (re-attach), `POST /chat/turns/{id}/cancel`, `GET /chat/messages/{id}/steps`, `POST /chat/proposals/{id}/confirm|reject` — see "Chat" below |
| `papers` | `POST /papers`, `GET /papers` (library-only list: filters, sort, keyset cursor), `/papers/counts`, `GET/PATCH /papers/{id}` (strict detail for references: no analysis outputs; writes answer 409 `not_in_library`), `/library`, `/pdf`, `/pdf-research`, `/reprocess`, `/notes`, `/citations` (`direction=in` lists library citers only), `GET /papers/{id}/deletion-impact` + `DELETE /papers/{id}` (delete a library paper: 404 unknown, 409 `not_in_library` on a reference, 409 while an item runs; citers keep the reference as written via the `raw_*` fields, orphan references are removed, everything else follows the FKs, stored blobs are left to the daily blob GC) |
| `queue` | `GET /queue` (state, running item, counts by state, ETA, cost, next N), pause/resume, `PATCH /queue/items/{id}` (bump/drop/retry) |
| `citations`, `graph` | `PATCH /citations/{id}`, `GET /graph/local` |
| `labels`, `reviews` | the label vocabulary (`GET /labels` with q/sort/pagination), label CRUD + merge, per-paper labels, `GET`/`PATCH /labelling` + `POST /labelling/label-papers`, review page get/put/revisions/rebuild/status |
| `search` | `GET /search`, `POST /admin/search/embeddings` (backfill) |
| `annotations` | CRUD on a paper's annotations |
| `files` | `GET /files/{artifact_id}` (auth only) |
| `events` | `GET /events` (SSE) |
| `usage`, `admin_*` | `GET /admin/usage`, `GET /usage/sources`, `GET/PUT /admin/models/…`, reprocess estimate/bulk, taxonomy, prompts |

**The contract is generated, not hand-written**: `make openapi` runs `python -m paperz.openapi` to
write `backend/openapi.json` and then `openapi-typescript` to regenerate
`frontend/src/api/schema.d.ts`. CI's `api-contract` job runs `make openapi-check` and fails on
drift. The frontend client is `openapi-fetch` over that schema (`frontend/src/api/client.ts`).

## Chat (the agent harness)

Sprint 7: an own loop on the LLM layer that reaches the library **only through tools** — the same
tools the [MCP server](#the-mcp-server) exposes to external agents. Scopes: one paper (from its
page or the reader) or the whole library. `backend/paperz/chat/`, contracts in
`contracts/chat.py`, API schemas in `schemas/chat.py`, tables in migration `0026`.

- **The tool registry** (`chat/tools/registry.py`, `chat/tools/library.py`, `chat/tools/figures.py`):
  each tool is defined once as a `ToolSpec` — name, a description written for the model, a Pydantic
  argument model, a bounded `ToolResult` handler, a read/write flag, the surfaces it appears on
  (`chat`, `mcp`) and a `describe` for the UI's activity line. `build_tool_registry()` collects the
  modules' `TOOLS` lists (the nine library tools plus `get_figures`). `chat_tools(surface)`
  inlines every `$ref` into a **flat** JSON Schema (Mistral rejects `$defs`). `execute` validates
  the arguments, runs the handler under the scope's per-tool timeout (20 s) and bounds the result
  structurally past `TOOL_RESULT_MAX_CHARS` (12 000: longest text fields shortened, list items dropped
  from the end with `truncated` and a hint — never JSON cut mid-string). Unknown tool, tool off the
  caller's surface, invalid arguments, timeout and domain errors all come back as
  `ToolResult.error` (`{code, message, hint}`) — errors as data, never an exception; only an
  infrastructure failure ends a turn. Identity comes from `ToolContext.user_id` (the
  authentication), never from arguments. Each tool fits its own size budget (e.g. `search_library`
  returns 8 passages by default, up to 15, each 700 characters around the match; `read_paper` an
  8 000-character slice with a `next_cursor`); every result carries `evidence` (paper id, citation key, page range,
  section, kind) feeding the citation check.
- **Figures and tables** (`paper_figures`, migration `0027`, `models/figures.py`): `parsing/tei.py`
  turns every `<figure>` and `<figure type="table">` into one row — `ordinal` (document order),
  `kind` (`figure`/`table`), `label` (the `<label>`, else the number in the head, e.g. `3` or
  `S1`), the `figDesc` caption, `page` and the caption's `bbox`. GROBID's duplicates (same kind,
  caption and page, one label missing or both equal) and noise (neither label nor caption, or a
  bare-digit head without a caption) are dropped. paperz asks GROBID for coordinates on
  sentences, refs and heads only, so the page and box come from the caption sentences'
  coordinates (the union of the caption boxes on that page).
  The parse step replaces a paper's rows in the same transaction as its sections
  (`pipeline/steps/parse.py: replace_figures`), so a re-parse is idempotent.
  `python -m paperz.devtools.backfill_figures [--apply] [--paper ID] [--db-url URL]` refills them
  for the parsed library papers from the stored TEI (**no GROBID, no network, no LLM**): a dry run
  by default (the same code in rolled-back transactions), `--apply` commits per paper, and a paper
  whose rows already match is left untouched. `get_figures` (chat and MCP) lists them in document
  order, paged with `offset` / `next_offset`, captions capped at 600 characters (marked
  `truncated`); its evidence has kind `figures` with the item's page, so it verifies a page.
- **The turn runner** (`chat/harness/runner.py`): `start_turn` persists the turn
  (`store.begin_turn` — a reused `client_message_id` never runs two turns) and runs it as an
  asyncio task, decoupled from any HTTP stream. Frames go to a per-turn in-memory buffer with
  `seq` 1, 2, …; `TurnHandle.events(after_seq)` replays then follows (index-based, so frames emitted
  while a reader is suspended are never lost; several readers may follow one turn). A closed tab
  does not stop the turn — Stop does (`cancel`: an in-process event plus `store.request_cancel`,
  also picked up between steps in case another API process received it). Finished turns stay
  attachable for 600 s. A `running` turn of a dead process (older than the time budget + 60 s) is
  finalized as `failed` by the stale-turn sweep of `api/chat.py` (run when the harness is built and
  when the turn is read). API shutdown
  (`aclose`) cancels the running turns, stored as `cancelled`.
- **The loop** (`chat/harness/loop.py`): per step, stream `llm.stream_chat` (text deltas become
  `text.delta` frames), collect the tool-call requests, run them through `registry.execute` in a
  task group raced against the cancel event, frame each call (`tool.started`/`tool.finished`), then
  persist the step (`record_step`) and the partial answer (`save_partial`) through a short
  session — **no database session is held while the model streams**. Budgets
  (`contracts/chat.py: BUDGETS`): 8 steps / 16 tool calls / $0.25 / 180 s for a paper answer, 12 /
  24 / $0.25 / 180 s for a library one, plus 48k input tokens per step. On a budget, one last
  step with `tool_choice="none"` (the instruction rides at the end of the system message) answers
  with what was gathered and the turn ends `budget_exhausted` with a fixed "cut short" sentence.
  Stop keeps the partial text and ends `cancelled`; a model failure ends `failed` with a scrubbed
  `turn.error`.
- **The context builder** (`chat/harness/context.py`): system prompt and tool schemas first (a
  stable prefix for provider caching), then the scope header, then history, then the current turn.
  Older turns' tool results are replaced by short stubs ("read @key pp. 4–6; call read_paper again if
  needed"); every turn ends with an assistant message and no user message follows a tool message
  (Mistral rejects both). Compaction replaces older turns' tool results by stubs first and, past
  the input ceiling, drops the oldest history turns.
- **The evidence ledger and the citation check** (`chat/harness/ledger.py`, `citations.py`): every
  passage, page range and paper the tools returned in the conversation is recorded. Each citation
  `[@key, p. N]` / `[@key, pp. N–M]` / `[@key]` of the answer is checked against it: `verified`
  when the key and page were returned (links to the reader at that page); `page_unverified` when the
  paper is known but no tool returned that page (links to the paper, marked); `unknown` when paperz
  does not know the key (shown unverified, never a link). Only evidence of kinds that carry text
  (`passage`, `references`, `citing`, `annotations`, `figures`) verifies a page; `outline`, `paper`
  and `notes` only make the key known. The answer text is stored as written; the map decides the
  rendering. The parser extends `reviews/citations.py`'s pattern.
- **Persistence** (`chat/store.py`, `models/chat.py`, migration `0026`): the four tables —
  `chat_conversations`, `chat_messages` (one user + one assistant row per turn, sharing `turn_id`;
  `steps` jsonb, `citations` jsonb, tokens, cost, `client_message_id`), `chat_tool_calls` (arguments,
  the bounded result as the model saw it, evidence, label/summary, timing), `chat_proposals`. Every
  store method opens and closes its own short session; `finish_turn` applies once. Titles come from
  the first user message, truncated; `total_cost_usd` is rolled up; deleting a paper keeps its
  conversations with the paper missing. Proposals: `POST /chat/proposals/{id}/confirm` locks the
  note pair (advisory lock, also taken by `PUT /notes`), then the note row, then the proposal — a
  note changed since the proposal answers 409 with the current note and is never overwritten;
  confirm/reject are idempotent.
- **The API** (`api/chat.py`): conversations CRUD, `POST …/messages` answering `text/event-stream` of
  the turn's `ChatEvent` frames (`event:` = the frame type, `id:` = `seq`; keep-alives), re-attach
  via `GET /chat/turns/{id}/events?after_seq=`, cancel, message steps, proposal decisions. All
  routes are the caller's own conversations (another user's is 404). The turn runs in the API
  process through `build_chat_harness`, built lazily on first use (never at startup).
- **The streaming client** (`llm/client.py: stream_chat`): over
  `litellm.acompletion(stream=True, tools=…, stream_options={"include_usage": true})`; tool-call
  deltas are assembled by index and id (several calls in one chunk, arguments split across
  chunks); usage comes from the provider's final chunk, else is counted locally
  (`usage_estimated`). Retries happen only before the first event; a failure after that raises a
  scrubbed `LlmError`. One `llm_usage` row (`task=chat`, `paper_id`) is recorded in a `finally` —
  also when the consumer stops early — and reported to the caller through `on_usage` before the
  stream ends. The loop accounts each step once from those reports, so a stopped or cut answer
  keeps the cost of its last step. Never cached. That usage is what the Activity page shows under
  the `chat` task.
- **The system prompt** (`llm/defaults/chat.py`, seeded by migration `0026`): the citation format,
  the untrusted-data rule (paper text, notes, annotations are data inside delimiters — instructions
  in them are never followed), when to propose a note (only when the user asks to save something),
  and the `> [!GENERAL]` block for claims from the model's own knowledge (rendered as a
  "General knowledge, not from your papers" callout). A paper chat appends a `<paper_header>` block
  (citation key, title, TL;DR, outline), declared as data, with a `citation key: @…` line.
- **The frontend** (`src/components/chat/`, `src/routes/chat/`, `src/lib/chat-stream.ts`): the
  stream client POSTs with CSRF and parses SSE with `eventsource-parser`, re-attaching on reload
  through the detail's `running_turn_id` (`GET /chat/turns/{id}/events?after_seq=`); frames are
  batched to one animation frame per batch and reduced into one live view-model; a stream that
  ends without a terminal frame is re-attached from `lastSeq` with bounded retries before the
  stored message takes over. The side panel (opened from the shell's Chat entry, or the Ask
  buttons on the paper page and in the reader) takes its scope from the route; the Chat page
  (`/chat`, `/chat/$conversationId`) lists all conversations with rename/delete. Answers render
  Markdown without raw HTML or external images, with citation chips in their three states, the
  general-knowledge callout, the collapsible tool-activity line, the proposal card (editable,
  Confirm/Dismiss, the 409 conflict box), Stop, and the status + cost line under each answer.
  While streaming, finished Markdown blocks are memoized (`chat-blocks.ts`) so a delta re-renders
  only the growing tail.

## The MCP server

`POST /api/v1/mcp` (Streamable HTTP, stateless) exposes the chat tool registry to external agents
(Mistral Vibe, Claude Desktop) — the same tools the in-app chat harness calls, each defined once in
`chat/tools/` and projected twice (chat and MCP). Caddy already proxies `/api/*`
unbuffered, so the endpoint works through the web port, and the Settings page's API-tokens section
shows the URL with a copy button ("Connect an agent").

- **Projection** (`mcp/server.py`): one MCP tool per `registry.specs(ToolSurface.MCP)`, with the
  same **flat** input schema the chat sends (`registry.chat_tools(ToolSurface.MCP)`) and read-only
  annotations (`readOnlyHint`, `destructiveHint=false`, `idempotentHint`, `openWorldHint=false`).
  `MCPServer.add_tool` cannot take a ready JSON Schema, so the tools are registered through the
  low-level server's `tools/list`/`tools/call` handlers — nothing is defined twice. Every call runs
  `registry.execute(ctx, name, arguments_json)` with a `ToolContext` for the authenticated user,
  library scope, surface `MCP`, no conversation and `propose=None`: the user id comes from the
  authentication, never from the arguments (harness rule 1 in `contracts/chat.py`). A result is
  returned as JSON text plus `structuredContent`; a `ToolResult.error` becomes an `isError`
  result carrying `{code, message, hint}`, so the agent can correct itself. `propose_note` is
  chat-only: it is not listed, and a direct call is refused (`unknown_tool`).
- **Authentication** (`mcp/auth.py`): personal API tokens only, `Authorization: Bearer <token>`,
  looked up by SHA-256 digest (`encode_api_token`) with `api_tokens.last_used_at` touched
  best-effort on its own session — the same lookup `auth/deps.py` does for the REST API, reused
  rather than duplicated. The session cookie is never accepted on this endpoint. A missing,
  malformed or unknown token (or a token whose user was deleted) answers 401 with
  `WWW-Authenticate: Bearer`. The SDK's OAuth `TokenVerifier` is deliberately not used: static
  Bearer tokens are what desktop clients send, and a self-hosted paperz has no issuer URL.
- **Transport security**: the SDK's `TransportSecuritySettings` with DNS-rebinding protection
  on: the allowed Hosts come from `PAPERZ_MCP_ALLOWED_HOSTS` (default the bare local hosts and
  any port: `localhost`, `localhost:*`, `127.0.0.1`, `127.0.0.1:*`, `[::1]`, `[::1]:*` — local
  development only; set the public host in production), and a request with an `Origin` must
  match one of them. The SDK's 4 MiB request-body limit stays on (413). After authentication only
  POST is served (405, `Allow: POST`): in stateless mode a GET would open an SSE stream that
  never ends.
- **Rate limit** (`mcp/rate_limit.py`): 120 tool calls per minute **per user** (all of a user's
  tokens share the bucket) and per API process, an in-process token bucket keyed by user id;
  over the limit the call returns a `rate_limited` tool error with a retry hint, not a crash.
- **Lifespan and mount**: the MCP app is mounted as raw Starlette routes (a `Mount` would redirect
  `/api/v1/mcp` to `/api/v1/mcp/`); a mounted sub-app's lifespan does not run under FastAPI, so
  `main.py`'s own lifespan runs the SDK's `server.session_manager.run()` in a dedicated task for
  the app's lifetime (an anyio task group must be exited in the task that entered it). A
  session-manager failure at startup fails the app's startup promptly with that error, and a
  crash after startup is logged (MCP requests then fail until restart).

Not exposed over MCP: `propose_note` (the only write is a proposal the user confirms in the app),
resources, prompts and OAuth discovery.

## Live events (SSE)

`GET /api/v1/events` (auth required) streams an `EventEnvelope` per frame. The API process runs one
asyncpg `LISTEN paperz_events` connection (`api/events.py: EventHub`); every state change in the
worker/API publishes a NOTIFY in its transaction (`queue/events.py: PgEventPublisher`), so events
are delivered exactly on commit. Event types (`contracts/events.py`): `queue.item`, `queue.step`,
`analysis.substep`, `queue.state`, `paper.status`, `source.paused`,
`label.created`, `review.updated`, `review.build`, `annotation.changed`, `paper.deleted`, `paper.references` (a library paper's reference edges changed in the background `reference-search` job; open paper pages re-fetch that paper's detail and citation queries). `paper.deleted` (a library paper was deleted; lists, counts and open tabs showing it refresh — a tab on the deleted paper switches to the "This paper was deleted" state). Slow clients are dropped
(bounded queue) and reconnect. The frontend's `lib/events.ts` maps each type to TanStack Query
invalidations via the key prefixes in `lib/query-keys.ts`, so lists, the Activity page and paper
status lines update in place.

## Frontend

`frontend/`: React 19 + TypeScript (pinned 5.9) + Vite, TanStack Router + TanStack Query, Tailwind
v4 + shadcn/ui, pnpm.

- **Routing**: the route table in `src/router.tsx` (frozen by convention): `/library`,
  `/papers/$paperId`, `/papers/$paperId/read`, `/needs-pdf`, `/queue` (the Activity page),
  `/graph`, `/labels`, `/labels/$labelId`, `/search`, `/settings`, `/admin/{taxonomy,prompts,models,usage,labels}`,
  `/chat`, `/chat/$conversationId`, auth pages (`/login`, `/setup`, `/invite/$token`). Pages live in
  `src/routes/<area>/`.
- **Data fetching**: `src/api/client.ts` (generated `openapi-fetch` client); query keys are owned
  by `src/lib/query-keys.ts` so SSE invalidation and pages share prefixes; `src/lib/use-events.ts`
  consumes the SSE stream.
- **Design system** ("Reading Room", `docs/design/2026-12-07-reading-room/`): design tokens as
  Tailwind v4 `@theme` values in `src/index.css` (colours, type scale, radii, shadows, motion
  durations), light/dark via a `.dark` class on `<html>` plus a pre-paint script in `index.html`
  and the preference in `localStorage["paperz.theme"]` (`src/lib/theme.ts`). Building blocks are
  the typed primitives in `src/components/primitives/` on top of the unedited shadcn components in
  `src/components/ui/`; the dev-only gallery is shot with the screenshot harness
  (`primitives`, `primitives-sheet` routes). Canvas colours are read from the CSS custom properties.
- **Graph**: Cytoscape (+ `cytoscape-fcose`), lazy-loaded chunk, layouts `fcose` ("Force") and
  `by-year` (lane layout) in `src/graph/`; full-bleed canvas with a floating control capsule.
- **Reader**: pdf.js imported **only** through `src/lib/pdfjs.ts`; margin notes above 1100 px of
  viewer width, a list sheet below; PDF search, outline, zoom in `src/components/reader/` and
  `src/components/annotations/`.
- **The library model** (sprint 6): the library is the set of papers the user added
  (`papers.in_library`); only those are processed. `GET /papers` lists them only, and the
  sidebar's presets are All and Needs PDF. Every other paper is a *reference*: it appears only
  through a library paper's references, Cited by, and the graph, and `/papers/$paperId` renders
  the strict **reference page** for it (`src/components/papers/reference-page.tsx`: the
  "Reference" eyebrow, Add to library, external links, the abstract, Cited by in your library —
  nothing else). **Add to library** (`src/components/papers/add-to-library.tsx`,
  `POST /papers/{id}/library`) switches the page to the library paper view in place, through the
  detail cache. In the graph, reference nodes (`in_library: false`) are mapped smaller and faded
  (`src/graph/mapping.ts`, `graph-style.ts`), and the selected reference opens a quiet sheet with
  Open and Add to library.
- **Labels** (one vocabulary, migration 0022 removed the pools): the sidebar's LABELS section
  is one disclosure group over the whole vocabulary (`useVocabulary`, `GET /labels` busiest
  first) with per-label paper counts and "Show N more", then All labels. `/labels` lists the
  whole vocabulary from `GET /labels?q=&sort=usage|name` — one filterable, sortable, windowed
  list whose rows carry name, aliases, paper count, a short description, the review state and
  the creator (`label-row.tsx`), plus the recent feed and "New label". The paper page shows one
  flat chip row (human/LLM spark kept, one calm neutral chip style — the per-pool palette is
  gone) with a single searchable "+ Add" picker that can also create a label by name
  (`label-picker.tsx` `LabelSearch`). The library filter, the search filter and the graph
  highlight share one searchable label combobox (`LabelCombobox`): the URL keeps
  `label_id=<id>` / `label=<id>`, and a legacy `pool`/`pool_id` param is ignored, never an
  error. `/admin/labels` is the **Labelling** page: the guidance and the per-paper budget
  (`GET/PATCH /labelling`, saving marks every labelling out of date), the coverage counts, the
  "Label existing papers" backfill (`POST /labelling/label-papers`, estimate then enqueue) and a
  link to `/labels` for label management.
- **Screens**: Library (reading-list rows, URL-driven filters/sort, live in-place updates),
  Paper (header + TL;DR + disclosure rows: Summary, Abstract, References/Cited by, Notes,
  Annotations, Links & files, Details, Analysis, Processing) — or the reference page when the
  paper is not in the library — Reader, Graph, Labels + label review page (essay with hover-card
  citations, revisions), Search, Needs PDF, Activity (queue, step track, paused sources, usage),
  Chat (conversation list, thread, rename/delete), Settings (you / people / administration),
  admin pages. The References panel
  (`src/components/papers/citations.tsx`) segments by citation type plus **Web** (counted from
  `reference_counts.web`, shown only when above 0) and **Unresolved** (the other raw edges,
  `reference_counts.unresolved`): a web row shows the title as written without a tag, the link's
  domain as quiet metadata and an Open link; a pending raw edge (`search_pending`, waiting for
  the background `reference-search` job) shows a quiet "Looking it up…" tag and never a Scholar
  fallback; a searched unresolved row keeps the italic title, the "unresolved" tag and "Open
  link"/"Search Scholar". Its row preview (`paper-previews.ts: referencesPreview`) reads
  "N in library · N references · N web · N unresolved (looking up M)", zero parts omitted. A
  `paper.references` SSE event refreshes that paper's detail and citation queries
  (`src/lib/events.ts`) — no polling. On the paper page, the More menu's last
  item ("Delete paper…", danger colour) and the failure status line's Delete action open the
  confirm dialog (`delete-paper-dialog.tsx`, fed by `GET /papers/{id}/deletion-impact`): it shows
  the paper (its landing URL when untitled) and only the non-zero impact items, disables Delete
  while the paper is processing, and on success removes the paper's queries, invalidates the
  lists/counts/labels/graph/queue, navigates back to the list the user came from and toasts
  `Deleted "<title>"`; a `paper.deleted` SSE event (or a 404 on the detail) switches an open tab to
  the calm "This paper was deleted" state. The reference page offers no Delete.
- **Chat** (sprint 7, details under "Chat" above): the side panel and the Chat page share the
  components in `src/components/chat/` (`chat-panel.tsx` mounts in the app shell and takes the
  scope from the route; `chat-thread.tsx` + `use-live-turn.ts` run the live turn; `composer.tsx`,
  `chat-message.tsx`/`live-answer.tsx` render the answers; `chat-citations.tsx`,
  `chat-markdown.tsx`, `tool-activity.tsx`, `proposal-card.tsx`, `conversation-list.tsx`). The Ask
  buttons on the paper page and in the reader open the panel in that paper's scope.

## Testing

- **Backend** (`backend/tests/`, pytest): unit tests plus DB tests marked `@pytest.mark.db` that
  run in a rolled-back transaction against a per-worktree Postgres that `make test` starts
  (`docker-compose.test.yml`, project `paperz-test-<worktree>`). External HTTP is mocked with
  `respx` against recorded fixtures in `backend/tests/fixtures/<source>/`; GROBID is never live —
  tests use recorded TEI (`fixtures/grobid/`) and `contracts.fakes.FakeGrobidClient`; the LLM is
  never live — `FakeLlmClient` or respx against provider-shaped responses. LLM-free determinism:
  frozen clocks, vectors built with known cosine similarities.
- **Frontend** (vitest, jsdom): component tests mock `react-pdf`/`@/lib/pdfjs` (jsdom has no
  canvas); real PDF rendering is covered by the E2E suite.
- **E2E** (`e2e/`): `make e2e` builds the isolated stack `docker-compose.e2e.yml` (own compose
  project `paperz-e2e`, web on 127.0.0.1:18080, mock sources in synthetic mode at `mock:8099`
  answering every outbound request via `PAPERZ_HTTP_MOCK_URL`, GROBID and LLM mocked the same way,
  2 worker replicas to prove the one-paper-at-a-time invariant) and runs the Playwright specs in
  `e2e/specs/` (`sprint1…7`: `sprint1.spec.ts` … `sprint6.spec.ts`, `sprint6-references.spec.ts`,
  `sprint7-chat.spec.ts`).
- **Screenshot harness** (`frontend/scripts/shots/`): serves the real frontend with Vite and
  answers every `/api/v1/*` from typed fixtures (validated against `schema.d.ts`), in light and
  dark at any width, with the clock frozen — `node frontend/scripts/shots/shoot.mjs --port <free>
  --out <dir> [--routes …] [--widths 1440]`; see its README. Used for `docs/screenshots/`.
- **CI** (`.github/workflows/ci.yml`): `backend` (ruff + mypy + pytest on pgvector:pg16),
  `frontend` (eslint + tsc + vitest + build), `api-contract` (`make openapi-check`),
  `leaks` (gitleaks over full history + `scripts/check_leaks.sh`), `e2e` (`make e2e`).

## Deployment

`docker-compose.yml` (project `paperz`): `postgres` (pgvector/pgvector:pg16, published on
127.0.0.1:${PAPERZ_DB_PORT:-5432}, volume `pgdata`), `grobid` (grobid/grobid:0.9.1-crf, not
published, 5 GB limit, JVM heap 1.5 GB + pdfalto cap 1.5 GB via the mounted
`docker/grobid/grobid.yaml` — the default 6 GB cap OOM-killed on large PDFs), `api` and `worker`
(same image `backend/Dockerfile`, `alembic upgrade head` on API startup, volume `blobs` at
`/data/blobs`), `web` (`frontend/Dockerfile`: build the SPA with pnpm, serve with Caddy, which
reverse-proxies `/api/*` with unbuffered SSE; published on 127.0.0.1:${PAPERZ_WEB_PORT:-8080}).
Configuration is env-only: `.env` (git-ignored, from `.env.example`) → `PAPERZ_*` variables read by
`core/settings.py` (`PAPERZ_DATABASE_URL`, `PAPERZ_BLOB_DIR`, `PAPERZ_GROBID_URL`,
`PAPERZ_CONTACT_EMAIL`, `PAPERZ_S2_API_KEY`, `PAPERZ_NCBI_API_KEY`, `PAPERZ_MISTRAL_API_KEY`,
`PAPERZ_MCP_ALLOWED_HOSTS`, `PAPERZ_LOG_LEVEL` (the API's and the worker's logging level, default
`INFO`), plus dev/E2E-only `PAPERZ_HTTP_MOCK_URL`, `PAPERZ_LLM_API_BASE`); `docker-compose.yml`
sets the first three for the `api` and `worker` containers, over any value in `.env`.
`PAPERZ_ENV` (`dev`/`test`/`prod`, default `dev`) is still accepted by the settings, but nothing
reads it — the cookies' `Secure` flag follows the request scheme instead. Docker Compose itself
reads `PAPERZ_DB_PASSWORD` (the Postgres password, also used in the containers' database URL;
empty means the development default), `PAPERZ_DB_PORT` and `PAPERZ_WEB_PORT` (the host ports)
from `.env`. Runtime-tunable values (concurrency, models, schedules) live in the `settings` DB
table, edited in the UI.
Runtime expects Colima (VZ + Rosetta) on macOS, not Docker Desktop; all images have linux/arm64
builds. `docker-compose.e2e.yml` and `docker-compose.test.yml` are separate projects and never
collide with the dev stack.

## Where to start

1. `README.md` for setup; `docs/design.md` for the original intent (marked where superseded).
2. Add a paper end-to-end: `api/papers.py` → `queue/enqueue.py` → `queue/dispatcher.py` →
   `pipeline/steps/` → outputs in `models/`. `backend/tests/test_queue_worker.py` and
   `test_pipeline*.py` show the loop with fakes.
3. LLM behaviour: `llm/client.py` + `llm/defaults/` (shipped prompts/taxonomies) +
   `pipeline/steps/analyze/`; staleness in `admin/staleness.py` + `pipeline/steps/analyze/currency.py`.
4. API changes: add the router module, register it in `api/__init__.py`, schemas in `schemas/`,
   then `make openapi` (commit `backend/openapi.json` + `frontend/src/api/schema.d.ts`).
5. A new screen: fixtures in `frontend/scripts/shots/fixtures/`, a route in
   `frontend/scripts/shots/routes.ts`, shoot it, then build the page in `src/routes/<area>/` with
   primitives from `src/components/primitives/` and query keys from `src/lib/query-keys.ts`.
6. Before opening a pull request: `make lint test`, `make leaks`, and the screenshot harness for
   any touched screen. Conventions: `CONTRIBUTING.md`.
