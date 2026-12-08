/**
 * Citation-type chips, the override form and the context card (design §4.3, §6.5(d), §11;
 * planning T23; sprint 5 slide 05): a chip per effective type with a bar in the type's theme
 * colour; while a human override is in effect the LLM answer shows as "LLM suggests …"; the
 * context card lists the in-text sentences with their section and "Read at p. N", the types and
 * who set them, and Change type, which saves through `PATCH /citations/{id}`.
 */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { DEFAULT_CITATION_TYPES } from "@/components/papers/citation-type-colors";
import {
  citationTypeOptions,
  citationTypeTokenColor,
  compareCitationTypes,
  contextCount,
  sectionKindLabel,
  shortCitationTypeLabel,
} from "@/components/papers/citation-type-meta";
import {
  CitationContextCard,
  CitationTypeChips,
  CitationTypeOverrideForm,
} from "@/components/papers/citation-types";
import { installDomStubs, mockApi, ok, makeCitationEdge, makeListItem } from "@/components/papers/test-mocks";
import { renderInRouter } from "@/components/papers/test-router";
import type { CitationEdge } from "@/components/papers/use-papers";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
});

const EDGE: CitationEdge = makeCitationEdge(makeListItem({ id: "citing-1" }), {
  id: "citation-1",
  kind: "library",
  cited: makeListItem({ id: "cited-1", title: "Deep Residual Learning" }),
  raw_reference: null,
  context_details: [
    {
      sentence: "Following He et al. (2016), we use residual connections.",
      section_kind: "methods",
      page: 4,
    },
    {
      sentence: "Our best models use the same residual setup as ResNet.",
      section_kind: "results",
      page: 8,
    },
  ],
  contexts: [
    "Following He et al. (2016), we use residual connections.",
    "Our best models use the same residual setup as ResNet.",
  ],
  types: [
    {
      key: "uses_method",
      confidence: 1.0,
      rationale: "Set by a human.",
      source: "human",
    },
  ],
  human_override: true,
  llm_suggestion: [
    { key: "builds_on", confidence: 0.7, rationale: "Extends ResNet.", source: "llm" },
  ],
});

describe("citationTypeOptions / sectionKindLabel", () => {
  it("offers the defaults plus the edge's keys", () => {
    const options = citationTypeOptions(EDGE);
    for (const key of DEFAULT_CITATION_TYPES) expect(options).toContain(key);
    expect(options).toContain("uses_method");
    expect(options).toContain("builds_on");
  });

  it("labels section kinds", () => {
    expect(sectionKindLabel("methods")).toBe("Methods");
    expect(sectionKindLabel("data_availability")).toBe("Data availability");
    expect(sectionKindLabel(null)).toBe("unknown section");
    expect(sectionKindLabel("weird")).toBe("weird");
  });
});

