/**
 * The local citation graph. BERT's ego graph has the scale of slide 06 (68 nodes: BERT, 18
 * references, 49 papers citing it): the ten references of the sample keep their real titles,
 * citation types and the ids `papers.ts` gives them (so their contexts resolve); the other
 * references are real BERT references with illustrative types; the citing papers are the
 * library rows (BERT aside) plus 20 well-known follow-ups (illustrative, in the library). Node
 * types, sizes, labels and the cross edges are illustrative, as on the slide. The reference
 * nodes (`in_library` false) are the faded, smaller ones.
 *
 * `/graph` (library scope) answers the same nodes; `?center=<library row>` answers that row's
 * neighbourhood. `GRAPH_SELECTED_FIXTURES` adds the detail and the citation context of
 * "Attention Is All You Need" for the shot with that node selected.
 */

import type { components } from "../../../src/api/schema.d.ts";
import type { Action } from "../lib/actions.ts";
import { daysAgo, get, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { LIBRARY_ITEMS } from "./library.ts";
import { labelByName } from "./labels.ts";
import { BERT_DETAIL, BERT_ID } from "./papers.ts";
import { BERT, type CitationTypeKey } from "./sample-data.ts";

type GraphNode = components["schemas"]["GraphNode"];
type GraphEdge = components["schemas"]["GraphEdge"];
type LocalGraphResponse = components["schemas"]["LocalGraphResponse"];
type PaperDetail = components["schemas"]["PaperDetail"];
type CitationsResponse = components["schemas"]["CitationsResponse"];

const TYPE_NAMES: Record<string, string> = {
  method: "Method / tool / algorithm",
  theory: "Theory / framework",
  observation: "Observation / new data",
  experiment: "Experiment",
  review: "Review / survey",
  opinion: "Opinion / perspective",
  proof: "Proof / formal result",
};

function typeRef(key: string | null): GraphNode["primary_type"] {
  return key === null ? null : { key, name: TYPE_NAMES[key] ?? key };
}

function labelIds(...names: string[]): string[] {
  return names.map((name) => labelByName(name).id);
}

interface Reference {
  id: string;
  title: string;
  year: number | null;
  type: string;
  types: CitationTypeKey[];
  cited: number;
  labels?: string[];
  /** A reference that is also in the library (then its node is a full library node). */
  inLibrary?: boolean;
}

/** The sample's references keep the ids of `papers.ts` (`uuid(0xe0, n)`) and their real types. */
const SAMPLE_REFERENCE_TYPES = ["observation", "method", "method", "method", "method", "method", "observation", "method", "experiment", "method"];
const SAMPLE_REFERENCE_CITED = [8, 3, 2, 4, 3, 1, 7, 10, 5, 2];

export const ATTENTION_ID = uuid(0x90, 1);

const REFERENCES: Reference[] = [
  ...BERT.referenceSample.map((reference, index) => ({
    id: uuid(0xe0, index + 1),
    title: reference.title,
    year: reference.year,
    type: SAMPLE_REFERENCE_TYPES[index] ?? "method",
    types: reference.types,
    cited: SAMPLE_REFERENCE_CITED[index] ?? 1,
  })),
  { id: ATTENTION_ID, title: "Attention Is All You Need", year: 2017, type: "method", types: ["builds_on", "uses_method"], cited: 31, labels: ["Transformer Architecture"], inLibrary: true },
  { id: uuid(0x90, 2), title: "Deep contextualized word representations", year: 2018, type: "method", types: ["compares_against"], cited: 22 },
  { id: uuid(0x90, 3), title: "Improving Language Understanding by Generative Pre-Training", year: 2018, type: "method", types: ["compares_against"], cited: 15, labels: ["Transformer Architecture"] },
  { id: uuid(0x90, 4), title: "GLUE: A Multi-Task Benchmark and Analysis Platform for Natural Language Understanding", year: 2018, type: "observation", types: ["uses_data"], cited: 18, labels: ["AI Benchmark"] },
  { id: uuid(0x90, 5), title: "SQuAD: 100,000+ Questions for Machine Comprehension of Text", year: 2016, type: "observation", types: ["uses_data"], cited: 14, labels: ["AI Benchmark"] },
  { id: uuid(0x90, 6), title: "Distributed Representations of Words and Phrases and their Compositionality", year: 2013, type: "method", types: ["background"], cited: 12 },
  { id: uuid(0x90, 7), title: "GloVe: Global Vectors for Word Representation", year: 2014, type: "method", types: ["background"], cited: 9 },
  { id: uuid(0x90, 8), title: "Skip-Thought Vectors", year: 2015, type: "method", types: ["background"], cited: 4 },
];

const FOLLOW_UPS: Array<[string, number, string, string[]]> = [
  ["RoBERTa: A Robustly Optimized BERT Pretraining Approach", 2019, "method", ["Transformer Architecture"]],
  ["ALBERT: A Lite BERT for Self-supervised Learning of Language Representations", 2019, "method", ["Self-Supervised Learning"]],
  ["DistilBERT, a distilled version of BERT: smaller, faster, cheaper and lighter", 2019, "method", []],
  ["SpanBERT: Improving Pre-training by Representing and Predicting Spans", 2019, "method", []],
  ["ELECTRA: Pre-training Text Encoders as Discriminators Rather Than Generators", 2020, "method", ["Self-Supervised Learning"]],
  ["XLNet: Generalized Autoregressive Pretraining for Language Understanding", 2019, "method", ["Transformer Architecture"]],
  ["Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks", 2019, "method", ["Dual Encoder"]],
  ["BioBERT: a pre-trained biomedical language representation model", 2019, "method", []],
  ["SciBERT: A Pretrained Language Model for Scientific Text", 2019, "method", []],
  ["DeBERTa: Decoding-enhanced BERT with Disentangled Attention", 2020, "method", ["Transformer Architecture"]],
  ["Language Models are Few-Shot Learners", 2020, "experiment", ["Scaling Laws"]],
  ["Exploring the Limits of Transfer Learning with a Unified Text-to-Text Transformer", 2019, "experiment", ["Transformer Architecture"]],
  ["What Does BERT Look At? An Analysis of BERT's Attention", 2019, "observation", []],
  ["A Primer in BERTology: What We Know About How BERT Works", 2020, "review", []],
  ["Dense Passage Retrieval for Open-Domain Question Answering", 2020, "method", ["Dual Encoder"]],
  ["ColBERT: Efficient and Effective Passage Search via Contextualized Late Interaction", 2020, "method", []],
  ["An Image is Worth 16x16 Words: Transformers for Image Recognition at Scale", 2020, "method", ["Vision Transformer"]],
  ["Learning Transferable Visual Models From Natural Language Supervision", 2021, "method", ["Contrastive Learning"]],
  ["Masked Autoencoders Are Scalable Vision Learners", 2021, "method", ["Self-Supervised Learning"]],
  ["Unsupervised Cross-lingual Representation Learning at Scale", 2019, "method", []],
];

const CITING_TYPES: CitationTypeKey[] = ["uses_method", "background", "builds_on", "compares_against", "uses_data"];

const centerNode: GraphNode = {
  id: BERT_ID,
  title: BERT_DETAIL.title,
  year: BERT_DETAIL.year,
  status: "ready",
  in_library: true,
  primary_type: BERT_DETAIL.classification?.primary ?? null,
  in_library_citations: 49,
  label_ids: [],
};

const referenceNodes: GraphNode[] = REFERENCES.map((reference) => ({
  id: reference.id,
  title: reference.title,
  year: reference.year,
  status: reference.inLibrary === true ? "ready" : "unprocessed",
  in_library: reference.inLibrary === true,
  primary_type: typeRef(reference.type),
  in_library_citations: reference.cited,
  label_ids: labelIds(...(reference.labels ?? [])),
}));

const libraryCitingNodes: GraphNode[] = LIBRARY_ITEMS.filter((item) => item.title !== BERT_DETAIL.title).map((item) => ({
  id: item.id,
  title: item.title,
  year: item.year,
  status: item.status,
  in_library: true,
  primary_type: item.primary_type ?? null,
  in_library_citations: item.citing_count ?? 0,
  label_ids: (item.labels ?? []).map((chip) => chip.label_id),
}));

const followUpNodes: GraphNode[] = FOLLOW_UPS.map(([title, year, type, labels], index) => ({
  id: uuid(0x91, index + 1),
  title,
  year,
  in_library: true,
  // Every fifth follow-up waits for a PDF (dashed ring).
  status: index % 5 === 3 ? "needs_pdf" : "ready",
  primary_type: typeRef(type),
  in_library_citations: [6, 4, 3, 2, 3, 5, 4, 1, 1, 2, 7, 3, 1, 0, 2, 1, 2, 3, 1][index] ?? 0,
  label_ids: labelIds(...labels),
}));

const citingNodes = [...libraryCitingNodes, ...followUpNodes];

const egoEdges: GraphEdge[] = [
  ...REFERENCES.map((reference) => ({ source: BERT_ID, target: reference.id, types: [...reference.types] })),
  ...citingNodes.map((node, index) => ({
    source: node.id,
    target: BERT_ID,
    // A few citing edges are not classified yet (grey).
    types: index % 11 === 7 ? [] : [CITING_TYPES[index % CITING_TYPES.length]!],
  })),
  // Cross edges: follow-ups citing the Transformer and the benchmarks, references citing each other.
  ...followUpNodes.slice(0, 12).map((node, index) => ({
    source: node.id,
    target: index % 3 === 0 ? ATTENTION_ID : index % 3 === 1 ? uuid(0x90, 4) : uuid(0x90, 2),
    types: [index % 3 === 1 ? "uses_data" : "builds_on"],
  })),
  { source: uuid(0x90, 2), target: uuid(0x90, 7), types: ["uses_data"] },
  { source: uuid(0x90, 3), target: ATTENTION_ID, types: ["uses_method"] },
  { source: uuid(0xe0, 8), target: uuid(0x90, 6), types: ["background"] },
];

const BERT_EGO: LocalGraphResponse = {
  nodes: [centerNode, ...referenceNodes, ...citingNodes],
  edges: egoEdges,
  node_cap: 500,
  truncated: false,
};

/** The neighbourhood of one node of the BERT graph (another centre). */
function egoOf(centerId: string): LocalGraphResponse {
  const neighbours = new Set<string>([centerId]);
  for (const edge of egoEdges) {
    if (edge.source === centerId) neighbours.add(edge.target);
    if (edge.target === centerId) neighbours.add(edge.source);
  }
  return {
    nodes: BERT_EGO.nodes.filter((node) => neighbours.has(node.id)),
    edges: egoEdges.filter((edge) => neighbours.has(edge.source) && neighbours.has(edge.target)),
    node_cap: 500,
    truncated: false,
  };
}

/** Details for the graph-only nodes (references and follow-ups are not library rows here). */
const GRAPH_DETAILS = new Map<string, PaperDetail>(
  [...referenceNodes, ...followUpNodes].map((node): [string, PaperDetail] => [
    node.id,
    {
      ...BERT_DETAIL,
      id: node.id,
      title: node.title,
      year: node.year,
      venue: null,
      in_library: node.in_library,
      status: node.status,
      authors: [],
      citation_key: null,
      created_at: daysAgo(9),
      abstract: null,
      summary: null,
      labels: [],
      artifacts: [],
      annotation_count: 0,
      note_preview: null,
      classification:
        node.primary_type == null
          ? null
          : { primary: node.primary_type, confidence: 0.8, source: "llm", rationale: null, secondary: [], stale: false },
    },
  ]),
);

const ATTENTION_DETAIL: PaperDetail = {
  ...GRAPH_DETAILS.get(ATTENTION_ID)!,
  venue: "Neural Information Processing Systems",
  authors: ["Ashish Vaswani", "Noam M. Shazeer", "Niki Parmar", "Jakob Uszkoreit", "Llion Jones", "Aidan N. Gomez", "Lukasz Kaiser", "Illia Polosukhin"].map(
    (name, index) => ({ id: uuid(0x92, index + 1), name }),
  ),
  summary: {
    tldr:
      "Introduces the Transformer, an encoder-decoder built only on attention, without recurrence or convolution; it sets a new BLEU state of the art on WMT 2014 translation while training far faster.",
    type_key: "method",
    type_version: 1,
    version: 1,
    stale: false,
  },
};

/** BERT's outgoing edge to "Attention Is All You Need", with its context (slide 06). */
const ATTENTION_CITATIONS: CitationsResponse = {
  items: [
    {
      id: uuid(0x93, 1),
      kind: "library",
      citing: { ...LIBRARY_ITEMS[0]!, id: BERT_ID, title: BERT_DETAIL.title, year: BERT_DETAIL.year },
      cited: { ...LIBRARY_ITEMS[0]!, id: ATTENTION_ID, title: ATTENTION_DETAIL.title, year: 2017, labels: [] },
      contexts: [],
      context_details: [
        {
          sentence:
            "For example, the largest synthetic model explored in Vaswani et al. (2017) is (L=6, H=512, A=8) with 60M parameters for the encoder, and the largest synthetic model we have found in the literature is (L=48, H=384, A=6) with 180M parameters.",
          page: 3,
          section_kind: "methods",
        },
      ],
      types: [
        { key: "builds_on", confidence: 0.86, source: "llm", rationale: null },
        { key: "uses_method", confidence: 0.74, source: "llm", rationale: null },
      ],
      sources: ["s2"],
    },
  ],
  next_cursor: null,
};

export const routes: FixtureRoute[] = [
  get("/api/v1/graph/local", ({ query }) => {
    const center = query.get("center");
    if (query.get("scope") !== "ego" || center === null || center === BERT_ID) return BERT_EGO;
    return egoOf(center);
  }),
  // After papers.ts (which answers BERT, Freehand and the library rows): the graph-only nodes.
  get("/api/v1/papers/{paper_id}", ({ params }) => GRAPH_DETAILS.get(params.paper_id)),
];

/** For the shot with "Attention Is All You Need" selected: its detail and BERT's context. */
export const GRAPH_SELECTED_FIXTURES: FixtureRoute[] = [
  get("/api/v1/papers/{paper_id}", ({ params }) => (params.paper_id === ATTENTION_ID ? ATTENTION_DETAIL : undefined)),
  get("/api/v1/papers/{paper_id}/citations", ({ params, query }) =>
    params.paper_id === BERT_ID && query.get("direction") === "out" ? ATTENTION_CITATIONS : undefined,
  ),
];

/** A reference node ("Deep contextualized word representations", cited by BERT). */
export const REFERENCE_NODE_ID = uuid(0x90, 2);

/** For the shot with a reference node selected: its detail (a reference page's content). */
export const GRAPH_REFERENCE_SELECTED_FIXTURES: FixtureRoute[] = [
  get("/api/v1/papers/{paper_id}", ({ params }) =>
    params.paper_id === REFERENCE_NODE_ID
      ? {
          ...GRAPH_DETAILS.get(REFERENCE_NODE_ID)!,
          in_library: false,
          status: "unprocessed",
          authors: [
            { id: uuid(0x95, 1), name: "E. Peters" },
            { id: uuid(0x95, 2), name: "C. L. Manning" },
            { id: uuid(0x95, 3), name: "L. M. S.Uy" },
            { id: uuid(0x95, 4), name: "A. N. Researcher" },
          ],
          abstract:
            "Contextual word representations derived from language models outperform static word vectors on many tasks; we show that deep bidirectional LMs can be used as word representations with state-of-the-art results on a range of tasks.",
          ids: { doi: "10.18653/v1/N18-1108", arxiv_id: null, s2_id: null },
        }
      : undefined,
  ),
];

/** Clicks a node of the graph canvas (its rendered position, read from Cytoscape). */
export function selectGraphNode(nodeId: string): Action {
  return async (page) => {
    const canvas = page.locator("[data-testid='graph-canvas']");
    const point = await canvas.evaluate((element, id) => {
      const cy = (element as unknown as { _cyreg?: { cy?: { $id: (id: string) => { renderedPosition: () => { x: number; y: number } } } } })._cyreg?.cy;
      return cy?.$id(id).renderedPosition() ?? null;
    }, nodeId);
    if (point === null) throw new Error(`graph node not found: ${nodeId}`);
    const box = await canvas.boundingBox();
    if (box === null) throw new Error("graph canvas not visible");
    await page.mouse.click(box.x + point.x, box.y + point.y);
  };
}
