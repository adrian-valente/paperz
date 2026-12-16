# paperz — Design Document

Status: draft v0.1
Scope: backend + frontend web application for a small team, self-hosted.

> **Status note (2026-12-09):** this is the original, pre-implementation design. The reference for
> the architecture as built is [`docs/architecture.md`](architecture.md) — read that first. Statements
> below that the implementation did not follow (or did not reach yet) are marked
> **“superseded”** / **“not built yet”** inline; the rest was built as designed.

## 1. Summary

paperz is a self-hosted research-paper database for a small team, similar to Zotero or Paperpile. Beyond storing papers, it understands them:

- **Auto-exploration.** Adding a paper pulls in the papers it cites, up to a fixed depth. **Superseded by sprint 6**: adding a paper processes only that paper; its references get metadata/abstract only, on their own reference pages.
- **Typed citation graph.** Each citation edge is classified by *why* B cites A (uses A's data, builds on A's framework, compares against A, ...). The graph can be visualized.
- **Paper-type classification.** Each paper gets a primary type (new observation/data, method, theoretical framework, proof, review, opinion) plus optional secondary types.
- **Type-directed summarization.** The summary template depends on the paper type: a method paper is summarized differently from a proof.
- **Auto-labelling.** Papers are labelled into user-defined label pools. The LLM may create new labels, with deduplication. **Superseded by the 2026-12-14 follow-up round (migration 0022): pools are removed** — labels form one library-wide vocabulary, labelled by one LLM call per paper (see §6.5c).
- **Live literature reviews.** Every label has a review page that an LLM maintains on a schedule.
- **Artifacts.** URLs, PDFs (open access or uploaded), dataset links, and code links.
- **Reading and writing support.** PDF reader with shared annotations, hybrid search, chat with the library (sprint 7) — built; **not built yet**: BibTeX/CSL export.

## 2. Decisions so far

| Area | Decision |
|---|---|
| Users | Self-hosted, small team, **one shared library**, per-user stars/read state/notes |
| Auth | Local accounts (email + password), admin invites; personal API tokens for the browser extension |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Pydantic v2 |
| Jobs | Explicit, inspectable **paper queue** table + single dispatcher (§6.7); Procrastinate (Postgres-backed) for periodic/maintenance jobs. No Redis |
| Concurrency | **One paper processed at a time** (configurable, default 1); queue is visible, pausable, reorderable, with ETA and cost estimates |
| Frontend | React + TypeScript + Vite, TanStack Query, TanStack Router |
| Database | PostgreSQL 16 + pgvector (graph = edge table; FTS = tsvector) |
| PDF parsing | GROBID (sidecar container) → TEI → sections, references, in-text citation contexts |
| File storage | Local volume (`blobs`) — **superseded**: the S3/MinIO backend (`S3BlobStore`) is still a placeholder that raises `NotImplementedError`; no MinIO service in compose |
| Metadata sources | Semantic Scholar (primary graph), Crossref (DOI metadata/references), arXiv, bioRxiv/medRxiv, PubMed/PMC |
| PDF acquisition | **Open access only**: arXiv, bioRxiv, PMC OA, S2 `openAccessPdf`, Unpaywall (see §13 assumption). Otherwise the paper waits for an upload |
| Exploration | **Backward only** (references), **fixed depth, default 1** (changed from 2 at the sprint-1 close — see §6.6), counted from user-added seeds; bulk imports count as seeds — **superseded by sprint 6**: no exploration; the library is the added papers, references are never processed |
| No PDF found | **Paused**: no further exploration and no full analysis until a PDF is uploaded. Only the paper type (since the post-sprint-2 follow-up round) and labels (sprint 3) are produced from title + abstract, and redone from the full text once a PDF is parsed |
| LLM | Provider-agnostic via LiteLLM; model configurable per task; structured (JSON-schema) outputs |
| LLM input | Full text when a PDF is available (processing requires it, see above) |
| Paper types | One primary + optional secondaries; taxonomy and summary templates **editable**, with shipped defaults |
| Citation types | Default set (§6.5), multiple per edge, **editable** |
| Labels | Pools of labels; **LLM may always create labels** in auto-labelled pools, guarded by embedding + LLM dedup; **manual pools** (e.g. "My labels") that only humans fill; human merge/rename tool. **Superseded (0022): one vocabulary, no pools; every label is a candidate** |
| Review pages | **Opt-in, on request only**: a label gets a page when a user asks for it, and the LLM updates it only on request (no scheduled builds); humans can edit freely, **last write wins** |
| Cost | **Tracking only** (usage dashboard), never blocks |
| Graph viz | Rich local views (Cytoscape.js) — built; **not built yet**: the global WebGL overview (Sigma.js) |
| Extra scope | PDF reader + annotations, semantic + full-text search, chat with the library (sprint 7) — built; **not built yet**: BibTeX/CSL/RIS export |
| Capture | DOI/arXiv/URL paste, PDF upload — built; **not built yet**: Zotero/BibTeX import, browser extension |

## 3. Architecture

```
                 ┌────────────────────┐      ┌──────────────────────┐
 Browser ───────►│  web (React SPA)   │      │ Browser extension    │
                 └─────────┬──────────┘      │ (MV3, API token)     │
                           │ REST + SSE      └──────────┬───────────┘
                           ▼                            │
                 ┌────────────────────┐◄────────────────┘
                 │  api (FastAPI)     │
                 └──┬──────────┬──────┘
                    │          │ enqueue jobs
                    │          ▼
                    │   ┌────────────────────┐     ┌──────────────┐
                    │   │ worker(s)          │────►│ GROBID       │
                    │   │ (Procrastinate)    │     └──────────────┘
                    │   │ + periodic tasks   │────► S2 / Crossref / arXiv /
                    │   └──┬─────────────┬───┘      bioRxiv / PubMed / Unpaywall
                    │      │             └────────► LLM providers (LiteLLM)
                    ▼      ▼
             ┌──────────────────────┐   ┌──────────────────────┐
             │ Postgres + pgvector  │   │ Blob store (PDFs,    │
             │ (data, queue, FTS)   │   │ TEI, thumbnails)     │
             └──────────────────────┘   └──────────────────────┘
```

Deployment is a single `docker compose` stack with `postgres`, `grobid`, `api`, `worker` (N replicas), `web` (static files behind Caddy, which also reverse-proxies `/api`). **Superseded**: there is no `minio` service and no browser-extension client; the worker also runs a Procrastinate `maintenance` lane next to the paper-queue dispatcher (see `docs/architecture.md`).

Principles:
- **Everything slow is a job.** API requests never call external APIs or LLMs synchronously, except chat, which streams. **Superseded**: the search query's embedding is a second exception — one `embed()` call bounded by a timeout; hybrid search falls back to full text when it fails.
- **Work is serialized and observable.** Papers are processed one at a time from an explicit queue that the system and the user can inspect, pause, and reorder (§6.7). Exploration never fans out faster than the dispatcher drains the queue.
- **Idempotent, re-runnable steps.** Each pipeline step records its inputs (prompt version, model, taxonomy version), so outputs can be recomputed selectively when templates change.
- **Human overrides win.** Any LLM-produced classification, label, or citation type that a human sets or corrects is stored with `source = human` and is never overwritten by re-processing. Review pages are the deliberate exception (last write wins).

