import { describe, expect, it } from "vitest";

import { diffLines, hasChanges } from "@/components/admin/diff";
import { extractTemplateVariables } from "@/components/admin/template-vars";

describe("diffLines", () => {
  it("marks added, removed and unchanged lines", () => {
    expect(diffLines("a\nb\nc", "a\nx\nc")).toEqual([
      { kind: "same", text: "a" },
      { kind: "remove", text: "b" },
      { kind: "add", text: "x" },
      { kind: "same", text: "c" },
    ]);
  });

  it("handles appends and empty inputs", () => {
    expect(diffLines("", "a")).toEqual([{ kind: "add", text: "a" }]);
    expect(diffLines("a", "a")).toEqual([{ kind: "same", text: "a" }]);
    expect(diffLines("", "")).toEqual([]);
  });

  it("hasChanges compares texts", () => {
    expect(hasChanges("a", "b")).toBe(true);
    expect(hasChanges("a", "a")).toBe(false);
  });
});

describe("extractTemplateVariables", () => {
  it("collects the top-level names of {{ ... }} placeholders, sorted and deduped", () => {
    const template = [
      "Classify this paper.",
      "{% for t in paper_types %}- {{ t.key }}: {{ t.description }}{% endfor %}",
      "Title: {{ title }}",
      "Abstract: {{ abstract }}",
      "Again: {{ title }}",
    ].join("\n");
    expect(extractTemplateVariables(template)).toEqual([
      "abstract",
      "paper_types",
      "t",
      "title",
    ]);
  });

  it("returns an empty list when the template has no variables", () => {
    expect(extractTemplateVariables("no variables here")).toEqual([]);
  });
});
