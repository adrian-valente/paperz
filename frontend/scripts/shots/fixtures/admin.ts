/**
 * Admin pages: the taxonomy (seven paper types with their summary schemas, seven citation types),
 * prompts with three versions each, models, usage by task / model / day, bulk reprocess. Names,
 * descriptions, schemas and templates follow the shipped defaults (`paperz/llm/defaults`);
 * counts and costs are illustrative. Overrides: `emptyUsage`, `modelsWithWarning`,
 * `promptSaveRejected`.
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, post, put, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { CITATION_TYPES, PAPER_TYPES } from "./sample-data.ts";

type LlmTask = components["schemas"]["LlmTask"];
type PaperTypeOut = components["schemas"]["PaperTypeOut"];
type PromptTemplateOut = components["schemas"]["PromptTemplateOut"];

const text = (description: string) => ({ type: "string", description });
const list = (description: string) => ({ type: "array", items: { type: "string" }, description });

/** The summary fields of each default paper type (the method type in full, the others shorter). */
const SCHEMAS: Record<string, Record<string, unknown>> = {
  method: {
    problem: text("The task, use case, or gap the method addresses."),
    prior_limitations: text("What existing approaches cannot do, as the paper motivates it in its own words."),
    key_idea: text("The core idea in one or two sentences."),
    approach: text("How the method works, in enough detail to reimplement it."),
    datasets: list("Datasets used, with any new dataset the paper introduces."),
    results: text("The main quantitative outcomes and ablations, with the headline numbers."),
    limitations: text("Limitations and failure modes the authors state."),
    code_availability: text("Where the implementation is available (URL, license); null if not stated."),
  },
  theory: {
    claim: text("The central theoretical claim."),
    assumptions: list("The assumptions the framework rests on."),
    predictions: list("Testable predictions."),
  },
  proof: { statement: text("The main result, stated formally."), proof_idea: text("The idea of the proof.") },
  review: { scope: text("What the review covers."), taxonomy: text("How it organizes the field."), open_problems: list("Open problems.") },
  opinion: { position: text("The position argued."), arguments: list("The main arguments.") },
  observation: {
    system_or_sample: text("The system, population or sample observed."),
    key_findings: list("The main findings, with numbers."),
    data_availability: text("Where the data is available."),
  },
  experiment: {
    hypothesis: text("The hypothesis tested."),
    results: text("The outcome, with effect sizes."),
    verdict_on_hypothesis: text("Supported, refuted or inconclusive, and why."),
  },
};

const DESCRIPTIONS: Record<string, string> = {
  method:
    "The paper's main contribution is a new method, tool, algorithm, model, or evaluation protocol. A mostly empirical paper that only applies existing methods is `observation`.",
  theory: "The main contribution is a theory, framework or model of a phenomenon, argued rather than built.",
  proof: "The main contribution is a formal result with its proof.",
  review: "The paper surveys a field and organizes prior work.",
  opinion: "The paper argues a position, a perspective or a call to action.",
  observation: "The paper reports measurements, a dataset or an empirical study of an existing system.",
  experiment: "The paper tests a hypothesis with a designed experiment.",
};

function paperType(index: number, version = 2): PaperTypeOut {
  const type = PAPER_TYPES[index]!;
  const properties = SCHEMAS[type.key] ?? {};
  return {
    id: uuid(0x70, index + 1),
    key: type.key,
    name: type.name,
    description: DESCRIPTIONS[type.key] ?? null,
    active: true,
    version,
    created_at: daysAgo(30 - index),
    secondary_fields: type.key === "method" ? ["key_idea", "results"] : [],
    summary_instructions:
      type.key === "method"
        ? "Fill every field from the paper's text; use null for anything not reported. Quote the headline numbers."
        : null,
    summary_schema: { type: "object", additionalProperties: false, properties, required: Object.keys(properties) },
  };
}

const HINTS: Record<string, string> = {
  uses_data: "Look for 'we use/train/evaluate on the dataset of [A]'. A dataset section that only cites [A] as related work is background.",
  uses_method: "Look for 'we use/apply/adopt [A]'s method', 'implemented with [A]'.",
  builds_on: "B extends or modifies A's idea: 'following [A], we extend…'.",
  compares_against: "A is a baseline in B's experiments or tables.",
};

