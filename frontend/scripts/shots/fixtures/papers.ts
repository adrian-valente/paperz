/**
 * Paper pages: BERT (ready, no labels, one stale output) and Freehand (in the library, labelled,
 * a note and two annotations), plus a generic detail for every library row — and the reference
 * page of a paper that is not in the library (`REFERENCE_ID`, GeoTransolver). References and
 * cited-by come from the real sample; a few unresolved references are added as written.
 *
 *   /papers/${BERT_ID}       /papers/${FREEHAND_ID}       /papers/${REFERENCE_ID}       /papers/<any library row id>
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, delete_, get, post, put, patch, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import type { ScriptedEvent } from "../lib/sse.ts";
import { ADMIN } from "./auth.ts";
import { labelByName } from "./labels.ts";
import { LIBRARY_ITEMS } from "./library.ts";
import { BERT, FREEHAND, PAPER_TYPES, type SamplePaper } from "./sample-data.ts";

type PaperDetail = components["schemas"]["PaperDetail"];
type PaperListItem = components["schemas"]["PaperListItem"];
type CitationEdge = components["schemas"]["CitationEdge"];
type ArtifactOut = components["schemas"]["ArtifactOut"];
type AnnotationOut = components["schemas"]["AnnotationOut"];

export const BERT_ID = uuid(0xd0, 1);
export const FREEHAND_ID = uuid(0xd0, 2);
/** The stored PDF of each paper (served by fixtures/reader.ts). */
export const BERT_PDF_ID = uuid(0xd1, 1);
export const FREEHAND_PDF_ID = uuid(0xd1, 2);

const FIELD_LABELS: Record<string, string> = {
  problem: "Problem",
  prior_limitations: "Prior limitations",
  key_idea: "Key idea",
  approach: "Approach",
  evaluation: "Evaluation",
  results: "Results",
  limitations: "Limitations",
  code_availability: "Code availability",
};

const typeName = (key: string): string => PAPER_TYPES.find((type) => type.key === key)?.name ?? key;

function artifacts(paper: SamplePaper, pdfId: string, group: number): ArtifactOut[] {
  const linked: ArtifactOut[] = paper.artifacts.map((artifact, index) => ({
    id: uuid(group, index + 1),
    kind: artifact.kind as ArtifactOut["kind"],
    url: artifact.url,
    label: artifact.label,
    source: artifact.url.includes("semanticscholar") ? "s2" : artifact.kind === "code" ? "llm_extracted" : "arxiv",
  }));
  const stored: ArtifactOut = {
    id: pdfId,
    kind: "pdf",
    label: null,
    mime: "application/pdf",
    source: "arxiv",
    storage_key: `pdf/${pdfId}.pdf`,
    url: null,
  };
  return [stored, ...linked];
}