## 4. Data model

The main tables are listed below. `id` is UUID unless noted. Every LLM output stores `model`, `prompt_version`, and `created_at`.

### 4.1 Papers and identity

```
papers
  id, title, abstract, year, venue, publication_date
  doi, arxiv_id, s2_id, pmid, pmcid, biorxiv_doi        -- each unique, nullable
  citation_key                                           -- stable, e.g. smith2021graph
  is_seed bool, min_depth int                            -- 0 for seeds [superseded by sprint 6: in_library bool, metadata_fetched_at timestamptz; min_depth dropped — migration 0020]
  added_by -> users, discovered_from -> papers (nullable)
  status        enum (see §5)
  pdf_status    enum: unknown | searching | found | not_found | uploaded
  field_sources jsonb                                    -- provenance per field, e.g. {"abstract": "s2", "venue": "crossref"} (§13.1)
  embedding vector(…)                                    -- title+abstract (+summary)
  search_tsv tsvector
  created_at, updated_at

authors(id, name, s2_author_id, orcid)
paper_authors(paper_id, author_id, position)

artifacts
  id, paper_id, kind enum: landing_url | pdf | dataset | code | supplementary | other
  url, storage_key (for stored files), sha256, mime
  source enum: s2 | crossref | arxiv | unpaywall | upload | extension | llm_extracted | regex_extracted | human
  label (e.g. "GEO GSE12345"), created_by
```

**Deduplication.** IDs are matched in the order DOI → arXiv → S2 → PMID/PMCID. If none match, papers are compared by normalized title + first-author surname + year, with fuzzy matching via `pg_trgm`. A preprint and its published version are treated as **one paper** with several landing URLs and PDFs, and the published PDF is preferred for parsing. Semantic Scholar usually links the two versions already. Merging two existing paper rows re-points all foreign keys and keeps a `paper_aliases` row so external IDs still resolve.

### 4.2 Full text

```
paper_texts(paper_id, tei_storage_key, parsed_at, grobid_version)
paper_sections(id, paper_id, ordinal, kind: abstract|intro|methods|results|discussion|data_availability|other, heading, text)
chunks(id, paper_id, section_id, ordinal, text, page_from, page_to, embedding vector, tsv tsvector)
```

### 4.3 Citations

```
citations
  id, citing_id -> papers, cited_id -> papers (nullable while unresolved)
  raw_reference text                     -- from GROBID/Crossref when unresolved
  sources text[]                         -- s2, grobid, crossref
  contexts jsonb                         -- [{sentence, section_kind, page}], from GROBID or S2
  unique(citing_id, cited_id)

citation_types(id, key, name, description, prompt_hint, active, version)
citation_classifications
  citation_id, citation_type_id, confidence, rationale, source: llm|human, model, prompt_version
```

### 4.4 Paper types and summaries

```
paper_types
  id, key, name, description, active
  summary_schema jsonb       -- JSON schema of the structured summary
  summary_instructions text  -- type-directed prompt section
  secondary_fields text[]    -- fields included when this type is secondary
  version

paper_classifications(paper_id, primary_type_id, secondary_type_ids[], confidence, rationale, source, model, prompt_version)
summaries(paper_id, version, primary_type_id, content jsonb, tldr text, model, prompt_version, created_at)
```

### 4.5 Labels and review pages

```
label_pools(id, name, description, guidance text, max_labels_per_paper int)   -- SUPERSEDED (0022): pools removed
labels(id, pool_id, name, description, embedding, merged_into -> labels, created_by: llm|user, created_at)
label_aliases(label_id, alias)                         -- produced by merges and renames
paper_labels(paper_id, label_id, confidence, rationale, source: llm|human)
```

**Superseded by the 2026-12-14 follow-up round (migration 0022):** `label_pools` and
`labels.pool_id` are gone, `paper_pool_labelings` is replaced by `paper_labelings` (one row per
paper: model, prompt_version, labelling_version, stale, labelled_at), and the schema is now:

```
labels(id, name, description, embedding, merged_into -> labels, created_by: llm|user, created_at)
label_aliases(label_id, alias)                         -- unique on lower(alias)
paper_labels(paper_id, label_id, confidence, rationale, source: llm|human)
paper_labelings(paper_id, model, prompt_version, labelling_version, stale, labelled_at)
```

review_pages(label_id PK, content_md, updated_at, updated_by: llm|user_id,
             last_built_at, built_through timestamptz)  -- watermark: papers labelled before this are covered
review_page_revisions(id, label_id, content_md, author: llm|user_id, created_at)
```

Revisions are kept even though edits are last-write-wins. They cost very little and give undo after a bad LLM rebuild or human edit.

### 4.6 Users, annotations, chat, ops

```
users(id, email, password_hash (argon2id), name, role: admin|member, created_at)
invites(token, email, role, expires_at)
api_tokens(id, user_id, hash, name, last_used_at)
user_paper_state(user_id, paper_id, starred, read_status: unread|skimmed|read, note_md)

annotations(id, paper_id, artifact_id, user_id, page, rects jsonb, quote, note_md, color, created_at)

chat_sessions(id, user_id, scope jsonb, created_at)    -- [superseded by sprint 7: chat_conversations, chat_messages, chat_tool_calls, chat_proposals of migration 0026, see §8 below]
chat_messages(id, session_id, role, content, citations jsonb, created_at)

exploration_runs(id, seed_paper_id, max_depth, state: active|paused|cancelled|done, started_at, counts jsonb)  [dropped by sprint 6, migration 0020]

queue_items                                             -- the paper queue, see §6.7
  id, paper_id, kind: process|reprocess|resume_after_pdf
  steps text[]                                          -- for reprocess: subset of pipeline steps
  priority int, depth int, exploration_run_id (nullable)  [depth and exploration_run_id dropped by sprint 6, migration 0020]
  state: queued|running|done|failed|cancelled|parked
  enqueued_at, started_at, finished_at, attempts, last_error
  current_step text                                     -- live progress while running
  enqueued_by: user_id | system
