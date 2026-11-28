/**
 * Shared test doubles for the T25 admin-page tests: a mock of the `@/lib/api` client (`api`) plus
 * fixture factories for the T19 admin contract. Every test file wires the mock in with:
 *
 *   vi.mock("@/lib/api", async () => {
 *     const { mockApi } = await import("@/components/admin/admin-test-mocks");
 *     return { api: mockApi };
 *   });
 *
 * and mocks `@/api/auth-api`'s `fetchMe` for the session role.
 */

import type { components } from "@/api/schema";
import type { User } from "@/api/auth-api";

type PaperTypeOut = components["schemas"]["PaperTypeOut"];
type CitationTypeOut = components["schemas"]["CitationTypeOut"];
type PromptTemplateOut = components["schemas"]["PromptTemplateOut"];
type LlmTask = components["schemas"]["LlmTask"];
type UsageResponse = components["schemas"]["UsageResponse"];
type ReprocessEstimate = components["schemas"]["ReprocessEstimate"];

/** The `api` object handed to `vi.mock("@/lib/api")`; tests set its method implementations. */
export const mockApi = {
  GET: vi.fn(),
  POST: vi.fn(),
  PUT: vi.fn(),
  PATCH: vi.fn(),
  DELETE: vi.fn(),
};

export const ADMIN_USER: User = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "ada@example.org",
  name: "Ada",
  role: "admin",
  created_at: "2026-11-26T10:00:00Z",
};

export const MEMBER_USER: User = {
  id: "22222222-2222-4222-8222-222222222222",
  email: "bob@example.org",
  name: "Bob",
  role: "member",
  created_at: "2026-11-26T11:00:00Z",
};

export function ok(data: unknown) {
  return {
    data,
    error: undefined,
    response: new Response(JSON.stringify(data), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  };
}

export function fail(status: number, detail: unknown) {
  return {
    data: undefined,
    error: typeof detail === "string" ? { detail } : detail,
    response: new Response(JSON.stringify({ detail }), { status }),
  };
}

let idCounter = 0;
function nextId(prefix: string): string {
  idCounter += 1;
  return `${prefix}-${String(idCounter).padStart(4, "0")}`;
}

/** A paper type shaped like the T19 stub's `method` entry. */
export function makePaperType(overrides: Partial<PaperTypeOut> = {}): PaperTypeOut {
  return {
    id: nextId("ptype"),
    key: "method",
    name: "Method / tool / algorithm",
    description: "A new method, tool, model or algorithm, with an evaluation.",
    summary_schema: {
      type: "object",
      additionalProperties: false,
      properties: {
        problem: { type: "string", title: "Problem", description: "The problem the method solves." },
        key_idea: { type: "string", title: "Key idea", description: "The core mechanism." },
        results: { type: "array", items: { type: "string" }, title: "Results", description: "Headline results." },
        sample_size: { type: "number", title: "Sample size", description: "n." },
        validated: { type: "boolean", title: "Validated", description: "Whether it was validated." },
      },
      required: ["problem", "key_idea", "results", "sample_size", "validated"],
    },
    summary_instructions: "Summarize the method: problem, key idea, approach, results.",
    secondary_fields: ["results"],
    active: true,
    version: 1,
    created_at: "2026-11-28T09:00:00Z",
    ...overrides,
  };
}

export function makeCitationType(overrides: Partial<CitationTypeOut> = {}): CitationTypeOut {
  return {
    id: nextId("ctype"),
    key: "uses_method",
    name: "Uses method",
    description: "B uses a method, tool, or software from A.",
    prompt_hint: "Look for adoption of A's method, model or tool.",
    active: true,
    version: 1,
    created_at: "2026-11-28T09:00:00Z",
    ...overrides,
  };
}

export function makePrompt(
  task: LlmTask = "classify_type",
  version = 1,
  active = true,
  overrides: Partial<PromptTemplateOut> = {},
): PromptTemplateOut {
  return {
    task,
    version,
    system: "You analyze research papers. Answer only with the requested JSON schema.",
    user: "Classify this paper.\n\nTaxonomy:\n{% for t in paper_types %}- {{ t.key }}: {{ t.description }}\n{% endfor %}\nTitle: {{ title }}\nAbstract: {{ abstract }}",
    active,
    created_at: version === 1 ? "2026-11-28T09:00:00Z" : "2026-11-28T09:05:00Z",
    ...overrides,
  };
}

export const DEFAULT_MODELS: Record<string, string> = {
  classify_type: "mistral/mistral-large-4",
  summarize: "mistral/mistral-large-4",
  summarize_section_notes: "mistral/mistral-large-4",
  classify_citations: "mistral/mistral-large-4",
  extract_artifacts: "mistral/mistral-large-4",
  embed: "mistral/mistral-embed",
};

export function makeUsage(overrides: Partial<UsageResponse> = {}): UsageResponse {
  return {
    group_by: "task",
    from: null,
    to: null,
    totals: { calls: 1234, input_tokens: 5_600_000, output_tokens: 900_000, cost_usd: 12.34 },
    buckets: [
      { key: "classify_type", calls: 600, input_tokens: 3_000_000, output_tokens: 400_000, cost_usd: 6.5 },
      { key: "summarize", calls: 634, input_tokens: 2_600_000, output_tokens: 500_000, cost_usd: 5.84 },
    ],
    ...overrides,
  };
}

export const EXAMPLE_ESTIMATE: ReprocessEstimate = {
  papers: 12,
  estimated_cost_usd: 0.84,
  basis: "12 papers x 0.07 USD median cost per analyzed paper (n=34 analyzed papers in llm_usage)",
};

/** jsdom lacks a few APIs radix-ui needs; stub them once per test file. */
export function installDomStubs(): void {
  window.HTMLElement.prototype.scrollIntoView = () => {};
  window.HTMLElement.prototype.hasPointerCapture = () => false;
  window.HTMLElement.prototype.releasePointerCapture = () => {};
  window.HTMLElement.prototype.setPointerCapture = () => {};
  if (typeof window.ResizeObserver === "undefined") {
    window.ResizeObserver = class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    } as unknown as typeof ResizeObserver;
  }
}