describe("citation-type helpers", () => {
  it("maps the default types to their theme tokens and short words, custom keys to the palette", () => {
    expect(citationTypeTokenColor("compares_against")).toBe("var(--color-cite-compares)");
    expect(citationTypeTokenColor("uses_data")).toBe("var(--color-cite-uses-data)");
    expect(citationTypeTokenColor("custom_type")).toMatch(/^hsl\(/);
    expect(shortCitationTypeLabel("compares_against")).toBe("Compares");
    expect(shortCitationTypeLabel("custom_type")).toBe("Custom type");
    expect(["background", "custom", "uses_data"].sort(compareCitationTypes)).toEqual(["uses_data", "background", "custom"]);
    expect(contextCount(EDGE)).toBe(2);
  });
});

describe("CitationTypeChips", () => {
  it("renders one chip per effective type with the type's colour bar", async () => {
    await renderInRouter(<CitationTypeChips edge={EDGE} />);
    const chip = screen.getByTitle(/Uses method/);
    expect(chip).toHaveAttribute("data-citation-type", "uses_method");
    expect(chip).toHaveTextContent("Uses method");
    expect(chip.querySelector("span")?.style.backgroundColor).toBe("var(--color-cite-uses-method)");
  });

  it('shows the LLM suggestion as muted "LLM suggests" chips while overridden', async () => {
    await renderInRouter(<CitationTypeChips edge={EDGE} />);
    expect(screen.getByText("LLM suggests")).toBeInTheDocument();
    expect(screen.getByTitle(/Builds on/)).toHaveAttribute("data-citation-type", "builds_on");
  });

  it("renders nothing when the edge has no types and no suggestion", () => {
    const { container } = render(
      <CitationTypeChips edge={makeCitationEdge(makeListItem(), { types: [], llm_suggestion: [] })} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe("CitationTypeOverrideForm", () => {
  it("saves the selected types through PATCH /citations/{id}", async () => {
    mockApi.PATCH.mockResolvedValue(ok(EDGE));
    const onDone = vi.fn();
    await renderInRouter(<CitationTypeOverrideForm edge={EDGE} onDone={onDone} />);
    for (const key of DEFAULT_CITATION_TYPES) {
      expect(screen.getByLabelText(new RegExp(key.replace(/_/g, " "), "i"))).toBeInTheDocument();
    }
    const usesMethod = screen.getByLabelText(/Uses method/i);
    expect(usesMethod).toBeChecked();
    await userEvent.click(usesMethod);
    await userEvent.click(screen.getByLabelText(/Supports/i));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/citations/{citation_id}", {
        params: { path: { citation_id: "citation-1" } },
        body: { types: ["supports"] },
      }),
    );
    await waitFor(() => expect(onDone).toHaveBeenCalled());
  });

  it("shows the LLM suggestion while overridden", async () => {
    await renderInRouter(<CitationTypeOverrideForm edge={EDGE} onDone={() => undefined} />);
    expect(screen.getByText(/LLM suggested: Builds on/)).toBeInTheDocument();
  });
});

describe("CitationContextCard", () => {
  async function open(edge: CitationEdge, startWith: "context" | "type" = "context") {
    await renderInRouter(
      <CitationContextCard edge={edge} startWith={startWith}>
        <button type="button">Open the card</button>
      </CitationContextCard>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Open the card" }));
    return screen.findByTestId("citation-context-card");
  }

  it("shows the sentences with their section and Read at p. N, the types and who set them", async () => {
    const card = await open(EDGE);
    expect(card).toHaveTextContent("Following He et al. (2016), we use residual connections.");
    expect(card).toHaveTextContent("Our best models use the same residual setup as ResNet.");
    expect(screen.getByText("Cited in Methods")).toBeInTheDocument();
    expect(screen.getByText("Cited in Results")).toBeInTheDocument();
    const pageLink = screen.getByRole("link", { name: "Read at p. 4" });
    expect(pageLink).toHaveAttribute("href", expect.stringContaining("/papers/citing-1/read"));
    expect(pageLink).toHaveAttribute("href", expect.stringContaining("page=4"));
    expect(screen.getByRole("link", { name: "Read at p. 8" })).toBeInTheDocument();
    expect(screen.getByText("by you")).toBeInTheDocument();
  });

  it("switches to Change type in place, and back on Cancel", async () => {
    await open(EDGE);
    await userEvent.click(screen.getByRole("button", { name: "Change type" }));
    expect(screen.getByTestId("citation-type-override")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByTestId("citation-type-override")).not.toBeInTheDocument();
    expect(screen.getByText("Cited in Methods")).toBeInTheDocument();
  });

  it("opens straight on the override from a chip", async () => {
    await open(EDGE, "type");
    expect(screen.getByTestId("citation-type-override")).toBeInTheDocument();
  });

  it("falls back to the plain contexts", async () => {
    const card = await open(
      makeCitationEdge(makeListItem(), { contexts: ["A plain context sentence."], context_details: [] }),
    );
    expect(card).toHaveTextContent("A plain context sentence.");
  });

  it("says when no citing sentence was recorded", async () => {
    const card = await open(makeCitationEdge(makeListItem(), { contexts: [], context_details: [], types: [] }));
    expect(card).toHaveTextContent("No citing sentence was recorded for this reference.");
    expect(screen.getByRole("button", { name: "Set type" })).toBeInTheDocument();
  });
});
