/**
 * Summary row tests (design §6.5(b), planning T23, sprint 5 slide 05): every default paper type's
 * summary layout — contributions first (three, then "N more"), then the fields in the order the
 * API sends them with the schema's label (its description as the tooltip), `null` values as "Not
 * reported", list-typed values as lists, objects as labelled lines; the footer with the model,
 * prompt and versions, Expand all and Collapse; the stale note. The six type keys and their
 * fields are the defaults of design §6.5(a) (`DEFAULT_PAPER_TYPES`). (The TL;DR is in the
 * header.)
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";

import { DEFAULT_PAPER_TYPES } from "@/components/papers/paper-type-colors";
import { SHOWN_CONTRIBUTIONS, SummaryPanel } from "@/components/papers/summary";
import { humanizeKey, parseSummaryValue, summaryFieldItems } from "@/components/papers/summary-fields";
import type { SummaryFieldOut, SummaryOut } from "@/components/papers/use-papers";

function renderPanel(ui: ReactElement) {
  return render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);
}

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

describe("SummaryPanel — every default type's layout", () => {
  for (const paperType of DEFAULT_PAPER_TYPES) {
    it(`renders the ${paperType.key} summary: contributions first, then the schema fields in order`, () => {
      const summary = makeSummary(paperType.key, paperType.fields);
      renderPanel(<SummaryPanel paperId="p1" summary={summary} typeName={paperType.name} />);

      const contributions = screen.getByRole("region", { name: "Contributions" });
      expect(within(contributions).getAllByRole("listitem")).toHaveLength(2);

      // every field of the type's schema, in order, with its label (description as the tooltip).
      const fieldLabels = screen.getAllByText((_, element) => element?.tagName === "DT");
      expect(fieldLabels.map((element) => element.textContent)).toEqual(paperType.fields.map(labelOf));
      paperType.fields.forEach((key, index) => {
        expect(fieldLabels[index]).toHaveAttribute("title", `What ${labelOf(key).toLowerCase()} means here.`);
      });
      const firstLabel = fieldLabels[0];
      expect(firstLabel).toBeDefined();
      expect(contributions.compareDocumentPosition(firstLabel!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

      // the first field was null → "Not reported"; the last is a list → two list items.
      expect(screen.getByText("Not reported")).toBeInTheDocument();
      const lastFieldKey = paperType.fields[paperType.fields.length - 1] ?? "";
      expect(screen.getByText(`${labelOf(lastFieldKey)} item one`).closest("ul")).not.toBeNull();
      expect(screen.getByText(`${labelOf(lastFieldKey)} item two`)).toBeInTheDocument();

      // the footer names the type's fields.
      expect(screen.getByText(new RegExp(`^${paperType.name.split(" / ")[0]} paper fields`))).toBeInTheDocument();
    });
  }

  it("shows the model, prompt and versions in the footer, and the stale note with a re-run", () => {
    const methodType = DEFAULT_PAPER_TYPES.find((t) => t.key === "method");
    expect(methodType).toBeDefined();
    const summary = { ...makeSummary("method", methodType?.fields ?? []), stale: true };
    renderPanel(<SummaryPanel paperId="p1" summary={summary} typeName="Method / tool / algorithm" />);
    expect(screen.getByText(/model mistral\/mistral-large-4/)).toHaveTextContent(/prompt v3/);
    expect(screen.getByText(/model mistral\/mistral-large-4/)).toHaveTextContent(/summary v2/);
    expect(screen.getByText("Summary out of date")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-run summary" })).toBeInTheDocument();
  });

  it("shows three contributions, then N more", async () => {
    const summary = {
      ...makeSummary("method", ["problem"]),
      contributions: ["One", "Two", "Three", "Four", "Five"],
    };
    renderPanel(<SummaryPanel paperId="p1" summary={summary} />);
    const contributions = screen.getByRole("region", { name: "Contributions" });
    expect(within(contributions).getAllByRole("listitem")).toHaveLength(SHOWN_CONTRIBUTIONS);
    await userEvent.click(within(contributions).getByRole("button", { name: "2 more contributions" }));
    expect(within(contributions).getAllByRole("listitem")).toHaveLength(5);
    expect(within(contributions).getByRole("button", { name: "Fewer contributions" })).toBeInTheDocument();
  });

  it("Expand all opens every clamped field; Collapse closes the row", async () => {
    const onCollapse = vi.fn();
    const summary = { ...makeSummary("method", ["problem", "key_idea"]), contributions: ["1", "2", "3", "4"] };
    renderPanel(<SummaryPanel paperId="p1" summary={summary} onCollapse={onCollapse} />);
    const expand = screen.getByRole("button", { name: "Expand all" });
    await userEvent.click(expand);
    expect(screen.getByRole("button", { name: "Clamp long fields" })).toHaveAttribute("aria-pressed", "true");
    // Every contribution is shown and nothing is clamped.
    expect(within(screen.getByRole("region", { name: "Contributions" })).getAllByRole("listitem")).toHaveLength(4);
    expect(document.querySelector(".line-clamp-3")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Collapse" }));
    expect(onCollapse).toHaveBeenCalled();
  });

  it("renders an empty state when there is no summary", () => {
    renderPanel(<SummaryPanel paperId="p1" summary={null} typeName={null} />);
    expect(screen.getByText(/No summary yet/)).toBeInTheDocument();
  });
});

describe("structured summary values (lists and objects serialized as JSON by the API)", () => {
  const field = (value: string | null, type = "string"): SummaryFieldOut => ({
    key: "k",
    label: "K",
    type,
    value,
  });

  it("parses objects, lists of objects and lists regardless of the declared type", () => {
    expect(parseSummaryValue(field(null))).toEqual({ kind: "empty" });
    expect(parseSummaryValue(field("plain text"))).toEqual({ kind: "text", text: "plain text" });
    expect(parseSummaryValue(field('["a", "b"]', "string"))).toEqual({
      kind: "list",
      items: [
        { kind: "text", text: "a" },
        { kind: "text", text: "b" },
      ],
    });
    expect(parseSummaryValue(field('{"metrics": ["F1"], "baselines": null}', "object"))).toEqual({
      kind: "record",
      entries: [
        { key: "metrics", label: "Metrics", value: { kind: "list", items: [{ kind: "text", text: "F1" }] } },
        { key: "baselines", label: "Baselines", value: { kind: "empty" } },
      ],
    });
    expect(parseSummaryValue(field("[not json"))).toEqual({ kind: "text", text: "[not json" });
    expect(humanizeKey("prior_limitations")).toBe("Prior limitations");
  });

  it("renders a method paper's evaluation object as labelled lines, not raw JSON", () => {
    const summary: SummaryOut = {
      ...makeSummary("method", ["problem"]),
      fields: [
        {
          key: "evaluation",
          label: "Evaluation",
          description: "Datasets, baselines, metrics.",
          type: "object",
          value: JSON.stringify({
            metrics: ["GLUE score", "SQuAD F1"],
            datasets: ["GLUE", "SQuAD v1.1"],
            baselines: ["OpenAI GPT"],
          }),
        },
        {
          key: "key_findings",
          label: "Key findings",
          type: "string",
          value: JSON.stringify([{ finding: "21 subsets", evidence: "scRNA-seq" }]),
        },
      ],
    };
    renderPanel(<SummaryPanel paperId="p1" summary={summary} typeName="Method / tool / algorithm" />);
    expect(screen.queryByText(/\{"metrics"/)).not.toBeInTheDocument();
    // One labelled line per entry (slide 05: "Metrics …", "Datasets …", "Baselines …").
    expect(screen.getByText("Metrics")).toBeInTheDocument();
    expect(screen.getByText("GLUE score; SQuAD F1")).toBeInTheDocument();
    expect(screen.getByText("Baselines")).toBeInTheDocument();
    // a list of objects renders each object's entries
    expect(screen.getByText("Finding")).toBeInTheDocument();
    expect(screen.getByText("21 subsets")).toBeInTheDocument();
  });
});