function detail(paper: SamplePaper, options: {
  id: string;
  pdfId: string;
  group: number;
  createdDaysAgo: number;
  annotationCount: number;
  staleCitationTypes: boolean;
}): PaperDetail {
  const list = artifacts(paper, options.pdfId, options.group);
  const paperLabels: NonNullable<PaperDetail["labels"]> = [];
  for (const { label: name, rationale } of paper.labels) {
    const label = labelByName(name);
    paperLabels.push({
      label_id: label.id,
      name: label.name,
      source: "llm",
      rationale,
      confidence: 0.86,
      basis: "full_text",
      rejected: false,
    });
  }
  return {
    id: options.id,
    title: paper.title,
    year: paper.year,
    venue: paper.venue,
    publication_date: `${paper.year}-06-02`,
    authors: paper.authors.map((name, index) => ({ id: uuid(options.group + 0x10, index + 1), name })),
    abstract: paper.abstract,
    citation_key: paper.citationKey,
    ids: { doi: paper.doi, arxiv_id: paper.arxivId, s2_id: "df2b0e26d0599ce3e70df8a9da02e51594e0e992" },
    in_library: paper.inLibrary,
    status: "ready",
    pdf_status: "found",
    analysis_status: options.staleCitationTypes ? "stale" : "done",
    added_by: ADMIN.id,
    discovered_from: null,
    created_at: daysAgo(options.createdDaysAgo),
    updated_at: daysAgo(1),
    field_sources: { title: "s2", authors: "s2", year: "s2", venue: "s2", abstract: "arxiv" },
    artifacts: list,
    artifacts_by_kind: Object.groupBy(list, (artifact) => artifact.kind) as PaperDetail["artifacts_by_kind"],
    reader: { artifact_id: options.pdfId, mime: "application/pdf", page_count: 2 },
    annotation_count: options.annotationCount,
    sections: [
      { kind: "abstract", ordinal: 0, heading: "Abstract", page_from: 1, page_to: 1 },
      { kind: "intro", ordinal: 1, heading: "1 Introduction", page_from: 1, page_to: 2 },
      { kind: "methods", ordinal: 2, heading: "3 Method", page_from: 2, page_to: 2 },
    ],
    classification: {
      primary: { key: paper.type, name: typeName(paper.type) },
      secondary: [],
      confidence: 1,
      rationale: paper.typeRationale,
      source: "llm",
      stale: false,
      basis: "full_text",
      model: "mistral/mistral-large-latest",
      prompt_version: 3,
      updated_at: daysAgo(options.createdDaysAgo - 0.1),
    },
    summary: {
      type_key: paper.type,
      type_version: 2,
      version: 1,
      tldr: paper.tldr,
      contributions: paper.contributions,
      fields: paper.fields.map(([key, value]) => ({ key, label: FIELD_LABELS[key] ?? key, value, type: "text" })),
      model: "mistral/mistral-large-latest",
      prompt_version: 4,
      stale: false,
      created_at: daysAgo(options.createdDaysAgo - 0.1),
    },
    analysis_outputs: [
      { name: "type", exists: true, stale: false },
      { name: "summary", exists: true, stale: false },
      { name: "labels", exists: true, stale: false },
      { name: "reference_checks", exists: true, stale: false },
      options.staleCitationTypes
        ? { name: "citation_types", exists: true, stale: true, changed: ["taxonomy"], reason: "The citation-type taxonomy changed (v3)" }
        : { name: "citation_types", exists: true, stale: false },
      { name: "artifacts", exists: true, stale: false },
      { name: "embeddings", exists: true, stale: false },
    ],
    labels: paperLabels,
    queue: null,
  };
}

export const BERT_DETAIL = detail(BERT, {
  id: BERT_ID,
  pdfId: BERT_PDF_ID,
  group: 0xd2,
  createdDaysAgo: 9,
  annotationCount: 0,
  staleCitationTypes: true,
});

const FREEHAND_DETAIL = detail(FREEHAND, {
  id: FREEHAND_ID,
  pdfId: FREEHAND_PDF_ID,
  group: 0xd3,
  createdDaysAgo: 2,
  annotationCount: 2,
  staleCitationTypes: false,
});

/** A plain detail for any library row. */
function detailFromItem(item: PaperListItem): PaperDetail {
  return {
    ...item,
    abstract: null,
    ids: {},
    updated_at: item.created_at,
    analysis_status: item.status === "ready" ? "done" : "not_started",
    annotation_count: 0,
    artifacts: [],
    labels: [],
    queue: null,
    summary: null,
    classification:
      item.primary_type == null
        ? null
        : { primary: item.primary_type, confidence: 0.8, source: "llm", rationale: null, secondary: [], stale: false },
  };
}

const DETAILS = new Map<string, PaperDetail>([
  [BERT_ID, BERT_DETAIL],
  [FREEHAND_ID, FREEHAND_DETAIL],
  ...LIBRARY_ITEMS.map((item): [string, PaperDetail] => [item.id, detailFromItem(item)]),
]);