queue_state(singleton): paused bool, concurrency int, paused_reason, updated_by
step_timings(step, model, duration_ms, created_at)      -- feeds ETA estimates
llm_usage(id, task, model, input_tokens, output_tokens, cost_usd, paper_id, label_id, created_at)
prompt_templates(id, task, version, body, active)       -- built-in prompts, admin-editable
settings(key, value jsonb)                              -- depth default, schedules, model per task, ... [the exploration.max_depth row is deleted by sprint 6, migration 0020]
```

## 5. Paper lifecycle

> **Superseded by sprint 6 (the library model, L1)**: seeds and auto-exploration are gone. The
> library is the set of papers the user added (`papers.in_library`); only those are processed.
> Every other paper is a *reference* — created `unprocessed` from a reference list, never
> queued — and gets its metadata and abstract through the pipeline's last step, `references`
> (was `explore`). The diagram below is the pre-sprint-6 lifecycle.

```
            add / discover
                 │
                 ▼
          ┌─────────────┐
          │   queued     │  waiting in the paper queue (§6.7)
          └──────┬──────┘  dispatcher picks it (one at a time)
                 ▼
          ┌─────────────┐
          │  resolving   │  metadata from S2/Crossref/arXiv/PubMed
          └──────┬──────┘
                 ▼
          ┌─────────────┐   no OA PDF   ┌──────────────┐
          │ pdf_search   │─────────────►│  needs_pdf   │  (paused: visible in graph,
          └──────┬──────┘               └──────┬───────┘   no LLM, no exploration)
                 │ found                      │ PDF uploaded (UI / extension)
                 ▼◄────────────────────────────┘
          ┌─────────────┐
          │  parsing     │  GROBID → sections, refs, contexts, chunks, artifacts
          └──────┬──────┘
                 ▼
          ┌─────────────┐
          │  analyzing   │  type → summary → labels → citation types → embeddings
          └──────┬──────┘
                 ▼
          ┌─────────────┐
          │  exploring   │  if min_depth < max_depth: enqueue references at depth+1  [superseded]
          └──────┬──────┘
                 ▼
               ready
  (any step) ──► failed(step, error)  — retried with backoff, manual retry in UI
