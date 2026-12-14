/**
 * The label vocabulary (one flat list) and the label pages, review status and labelling
 * settings. Labels come from the real sample; their ids are stable so library rows and papers
 * can point at them (`labelByName`).
 *
 * The label pages (slide 09): "Explicit Dynamics" (the slide's label, its five real
 * sample papers) has a long review (six sections, illustrative prose) citing them by key, two
 * papers pending, four revisions with a change summary and diffable contents; "Agent Harness"
 * and "AI Benchmark" have short, up-to-date reviews; "Neural Operator" needs a full rebuild; every
 * other label has no review yet. The recent feed names the papers that created two labels.
 * `scheduleReviewBuild` puts a review build in flight (or failed) for the live-status shots.
 *
 * This module stays a leaf (sample data only): `library.ts`, `papers.ts` and others import it.
 */

import type { components } from "../../../src/api/schema.d.ts";
import type { Action } from "../lib/actions.ts";
import { daysAgo, get, NOW, post, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { LABEL_NAMES, LIBRARY_ROWS, PAPER_TYPES } from "./sample-data.ts";

type LabelOut = components["schemas"]["LabelOut"];
type LabellingStatus = components["schemas"]["LabellingStatus"];
type LabeledPaperOut = components["schemas"]["LabeledPaperOut"];
type PaperListItem = components["schemas"]["PaperListItem"];
type PaperStatus = components["schemas"]["PaperStatus"];
type PdfStatus = components["schemas"]["PdfStatus"];
type ReviewPageOut = components["schemas"]["ReviewPageOut"];
type ReviewRevisionOut = components["schemas"]["ReviewRevisionOut"];

/** Every label name of the sample and of the library rows, in the vocabulary. */
function buildLabels(): LabelOut[] {
  const byName = new Map<string, LabelOut>();
  const add = (name: string): void => {
    if (byName.has(name)) return;
    byName.set(name, {
      id: uuid(0x1b, byName.size + 1),
      name,
      aliases: [],
      created_by: name === "AI Benchmark" ? "user" : "llm",
      created_at: daysAgo(30 - (byName.size % 20)),
      updated_at: daysAgo(1),
      paper_count: 0,
    });
  };
  LABEL_NAMES.forEach(add);
  for (const row of LIBRARY_ROWS) for (const name of row[9]) add(name);
  for (const row of LIBRARY_ROWS) {
    for (const name of row[9]) {
      const label = byName.get(name);
      if (label !== undefined) label.paper_count = (label.paper_count ?? 0) + 1;
    }
  }
  return [...byName.values()];
}

export const LABELS: LabelOut[] = buildLabels();

export function labelByName(name: string): LabelOut {
  const label = LABELS.find((candidate) => candidate.name === name);
  if (label === undefined) throw new Error(`fixture label not found: ${name}`);
  return label;
}

// --------------------------------------------------------------------------- label pages

/** The library's paper id of a sample row (the same as `library.ts`, which this leaf cannot import). */
const rowPaperId = (index: number) => uuid(0xb0, index + 1);
/** `papers.ts`'s Freehand id. */
const FREEHAND_PAPER_ID = uuid(0xd0, 2);

const typeName = (key: string): string => PAPER_TYPES.find((type) => type.key === key)?.name ?? key;

/** The backend's `surnameYearFirstword` key (`pipeline/citation_keys.py`, without stopwords). */
function citationKey(authors: string[], year: number | null, title: string): string {
  const surname = (authors[0] ?? "anon").split(/\s+/).pop()!.normalize("NFKD").replace(/[^a-zA-Z0-9]/g, "").toLowerCase();
  const word = title.toLowerCase().split(/[^a-z0-9]+/).find((w) => w !== "" && !["a", "an", "the", "on", "of"].includes(w)) ?? "paper";
  return `${surname}${year ?? "nd"}${word}`;
}

/** The list item of a library sample row, as `GET /labels/{id}` lists it. */
function rowItem(index: number): PaperListItem {
  const [title, year, venue, authors, authorCount, type, inLibrary, status, pdf, labels, added, citedBy] = LIBRARY_ROWS[index]!;
  return {
    id: rowPaperId(index),
    title,
    year,
    venue,
    authors: Array.from({ length: Math.max(authorCount, authors.length) }, (_, position) => ({
      id: uuid(0xc0, index * 1000 + position + 1),
      name: authors[position] ?? `Author ${position + 1}`,
    })),
    citation_key: citationKey(authors, year, title),
    created_at: `${added}T12:00:00Z`,
    in_library: inLibrary,
    status: status as PaperStatus,
    pdf_status: pdf as PdfStatus,
    primary_type: type === null ? null : { key: type, name: typeName(type) },
    citing_count: citedBy,
    pdf_searched_at: status === "needs_pdf" ? daysAgo(2.2) : null,
    labels: labels.flatMap((name) => {
      const label = LABELS.find((candidate) => candidate.name === name);
      return label === undefined ? [] : [{ id: label.id, name: label.name }];
    }),
  };
}

/** The papers of a label: every sample row carrying it, labelled by the LLM. */
function labelPapers(label: LabelOut): LabeledPaperOut[] {
  return LIBRARY_ROWS.flatMap((row, index) =>
    row[9].includes(label.name)
      ? [
          {
            paper: rowItem(index),
            source: "llm" as const,
            confidence: 0.72 + ((index * 7) % 25) / 100,
            rationale: `The paper is centrally about ${label.name.toLowerCase()}.`,
            basis: row[7] === "needs_pdf" ? ("abstract" as const) : ("full_text" as const),
            rejected: false,
          },
        ]
      : [],
  );
}

const ED = labelByName("Explicit Dynamics");
Object.assign(ED, {
  aliases: ["explicit time integration", "explicit FEM"],
  description:
    "Explicit time integration of the equations of motion for short, violent events (crash, impact): solvers, stable time steps and their cost.",
  created_at: daysAgo(2.3),
});
labelByName("Agent Harness").aliases = ["agent scaffold"];
labelByName("Structural Crashworthiness").aliases = ["crash safety"];

const edRowIndex = (prefix: string) => LIBRARY_ROWS.findIndex((row) => row[0].startsWith(prefix));
const ED_KEYS = {
  belytschko: rowItem(edRowIndex("Explicit algorithms")).citation_key!,
  olovsson: rowItem(edRowIndex("Selective mass scaling")).citation_key!,
  fang: rowItem(edRowIndex("On design optimization")).citation_key!,
  simpson: rowItem(edRowIndex("Challenges in GPU")).citation_key!,
  kim: rowItem(edRowIndex("Design and computational")).citation_key!,
};

/** The Explicit Dynamics review (illustrative prose, real papers): six sections, a list, a quotation. */
const ED_REVIEW = `## What the label covers

Explicit dynamics integrates the equations of motion forward in time without solving a global system at every step, which makes it the workhorse for short, violent events such as crash and impact. The oldest paper here sets out explicit algorithms for the nonlinear dynamics of shells [@${ED_KEYS.belytschko}], the element family that still dominates vehicle models.

## Cost and the time step

Because the stable time step shrinks with the smallest element, much of the work is about cost. Selective mass scaling adds mass only where it raises the critical step [@${ED_KEYS.olovsson}]. Recent papers move the whole pipeline onto the GPU [@${ED_KEYS.kim}] and list what still makes GPU-accelerated nonlinear analysis hard for structural systems [@${ED_KEYS.simpson}].

> The time step is set by the smallest element, so a single badly shaped element can make a whole model expensive.

## Elements and contact

Shell elements with one-point integration keep each step cheap, at the price of hourglass control. Contact is searched again at every step; the GPU pipelines treat contact search as the part that scales worst [@${ED_KEYS.kim}; @${ED_KEYS.simpson}].

## Where it is used

Crashworthiness design is the main consumer: a survey of design optimization for structural crashworthiness treats explicit simulation as the inner loop of the optimizer [@${ED_KEYS.fang}]. Each design evaluation is a full crash run, which is why cost reductions matter more here than anywhere else.

## Open questions

- How far mass scaling can go before it changes the physics of the event [@${ED_KEYS.olovsson}].
- Whether GPU solvers keep their speed-up on models with millions of contact pairs [@${ED_KEYS.simpson}].
- How learned surrogates fit next to explicit solvers in an optimization loop [@${ED_KEYS.fang}].

## Reading order

1. Start with the shell algorithms [@${ED_KEYS.belytschko}].
2. Then the cost of a step and how to lower it [@${ED_KEYS.olovsson}].
3. Then the GPU pipelines [@${ED_KEYS.kim}; @${ED_KEYS.simpson}] and their use in design [@${ED_KEYS.fang}].
`;

/** The revision before the last build: one section shorter, an older sentence. */
const ED_PREVIOUS = ED_REVIEW.replace(
  `Recent papers move the whole pipeline onto the GPU [@${ED_KEYS.kim}] and list what still makes GPU-accelerated nonlinear analysis hard for structural systems [@${ED_KEYS.simpson}].`,
  "Mass scaling remains the main lever on the cost of a step.",
).replace(/## Elements and contact[\s\S]*?(?=## Where it is used)/, "");

const ED_RUN_ID = uuid(0x1e, 1);
export const ED_ID = ED.id;
export const NO_REVIEW_LABEL = labelByName("Structural Crashworthiness");
const AGENT_HARNESS = labelByName("Agent Harness");

function page(labelId: string, overrides: Partial<ReviewPageOut> = {}): ReviewPageOut {
  return {
    label_id: labelId,
    has_page: false,
    content_md: "",
    updated_at: daysAgo(1),
    updated_by: "llm",
    updated_by_model: null,
    updated_by_user_id: null,
    last_built_at: null,
    built_through: null,
    last_full_build_at: null,
    papers_at_full_build: null,
    needs_full_rebuild: false,
    pending_papers: LABELS.find((label) => label.id === labelId)?.paper_count ?? 0,
    ...overrides,
  };
}

const MODEL = "mistral/mistral-large-latest";

const REVIEW_PAGES = new Map<string, ReviewPageOut>([
  [
    ED.id,
    page(ED.id, {
      has_page: true,
      content_md: ED_REVIEW,
      updated_at: daysAgo(2.1),
      updated_by_model: MODEL,
      last_built_at: daysAgo(2.1),
      built_through: daysAgo(2.2),
      last_full_build_at: daysAgo(12),
      papers_at_full_build: 3,
      pending_papers: 2,
    }),
  ],
  [
    AGENT_HARNESS.id,
    page(AGENT_HARNESS.id, {
      has_page: true,
      content_md:
        "## What the label covers\n\nAgent harnesses are the scaffolding around a model that turns it into an agent: the loop, the tools and the memory. Freehand argues that the scaffolding should shrink as models improve.\n",
      updated_at: daysAgo(3),
      updated_by_model: MODEL,
      last_built_at: daysAgo(3),
      pending_papers: 0,
    }),
  ],
  [
    labelByName("AI Benchmark").id,
    page(labelByName("AI Benchmark").id, {
      has_page: true,
      content_md: "## Benchmarks\n\nNotes on the benchmarks used across the library.\n",
      updated_at: daysAgo(6),
      updated_by: "user",
      pending_papers: 0,
    }),
  ],
  [
    labelByName("Neural Operator").id,
    page(labelByName("Neural Operator").id, {
      has_page: true,
      content_md: "## Neural operators\n\nLearned solution operators for PDEs.\n",
      updated_at: daysAgo(9),
      updated_by_model: MODEL,
      needs_full_rebuild: true,
      pending_papers: 0,
    }),
  ],
]);

const ED_REVISIONS: ReviewRevisionOut[] = [
  {
    id: uuid(0x1d, 4),
    label_id: ED.id,
    content_md: ED_REVIEW,
    author: "llm",
    user_id: null,
    model: MODEL,
    trigger: "manual",
    created_at: daysAgo(2.1),
    change_summary: "Integrated two papers on GPU pipelines; new section on elements and contact; reading order updated.",
  },
  {
    id: uuid(0x1d, 3),
    label_id: ED.id,
    content_md: ED_PREVIOUS,
    author: "user",
    user_id: null,
    model: null,
    trigger: "edit",
    created_at: daysAgo(4.4),
    change_summary: null,
  },
  {
    id: uuid(0x1d, 2),
    label_id: ED.id,
    content_md: ED_PREVIOUS,
    author: "llm",
    user_id: null,
    model: MODEL,
    trigger: "manual",
    created_at: daysAgo(9),
    change_summary: "First update: the time-step section and the survey of crashworthiness design.",
  },
  {
    id: uuid(0x1d, 1),
    label_id: ED.id,
    content_md: "## What the label covers\n\nExplicit time integration for crash and impact.\n",
    author: "llm",
    user_id: null,
    model: MODEL,
    trigger: "manual",
    created_at: daysAgo(12),
    change_summary: "First review, from three papers.",
  },
];

/** The detail of a label: its sample papers; Explicit Dynamics adds a human row and an abstract basis. */
function labelDetailPapers(label: LabelOut): LabeledPaperOut[] {
  const papers = labelPapers(label);
  if (label.id !== ED.id) return papers;
  return papers.map((entry, index) =>
    index === 0
      ? { ...entry, source: "human" as const, confidence: null, rationale: null, basis: null }
      : entry,
  );
}

/** The recent feed: the two labels the slide shows first (created by the LLM from a paper). */
function recentLabels(): LabelOut[] {
  const minimal = labelByName("Minimal Agent Harnesses");
  const first: LabelOut[] = [
    { ...minimal, created_at: daysAgo(1.6), created_from_paper_id: FREEHAND_PAPER_ID },
    { ...ED, created_from_paper_id: rowPaperId(edRowIndex("Selective mass scaling")) },
  ];
  const rest = LABELS.filter((label) => label.id !== minimal.id && label.id !== ED.id);
  return [...first, ...rest];
}

/** The labelling settings (`GET/PATCH /api/v1/labelling`). */
export const LABELLING: LabellingStatus = {
  guidance:
    "Short, reusable names in Title Case (1-3 words) for a paper's main topics, methods, systems or resources. Prefer an existing label over proposing a new one; never name a specific paper, author, dataset or venue.",
  max_labels_per_paper: 10,
  version: 4,
  library_papers: 30,
  current_papers: 12,
};

export const routes: FixtureRoute[] = [
  get("/api/v1/labels", ({ query }) => {
    const needle = (query.get("q") ?? "").trim().toLowerCase();
    const sort = query.get("sort") ?? "name";
    let items = LABELS.filter((label) => label.merged_into == null);
    if (needle !== "") {
      items = items.filter(
        (label) =>
          label.name.toLowerCase().includes(needle) ||
          (label.aliases ?? []).some((alias) => alias.toLowerCase().includes(needle)),
      );
    }
    if (sort === "usage") {
      items = [...items].sort((a, b) => b.paper_count - a.paper_count || a.name.localeCompare(b.name));
    } else {
      items = [...items].sort((a, b) => a.name.localeCompare(b.name));
    }
    const limit = Number(query.get("limit") ?? 50);
    const offset = Number(query.get("offset") ?? 0);
    return { items: items.slice(offset, offset + limit), total: items.length, next_cursor: null };
  }),
  get("/api/v1/labelling", () => LABELLING),
  post("/api/v1/labelling/label-papers", ({ body }) => {
    const request = body as { estimate_only: boolean };
    return {
      estimate_only: request.estimate_only,
      papers: 18,
      estimated_calls: 18,
      estimated_cost_usd: 0.09,
      basis: "18 papers x 0.005 USD per paper",
      enqueued: request.estimate_only ? null : 18,
    };
  }),
  get("/api/v1/labels/recent", ({ query }) => ({
    items: recentLabels().slice(0, Number(query.get("limit") ?? 10)),
    total: recentLabels().length,
    next_cursor: null,
  })),
  get("/api/v1/labels/{label_id}", ({ params }) => {
    const label = LABELS.find((candidate) => candidate.id === params.label_id);
    return label === undefined ? reply.status(404) : { label, papers: labelDetailPapers(label), next_cursor: null };
  }),
  get("/api/v1/labels/{label_id}/review", ({ params }) =>
    LABELS.some((label) => label.id === params.label_id)
      ? (REVIEW_PAGES.get(params.label_id) ?? page(params.label_id))
      : reply.status(404),
  ),
  get("/api/v1/labels/{label_id}/review/revisions", ({ params }) => ({
    items: (params.label_id === ED.id ? ED_REVISIONS : []).map(({ content_md: _content, ...summary }) => summary),
    next_cursor: null,
  })),
  get("/api/v1/labels/{label_id}/review/revisions/{revision_id}", ({ params }) =>
    ED_REVISIONS.find((revision) => revision.id === params.revision_id) ?? reply.status(404),
  ),
  post("/api/v1/labels/{label_id}/review/rebuild", ({ body }) => {
    const request = body as { mode: "full" | "incremental"; estimate_only: boolean };
    return {
      estimate_only: request.estimate_only,
      mode: request.mode,
      papers: request.mode === "full" ? 5 : 2,
      estimated_calls: request.mode === "full" ? 3 : 1,
      estimated_cost_usd: request.mode === "full" ? 0.21 : 0.06,
      basis: null,
      run_id: request.estimate_only ? null : ED_RUN_ID,
    };
  }),
  get("/api/v1/reviews/status", () => ({
    labels_pending: 3,
    last_run: {
      id: uuid(0x1e, 9),
      trigger: "manual",
      started_at: daysAgo(2.1),
      finished_at: daysAgo(2.09),
      labels_built: 1,
      labels_failed: 0,
      cost_usd: 0.07,
      error: null,
    },
    last_run_cost_usd: 0.07,
  })),
];

/** A failed run for the build-failed shot: the status's last run is the build's run. */
export const failedRun: FixtureRoute[] = [
  get("/api/v1/reviews/status", () => ({
    labels_pending: 3,
    last_run: {
      id: ED_RUN_ID,
      trigger: "manual",
      started_at: daysAgo(0.01),
      finished_at: daysAgo(0.005),
      labels_built: 0,
      labels_failed: 1,
      cost_usd: 0.02,
      error: "LlmError: the model answered without the required citations",
    },
    last_run_cost_usd: 0.02,
  })),
];

/**
 * Puts a review build of `labelId` in flight (as if this browser had started it) and reloads, so
 * the label page shows its status line: `review-build-store.ts`'s `sessionStorage` entry.
 */
export function scheduleReviewBuild(
  labelId: string,
  build: { kind: "write" | "update" | "rebuild"; phase: "queued" | "running" | "saving" | "failed" },
): Action {
  const entry = {
    labelId,
    runId: ED_RUN_ID,
    kind: build.kind,
    phase: build.phase,
    startedAt: Date.parse(NOW),
    baseUpdatedAt: (REVIEW_PAGES.get(labelId) ?? page(labelId)).updated_at,
  };
  return async (browserPage) => {
    await browserPage.evaluate((value) => {
      window.sessionStorage.setItem("paperz.review-builds.v1", JSON.stringify({ [value.labelId]: value }));
    }, entry);
    await browserPage.reload();
    await browserPage.locator("h1").first().waitFor({ state: "visible" });
  };
}

/** Scrolls the element to the top of the window (a row unfolded at the bottom of the page). */
export const scrollIntoView =
  (selector: string): Action =>
  async (page) => {
    await page.locator(selector).first().evaluate((element) => element.scrollIntoView({ block: "start" }));
  };

/** Collapses a disclosure row the same browser left open in an earlier shot (rows are remembered). */
export const collapseIfOpen =
  (name: string): Action =>
  async (page) => {
    const open = page.locator(`role=button[name="${name}"][expanded=true]`);
    if ((await open.count()) > 0) await open.first().click();
  };

/** Opens a disclosure row unless it is open already (rows are remembered across the shots of one
 * theme, so a click alone would close it again in the next width). */
export const openIfClosed =
  (name: string): Action =>
  async (page) => {
    const closed = page.locator(`role=button[name="${name}"][expanded=false]`);
    if ((await closed.count()) > 0) await closed.first().click();
  };