/** A library paper still waiting for its PDF: Read disabled, its queue item parked. */
export const NO_PDF_ID = (LIBRARY_ITEMS.find((item) => item.status === "needs_pdf") ?? LIBRARY_ITEMS[0]!).id;
Object.assign(DETAILS.get(NO_PDF_ID)!, {
  pdf_status: "not_found",
  status: "needs_pdf",
  queue: {
    item_id: uuid(0x91, 1),
    kind: "process",
    state: "parked",
    current_step: "pdf_search",
    priority: 40,
    position: null,
    attempts: 1,
    last_error: null,
    enqueued_at: daysAgo(2.2),
    started_at: daysAgo(2.1),
  },
} satisfies Partial<PaperDetail>);

/** The list-row form of a detail (citations reference papers as list items). */
function asListItem(paper: PaperDetail): PaperListItem {
  return {
    id: paper.id,
    title: paper.title,
    year: paper.year,
    venue: paper.venue ?? null,
    authors: paper.authors,
    citation_key: paper.citation_key ?? null,
    created_at: paper.created_at,
    in_library: paper.in_library,
    status: paper.status,
    pdf_status: paper.pdf_status,
    primary_type: paper.classification?.primary ?? null,
    labels: [],
  };
}

/** A linked reference: a paper row that is not in the library (status `unprocessed`). */
function stubItem(title: string, year: number | null, index: number, group: number, inLibrary = false): PaperListItem {
  return {
    id: uuid(group, index + 1),
    title,
    year,
    venue: null,
    authors: [],
    citation_key: null,
    created_at: daysAgo(3),
    in_library: inLibrary,
    status: inLibrary ? "ready" : "unprocessed",
    pdf_status: inLibrary ? "found" : "unknown",
    primary_type: null,
  };
}

const UNRESOLVED: Record<string, Array<{ title: string; authors: string; year: number; raw: string; url?: string }>> = {
  [BERT_ID]: [
    {
      title: "Improving language understanding with unsupervised learning",
      authors: "Alec Radford, Karthik Narasimhan, Tim Salimans, Ilya Sutskever",
      year: 2018,
      raw: "[37] Alec Radford, Karthik Narasimhan, Tim Salimans, and Ilya Sutskever. 2018. Improving language understanding with unsupervised learning. Technical report, OpenAI.",
    },
  ],
  [FREEHAND_ID]: [
    {
      title: "The Bitter Lesson",
      authors: "R. Sutton",
      year: 2019,
      raw: "[1] R. Sutton. The Bitter Lesson. http://www.incompleteideas.net/IncIdeas/BitterLesson.html, 2019.",
      url: "http://www.incompleteideas.net/IncIdeas/BitterLesson.html",
    },
    // Illustrative raw strings (slide 05 marks its unresolved rows illustrative too).
    {
      title: "Building effective agents",
      authors: "E. Schluntz, B. Zhang",
      year: 2024,
      raw: "[4] E. Schluntz and B. Zhang. Building effective agents. Anthropic engineering blog, 2024. https://www.anthropic.com/research/building-effective-agents",
      url: "https://www.anthropic.com/research/building-effective-agents",
    },
    {
      title: "Codex CLI: a lightweight coding agent that runs in your terminal",
      authors: "OpenAI",
      year: 2025,
      raw: "[7] OpenAI. Codex CLI: a lightweight coding agent that runs in your terminal. https://github.com/openai/codex, 2025.",
      url: "https://github.com/openai/codex",
    },
    {
      title: "Gemini CLI",
      authors: "Google",
      year: 2025,
      raw: "[9] Google. Gemini CLI. GitHub repository, 2025.",
    },
    {
      title: "OpenCode: the AI coding agent built for the terminal",
      authors: "SST",
      year: 2025,
      raw: "[18] SST. OpenCode: the AI coding agent built for the terminal. 2025.",
    },
    {
      title: "Pi: a minimal coding agent harness",
      authors: "M. Zechner",
      year: 2025,
      raw: "[21] M. Zechner. Pi: a minimal coding agent harness. 2025.",
    },
    {
      title: "Context engineering for agents",
      authors: "L. Martin",
      year: 2025,
      raw: "[16] L. Martin. Context engineering for agents. Blog post, 2025.",
    },
  ],
};