```

Notes:
- `needs_pdf` papers still appear as nodes with metadata, and edges *into* them are still classified, because classification uses the **citing** paper's text (§6.5).
- Because no-PDF papers are fully paused, their own references are not fetched. The graph will have gaps behind paywalled papers. See §14. [superseded: a parked library paper's references *do* get their metadata, through the `references` fetch wired into the park path]
- Uploading a PDF to a `needs_pdf` paper enqueues a `resume_after_pdf` item. When it is picked, the paper resumes from `parsing` and explores normally if its `min_depth` allows. [the exploration clause is superseded]
- All states from `resolving` to `exploring` run inside **one queue item**. The dispatcher works on a single paper end-to-end before picking the next one. [the lifecycle now ends at `fetching_references`]

## 6. Pipelines

### 6.1 Ingestion

| Entry point | Behaviour |
|---|---|
| Paste DOI / arXiv ID / URL | Normalize the identifier (URL parsers for doi.org, arxiv.org, biorxiv.org, pubmed, publisher pages via DOI meta tags) → `resolving`. Seed, depth 0. [superseded wording: the paper is added to the library and processed] |
| Upload PDF | Store blob → GROBID header extraction → resolve by DOI/title → merge with an existing row or create one. Seed. |
| Zotero / BibTeX import | **Not built yet.** (Planned: parse BibTeX, RIS, or Zotero RDF/CSL-JSON export, plus attached PDFs; each entry becomes a seed with an import report.) |
| Browser extension (MV3) | **Not built yet.** (Planned: send the page URL and DOI from meta tags, optionally upload the PDF bytes via a personal API token — the main legitimate way to fill `needs_pdf` papers. The `api_tokens` table and the token-auth path already exist.) |

Every ingested paper records `added_by`, so the UI can show who added what.

### 6.2 Metadata resolution and rate limiting

- **Semantic Scholar** is the primary source for metadata and the reference list (with resolved S2 IDs). **Batching (B1):** every multi-id lookup goes to `POST /graph/v1/paper/batch` with the `references.*` sub-fields requested (`references.paperId,references.externalIds,references.title,references.year,references.authors`), so one batch call returns each paper *with its reference list embedded* — no per-paper `GET /paper/{id}/references`. Requests are chunked to 100 ids (configurable, hard max 500 = S2's limit per request). `references: null` (elided) is treated as an empty list; unknown ids come back as `null` entries and map to "not found". The `GET /paper/{id}/references` endpoint is only a fallback for records whose embedded list was absent. Citation `contexts`/`intents` only exist on that endpoint, so sprint 1 stores what the embedded list carries (the `citations.contexts` column stays; sprint 2 gets contexts from GROBID). **All-unknown batches (F1):** when *none* of a batch's ids is known, S2 answers `400 {"error": "No valid paper ids given"}` instead of a list — that 400 is treated as "not found" for the whole batch (all-`null` results, NOT negative-cached so a later request for one of the ids can still succeed); any other 400 stays a permanent error. A *permanent* S2 failure for a seed paper does not fail its `resolve` step: it is logged and the fill-in sources provide the metadata (transient unavailability still defers).
- Every S2 `SourcePaper` (batch or single) is additionally cached **per identifier** — under all of the paper's ids (DOI, arXiv, S2, PMID, PMCID) and, for its embedded references, under each reference's ids — in the `external_cache` (S2 TTL). `get_paper`/`get_papers`/`get_references` serve from it before any HTTP, and `explore` batch-prefetched the cited papers it was about to enqueue so their `resolve` steps hit the cache [superseded by sprint 6: the `references` step batch-fetches the linked references' metadata the same way]. The PDF-candidate provider reads S2's `openAccessPdf` from this cache and never issues a `GET /paper/{id}` itself.
- **Crossref** fills in DOI metadata (venue, dates, licence) and supplies reference lists when S2 has none. Fill-in sources are only queried for fields still missing after S2 (e.g. the abstract), per the §17 Q6 identifier order.
- **Crossref** also offers a bibliographic *search* (`GET /works?query.bibliographic=...&rows=5`, through the same rate-limited, polite-pool HTTP layer). It is the fallback for **publisher landing pages that block automated access (F1)**: when fetching a pasted URL is refused (401/403/429 or a bot-challenge page) or its `citation_*` meta tags yield no identifier, the title words of the URL slug (last path segment, numeric article id stripped, hyphens → spaces, fragment/query dropped) are searched, and a candidate is accepted only on a confident match — BOTH the slug-side token coverage (`|A∩B|/|slug tokens|`) and the token-set ratio (`|A∩B|/min(|A|,|B|)`) must be ≥ 0.9 against the slug's normalized tokens, DOI required (this rejects short generic titles that are a mere subset of the slug, while publisher-truncated slugs still match); a candidate whose landing URL is on the same registrable host as the pasted page is preferred (a bonus, never mandatory). Resolution then continues with the found DOI. If the page was refused and no confident match exists, the resolve step fails *permanently* with a user-facing message ("… refused automated access (HTTP 403) and no confident match was found by title; add this paper by DOI instead") — retrying a 403 cannot help.
- **arXiv / bioRxiv / PubMed** provide preprint and biomedical metadata and direct PDF links.
- A shared **token-bucket rate limiter per source** is stored in Postgres, so all workers share it. Responses are cached in an `external_cache` table keyed by URL with a TTL.

### 6.3 PDF acquisition (open access only)

The worker tries these sources in order: uploaded PDF → arXiv → bioRxiv/medRxiv → PMC OA → S2 `openAccessPdf` → Unpaywall `best_oa_location`. Each candidate is downloaded, its content type and `%PDF` header are checked, and the file is stored by sha256. If nothing is found, the paper goes to `needs_pdf`. The library has a "Needs PDF" view that lists these papers, sorted by how many library papers cite them, so the team knows which uploads matter most.

### 6.4 Parsing and artifact extraction

1. GROBID `processFulltextDocument` returns TEI, which is stored in the blob store.
2. The TEI is split into sections, with each section mapped to a `kind` using heading heuristics.
3. References are extracted and matched to S2 references by DOI/title. Matching updates `citations.contexts` with the in-text sentences where each reference is cited. References that S2 lacks become `citations` with `cited_id` resolved via Crossref/S2 search, or left as `raw_reference`.

   **Superseded by the 2026-12-14 follow-up round (R1, migration 0023): identifiers first, no
   title search at parse time.** The parse step resolves a raw reference by the identifiers
   written in its link/text (arXiv/DOI/PMID/PMCID — local lookup, then one S2 batch per paper;
   unknown ids still link to an id-plus-written-fields stub), classifies the remaining raw edges
   (web / not-searchable / pending), and never searches by title: the title searches moved to
   the periodic background `reference-search` job (S2 `search/match` first, Crossref only when S2
   answered; S2 unavailability stops the run instead of silently falling back to Crossref).
   Raw edges carry `citations.search_status` (`pending`/`no_match`/`web`/`not_searchable`).
4. Text is chunked to roughly 500 tokens, respecting section boundaries, then embedded and FTS-indexed.
5. **Artifact extraction** runs in two passes:
   - Regex pass over full text: dataset DOIs (Zenodo, Figshare, Dryad, OSF), accessions (GEO `GSE…`, SRA `SRR/PRJNA…`, PDB, ArrayExpress, ...), GitHub/GitLab/HuggingFace URLs.
   - LLM pass over the *Data availability* and *Code availability* sections plus the regex hits. It classifies each hit as dataset, code, supplementary, or irrelevant (a cited tool's repo is not this paper's code), and adds a short label.

### 6.5 LLM analysis

These steps run in order for each paper in `analyzing`. All calls use structured output against a JSON schema and are retried on schema violations.

**(a) Paper-type classification.** Input: title, abstract, introduction (truncated), conclusion, and section headings. Output: `primary_type`, `secondary_types[]`, `confidence`, and a one-sentence `rationale`. The prompt is built from the active `paper_types` rows (key + description).

Default types:

| key | Meaning | Default summary schema fields |
|---|---|---|
| `observation` | New observation / new data | system_or_sample, what_was_measured, data_collection, key_findings, novelty, data_availability, caveats |
| `method` | New method / tool / algorithm | problem, prior_limitations, key_idea, approach, evaluation (datasets, baselines, metrics), results, limitations, code_availability |
| `theory` | New theoretical framework / model | phenomena_addressed, assumptions, core_constructs, predictions, relation_to_prior_frameworks, empirical_support |
| `proof` | Proof / formal result | statement, assumptions, proof_technique, significance, generalizes_or_improves |
| `review` | Review / survey | scope, organization, consensus_points, controversies, open_questions, key_references |
| `opinion` | Opinion / perspective / commentary | thesis, arguments, evidence_cited, counterarguments_addressed, recommendations |

**(b) Type-directed summary.** The prompt is the primary type's `summary_instructions`, plus the fields listed in `secondary_fields` for each secondary type. For example, a `method` paper that is also `observation` gets a `data_availability` field. The input is the full text if it fits the model context. Otherwise it is a map-reduce: per-section notes, then the final summary. Every summary also gets a `tldr` (≤ 2 sentences) and a `contributions[]` list. Summaries are versioned, and editing a type's template marks existing summaries as stale. Re-summarizing stale papers is a manual bulk action, so costs stay visible.

**(c) Labelling.** For each label pool:
- The prompt contains the pool description and guidance, the paper's tldr, contributions, and abstract (title + abstract only for a paper without a PDF; such labels are redone from the full text once it is parsed), and the pool's labels. Large pools (> ~150 labels) send only the top-K labels by embedding similarity to the paper, plus the most frequent labels.
- The LLM returns `existing_labels[]` (with confidence and rationale) and `new_labels[]` (with name and description).
- **New-label dedup.** Each proposed label is embedded. If its cosine similarity to an existing label (or alias) exceeds 0.92, it maps to that label automatically. If similarity is between 0.80 and 0.92, a small LLM call decides whether the two are the same. Otherwise the label is created with `created_by = llm`.
- The UI shows a "recently created labels" feed and a merge tool (§9.5).

**Superseded by the 2026-12-14 follow-up round (migration 0022): no pools.** One `label_paper`
call per paper (prompt v2) labels it against the whole vocabulary with a budget of
`labels.labelling.max_labels_per_paper` (default 10, guidance in `labels.labelling.guidance`);
the candidates are the union of the top-K by similarity, the whole-word text matches, and the
top-K most used (all of them while the vocabulary has ≤ `labels.top_k` labels), and the dedup
runs against every non-merged label.

**(d) Citation-type classification** for every outgoing citation of this paper (B = this paper, A = cited):
- Input per edge: the citation context sentences from B, the section kind where each occurs (Methods → likely uses-method/uses-data), A's title, abstract, and type if known, and S2 intent as a hint.
- Calls are batched, with ~20 edges per call.
- Output per edge: `types[]` (multi-label), `confidence`, `rationale`.
- Edges with no context sentences (a reference that is never cited inline) are labelled `background` with low confidence and no LLM call.

Default citation types:

| key | B cites A because… |
|---|---|
| `uses_data` | B uses a dataset or resource produced by A |
| `uses_method` | B uses a method, tool, or software from A |
| `builds_on` | B extends or depends on A's framework, theory, or results |
| `compares_against` | A is a baseline or comparison point in B's evaluation |
| `supports` | B's results confirm or agree with A |
| `contradicts` | B disputes, fails to replicate, or refutes A |
| `background` | Same problem or general context, with no direct dependency |

**(e) Embeddings.** The paper embedding uses title + abstract + tldr. Chunk embeddings come from §6.4. The embedding model is configurable, and changing it triggers a background re-embed.

### 6.6 Auto-exploration

> **Superseded by sprint 6 (the library model, L1)**: there is no auto-exploration, no
> `min_depth`/`max_depth`, no `exploration_runs`, and no depth in the queue. References are never
> enqueued; the pipeline's last step `references` (renamed from `explore`) fetches only their
> metadata and abstract, and a reference is processed only when the user adds it to the library
> (`POST /papers/{id}/library`). The text below is the pre-sprint-6 design.

- When a paper reaches `exploring` with `min_depth < max_depth` (default **1** — the sprint-1 close decision, migration 0006; it used to be 2), the worker creates each referenced paper as a lightweight `queued` row (title/IDs from the reference list only) and adds a `queue_items` entry with depth `min_depth + 1`. Referenced papers that already exist only have their `min_depth` lowered, if the new path is shorter, and their queued item is re-prioritized. Nothing else happens to them until the dispatcher picks them.
- If a paper's `min_depth` decreases (for example, a user adds it explicitly, making it depth 0) and it is already `ready`, exploration re-runs for it.
- Exploration is backward only. A "show papers citing this" button fetches forward citations from S2 for display, without ingesting them unless the user clicks "add".
- Each `exploration_runs` row tracks discovered, queued, unexplored, ready, `needs_pdf`, and failed counts per seed, and the UI shows them as progress. `unexplored` counts the discovered reference stubs beyond the current max depth — they have no queue item and will not get one at that depth, so the progress bar is `(ready + needs_pdf + failed) / (discovered - unexplored)` and can reach 100% (added at the sprint-1 close; they used to be counted as `queued`, which could never drain).
- Expected volume: about 40 references per paper. With ~30–50% open-access coverage, a seed at the default depth 1 yields roughly 40 depth-1 papers (about 15–20 of them get a PDF and are processed). With `max_depth = 2`, those processed depth-1 papers lead to ~600–800 depth-2 papers, which are processed but not expanded.
- Throughput with concurrency 1: about 30–90 s per paper with a PDF (GROBID ~10 s, LLM steps ~20–60 s) and a few seconds for papers that end in `needs_pdf`. A seed at the default depth 1 therefore drains in minutes; at depth 2 it takes roughly **4–10 hours**. Seeds are prioritized (§6.7), so the papers you add yourself are always processed within minutes.
- An exploration run can be paused or cancelled from the UI. Cancelling sets its pending queue items to `cancelled`. The papers stay as unprocessed stubs, which can be re-enqueued later.

### 6.7 Processing queue and concurrency

The queue is a first-class domain object, not just an internal job table. The system always knows what it is going to do, in what order, roughly how long it will take, and roughly what it will cost.

**Dispatcher**
- A single dispatcher loop claims the next `queued` item with `SELECT … FOR UPDATE SKIP LOCKED`, ordered by `(priority DESC, depth ASC, enqueued_at ASC)`. It runs the whole pipeline for that paper, then claims the next item. [superseded: the claim order is now `priority DESC, enqueued_at ASC` — no depth]
- `queue_state.concurrency` defaults to **1**. It can be raised later without code changes, because claiming uses row locks.
- Within one paper, independent calls may still run in parallel (e.g. citation-classification batches, chunk embeddings). The cap applies to *papers*, not to HTTP calls.
- `queue_state.paused` stops claiming new items. The running item finishes its current step and then stops cleanly. Each step is idempotent, so a crashed or killed worker resumes from the paper's last completed step.

**Priorities** (higher first)

| Priority | Source |
|---|---|
| 100 | User-added paper (paste, upload, extension) |
| 90 | `resume_after_pdf` (a human just provided a PDF) |
| 80 | Manual reprocess requested from the UI |
| 50 | Bulk import entries |
| 50 − 10×depth | Exploration (depth 1 = 40, depth 2 = 30) | [superseded: removed with exploration]

Within equal priority, the order is breadth-first by depth and then FIFO, so depth-1 papers of all seeds finish before depth-2 papers start. [superseded: FIFO within equal priority] Users can move an item to the top — the UI calls this action **"Run next"** (bump) — or **drop** it; both the queue page and the paper page offer it.

**Parking.** A paper that ends in `needs_pdf` leaves the queue as `parked`. It is not retried automatically, and it re-enters only via `resume_after_pdf`. Failed items retry up to 3 times with backoff and then stay `failed` in the queue view with their error. A step may instead raise a **permanent** error (`PermanentStepError`, e.g. a publisher page that refuses automated access and has no confident title match): the item fails immediately — no attempt consumed, no backoff — because retrying cannot change the answer.

**Awareness and estimates.** The API and UI expose:
- the running item with `current_step` and elapsed time;
- counts by state, by exploration run, and by depth; [superseded: by state only — no exploration runs, no depth]
- **ETA**, computed as pending items × median duration per paper from `step_timings`, adjusted by the observed OA rate (papers that end in `needs_pdf` are cheap);
- **estimated remaining LLM cost**, computed as pending items × observed OA rate × median cost per processed paper from `llm_usage`. This is shown only; it never blocks;
- an ordered list of the next N items, with an audit trail of who enqueued what (user or which seed's exploration). [the audit trail is now user/system only]

**Other work.** Review page builds and bulk reprocessing of stale outputs run as Procrastinate jobs in a separate `maintenance` lane, also with concurrency 1; bulk reprocessing goes through `queue_items` (kind `reprocess`), so it obeys the same one-at-a-time rule. **Superseded**: there is no periodic global-graph-layout or re-embedding job — re-embedding is the admin backfill endpoint (`POST /admin/search/embeddings`) plus reprocessing; the worker's maintenance lane runs daily cache eviction, on-demand `review-build` jobs, and the optional periodic PDF re-search (T48, off by default). Chat is interactive and does not use the queue — **superseded by sprint 7**: chat is built (see §8 below and `docs/architecture.md` → "Chat"), and it indeed does not use the queue.

### 6.8 Live literature review pages

- **On request only** (changed at the sprint-3 close; the nightly build was removed). A label has no page until a user presses "Create review page" (a full build, with the cost estimate first); "Update now" integrates the papers labelled since `built_through`, and "Full rebuild" starts over.
- **Incremental update.** The input is the current `content_md` (which may include human edits), the summaries of new papers, typed citation edges among the label's papers, and the label description. The LLM returns the updated Markdown. The prompt asks it to integrate the new papers into the existing structure and to preserve existing content unless it is contradicted.
- **Full rebuild** runs on demand from the label page. **Superseded**: nothing builds automatically anymore — when the label's paper count has doubled since the last full build, a manual "Update now" is *upgraded* to a full rebuild (the rule still exists, only as a mode choice, `reviews/engine.py`). **Superseded**: for large labels, papers are clustered by greedy embedding similarity (`reviews/cluster.py`); Leiden on the label subgraph is deferred to the global-graph milestone.
- **Page structure (default):** Overview → Main threads/sub-problems → Methods landscape → Datasets & resources → Key results & points of disagreement (uses `supports`/`contradicts` edges) → Open questions → Timeline.
- **Citations** in the Markdown use `[@citation_key]` and render as hover cards linking to papers. Any key the LLM invents that does not exist is stripped and logged.
- **Editing.** Humans edit in a Markdown editor, and the last write wins. Every save, human or LLM, creates a `review_page_revisions` row, which gives history and a diff view.

## 7. Search

- **Full-text search:** a Postgres `tsvector` over title, abstract, authors, and summaries (paper level) and over chunks (passage level).
- **Semantic search:** pgvector HNSW indexes on paper and chunk embeddings.
- **Hybrid ranking:** reciprocal rank fusion of FTS and vector results.
- **Filters:** paper type, labels, citation type (for example, "papers that `uses_data` from X"), year, status, starred/read, added_by.
- **Results:** results are grouped by paper and show the matching passage with page number. Clicking a passage opens the reader at that page.

## 8. Chat with the library

> **Superseded by sprint 7 (chat as an agent harness)**: the code as built is documented in
> [`docs/architecture.md` → "Chat (the agent harness)"](architecture.md#chat-the-agent-harness). The
> original plan below stays for the record; the differences that matter:
> - The scope is **one paper or the whole library** — not a label or a manual selection (out of
>   scope for this sprint).
> - The model reaches the library **only through tools** (`search_library`, `get_paper`,
>   `get_outline`, `read_paper`, `get_references`, `get_citing`, `get_my_notes`,
>   `get_my_annotations`, `get_figures`, plus `propose_note` in the app only) — not the planned
>   `search_papers`/`get_citations`/`get_summary` trio; the same registry is projected over MCP
>   at `/api/v1/mcp`.
> - Citations are checked against the evidence the tools returned: `[@key, p. N]` links to the
>   reader at that page only when a tool returned that page (`verified`); a known paper's
>   unreturned page links to the paper marked "page not verified"; an unknown key is shown as an
>   unverified citation, never a link. Claims from the model's own knowledge go in a `> [!GENERAL]`
>   block, rendered as a "General knowledge, not from your papers" callout.
> - Answers stream over SSE as frames (`turn.started`, `text.delta`, `tool.started`/`finished`,
>   `proposal`, `citations`, `turn.done`/`turn.error`); the turn runs as a task in the API
>   process, re-attaches on reload, and Stop keeps the partial answer as `cancelled`.
> - Conversations are kept and listed per user (on `/chat` and in the side panel, a paper's
>   conversations on that paper), can be reopened, continued, renamed and deleted. The only write is
>   a note **proposal** the user confirms (or edits, then confirms) — `propose_note` is not exposed
>   over MCP.

(Original plan below, superseded as marked.)

- The scope is the whole library, a label, or a manual selection. [superseded: one paper or the library]
- Retrieval uses hybrid search over chunks and summaries within the scope. Answers stream over SSE.
  [superseded: retrieval is a tool (`search_library`), not an implicit pre-step; answers stream as SSE frames]
- Answers must cite `[@citation_key, p. N]`, and citations link to the reader at that page.
  [superseded: citations are verified against the tools' evidence first — see above]
- Chat also has tool calls for structured questions, which the LLM can invoke via function calling:
  - `search_papers(filters)` [superseded: `search_library` with bounded, paginated passages]
  - `get_citations(paper, types, direction)` [superseded: `get_references` / `get_citing`]
  - `get_summary(paper)` [superseded: `get_paper` (record, TL;DR, labels) and `read_paper`]
- Sessions are private to each user. [built as planned: conversations are per user, plus the side
  panel + `/chat` page, and the same tools over MCP]

## 9. Frontend

### 9.1 Main views

```
├── Library          table/list, filters (type, label, status, year), bulk actions
├── Paper            metadata, artifacts, summary (type-specific layout), labels,
│                    references/cited-by with citation types, local graph, notes
├── Reader           PDF.js viewer, shared annotations sidebar, "chat about this paper"
├── Graph            local (Cytoscape) and global (Sigma) modes
├── Labels           one vocabulary → labels → live review page (view/edit/history)   (pools superseded by 0022)
├── Search           hybrid search
├── Queue            running item + current step, upcoming items, pause/resume,   (chat: built by sprint 7, see §8 above — interactive, not queued)
│                    bump/drop, per-exploration-run progress, ETA, est. cost  [exploration-run progress superseded by sprint 6]
├── Inbox            Needs-PDF queue, failed jobs, recently created labels
└── Admin            users/invites, taxonomies (paper types, citation types),
                     prompt templates, model-per-task config, schedules, usage dashboard
