# paperz UI inventory (as of 2026-12-07)

Everything the current interface shows or lets the user do, screen by screen. Each item has an ID;
the "information map" slide of every proposal maps each ID to its new location and the number of
clicks from the place you would naturally start (the library, or the paper page for paper-level
items). Nothing on this list may be dropped by a proposal.

Read from: `frontend/src/router.tsx`, `frontend/src/routes/**`, `frontend/src/components/**`,
`backend/paperz/schemas/{papers,analysis,…}.py`, `backend/paperz/contracts/domain.py`,
`docs/design.md` §9.

Scale of the live library (sample of 2026-12-07): 452 resolved papers shown in the library, 10,195
papers in total (stubs included), 19,740 citations, 111 labels in 3 pools (Topics, Methods,
My labels), 7 paper types, 7 citation types.

## Not in the product (do not design for it)

Designed in `docs/design.md` but not built in the frontend: chat with the library, BibTeX / CSL
export and live `.bib` URLs, the global WebGL (Sigma) graph, saved collections, bulk actions in
the library. A proposal may suggest one as an explicitly labelled **new** idea, never show it as
existing.

Also: there is a `.dark` token set in `frontend/src/index.css` but **no theme switch** anywhere
(guideline 2 gap), and no command palette.

---

## G — Global shell

| ID | Item |
|---|---|
| G1 | Main navigation: Library, Search, Queue, Needs PDF, Graph, Labels, Settings (left sidebar, 224 px) |
| G2 | Admin section of the navigation, admins only: Taxonomy, Prompts, Models, Usage, Label pools |
| G3 | Global search box in the header: `/` focuses it from anywhere, Enter goes to `/search?q=…`; on `/search` it mirrors the page query |
| G4 | User menu: signed-in name and role, Account (→ settings), Log out |
| G5 | Attribution footer "Paper data from Semantic Scholar …" with source links (S2 licence obligation, design §13.1: must stay visible) |
| G6 | Live updates over SSE: paper status, queue items and steps, analysis sub-steps, labels created, review pages rebuilt, annotations changed; no reload or polling |
| G7 | Loading skeletons, empty states and error alerts with retry on every data view |

## AU — Authentication (chrome-less layout)

| ID | Item |
|---|---|
| AU1 | Login (`/login`): email + password; forwards to setup while no admin exists |
| AU2 | First-admin setup (`/setup`) |
| AU3 | Accept invite / sign up (`/invite/:token`); invalid, used or expired token states |

## L — Library (`/library`)

| ID | Item |
|---|---|
| L1 | "Add paper" dialog: paste a DOI, arXiv ID, bioRxiv / PubMed URL…; answers "added" or "already in the library", links to the paper page |
| L2 | Free-form search box (title, author, year, label), debounced |
| L3 | Origin filter: All papers / Seeds (added by you) / Explored references. Since F1 the library shows Seeds by default (the pill always shows its value) |
| L4 | Type filter: All types / each paper type / Not classified |
| L5 | Label filter: one combobox over the labels of every active pool, matches names and aliases, shows the pool name |
| L6 | Year range (from / to) |
| L7 | Filter state in the URL (a filtered view is linkable) |
| L8 | Row: title (link to paper page) |
| L9 | Row: first author |
| L10 | Row: year, venue |
| L11 | Row: paper type badge + "analysis stale" indicator |
| L12 | Row: label chips coloured by pool, truncated "+N", the filtered label always first |
| L13 | Row: paper status badge (queued, resolving, pdf_search, needs_pdf, parsing, analyzing, exploring, ready, failed) |
| L14 | Row: PDF indicator |
| L15 | Row: origin (seed / explored · depth N) |
| L16 | Row: added date |
| L17 | Cursor pagination ("Load more") |
| L18 | Rows refresh live while papers are processed |

Scope: the list shows resolved papers only (452 of 10,195); stubs appear only through references.

## NP — Needs PDF (`/needs-pdf`)

| ID | Item |
|---|---|
| NP1 | Papers parked in `needs_pdf`, most-cited first: title, first author, year, cited by (in library), status, last searched (relative), added |
| NP2 | Per-row "Upload PDF" with progress, success note (paper resumes) and error |
| NP3 | Per-row "Re-search" (open-access PDF search again) |
| NP4 | "Search all again" with a confirm stating the count and that a found PDF triggers the paid analysis |

## P — Paper page (`/papers/:id`)

Header and metadata

| ID | Item |
|---|---|
| P1 | Title |
| P2 | Authors, full list (BERT: 6, Freehand: 10, some library papers: 368) |
| P3 | Year, venue, publication date |
| P4 | Citation key (e.g. `devlin2019bert`) |
| P5 | Origin: seed, or explored · depth N |
| P6 | "Discovered from" link to the citing paper (explored papers) |
| P7 | Added (date-time) and last updated |
| P8 | Per-field source hints (Semantic Scholar, Crossref, arXiv, …) on title, year, venue, date, abstract |
| P9 | Paper status badge |
| P10 | PDF status badge (unknown, searching, found, not found, uploaded) |
| P11 | "Read" button (when a PDF is stored) → reader |
| P12 | "Open in graph" (ego graph centred on the paper) |
| P13 | Reprocess menu: everything, or one step: Resolve metadata, Search PDF, Parse (GROBID), Analyze (LLM), Explore references; 409 when an item is already open |
| P14 | External identifiers: DOI, arXiv, PubMed / PMCID, Semantic Scholar page |

