import { enqueuedByLabel, originPhrase } from "@/components/queue/queue-labels";
import { currentStepFill, describeStep, stepIndex } from "@/components/queue/step-track";

describe("describeStep", () => {
  it.each([
    ["resolve", null, "Resolve"],
    ["pdf_search", null, "Find PDF"],
    ["analyze", null, "Analyze"],
    ["analyze", "summarize", "Analyze · summarize, step 2 of 7"],
    ["analyze", "embed", "Analyze · embed, step 7 of 7"],
    ["analyze", "new_substep", "Analyze · new substep"],
    ["references", null, "References"],
    [null, null, "Starting"],
    ["something_else", null, "something_else"],
  ])("%s / %s → %s", (step, substep, expected) => {
    expect(describeStep(step, substep)).toBe(expected);
  });

  it("orders the five steps and fills the current one by its sub-step", () => {
    expect(stepIndex("resolve")).toBe(0);
    expect(stepIndex("references")).toBe(4);
    expect(stepIndex(null)).toBe(-1);
    expect(currentStepFill("parse", null)).toBe(0.45);
    expect(currentStepFill("analyze", "classify_type")).toBeCloseTo(0.5 / 7);
    expect(currentStepFill("analyze", "embed")).toBeCloseTo(6.5 / 7);
  });
});

describe("queue labels", () => {
  it("names who enqueued an item", () => {
    expect(enqueuedByLabel({ enqueued_by: "user-me" }, "user-me")).toBe("you");
    expect(enqueuedByLabel({ enqueued_by: "0123456789ab" }, "user-me")).toBe("user 01234567");
    expect(enqueuedByLabel({ enqueued_by: null }, null)).toBe("system");
    expect(originPhrase({ enqueued_by: "user-me" }, "user-me")).toBe("Added by you");
    expect(originPhrase({ enqueued_by: null }, null)).toBe("Queued by the system");
  });
});