```

### 9.2 Graph visualization

- **Local mode (Cytoscape.js, ≤ ~5k nodes).** Shows the ego graph of a paper (N hops), the subgraph of a label, or a search result set.
  - Node color = primary paper type; node size = in-library citation count; dashed border = `needs_pdf`.
  - Edge color/style = citation type, with a filter toggle per type.
  - Layouts: fcose (force-directed), plus a "dagre by year" layout that places the citation DAG on a timeline.
  - Clicking a node opens a side panel with the tldr.
- **Global mode (Sigma.js + graphology, WebGL, up to ~100k nodes).** **Not built yet** — only the local Cytoscape view exists (`GET /graph/local`, layouts `fcose` and a by-year lane layout).
  - The layout is precomputed server-side by a periodic job, using igraph's DrL or a ForceAtlas2 implementation, and stored in `graph_layout(paper_id, x, y, community)`.
  - Communities come from Leiden and are colored by community or by label.
  - Zooming into a region can open it in local mode.
- Graph data endpoints return compact JSON with node and edge arrays. The global graph is cached and served gzip-compressed.

### 9.3 Reader and annotations

- PDF.js renders the PDF, via `react-pdf-highlighter` or an equivalent.
- Annotations store page + rects in PDF coordinates + the quoted text. They are visible to the whole team, with author and color.
- Annotations are indexed for search and can be included in chat context.

### 9.4 Real-time updates

The API exposes an SSE stream of job and status events (paper status changes, exploration progress, review page rebuilt). [the exploration_run event is removed by sprint 6] TanStack Query invalidates caches from these events.

### 9.5 Label management

~~Pools hold labels~~ **Superseded (0022): one vocabulary holds the labels**, shown with counts, descriptions, and the creator (llm/user).
- **Merge** label X into Y:
  - Repoints `paper_labels` to Y.
  - Adds X's name as an alias of Y.
  - Sets `X.merged_into = Y`.
  - Concatenates X's review page into Y's revision history and marks Y for rebuild at the next scheduled run.
- **Rename** keeps the old name as an alias.
- **Split** is not supported in v1. Instead, create the new label and re-run labelling for the pool on the selected papers. **Superseded (0022):** re-run labelling via `POST /labelling/label-papers` (no pool).

## 10. Export

**Not built yet.** (Planned: BibTeX/BibLaTeX/CSL-JSON/RIS for a selection, a label or the whole
library; stable citation keys; token-protected live .bib URLs.)

- Exports BibTeX, BibLaTeX, CSL-JSON, and RIS for a selection, a label, or the whole library.
- Citation keys are stable: `authorYearFirstword`, de-duplicated with suffixes, and editable.
- **Live .bib URL** per label or collection. The URL is token-protected, which makes it usable as an Overleaf "import from URL" source that stays in sync.

## 11. API (sketch)

REST under `/api/v1`. The OpenAPI schema is generated by FastAPI, and the TS client is generated with `openapi-typescript`.

```
POST   /papers                      {identifier | url}       → seed [superseded by sprint 6: adds the paper to the library; POST /papers/{id}/library replaces POST /papers/{id}/seed]
POST   /papers/upload               multipart PDF
POST   /imports                     BibTeX/RIS/Zotero file   → import job   (not built yet)
GET    /papers?filters…             list/search
GET    /papers/{id}                 detail (+summary, labels, artifacts)
PATCH  /papers/{id}                 human overrides (type, labels, metadata)
POST   /papers/{id}/pdf             attach PDF (resumes needs_pdf)
POST   /papers/{id}/reprocess       {steps[]}
GET    /papers/{id}/citations?direction=out|in&types=…
PATCH  /citations/{id}              human citation-type override
GET    /graph/local?center=…&hops=… | ?label=…
GET    /graph/global
GET    /label-pools, /labels, POST /labels/{id}/merge, PATCH /labels/{id}   -- SUPERSEDED (0022): /label-pools* removed; GET /labels (q/sort/pagination), GET|PATCH /labelling, POST /labelling/label-papers
GET    /labels/{id}/review, PUT /labels/{id}/review, GET /labels/{id}/review/revisions
POST   /labels/{id}/review/rebuild
GET    /search?q=…&mode=hybrid
POST   /chat/sessions, POST /chat/sessions/{id}/messages (SSE)   [superseded by sprint 7: the /chat routes of §8 above]
GET    /annotations?paper=…, POST/PATCH/DELETE /annotations
GET    /export?format=bibtex&label=…   (not built yet)
GET    /queue                       state, running item, counts, ETA, est. cost, next N items
POST   /queue/pause, /queue/resume
PATCH  /queue/items/{id}            {priority} (bump) | {state: cancelled} (drop)
POST   /exploration-runs/{id}/pause | /resume | /cancel  [removed by sprint 6]
GET    /events                      SSE
/admin/…                            users, invites, taxonomies, prompts, settings, usage
```

## 12. LLM layer

- **LiteLLM** provides the provider-agnostic interface. `settings.models` maps each task (`classify_type`, `summarize`, `label`, `dedup_label`, `classify_citations`, `extract_artifacts`, `review_update`, `review_rebuild`, `chat`, `embed`) to a model, so cheap models can handle classification and strong models handle summaries and reviews.
- **Prompts** live in `prompt_templates` and are versioned. Taxonomy rows (paper types, citation types, pools) are rendered into prompts. Every output stores the template version. (Pools superseded by 0022.)
- **Structured outputs:** responses are validated against Pydantic models. A failed validation triggers one repair retry, then the step is marked failed.
- **Caching:** results are keyed by `(task, model, prompt_version, input_hash)` to avoid repeat cost on retries and reprocessing.
- **Usage tracking:** every call writes `llm_usage`. Cost uses LiteLLM's price table, and the admin dashboard shows usage per task, model, and day. Usage is never blocked.
- **Concurrency:** papers are processed one at a time (§6.7). Within a paper, a per-provider semaphore caps parallel LLM calls (default 4).

## 13. Auth and security

- Local accounts store passwords as argon2id hashes. Sessions use HTTP-only cookies — marked `Secure` exactly when the request reached paperz over HTTPS (behind the reverse proxy the API trusts `X-Forwarded-Proto`, so the browser's scheme decides) — with CSRF protection on mutating requests.
- The first user to sign up becomes admin. After that, signup requires an invite link.
- Personal API tokens (hashed) are used by the browser extension and the live .bib URLs.
- Uploaded PDFs are only served to authenticated users.
- Assumption: **Unpaywall** is used only as an OA PDF locator, even though it wasn't in the chosen metadata sources. It needs a contact email in settings.

### 13.1 Semantic Scholar API license obligations

Source: [S2 API License Agreement](https://www.semanticscholar.org/product/api/license), last updated May 17, 2023.

| License clause | Design consequence |
|---|---|
| §1.1: the API key must not be disclosed beyond the licensee's authorized users | The key lives only in server-side settings (env var / secret). It is never sent to the browser or extension, never logged, never committed to the repo, and shown masked in the admin UI. Any other deployment of paperz must use its own key. |
| §2: S2 Data is governed by its own licenses ("such as CC BY-NC or ODC-BY") and by third-party content licenses | Track which source supplied each stored field (`papers.field_sources`, `artifacts.source`, `citations.sources`), so S2-derived data can be identified, attributed, or removed if needed. paperz is a personal, non-commercial project (§17, Q7), which is compatible with CC BY-NC data. |
| §3: AI2 uses the data we send in API calls | Our lookups reveal the contents of the team's library to AI2. Accepted, but documented for users. |
| §4: attribution to "Semantic Scholar" for S2 contributions, and citation of *The Semantic Scholar Open Data Platform* in scientific publications that use API results | The app footer and About page include "Paper data from Semantic Scholar". The paper page shows each field's source with a link to the S2 paper page. S2 logos/marks are not used. |
| §5.1, §6.6: do not exceed or circumvent rate limits; keep request volume reasonable | One shared rate limiter for all processes (§6.2), exponential backoff with jitter, and a circuit breaker. **No fallback to unauthenticated requests when a key is configured, and no use of multiple keys**: either would count as circumventing the limits. |
| §5: access is "at will" and can be suspended or terminated | S2 is a single point of failure for references. Crossref (references by DOI) is the fallback, so the pipeline degrades instead of stopping. |
| §6.1: do not repackage, distribute, or sublicense the API | paperz's own API and exports serve only the team's authenticated users. It must not act as a public proxy for S2 data. Offering paperz as a hosted service to other organizations would need separate permission from AI2. |

### 13.2 Other source terms

| Source | Obligation | Design consequence |
|---|---|---|
| arXiv API | At most 1 request every 3 seconds; acknowledgement "Thank you to arXiv for use of its open access interoperability." | arXiv limiter set to 1 request per 3 s. The acknowledgement goes in the footer/About page next to the S2 attribution. |
| Crossref | Polite pool: include a `mailto` contact | Contact email in settings, sent as `mailto` and in the User-Agent. |
| Unpaywall | `email` parameter required on every request | Same contact email. |
| NCBI E-utilities | `tool` and `email` parameters; 3 requests/s without a key, 10 with one | `tool=paperz` + contact email. Optional NCBI API key in settings. |
| Europe PMC REST API | Used for the PMC open-access PDF lookup instead of NCBI's `oa.fcgi`, which T3 found retired. No key required. **Terms of use not yet reviewed.** | Shares the NCBI rate limit. Review the Europe PMC terms before relying on it beyond personal use. |

## 14. Risks and open issues

| Risk | Impact | Mitigation / note |
|---|---|---|
| Depth 2 × bulk imports | A 500-paper Zotero import could discover hundreds of thousands of papers. | Concurrency 1 bounds the *rate* of spend, and the queue view shows ETA and estimated cost, with pause/cancel per run. An **estimate is shown before an import runs**, and the import dialog offers a per-import depth override. Default stays at 1. |
| Throughput | With one paper at a time, a seed at depth 2 takes hours, and a large import could take weeks to drain. | Seeds and resumed papers are prioritized, so interactive use stays responsive. Concurrency can be raised in settings. |
| Fully paused no-PDF papers | References of paywalled papers are never fetched, so the graph has holes behind them. | "Needs PDF" queue sorted by impact; the browser extension uploads PDFs. A later option could add metadata-only expansion for paused papers. |
| S2 rate limits and terms | Without a key, S2 rate limits are shared and unpredictable. Exceeding or circumventing the limits can get access suspended (license §5.1). | An S2 API key is configured in settings. Global rate limiter, backoff, circuit breaker, response cache. No keyless fallback. See §13.1. |
| S2 data licensing | Some S2 data is licensed CC BY-NC. paperz is non-commercial (§17, Q7), so this is compatible today. It becomes a problem only if paperz is ever used commercially or offered to others. | Per-field provenance stays in place, so S2-derived fields can be swapped for Crossref/arXiv/PubMed data if the use case changes. |
| Label sprawl | The LLM can always create labels. | Embedding + LLM dedup, aliases, merge tool, "recent labels" feed. Per-pool `max_labels_per_paper`. **Superseded (0022): one vocabulary, `labels.labelling.max_labels_per_paper`, global dedup.** |
| Last-write-wins review pages | A scheduled LLM update can rewrite recent human edits, and two humans editing concurrently can overwrite each other. | The prompt tells the LLM to preserve existing content. Revisions give undo. Can be upgraded to pinned sections later. |
| Citation context quality | GROBID misses some inline citations, especially in numeric styles with ranges. | Combine GROBID with S2 contexts. Edges without context default to `background` with low confidence. |
| Taxonomy edits | Changing citation or paper types makes old classifications stale. | Version taxonomies. Mark outputs stale and re-run them through an explicit bulk action. |
| Copyright | Uploaded paywalled PDFs are shared with the team. | Access limited to authenticated users. The team is responsible for its own usage. |
| LLM hallucinated citations in review pages | Broken or fake references. | Keys are validated against the label's papers and invalid keys are stripped. |

## 15. Repository layout

**Superseded**: the tree below is the plan. The actual layout (and the extra packages that grew:
`queue/`, `parsing/`, `annotations/`, `notes/`, `references/`, `library/`, `admin/`, `contracts/`,
`devtools/`) is documented in [`docs/architecture.md`](architecture.md). `chat/` (the agent
harness and its tool registry, not RAG) and `mcp/` (the MCP server) were added by sprint 7 (see
§8 above); the `importers/`, `export/`, `jobs/` packages and `extension/` do not exist yet; the
Procrastinate app lives in `worker.py` + `reviews/jobs.py`, and the graph is local-only
(`graph/local.py`).

```
paperz/
├── docker-compose.yml
├── backend/
│   ├── pyproject.toml              (uv)
│   ├── alembic/
│   └── paperz/
│       ├── api/                    FastAPI routers, auth, SSE
│       ├── core/                   settings, db session, blob store, rate limiter
│       ├── models/                 SQLAlchemy models
│       ├── schemas/                Pydantic I/O + LLM output schemas
│       ├── sources/                semantic_scholar, crossref, arxiv, biorxiv, pubmed, unpaywall
│       ├── pipeline/               resolve, pdf_fetch, parse (grobid), artifacts, analyze, explore
│       ├── llm/                    litellm wrapper, prompts, tasks, usage tracking
│       ├── labels/                 labelling, dedup, merge
│       ├── reviews/                review page update/rebuild
│       ├── search/                 hybrid search
│       ├── chat/                   RAG + tools
│       ├── graph/                  local graph queries, global layout job
│       ├── importers/              bibtex, ris, zotero
│       ├── export/                 bibtex, csl, ris
│       └── jobs/                   procrastinate app, task registration, schedules
│   └── tests/
├── frontend/
│   ├── package.json                (pnpm)
│   └── src/
│       ├── api/                    generated client
│       ├── routes/                 library, paper, reader, graph, labels, search, chat, inbox, admin
│       ├── components/
│       └── graph/                  cytoscape + sigma views
├── extension/                      MV3 browser extension
└── docs/
    └── design.md