Analysis

| ID | Item |
|---|---|
| P15 | Paper type: badge (primary), secondary types, confidence, rationale (tooltip), "from abstract" hint, human override select, "LLM suggests X" while overridden |
| P16 | Analysis status (not analyzed, analyzing, done, stale, failed) and live sub-step progress: classify type → summarize → label → check references → classify citations → extract artifacts → embed |
| P17 | Per-output staleness markers next to each section (type, summary, labels, citation types, artifacts, embeddings, reference checks) with the reason (prompt / taxonomy / model / inputs changed); "N of M outputs out of date" + "Re-run analysis" |
| P18 | Summary: TL;DR (prominent) |
| P19 | Summary: contributions (list) |
| P20 | Summary: type-specific fields in schema order (method papers: problem, prior limitations, key idea, approach, evaluation {metrics, datasets, baselines}, results, limitations, code availability); "Not reported" for empty fields; summary model / prompt version |
| P21 | Abstract (with source hint) |

Labels, notes, artifacts, annotations

| ID | Item |
|---|---|
| P22 | Labels grouped by pool; each chip shows source (LLM / you) |
| P23 | Label chip tooltip: confidence and rationale; "from abstract" hint |
| P24 | Remove a label (× with undo toast); labels a human removed stay as "removed (LLM suggested)" with re-add |
| P25 | Add label per pool: search existing (name or alias) or create new; manual pools ("My labels") show no LLM markers |
| P26 | Human notes: private Markdown note, view / edit (Write / Preview), Save / Cancel, ⌘↵, character counter, discard confirm, "Saved <time>" |
| P27 | Artifacts grouped by kind: PDF, landing pages, datasets, code, supplementary, other; stored files downloadable; staleness marker |
| P28 | PDF upload on the paper page |
| P29 | Annotations section: "Annotations (N)" by page, each linking into the reader at that annotation |

Processing

| ID | Item |
|---|---|
| P30 | Queue status strip: "Queued — position N", "Processing — step X (sub-step)", "Waiting for a PDF", "Failed: <error>" |
| P31 | Queue status panel: state, current step, position, priority, depth, attempts, enqueued / started at, last error; "Run next"; "Retry" for failed items |

Citations

| ID | Item |
|---|---|
| P32 | References (outgoing): count; each row: title (display title), authors · year · venue, link to paper page (library) or status (stub) |
| P33 | Citation-type chips per reference (Uses data / resource, Uses method / tool, Builds on, Compares against, Supports, Contradicts, Background), coloured like the graph edges |
| P34 | Citation-type human override popover; muted "LLM suggests …" chips while overridden |
| P35 | Citation contexts: the in-text sentences in a hover card with section kind and "p. N" linking to the reader with the sentence flashed |
| P36 | Unresolved references: raw title as written, muted "unresolved" badge (tooltip: not found in Semantic Scholar or Crossref), link to the raw URL or a Google Scholar search, "show raw" toggle with the full raw string |
| P37 | Cited by (in this library): same rows, chips and contexts |
| P38 | "Search papers citing this" → `/search?cites=<id>` |
| P39 | Loading skeleton, "Paper not found", load error |

## R — Reader (`/papers/:id/read`)

| ID | Item |
|---|---|
| R1 | PDF viewer, continuous vertical scroll, only pages ±2 around the viewport rendered |
| R2 | Zoom out / in / fit width, zoom %, keys `+` / `-`, anchored zoom |
| R3 | Current page, jump-to-page input, page count |
| R4 | Outline (table of contents) panel toggle |
| R5 | Deep links: `?page=N`, `?page=N&q=…` (passage flash), `?annotation=<id>` |
| R6 | No-PDF state (why, links to Needs PDF and upload) and load error with download link |
| R7 | Selection popover: colour swatches, "Highlight", "Add note" (Markdown, counter), Escape cancels |
| R8 | Highlights drawn over the text, handle with hover tooltip (author + note preview), selected ring, flash pulse |
| R9 | Annotation sidebar: by page, colour, quote, note, author, relative time; click scrolls + flashes; author can edit colour / note and delete (confirm); others read-only; "On another PDF" group |
| R10 | Way back to the paper page |

## S — Search (`/search`)