function references(paper: SamplePaper, citing: PaperDetail, group: number): CitationEdge[] {
  const resolved = paper.referenceSample.map((reference, index): CitationEdge => {
    // Every third reference is already in the library; the others are reference pages.
    const inLibrary = index % 3 !== 2;
    const cited = stubItem(reference.title, reference.year, index, group, inLibrary);
    return {
      id: uuid(group + 1, index + 1),
      kind: inLibrary ? "library" : "stub",
      citing: asListItem(citing),
      cited,
      contexts: [reference.context],
      context_details: [{ sentence: reference.context, page: 1 + (index % 2), section_kind: index % 2 === 0 ? "intro" : "results" }],
      types: reference.types.map((key) => ({ key, confidence: 0.82, source: "llm", rationale: null })),
      sources: ["s2"],
      human_override: false,
    };
  });
  // A written reference with a link to a non-scholarly page (blog, GitHub) is a web reference, as
  // the API classifies it; the others stay unresolved.
  const unresolved = (UNRESOLVED[citing.id] ?? []).map((reference, index): CitationEdge => ({
    id: uuid(group + 2, index + 1),
    kind: reference.url ? "web" : "unresolved",
    citing: asListItem(citing),
    cited: null,
    display_title: reference.title,
    raw_title: reference.title,
    raw_authors: reference.authors,
    raw_year: reference.year,
    raw_reference: reference.raw,
    raw_url: reference.url ?? null,
    contexts: [],
    types: [{ key: "background", confidence: 0.6, source: "llm", rationale: null }],
    sources: ["regex_extracted"],
  }));
  return [...resolved, ...unresolved];
}

const REFERENCES = new Map<string, CitationEdge[]>([
  [BERT_ID, references(BERT, BERT_DETAIL, 0xe0)],
  [FREEHAND_ID, references(FREEHAND, FREEHAND_DETAIL, 0xe4)],
]);

/** A reference of the sample (GeoTransolver): a paper that is not in the library, so its page is
 * the strict reference page with Add to library. Its abstract and citation counts are illustrative. */
export const REFERENCE_ID = (
  LIBRARY_ITEMS.find((item) => !item.in_library && item.status === "ready" && item.title?.startsWith("GeoTransolver")) ??
  LIBRARY_ITEMS.find((item) => !item.in_library && item.status === "ready")!
).id;
Object.assign(DETAILS.get(REFERENCE_ID)!, {
  abstract:
    "We present GeoTransolver, a multiscale geometry-aware physics attention transformer for CAE that replaces standard attention with geometry-aware cross-attention to multiscale ball queries, so it learns physics on irregular domains.",
  reference_counts: { total: 58, linked: 52, in_library: 9, unresolved: 6, unprocessed: 43, by_type: {} },
  cited_by_count: 1,
  ids: { doi: "10.48550/arxiv.2505.23903", arxiv_id: "2505.23903", s2_id: "df2b0e26d0599ce3e70df8a9da02e51594e0e992" },
  artifacts: [
    { id: uuid(0xd9, 1), kind: "landing_url", url: "https://arxiv.org/abs/2505.23903", source: "arxiv" },
    { id: uuid(0xd9, 2), kind: "pdf", url: "https://arxiv.org/pdf/2505.23903", source: "arxiv", label: null },
  ],
} satisfies Partial<PaperDetail>);

/** Library papers that cite BERT (the sample's later rows), and one that cites the GeoTransolver
 * reference (the reference page's "Cited by in your library"). */