```

## 16. Milestones

**Status (2026-12-09, updated 2026-12-16):** milestones 1–5 are built (chat of milestone 5 by
sprint 7, see §8 above), plus the sprint-5 interface redesign; milestones 6
(capture/export/extension) and 7 (global graph) are not started.

1. **Foundation.** Compose stack, auth, papers CRUD, DOI/arXiv/URL ingestion, S2/Crossref/arXiv resolution, OA PDF fetch, blob store, library UI.
2. **Parsing, queue and graph.** GROBID parsing, citation contexts, paper queue + dispatcher + queue view, reference exploration (default depth 1), Needs-PDF inbox, local graph view.
3. **LLM analysis.** LiteLLM layer, paper-type classification, type-directed summaries, citation-type classification, admin taxonomy/prompt editing, usage dashboard.
4. **Labels and reviews.** Pools, auto-labelling with dedup, merge tool, scheduled review pages with revisions. (Pools superseded by 0022: one vocabulary, one call per paper.)
5. **Reading and search.** PDF reader + annotations, hybrid search, chat.
6. **Capture and export.** BibTeX/Zotero import, BibTeX/CSL/RIS export, live .bib URLs, browser extension.
7. **Scale.** Global WebGL graph with server-side layout and communities, performance work.

## 17. Open questions

1. ~~**Review page schedule.**~~ Resolved (sprint 3 close): **no schedule**. Pages are opt-in and built or updated only when a user asks (the first live nightly run wrote 44 pages nobody asked for).
2. **Embedding model.** Should it be a hosted API (e.g. `mistral-embed`, `text-embedding-3-small`) or local (e.g. `bge-m3`)? This affects whether a GPU or extra container is needed.
3. ~~**Human overrides vs. re-processing.**~~ Resolved (sprint 2): human-set types, labels, and citation types are never overwritten; a label a human removed is never re-added by the LLM.
4. ~~**Default label pools.**~~ Resolved (sprint 3): paperz **starts with no pools**; the user creates them. **Superseded (0022): pools removed entirely.**
5. **Unpaywall.** Is it acceptable as the OA locator (§13)?
6. ~~**Domain focus.**~~ Resolved: **mixed** (ML/CS, biology, physics/math). All artifact patterns are enabled (GEO/SRA/PDB/ArrayExpress, Zenodo/Figshare/Dryad/OSF, GitHub/GitLab/HuggingFace). Source order follows the identifiers a paper has (an arXiv ID tries arXiv first, a PMID tries PubMed/PMC first, a bioRxiv DOI tries bioRxiv first), then the §6.3 order.
7. ~~**Commercial or non-commercial use.**~~ Resolved: paperz is a personal, non-commercial project. S2 data, including CC BY-NC data, may be stored and fed to LLMs for the team's own use (§13.1). Revisit if this ever changes.
