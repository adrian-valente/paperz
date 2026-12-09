/**
 * Activity's Usage view (`/queue?view=usage`, sprint 5 S2): the Queue · Usage switch (admins
 * only, state in the URL), the date range driving both usage endpoints, the LLM section (four
 * numbers, breakdown by task / model / day) and the external APIs (one row per source, details
 * card, breaker state), with their empty and error states. The generated client is mocked with
 * the admin test doubles; responses are schema-valid.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import type { components } from "@/api/schema";
import {
  ADMIN_USER,
  MEMBER_USER,
  fail,
  installDomStubs,
  makeUsage,
  mockApi,
  ok,
} from "@/components/admin/admin-test-mocks";
import { renderAt } from "@/components/admin/admin-test-render";
import { presetRange } from "@/components/admin/usage-range";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/admin/admin-test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);

type UsageResponse = components["schemas"]["UsageResponse"];
type SourceUsageResponse = components["schemas"]["SourceUsageResponse"];
type SourceUsageBucket = components["schemas"]["SourceUsageBucket"];
type QueueOverview = components["schemas"]["QueueOverview"];

interface CallOptions {
  params?: { query?: Record<string, unknown> };
}

const IDLE_QUEUE: QueueOverview = {
  paused: false,
  paused_reason: null,
  concurrency: 1,
  running: null,
  counts: { by_state: {}, by_depth: {} },
  next_items: [],
  eta_seconds: null,
  paused_sources: [],
};

const NO_OUTCOMES = {
  ok: 0,
  not_found: 0,
  cache_hit: 0,
  rate_limited: 0,
  client_error: 0,
  server_error: 0,
  network_error: 0,
  breaker_open: 0,
};

function bucket(key: string, overrides: Partial<SourceUsageBucket> = {}): SourceUsageBucket {
  return {
    key,
    requests: 0,
    cache_hits: 0,
    errors: 0,
    rate_limited: 0,
    cache_hit_rate: null,
    mean_latency_ms: null,
    outcomes: { ...NO_OUTCOMES },
    days: [],
    breaker_open_until: null,
    ...overrides,
  };
}

const IN_FOUR_MINUTES = () => new Date(Date.now() + 4 * 60_000 + 5_000).toISOString();

function makeSources(overrides: Partial<SourceUsageResponse> = {}): SourceUsageResponse {
  const today = new Date().toISOString().slice(0, 10);
  return {
    group: "source",
    from: null,
    to: null,
    buckets: [
      bucket("s2", {
        requests: 1204,
        cache_hits: 800,
        rate_limited: 37,
        cache_hit_rate: 0.399,
        mean_latency_ms: 412,
        outcomes: { ...NO_OUTCOMES, ok: 1100, not_found: 67, cache_hit: 800, rate_limited: 37 },
        days: [{ day: today, requests: 1204, cache_hits: 800, errors: 0, rate_limited: 37 }],
      }),
      bucket("crossref", {
        requests: 310,
        errors: 3,
        cache_hit_rate: 0,
        mean_latency_ms: 1460,
        outcomes: { ...NO_OUTCOMES, ok: 307, server_error: 2, network_error: 1 },
        days: [{ day: today, requests: 310, cache_hits: 0, errors: 3, rate_limited: 0 }],
      }),
      bucket("arxiv"),
      bucket("biorxiv"),
      bucket("pubmed"),
      bucket("unpaywall", { outcomes: { ...NO_OUTCOMES, breaker_open: 5 }, breaker_open_until: IN_FOUR_MINUTES() }),
    ],
    totals: {
      requests: 1514,
      cache_hits: 800,
      errors: 3,
      rate_limited: 37,
      cache_hit_rate: 0.346,
      mean_latency_ms: 627,
      outcomes: { ...NO_OUTCOMES, ok: 1407, not_found: 67, cache_hit: 800, rate_limited: 37, server_error: 2, network_error: 1, breaker_open: 5 },
    },
    ...overrides,
  };
}

const DAY_BUCKETS: UsageResponse["buckets"] = [
  { key: "2026-12-05", calls: 100, input_tokens: 1_000_000, output_tokens: 200_000, cost_usd: 4.0 },
  { key: "2026-12-06", calls: 200, input_tokens: 2_000_000, output_tokens: 300_000, cost_usd: 5.0 },
];

function installApi({
  usage = makeUsage(),
  sources = makeSources(),
}: { usage?: UsageResponse; sources?: SourceUsageResponse | "forbidden" } = {}) {
  mockApi.GET.mockImplementation((path: string, options?: CallOptions) => {
    const query = options?.params?.query ?? {};
    if (path === "/api/v1/admin/usage") {
      const groupBy = (query.group_by as UsageResponse["group_by"]) ?? "task";
      const buckets =
        usage.buckets.length === 0 ? [] : groupBy === "day" ? DAY_BUCKETS : groupBy === "model" ? [{ ...usage.buckets[0]!, key: "mistral/mistral-large-4" }] : usage.buckets;
      return Promise.resolve(ok({ ...usage, group_by: groupBy, buckets }));
    }
    if (path === "/api/v1/usage/sources") {
      if (sources === "forbidden") return Promise.resolve(fail(403, "admin role required"));
      return Promise.resolve(ok(sources));
    }
    if (path === "/api/v1/queue") return Promise.resolve(ok(IDLE_QUEUE));
    if (path === "/api/v1/exploration-runs") return Promise.resolve(ok({ items: [], next_cursor: null }));
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
}

function calledWith(path: string, query: Record<string, unknown>) {
  return mockApi.GET.mock.calls.some((call: unknown[]) => {
    const [calledPath, options] = call as [string, CallOptions | undefined];
    return (
      calledPath === path &&
      Object.entries(query).every(([key, value]) => (options?.params?.query ?? {})[key] === value)
    );
  });
}

const LAZY = { timeout: 5000 };

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchMe.mockResolvedValue(ADMIN_USER);
});

describe("Activity: Queue · Usage switch", () => {
  it("lets an admin switch to Usage, written to the URL, and back", async () => {
    installApi();
    const router = renderAt("/queue");
    const user = userEvent.setup();

    const views = await screen.findByRole("radiogroup", { name: "Activity view" });
    expect(within(views).getByRole("radio", { name: "Queue" })).toBeChecked();
    expect(screen.getByRole("button", { name: /Pause queue/ })).toBeInTheDocument();

    await user.click(within(views).getByRole("radio", { name: "Usage" }));
    expect(await screen.findByRole("heading", { name: "LLM" }, LAZY)).toBeInTheDocument();
    expect(router.state.location.href).toBe("/queue?view=usage");
    expect(screen.getByRole("heading", { level: 1, name: "Activity" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Pause queue/ })).not.toBeInTheDocument();

    await user.click(within(screen.getByRole("radiogroup", { name: "Activity view" })).getByRole("radio", { name: "Queue" }));
    await waitFor(() => expect(router.state.location.href).toBe("/queue"));
    expect(screen.queryByRole("heading", { name: "LLM" })).not.toBeInTheDocument();
  });

  it("shows members the queue only, even at ?view=usage", async () => {
    mockFetchMe.mockResolvedValue(MEMBER_USER);
    installApi();
    renderAt("/queue?view=usage");
    expect(await screen.findByRole("heading", { level: 1, name: "Activity" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("activity-summary")).toHaveTextContent(/nothing waiting/));
    expect(screen.queryByRole("radiogroup", { name: "Activity view" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "LLM" })).not.toBeInTheDocument();
    expect(calledWith("/api/v1/usage/sources", {})).toBe(false);
  });
});

describe("Usage view: LLM", () => {
  it("shows the four numbers and the breakdown by task, then by model and by day", async () => {
    installApi();
    renderAt("/queue?view=usage");
    const user = userEvent.setup();

    await waitFor(() => expect(screen.getByTestId("usage-total-calls")).toHaveTextContent("1,234"), LAZY);
    const totals = screen.getByLabelText("LLM totals");
    expect(within(totals).getByText("5,600,000")).toBeInTheDocument();
    expect(within(totals).getByText("900,000")).toBeInTheDocument();
    expect(within(totals).getByText("$12.34")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Cost per day/ })).toBeInTheDocument();

    const byTask = await screen.findByRole("table", { name: "LLM usage by task" });
    expect(within(byTask).getByText("classify_type")).toBeInTheDocument();
    expect(within(byTask).getByText("$6.50")).toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "By model" }));
    const byModel = await screen.findByRole("table", { name: "LLM usage by model" });
    expect(within(byModel).getByText("mistral/mistral-large-4")).toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "By day" }));
    const byDay = await screen.findByRole("table", { name: "LLM usage by day" });
    expect(within(byDay).getByText("2026-12-05")).toBeInTheDocument();
    expect(within(byDay).getByRole("columnheader", { name: "Day" })).toBeInTheDocument();
  });

  it("shows an empty state instead of the chart and the breakdown", async () => {
    installApi({
      usage: makeUsage({ buckets: [], totals: { calls: 0, input_tokens: 0, output_tokens: 0, cost_usd: null } }),
    });
    renderAt("/queue?view=usage");
    expect(await screen.findByText("No LLM calls in the last 30 days", undefined, LAZY)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: /LLM usage/ })).not.toBeInTheDocument();
    expect(screen.getByTestId("usage-total-calls")).toHaveTextContent("0");
  });
});

describe("Usage view: date range", () => {
  it("asks both endpoints for the last 30 days, then 7 days, then a custom range", async () => {
    installApi();
    renderAt("/queue?view=usage");
    const user = userEvent.setup();
    const days30 = presetRange("30d", Date.now());
    const days7 = presetRange("7d", Date.now());

    const range = await screen.findByRole("radiogroup", { name: "Date range" }, LAZY);
    expect(within(range).getByRole("radio", { name: "Last 30 days" })).toBeChecked();
    await waitFor(() => {
      expect(calledWith("/api/v1/admin/usage", { group_by: "day", from: days30.from, to: days30.to })).toBe(true);
      expect(calledWith("/api/v1/usage/sources", { group: "source", from: days30.from, to: days30.to })).toBe(true);
    });

    await user.click(within(range).getByRole("radio", { name: "Last 7 days" }));
    await waitFor(() => {
      expect(calledWith("/api/v1/admin/usage", { group_by: "task", from: days7.from, to: days7.to })).toBe(true);
      expect(calledWith("/api/v1/usage/sources", { from: days7.from, to: days7.to })).toBe(true);
    });

    // Custom starts from the range on screen; the days are typed as on the former usage page.
    await user.click(within(range).getByRole("radio", { name: "Custom" }));
    const from = screen.getByLabelText("From (inclusive)");
    const to = screen.getByLabelText(/^to \(exclusive\)$/i);
    expect(from).toHaveValue(days7.from);
    expect(to).toHaveValue(days7.to);
    await user.clear(from);
    await user.type(from, "2026-11-01");
    await user.clear(to);
    await user.type(to, "2026-12-01");
    await waitFor(() => {
      expect(calledWith("/api/v1/admin/usage", { from: "2026-11-01", to: "2026-12-01" })).toBe(true);
      expect(calledWith("/api/v1/usage/sources", { from: "2026-11-01", to: "2026-12-01" })).toBe(true);
    });
  });

  it("refuses a custom range that ends before it starts, without asking the API", async () => {
    installApi();
    renderAt("/queue?view=usage");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: "Custom" }, LAZY));
    const from = screen.getByLabelText("From (inclusive)");
    const to = screen.getByLabelText(/^to \(exclusive\)$/i);
    await user.clear(from);
    await user.type(from, "2026-12-05");
    await user.clear(to);
    await user.type(to, "2026-12-01");
    expect(await screen.findByText(/The last day must come after the first/)).toHaveAttribute("role", "alert");
    expect(screen.queryByRole("heading", { name: "LLM" })).not.toBeInTheDocument();
    expect(calledWith("/api/v1/usage/sources", { from: "2026-12-05", to: "2026-12-01" })).toBe(false);
  });
});

describe("Usage view: external APIs", () => {
  it("lists every source with requests, cache share, errors, rate limits and latency", async () => {
    installApi();
    renderAt("/queue?view=usage");
    const table = await screen.findByRole("table", { name: "External API usage by source" }, LAZY);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getAllByRole("cell")[0]!.textContent)).toEqual([
      "Semantic Scholar",
      "Crossref",
      "arXiv",
      "bioRxiv",
      "PubMed",
      "Unpaywall paused",
    ]);
    const s2 = within(rows[0]!).getAllByRole("cell").map((cell) => cell.textContent);
    expect(s2.slice(1, 6)).toEqual(["1,204", "40%", "0", "37", "412 ms"]);
    const crossref = within(rows[1]!).getAllByRole("cell").map((cell) => cell.textContent);
    expect(crossref.slice(1, 6)).toEqual(["310", "0%", "3", "0", "1.5 s"]);
    expect(within(rows[2]!).getAllByRole("cell").map((cell) => cell.textContent).slice(1, 6)).toEqual([
      "0",
      "—",
      "0",
      "0",
      "—",
    ]);
    expect(within(rows[0]!).getByRole("img", { name: /Semantic Scholar: requests per day over 30 days, at most 1,204/ })).toBeInTheDocument();
    expect(within(rows[2]!).getByRole("img", { name: "arXiv: no request on these 30 days" })).toBeInTheDocument();
    expect(screen.getByText("1,514 requests · 35% from the cache")).toBeInTheDocument();
  });

  it("opens a source's outcomes and its breaker state", async () => {
    installApi();
    renderAt("/queue?view=usage");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Semantic Scholar" }, LAZY));
    const s2 = await screen.findByRole("dialog");
    expect(within(s2).getByLabelText("Semantic Scholar: outcomes")).toBeInTheDocument();
    expect(within(s2).getByText("Rate-limited (429)").nextSibling).toHaveTextContent("37");
    expect(within(s2).getByText("Not found (404)").nextSibling).toHaveTextContent("67");
    expect(within(s2).getByText("Circuit breaker").nextSibling).toHaveTextContent("Closed");
    await user.keyboard("{Escape}");

    await user.click(screen.getByRole("button", { name: "Unpaywall paused" }));
    const unpaywall = await screen.findByRole("dialog");
    expect(within(unpaywall).getByText("Refused, breaker open").nextSibling).toHaveTextContent("5");
    expect(within(unpaywall).getByText("Circuit breaker").nextSibling).toHaveTextContent("Open, retries in 4 min");
  });

  it("shows an empty state when no request went out in the range", async () => {
    installApi({
      sources: makeSources({
        buckets: ["s2", "crossref", "arxiv", "biorxiv", "pubmed", "unpaywall"].map((key) => bucket(key)),
        totals: { requests: 0, cache_hits: 0, errors: 0, rate_limited: 0, outcomes: { ...NO_OUTCOMES } },
      }),
    });
    renderAt("/queue?view=usage");
    expect(await screen.findByText("No requests to external APIs in the last 30 days", undefined, LAZY)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "External API usage by source" })).not.toBeInTheDocument();
  });

  it("shows 'not allowed' when the API answers 403", async () => {
    installApi({ sources: "forbidden" });
    renderAt("/queue?view=usage");
    expect(await screen.findByText("Not allowed", undefined, LAZY)).toBeInTheDocument();
  });
});