const CITED_BY = new Map<string, CitationEdge[]>([
  [
    BERT_ID,
    LIBRARY_ITEMS.slice(4, 10).map((item, index) => ({
      id: uuid(0xe8, index + 1),
      kind: "library",
      citing: item,
      cited: asListItem(BERT_DETAIL),
      contexts: ["We build on BERT (Devlin et al., 2019) for the text encoder."],
      context_details: [{ sentence: "We build on BERT (Devlin et al., 2019) for the text encoder.", page: 2, section_kind: "methods" }],
      types: [{ key: index % 2 === 0 ? "uses_method" : "background", confidence: 0.8, source: "llm", rationale: null }],
      sources: ["s2"],
    })),
  ],
  [
    REFERENCE_ID,
    [
      {
        id: uuid(0xe9, 1),
        kind: "library",
        citing: LIBRARY_ITEMS[0]!,
        cited: asListItem(DETAILS.get(REFERENCE_ID)!),
        contexts: ["GeoTransolver's geometry-aware attention transfers directly to our crash meshes."],
        context_details: [
          {
            sentence: "GeoTransolver's geometry-aware attention transfers directly to our crash meshes.",
            page: 4,
            section_kind: "results",
          },
        ],
        types: [{ key: "builds_on", confidence: 0.9, source: "llm", rationale: null }],
        sources: ["s2"],
      },
    ],
  ],
]);

const NOTES = new Map<string, string>([[FREEHAND_ID, "Revisit the ablations before citing the average gain."]]);

/** `reference_counts` of a detail, computed from its fixture references as the API counts them
 * (`unprocessed`: the linked references that are not in the library; `unresolved` excludes web
 * references, so `total = linked + web + unresolved`). */
function referenceCounts(edges: readonly CitationEdge[]): NonNullable<PaperDetail["reference_counts"]> {
  const byType: Record<string, number> = {};
  for (const edge of edges) for (const type of edge.types ?? []) byType[type.key] = (byType[type.key] ?? 0) + 1;
  return {
    total: edges.length,
    linked: edges.filter((edge) => edge.cited != null).length,
    in_library: edges.filter((edge) => edge.cited?.in_library === true).length,
    web: edges.filter((edge) => edge.kind === "web").length,
    unresolved: edges.filter((edge) => edge.cited == null && edge.kind !== "web").length,
    searching: 0,
    unprocessed: edges.filter((edge) => edge.cited != null && edge.cited.in_library !== true).length,
    by_type: byType,
  };
}

for (const [id, paper] of DETAILS) {
  paper.reference_counts = referenceCounts(REFERENCES.get(id) ?? []);
  paper.cited_by_count = CITED_BY.get(id)?.length ?? 0;
  paper.note_preview = NOTES.get(id) ?? null;
}

function annotation(paperId: string, pdfId: string, index: number, page: number, quote: string, note: string | null): AnnotationOut {
  return {
    id: uuid(0xf0, index),
    paper_id: paperId,
    artifact_id: pdfId,
    author: { id: ADMIN.id, name: ADMIN.name },
    can_delete: true,
    can_edit: true,
    color: index % 2 === 0 ? "yellow" : "green",
    page,
    quote,
    note_md: note,
    rects: [{ x0: 0.12, y0: 0.2 + index * 0.05, x1: 0.82, y1: 0.23 + index * 0.05 }],
    created_at: daysAgo(1.5 - index * 0.1),
    updated_at: daysAgo(1.5 - index * 0.1),
  };
}

const ANNOTATIONS = new Map<string, AnnotationOut[]>([
  [
    FREEHAND_ID,
    [
      annotation(FREEHAND_ID, FREEHAND_PDF_ID, 1, 1, "give the model a shell, its own memory, and a meter", "Core rule of the harness."),
      annotation(FREEHAND_ID, FREEHAND_PDF_ID, 2, 2, "outscores every first-party and third-party baseline", null),
    ],
  ],
]);

/** The analyze queue item of the "BERT being analyzed" shot. */
const ANALYZE_ITEM_ID = uuid(0x92, 1);