| ID | Item |
|---|---|
| S1 | Query box (debounced, URL state), syntax help when empty ("phrase", -term, or, prefix*) |
| S2 | Mode: Hybrid / Text / Meaning |
| S3 | Scope: "Include references" (beyond the library) |
| S4 | Filters: type, pool → label, year range, status |
| S5 | "Citing: <title>" chip (from P38), removable, with a citation-type select |
| S6 | Result card: title, authors (3 + et al.), year, type badge, label chips, "matched by" badges (text / meaning) |
| S7 | Passages under a result: PDF chunk (page range, snippet with `<mark>`) → reader at the page with flash; annotation (author + colour) → reader at the annotation |
| S8 | States: skeletons, empty, "degraded" notice (meaning part unavailable), 503 for Meaning with "switch to Hybrid", error with retry; pagination |

## GR — Graph (`/graph`)

| ID | Item |
|---|---|
| GR1 | Ego mode: centred paper (`?center=`), 1 or 2 hops, centred node unmistakable |
| GR2 | Whole-library mode |
| GR3 | Layout: force (fcose) / by year (one lane per year) |
| GR4 | Edge colour = citation type; per-type toggles double as the edge legend |
| GR5 | Highlight label (pool → label): other nodes dimmed; clear |
| GR6 | Node legend: colour = primary type, size = in-library citations, dashed = needs PDF |
| GR7 | Node side panel: title, year, type, in-library citation count, authors (3 + et al.), TL;DR; "Open paper", "Center graph here", close |

## LB — Labels and review pages (`/labels`, `/labels/:id`)

| ID | Item |
|---|---|
| LB1 | Labels view: pools → labels with paper count, creator (LLM / user), aliases, description; manual pools first with a "manual" badge |
| LB2 | Filter box (name, aliases, description) |
| LB3 | "Recently created labels" feed (LLM-created highlighted, with the paper that created them) |
| LB4 | Dialogs: create label, rename / describe (old name kept as alias), merge X into Y |
| LB5 | Empty state (no pools; admins get a link to Label pools) |
| LB6 | Label page header: name, pool, aliases, paper count, creator |
| LB7 | Review page: "Create review page" (cost estimate confirm) when none; rendered Markdown with `[@key]` citation hover cards; "Update now" (incremental) with pending-papers count; "Full rebuild" (estimate) |
| LB8 | Review editor: Markdown with preview, warning when a newer version arrived while editing |
| LB9 | Revision history: author, trigger, model, time; diff against current; Restore |
| LB10 | The label's papers: title, type, year, source (LLM / you), confidence, basis |

## Q — Queue and exploration (`/queue`)

| ID | Item |
|---|---|
| Q1 | Queue paused banner (+ reason); Pause (optional reason) / Resume |
| Q2 | Running now: paper, current step, elapsed time ticking |
| Q3 | Overview: counts by state and by depth, ETA, estimated remaining LLM cost, concurrency |
| Q4 | Paused sources (open circuit breakers) |
| Q5 | Up next (≤ 50): paper, kind, state, priority, depth, enqueued by / at; "Run next", "Drop"; failed rows show the error + "Retry"; explanation when empty |
| Q6 | Exploration runs: one per seed, counts, progress bar, pause / resume / cancel |

## AD — Admin (admins only)

| ID | Item |
|---|---|
| AD1 | Taxonomy: paper types / citation types tabs, active version per key, editor, save → new version, version history with diff, activate an older version |
| AD2 | Prompts: active template per LLM task (classify type, summarize, section notes, classify citations, extract artifacts, label, label dedup, review, check references), system + user Jinja2 editors, template variables, versions, diff, activate |
| AD3 | Models: LiteLLM model id per task, warnings from the API |
| AD4 | Bulk reprocess: filter, cost estimate before confirm, enqueued count |
| AD5 | Usage: calls, input / output tokens and cost by task, model and day; totals; date range; group by |
| AD6 | Label pools: table (name, labels, max per paper, version, status); create / edit (auto-label switch, description, guidance, stale warning), archive, "Label existing papers" with an estimate |
| AD7 | Review status card: last run, cost, labels pending an update |

## ST — Settings (`/settings`)

| ID | Item |
|---|---|
| ST1 | Account: name, email, role, created |
| ST2 | Personal API tokens (browser extension): create (shown once), list by prefix, revoke |
| ST3 | Invites (admin): create link (shown once), list, revoke |
| ST4 | Users (admin): everyone with access |

---

## Observations that drive the redesign

- The paper page stacks **14 full-width cards** in a fixed order (identifiers, analysis, summary,
  labels, notes, artifacts, annotations, abstract, queue panel, references, cited-by). BERT's
  summary alone is ~5,000 characters; references are 63 rows; cited-by 49. The essentials (what
  it is, TL;DR, labels, Read) are not visually separated from bookkeeping (queue panel,
  identifiers, per-field sources).
- Status is shown three times on the paper page (status badge, queue strip, queue panel) and
  staleness in up to seven places; one compact "health" surface would do.
- The library table has 10 columns; the scan path (title → type → labels) competes with status,
  PDF, origin and added date that only matter occasionally.
- Navigation mixes daily destinations (Library, Search, Labels, Graph) with maintenance (Queue,
  Needs PDF) and administration in one flat list.
- No theme switch, no keyboard-first navigation beyond `/`, no narrow-window layout.
