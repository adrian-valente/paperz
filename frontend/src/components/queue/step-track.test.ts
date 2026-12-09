import { enqueuedByLabel, originPhrase, shortTitle } from "@/components/queue/queue-labels";
import { currentStepFill, describeStep, stepIndex } from "@/components/queue/step-track";

describe("describeStep", () => {
  it.each([
    ["resolve", null, "Resolve"],
    ["pdf_search", null, "Find PDF"],
    ["analyze", null, "Analyze"],
    ["analyze", "summarize", "Analyze · summarize, step 2 of 7"],
    ["analyze", "embed", "Analyze · embed, step 7 of 7"],
    ["analyze", "new_substep", "Analyze · new substep"],
    ["explore", "summarize", "Explore"],
    [null, null, "Starting"],
    ["something_else", null, "something_else"],
  ])("%s / %s → %s", (step, substep, expected) => {
    expect(describeStep(step, substep)).toBe(expected);
  });

  it("orders the five steps and fills the current one by its sub-step", () => {
    expect(stepIndex("resolve")).toBe(0);
    expect(stepIndex("explore")).toBe(4);
    expect(stepIndex(null)).toBe(-1);
    expect(currentStepFill("parse", null)).toBe(0.45);
    expect(currentStepFill("analyze", "classify_type")).toBeCloseTo(0.5 / 7);
    expect(currentStepFill("analyze", "embed")).toBeCloseTo(6.5 / 7);
  });
});

describe("queue labels", () => {
  const RUN = {
    id: "run-1",
    seed_paper: { id: "p", title: "Freehand: The Bitter Lesson Comes to Agent Harnesses" },
  } as Parameters<typeof enqueuedByLabel>[1] extends readonly (infer R)[] | undefined ? R : never;

  it("shortens a title to the part before its colon", () => {
    expect(shortTitle("Freehand: The Bitter Lesson")).toBe("Freehand");
    expect(shortTitle("Attention Is All You Need")).toBe("Attention Is All You Need");
    expect(shortTitle(null)).toBe("Untitled paper");
  });

  it("names who enqueued an item", () => {
    expect(enqueuedByLabel({ exploration_run_id: "run-1", enqueued_by: null }, [RUN], null)).toBe("Freehand");
    expect(enqueuedByLabel({ exploration_run_id: "run-x", enqueued_by: null }, [RUN], null)).toBe("exploration");
    expect(enqueuedByLabel({ exploration_run_id: null, enqueued_by: "user-me" }, [], "user-me")).toBe("you");
    expect(enqueuedByLabel({ exploration_run_id: null, enqueued_by: "0123456789ab" }, [], "user-me")).toBe(
      "user 01234567",
    );
    expect(enqueuedByLabel({ exploration_run_id: null, enqueued_by: null }, [], null)).toBe("system");
    expect(originPhrase({ exploration_run_id: "run-1", enqueued_by: null }, [RUN], null)).toBe("Explored from Freehand");
    expect(originPhrase({ exploration_run_id: null, enqueued_by: "user-me" }, [], "user-me")).toBe("Added by you");
  });
});