const PROMPT_TASKS: LlmTask[] = [
  "classify_type",
  "summarize",
  "summarize_section_notes",
  "classify_citations",
  "extract_artifacts",
  "label_paper",
  "label_dedup",
  "review_update",
  "check_references",
];

const SUMMARIZE_SYSTEM = [
  "You are a research librarian writing the structured summary of one paper for a personal research",
  "library. Answer only with the JSON object requested by the schema.",
  "",
  "Rules:",
  "- Use ONLY the paper text provided below. Never invent content, numbers, dataset names, or URLs.",
  "- Every property of the summary schema is required: fill it from the paper, or answer null.",
  "- tldr: at most two sentences: what the paper does and what it contributes.",
  "- contributions: the 1-5 main contributions, one short bullet each.",
].join("\n");

const SUMMARIZE_USER = [
  "Paper to summarize:",
  "",
  "Title: {{ title }}",
  "",
  "Abstract: {{ abstract }}",
  "",
  "Primary type: {{ primary_type.name }} ({{ primary_type.key }})",
  "{{ primary_type.description }}",
  "",
  "Type-specific instructions for this summary:",
  "{{ summary_instructions }}",
  "",
  "Summary schema (JSON Schema; every property is required):",
  "{{ summary_schema }}",
  "",
  "{% for section in sections %}",
  "## {{ section.title }}",
  "{{ section.text }}",
  "{% endfor %}",
].join("\n");

function promptVersion(task: LlmTask, version: number, active: boolean): PromptTemplateOut {
  const system =
    version >= 3
      ? SUMMARIZE_SYSTEM
      : SUMMARIZE_SYSTEM.replace("- tldr: at most two sentences: what the paper does and what it contributes.\n", "");
  const user = version >= 2 ? SUMMARIZE_USER : SUMMARIZE_USER.replace("{{ summary_instructions }}", "(none)");
  return {
    task,
    version,
    active,
    system: task === "summarize" ? system : `You are a careful research assistant (${task}).`,
    user: task === "summarize" ? user : "Paper: {{ title }}\n\n{{ abstract }}",
    created_at: daysAgo(10 + (3 - version) * 6),
  };
}

const MODELS: Partial<Record<LlmTask, string>> = {
  classify_type: "mistral/mistral-small-latest",
  summarize: "mistral/mistral-large-latest",
  summarize_section_notes: "mistral/mistral-small-latest",
  classify_citations: "mistral/mistral-small-latest",
  extract_artifacts: "mistral/mistral-small-latest",
  embed: "mistral/mistral-embed",
  label_paper: "mistral/mistral-medium-latest",
  review_update: "mistral/mistral-large-latest",
};

const USAGE_TASKS: Array<[string, number, number, number, number]> = [
  ["summarize", 452, 6_120_000, 612_000, 21.84],
  ["classify_citations", 1_380, 3_410_000, 214_000, 4.12],
  ["summarize_section_notes", 904, 2_260_000, 301_000, 3.05],
  ["classify_type", 452, 980_000, 41_000, 0.94],
  ["label_paper", 452, 1_120_000, 66_000, 2.31],
  ["extract_artifacts", 452, 870_000, 52_000, 0.88],
  ["review_update", 38, 640_000, 118_000, 3.42],
  ["embed", 9_240, 4_480_000, 0, 0.45],
];

function usageBuckets(groupBy: string): components["schemas"]["UsageResponse"]["buckets"] {
  if (groupBy === "model") {
    return [
      { key: "mistral/mistral-large-latest", calls: 490, input_tokens: 6_760_000, output_tokens: 730_000, cost_usd: 25.26 },
      { key: "mistral/mistral-small-latest", calls: 3_188, input_tokens: 7_520_000, output_tokens: 608_000, cost_usd: 8.99 },
      { key: "mistral/mistral-medium-latest", calls: 452, input_tokens: 1_120_000, output_tokens: 66_000, cost_usd: 2.31 },
      { key: "mistral/mistral-embed", calls: 9_240, input_tokens: 4_480_000, output_tokens: 0, cost_usd: 0.45 },
    ];
  }
  if (groupBy === "day") {
    return Array.from({ length: 21 }, (_, index) => {
      const day = daysAgo(20 - index).slice(0, 10);
      const wave = 1 + Math.sin(index / 2.2) * 0.6 + (index % 5 === 0 ? 0.8 : 0);
      const calls = Math.round(420 * wave);
      return { key: day, calls, input_tokens: calls * 1_420, output_tokens: calls * 96, cost_usd: Math.round(calls * 0.27) / 100 };
    });
  }
  return USAGE_TASKS.map(([key, calls, input_tokens, output_tokens, cost_usd]) => ({ key, calls, input_tokens, output_tokens, cost_usd }));
}