/** BERT while its analysis re-runs (put in front of the base set). */
export const analyzingBert: FixtureRoute[] = [
  get("/api/v1/papers/{paper_id}", ({ params }) =>
    params.paper_id !== BERT_ID
      ? undefined
      : {
          ...BERT_DETAIL,
          status: "analyzing",
          analysis_status: "running",
          queue: {
            item_id: ANALYZE_ITEM_ID,
            kind: "reprocess",
            state: "running",
            current_step: "analyze",
            priority: 80,
            position: null,
            attempts: 1,
            last_error: null,
            enqueued_at: daysAgo(0.01),
            started_at: daysAgo(0.004),
          },
        },
  ),
];

/** The live sub-steps of that run, on the SSE stream. */
export const ANALYZING_BERT_EVENTS: ScriptedEvent[] = [
  { afterMs: 150, type: "analysis.substep", data: { type: "analysis.substep", item_id: ANALYZE_ITEM_ID, paper_id: BERT_ID, substep: "classify_type" } },
  { afterMs: 300, type: "analysis.substep", data: { type: "analysis.substep", item_id: ANALYZE_ITEM_ID, paper_id: BERT_ID, substep: "summarize" } },
];

export const routes: FixtureRoute[] = [
  // Unknown ids fall through (other `/papers/<word>` endpoints, or an "unmocked" report).
  get("/api/v1/papers/{paper_id}", ({ params }) => DETAILS.get(params.paper_id)),
  get("/api/v1/papers/{paper_id}/citations", ({ params, query }) => {
    const direction = query.get("direction") ?? "out";
    const all = (direction === "in" ? CITED_BY : REFERENCES).get(params.paper_id) ?? [];
    const types = query.getAll("types");
    const items = types.length === 0 ? all : all.filter((edge) => (edge.types ?? []).some((type) => types.includes(type.key)));
    return { items, next_cursor: null };
  }),
  get("/api/v1/papers/{paper_id}/notes", ({ params }) => {
    const note = NOTES.get(params.paper_id);
    return { note_md: note ?? null, updated_at: note === undefined ? null : daysAgo(1) };
  }),
  put("/api/v1/papers/{paper_id}/notes", ({ body }) => ({
    note_md: (body as { note_md?: string | null } | null)?.note_md ?? null,
    updated_at: daysAgo(0),
  })),
  get("/api/v1/papers/{paper_id}/annotations", ({ params }) => {
    const paper = DETAILS.get(params.paper_id);
    return {
      current_artifact_id: paper?.reader?.artifact_id ?? null,
      current: ANNOTATIONS.get(params.paper_id) ?? [],
      other_pdfs: [],
    };
  }),
  patch("/api/v1/papers/{paper_id}", ({ params }) => DETAILS.get(params.paper_id) ?? reply.status(404)),
  post("/api/v1/papers/{paper_id}/reprocess", () => reply.json(202, { queued: true })),
  // The delete-confirm dialog's impact: Freehand carries two labels, a note, two annotations
  // (one by another user) and is cited by one library paper.
  get("/api/v1/papers/{paper_id}/deletion-impact", ({ params }) => {
    if (params.paper_id !== FREEHAND_ID) return reply.status(404);
    return {
      title: FREEHAND.title,
      landing_url: null,
      annotations: 2,
      annotations_by_others: 1,
      has_own_note: true,
      other_notes: [],
      labels: FREEHAND.labels.map((entry) => {
        const label = labelByName(entry.label);
        return { id: label.id, name: label.name };
      }),
      citing_library_papers: [BERT_ID],
      processing: false,
    };
  }),
  delete_("/api/v1/papers/{paper_id}", ({ params }) => {
    if (params.paper_id !== FREEHAND_ID) return reply.status(404);
    return reply.noContent();
  }),
  // Add to library answers the paper as in the library (the fixtures stay as they are: shots are stateless).
  post("/api/v1/papers/{paper_id}/library", ({ params }) => {
    const paper = DETAILS.get(params.paper_id);
    if (paper === undefined) return reply.status(404);
    return { paper: { ...paper, in_library: true } };
  }),
];
