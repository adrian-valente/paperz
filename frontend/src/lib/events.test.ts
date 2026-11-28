import { EVENT_TYPES, parseEvent, queryKeysForEvent } from "@/lib/events";
import { queryKeys } from "@/lib/query-keys";

describe("parseEvent", () => {
  it("parses every documented event type", () => {
    const samples = [
      {
        type: "queue.item",
        item_id: "i",
        paper_id: "p",
        state: "running",
        priority: 100,
        error: null,
      },
      { type: "queue.step", item_id: "i", paper_id: "p", step: "resolve", started_at: "2026-11-26T10:00:00Z" },
      { type: "analysis.substep", item_id: "i", paper_id: "p", substep: "summarize" },
      { type: "queue.state", paused: true, concurrency: 1, reason: "lunch" },
      { type: "paper.status", paper_id: "p", status: "ready" },
      {
        type: "exploration_run",
        run_id: "r",
        seed_paper_id: "p",
        state: "active",
        counts: { discovered: 3, queued: 2 },
      },
      { type: "source.paused", source: "s2", until: null },
    ];
    for (const sample of samples) {
      expect(parseEvent(JSON.stringify(sample))).toEqual(sample);
    }
    expect(EVENT_TYPES).toHaveLength(samples.length);
  });

  it("keeps snake_case field names (mirrors contracts/events.py)", () => {
    const event = parseEvent(
      JSON.stringify({ type: "queue.item", item_id: "1", paper_id: "2", state: "done", priority: 40, error: "x" }),
    );
    expect(event).toMatchObject({ item_id: "1", paper_id: "2", error: "x" });
  });

  it("returns null for malformed or unknown payloads", () => {
    expect(parseEvent("not json")).toBeNull();
    expect(parseEvent('"string"')).toBeNull();
    expect(parseEvent("{}")).toBeNull();
    expect(parseEvent(JSON.stringify({ type: "unknown.event" }))).toBeNull();
    expect(parseEvent(JSON.stringify({ type: 42 }))).toBeNull();
  });
});

describe("queryKeysForEvent", () => {
  it("maps queue events to the queue key", () => {
    expect(queryKeysForEvent(parseEvent(JSON.stringify({ type: "queue.item", item_id: "i", paper_id: "p", state: "queued", priority: 1, error: null }))!)).toEqual([queryKeys.queue()]);
    expect(queryKeysForEvent(parseEvent(JSON.stringify({ type: "queue.step", item_id: "i", paper_id: "p", step: "resolve", started_at: "t" }))!)).toEqual([queryKeys.queue()]);
    expect(queryKeysForEvent(parseEvent(JSON.stringify({ type: "queue.state", paused: false, concurrency: 1, reason: null }))!)).toEqual([queryKeys.queue()]);
  });

  it("maps analysis.substep to the affected paper's detail query", () => {
    expect(
      queryKeysForEvent(
        parseEvent(JSON.stringify({ type: "analysis.substep", item_id: "i", paper_id: "p", substep: "classify_citations" }))!,
      ),
    ).toEqual([queryKeys.papers.detail("p")]);
    expect(queryKeys.papers.detail("p")).toEqual(["papers", "detail", "p"]);
  });

  it("maps paper.status to all papers queries (lists and details)", () => {
    expect(queryKeysForEvent(parseEvent(JSON.stringify({ type: "paper.status", paper_id: "p", status: "needs_pdf" }))!)).toEqual([queryKeys.papers.all]);
    expect(queryKeys.papers.all).toEqual(["papers"]);
    expect(queryKeys.papers.detail("p").slice(0, 1)).toEqual(queryKeys.papers.all);
  });

  it("maps exploration_run to runs and queue", () => {
    expect(
      queryKeysForEvent(
        parseEvent(JSON.stringify({ type: "exploration_run", run_id: "r", seed_paper_id: "p", state: "done", counts: {} }))!,
      ),
    ).toEqual([queryKeys.explorationRuns(), queryKeys.queue()]);
  });

  it("maps source.paused to the sources key", () => {
    expect(queryKeysForEvent(parseEvent(JSON.stringify({ type: "source.paused", source: "arxiv", until: "2026-11-26T11:00:00Z" }))!)).toEqual([queryKeys.sources()]);
  });
});