export const routes: FixtureRoute[] = [
  get("/api/v1/admin/taxonomy/paper-types", () => ({ items: PAPER_TYPES.map((_, index) => paperType(index)) })),
  put("/api/v1/admin/taxonomy/paper-types/{key}", ({ params, body }) => {
    const index = Math.max(0, PAPER_TYPES.findIndex((type) => type.key === params.key));
    const saved = paperType(index, 3);
    const edit = (body ?? {}) as Partial<PaperTypeOut>;
    return { ...saved, ...edit, version: 3, created_at: daysAgo(0) };
  }),
  get("/api/v1/admin/taxonomy/citation-types", () => ({
    items: CITATION_TYPES.map((type, index) => ({
      id: uuid(0x71, index + 1),
      key: type.key,
      name: type.name,
      description: `Why a paper cites another: ${type.name.toLowerCase()}.`,
      prompt_hint: HINTS[type.key] ?? null,
      active: true,
      version: 3,
      created_at: daysAgo(4),
    })),
  })),
  get("/api/v1/admin/prompts", () => ({
    items: PROMPT_TASKS.map((task) => promptVersion(task, 3, true)),
  })),
  get("/api/v1/admin/prompts/{task}/versions", ({ params }) => ({
    items: [3, 2, 1].map((version) => promptVersion(params.task as LlmTask, version, version === 3)),
  })),
  get("/api/v1/admin/models", () => ({ models: MODELS })),
  get("/api/v1/admin/usage", ({ query }) => {
    const groupBy = (query.get("group_by") as "task" | "model" | "day" | null) ?? "task";
    const buckets = usageBuckets(groupBy);
    const sum = (pick: (bucket: (typeof buckets)[number]) => number) => buckets.reduce((total, bucket) => total + pick(bucket), 0);
    return {
      group_by: groupBy,
      from: query.get("from"),
      to: query.get("to"),
      buckets,
      totals: {
        calls: sum((b) => b.calls),
        input_tokens: sum((b) => b.input_tokens),
        output_tokens: sum((b) => b.output_tokens),
        cost_usd: Math.round(sum((b) => b.cost_usd ?? 0) * 100) / 100,
      },
    };
  }),
  post("/api/v1/admin/reprocess/estimate", () => ({
    papers: 37,
    estimated_cost_usd: 2.41,
    basis: "median cost per analyzed paper over the last 30 days × 37 papers",
  })),
  post("/api/v1/admin/reprocess", () => ({ enqueued: 37, filter: "stale" })),
];

/** No LLM call recorded yet (a fresh install). */
export const emptyUsage: FixtureRoute[] = [
  get("/api/v1/admin/usage", ({ query }) => ({
    group_by: (query.get("group_by") as "task" | "model" | "day" | null) ?? "task",
    from: null,
    to: null,
    buckets: [],
    totals: { calls: 0, input_tokens: 0, output_tokens: 0, cost_usd: 0 },
  })),
];

/** The models endpoint with a warning next to the map (`warnings` is outside the contract: the API
 * may add it, and the Models table shows it when present). */
export const modelsWithWarning: FixtureRoute[] = [
  get("/api/v1/admin/models", () => ({
    models: { ...MODELS, label_paper: "mistral/mistral-medium-2505" },
    warnings: ["label_paper: unknown model id mistral/mistral-medium-2505 (not in the LiteLLM price table)"],
  })),
];

/** Saving a prompt answers 422 (the API's validation of the body). */
export const promptSaveRejected: FixtureRoute[] = [
  put("/api/v1/admin/prompts/{task}", () => reply.status(422, "user: template syntax error: unexpected '}' (line 14)")),
];
