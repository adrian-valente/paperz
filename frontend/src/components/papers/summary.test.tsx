/**
 * Summary card tests (design §6.5(b), planning T23): every default paper type's summary layout
 * — fields rendered in the order the API sends them, with the schema's label and description,
 * `null` values as "Not reported", list-typed values as lists, the tldr prominent and
 * contributions as a list. The six type keys and their fields are the defaults of design
 * §6.5(a) (`DEFAULT_PAPER_TYPES`).
 */
import { render, screen, within } from "@testing-library/react";

import { DEFAULT_PAPER_TYPES } from "@/components/papers/paper-type-colors";
import { SummaryCard } from "@/components/papers/summary";
import { summaryFieldItems } from "@/components/papers/summary-fields";
import type { SummaryFieldOut, SummaryOut } from "@/components/papers/use-papers";

/** Humanized label for a field key, as a taxonomy's schema title would read. */
function labelOf(key: string): string {
  return key
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

/** A summary for a default type: every schema field with a value, one null, one list. */
function makeSummary(typeKey: string, fields: readonly string[]): SummaryOut {
  const summaryFields: SummaryFieldOut[] = fields.map((key, index) => ({
    key,
    label: labelOf(key),
    description: `What ${labelOf(key).toLowerCase()} means here.`,
    type: index === fields.length - 1 ? "array" : "string",
    value:
      index === 0
        ? null // first field not reported
        : index === fields.length - 1
          ? JSON.stringify([`${labelOf(key)} item one`, `${labelOf(key)} item two`])
          : `${labelOf(key)} value`,
  }));
  return {
    type_key: typeKey,
    type_version: 1,
    fields: summaryFields,
    tldr: `Tldr of the ${typeKey} paper.`,
    contributions: ["First contribution", "Second contribution"],
    model: "mistral/mistral-large-4",
    prompt_version: 3,
    version: 2,
    stale: false,
    created_at: "2026-11-28T16:45:00Z",
  };
}

describe("summaryFieldItems", () => {
  it("returns null for plain string fields and null values", () => {
    expect(summaryFieldItems({ key: "k", label: "K", type: "string", value: "hello" })).toBeNull();
    expect(summaryFieldItems({ key: "k", label: "K", type: "array", value: null })).toBeNull();
    expect(summaryFieldItems({ key: "k", label: "K", type: "array", value: "  " })).toBeNull();
  });

  it("parses JSON arrays, newline lists and bullet lists", () => {
    expect(
      summaryFieldItems({ key: "k", label: "K", type: "array", value: '["a", "b"]' }),
    ).toEqual(["a", "b"]);
    expect(
      summaryFieldItems({ key: "k", label: "K", type: "list", value: "one\ntwo\nthree" }),
    ).toEqual(["one", "two", "three"]);
    expect(
      summaryFieldItems({ key: "k", label: "K", type: "array", value: "- a\n* b" }),
    ).toEqual(["a", "b"]);
  });

  it("treats a single-line list value as one item", () => {
    expect(summaryFieldItems({ key: "k", label: "K", type: "array", value: "only" })).toEqual([
      "only",
    ]);
  });
});

describe("SummaryCard — every default type's layout", () => {
  for (const paperType of DEFAULT_PAPER_TYPES) {
    it(`renders the ${paperType.key} summary: schema fields in order, tldr, contributions`, () => {
      const summary = makeSummary(paperType.key, paperType.fields);
      render(<SummaryCard summary={summary} typeName={paperType.name} />);

      // tldr prominent, contributions as a list.
      expect(screen.getByTestId("summary-tldr")).toHaveTextContent(`Tldr of the ${paperType.key} paper.`);
      const contributions = screen.getByText("Contributions").closest("div") as HTMLElement;
      expect(within(contributions).getAllByRole("listitem")).toHaveLength(2);

      // every field of the type's schema, in order, with label and description.
      const fieldLabels = screen
        .getAllByText((_, element) => element?.tagName === "DT" && element.textContent != null && element.textContent.includes("—"))
        .map((element) => element.textContent ?? "");
      expect(fieldLabels).toHaveLength(paperType.fields.length);
      paperType.fields.forEach((key, index) => {
        expect(fieldLabels[index]).toContain(labelOf(key));
        expect(fieldLabels[index]).toContain(`What ${labelOf(key).toLowerCase()} means here.`);
      });

      // the first field was null → "Not reported"; the last is a list → two list items.
      expect(screen.getByText("Not reported")).toBeInTheDocument();
      const lastFieldKey = paperType.fields[paperType.fields.length - 1] ?? "";
      expect(screen.getByText(`${labelOf(lastFieldKey)} item one`).closest("ul")).not.toBeNull();
      expect(screen.getByText(`${labelOf(lastFieldKey)} item two`)).toBeInTheDocument();

      // the type badge carries the type key and name.
      const badge = screen.getByTitle(`Primary type: ${paperType.key}`);
      expect(badge).toHaveTextContent(paperType.name);
    });
  }

  it("shows the model/prompt/summary versions and a stale badge when stale", () => {
    const methodType = DEFAULT_PAPER_TYPES.find((t) => t.key === "method");
    expect(methodType).toBeDefined();
    const summary = { ...makeSummary("method", methodType?.fields ?? []), stale: true };
    render(<SummaryCard summary={summary} typeName="Method / tool / algorithm" />);
    expect(screen.getByText(/model mistral\/mistral-large-4/)).toBeInTheDocument();
    expect(screen.getByText(/prompt v3/)).toBeInTheDocument();
    expect(screen.getByText(/summary v2/)).toBeInTheDocument();
    expect(screen.getByText("stale")).toBeInTheDocument();
  });

  it("renders an empty state when there is no summary", () => {
    render(<SummaryCard summary={null} typeName={null} />);
    expect(screen.getByText(/No summary yet/)).toBeInTheDocument();
  });
});
