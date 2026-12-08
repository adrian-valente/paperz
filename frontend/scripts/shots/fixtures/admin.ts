/**
 * Admin pages: the taxonomy (seven paper types, seven citation types), prompts, models and
 * usage. Values are illustrative; the shapes are the API's.
 */

import { daysAgo, get, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { CITATION_TYPES, PAPER_TYPES } from "./sample-data.ts";

const TASKS = ["classify_type", "summarize", "classify_citations", "label_paper", "review_update"] as const;

export const routes: FixtureRoute[] = [
  get("/api/v1/admin/taxonomy/paper-types", () => ({
    items: PAPER_TYPES.map((type, index) => ({
      id: uuid(0x70, index + 1),
      key: type.key,
      name: type.name,
      description: `Papers whose main contribution is: ${type.name.toLowerCase()}.`,
      active: true,
      version: 2,
      created_at: daysAgo(30),
      secondary_fields: [],
      summary_instructions: null,
      summary_schema: {},
    })),
  })),
  get("/api/v1/admin/taxonomy/citation-types", () => ({
    items: CITATION_TYPES.map((type, index) => ({
      id: uuid(0x71, index + 1),
      key: type.key,
      name: type.name,
      description: null,
      prompt_hint: null,
      active: true,
      version: 3,
      created_at: daysAgo(4),
    })),
  })),
  get("/api/v1/admin/prompts", () => ({
    items: TASKS.map((task, index) => ({
      task,
      version: 3 + index,
      active: true,
      system: "You are a careful research assistant.",
      user: "Paper: {{ title }}\n\n{{ abstract }}",
      created_at: daysAgo(10 - index),
    })),
  })),
  get("/api/v1/admin/prompts/{task}/versions", () => ({ items: [] })),
  get("/api/v1/admin/models", () => ({
    models: Object.fromEntries(TASKS.map((task) => [task, "mistral/mistral-large-latest"])),
  })),
  get("/api/v1/admin/usage", ({ query }) => ({
    group_by: (query.get("group_by") as "task" | "model" | "day" | null) ?? "task",
    from: null,
    to: null,
    buckets: TASKS.map((task, index) => ({
      key: task,
      calls: 1200 - index * 180,
      input_tokens: 4_200_000 - index * 600_000,
      output_tokens: 610_000 - index * 90_000,
      cost_usd: 18.4 - index * 2.7,
    })),
    totals: { calls: 4200, input_tokens: 15_000_000, output_tokens: 2_150_000, cost_usd: 64.9 },
  })),
];
