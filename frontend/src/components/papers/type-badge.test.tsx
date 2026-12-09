/**
 * Paper type badge + override control tests (design §3, §11): the badge's dot takes the type's
 * theme token (the shared palette for a custom key); the override select offers the default type
 * keys plus keys present in the API data and calls `PATCH /papers/{id}` with `primary_type`;
 * "LLM suggests X" shows while the human value differs from the stored LLM answer; "Clear" sends
 * `primary_type: null`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { DEFAULT_PAPER_TYPES, paperTypeColor } from "@/components/papers/paper-type-colors";
import { PaperTypeBadge, PaperTypeOverride } from "@/components/papers/type-badge";
import { mockApi, ok, installDomStubs } from "@/components/papers/test-mocks";
import type { PaperClassificationOut, PaperDetail } from "@/components/papers/use-papers";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

function renderWithClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>,
  );
}

const LLM_CLASSIFICATION: PaperClassificationOut = {
  primary: { key: "method", name: "Method / tool / algorithm" },
  secondary: [{ key: "observation", name: "Observation / new data" }],
  confidence: 0.8,
  rationale: "Proposes a new architecture.",
  source: "llm",
  stale: false,
  llm_suggestion: null,
  model: "mistral/mistral-large-4",
  prompt_version: 1,
  updated_at: "2026-11-28T16:45:00Z",
};

const HUMAN_OVERRIDE: PaperClassificationOut = {
  ...LLM_CLASSIFICATION,
  primary: { key: "review", name: "Review / survey" },
  source: "human",
  llm_suggestion: {
    primary: { key: "method", name: "Method / tool / algorithm" },
    secondary: [],
  },
};

const PAPER: Pick<PaperDetail, "id" | "classification"> = {
  id: "paper-1",
  classification: LLM_CLASSIFICATION,
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe("PaperTypeBadge", () => {
  it("renders the type name with the theme token colour and the type key", () => {
    renderWithClient(<PaperTypeBadge type={{ key: "method", name: "Method / tool / algorithm" }} />);
    const badge = screen.getByTitle("Paper type: method");
    expect(badge).toHaveTextContent("Method / tool / algorithm");
    expect(badge).toHaveAttribute("data-type-key", "method");
    // The dot takes the type's token (light and dark values live in index.css).
    const dot = badge.querySelector<HTMLElement>("[data-slot='type-dot']");
    expect(dot?.style.backgroundColor).toBe("var(--color-type-method)");
  });

  it("falls back to the shared palette for a custom type key", () => {
    renderWithClient(<PaperTypeBadge type={{ key: "dataset", name: "Dataset" }} />);
    const dot = screen.getByTitle("Paper type: dataset").querySelector<HTMLElement>("[data-slot='type-dot']");
    // the fallback palette colour, browser-normalized from hsl()/hex.
    const probe = document.createElement("span");
    probe.style.backgroundColor = paperTypeColor("dataset");
    expect(dot?.style.backgroundColor).toBe(probe.style.backgroundColor);
  });

  it("renders nothing without a type", () => {
    const { container } = renderWithClient(<PaperTypeBadge type={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("PaperTypeOverride", () => {
  it("offers the default types plus keys present in the API data", async () => {
    const classification: PaperClassificationOut = {
      ...HUMAN_OVERRIDE,
      llm_suggestion: {
        primary: { key: "custom_type", name: "Custom type" },
        secondary: [],
      },
    };
    renderWithClient(<PaperTypeOverride paper={{ id: "paper-1", classification }} />);
    await userEvent.click(screen.getByRole("combobox", { name: "Override paper type" }));
    for (const paperType of DEFAULT_PAPER_TYPES) {
      expect(await screen.findByRole("option", { name: paperType.name })).toBeInTheDocument();
    }
    expect(await screen.findByRole("option", { name: "Custom type" })).toBeInTheDocument();
  });

  it("sends PATCH /papers/{id} with the chosen primary_type", async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "paper-1" }));
    renderWithClient(<PaperTypeOverride paper={PAPER} />);
    await userEvent.click(screen.getByRole("combobox", { name: "Override paper type" }));
    await userEvent.click(await screen.findByRole("option", { name: "Review / survey" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: "paper-1" } },
        body: { primary_type: "review" },
      }),
    );
  });

  it('shows "LLM suggests X" while the human override differs, and Clear sends primary_type: null', async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "paper-1" }));
    renderWithClient(<PaperTypeOverride paper={{ id: "paper-1", classification: HUMAN_OVERRIDE }} />);
    expect(screen.getByTestId("llm-suggestion")).toHaveTextContent(
      "LLM suggests Method / tool / algorithm",
    );
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: "paper-1" } },
        body: { primary_type: null },
      }),
    );
  });

  it("does not show an LLM suggestion when the LLM answer matches the override", () => {
    const classification: PaperClassificationOut = {
      ...HUMAN_OVERRIDE,
      llm_suggestion: { primary: { key: "review", name: "Review / survey" }, secondary: [] },
    };
    renderWithClient(<PaperTypeOverride paper={{ id: "paper-1", classification }} />);
    expect(screen.queryByTestId("llm-suggestion")).not.toBeInTheDocument();
  });

  it("shows a 'from abstract' hint with a tooltip when the type was classified from the abstract", () => {
    const classification: PaperClassificationOut = { ...LLM_CLASSIFICATION, basis: "abstract" };
    renderWithClient(<PaperTypeOverride paper={{ id: "paper-1", classification }} />);
    const hint = screen.getByTestId("abstract-basis-hint");
    expect(hint).toHaveTextContent("from abstract");
    expect(hint.getAttribute("title")).toContain("title and abstract only");
  });

  it("shows no 'from abstract' hint for a full-text or human classification", () => {
    const fullText: PaperClassificationOut = { ...LLM_CLASSIFICATION, basis: "full_text" };
    const { unmount } = renderWithClient(
      <PaperTypeOverride paper={{ id: "paper-1", classification: fullText }} />,
    );
    expect(screen.queryByTestId("abstract-basis-hint")).not.toBeInTheDocument();
    unmount();
    const human: PaperClassificationOut = { ...HUMAN_OVERRIDE, basis: null };
    renderWithClient(<PaperTypeOverride paper={{ id: "paper-1", classification: human }} />);
    expect(screen.queryByTestId("abstract-basis-hint")).not.toBeInTheDocument();
  });

  it("shows the error when the PATCH fails", async () => {
    mockApi.PATCH.mockResolvedValue({
      data: undefined,
      error: { detail: "paper not found" },
      response: new Response(JSON.stringify({ detail: "paper not found" }), { status: 404 }),
    });
    renderWithClient(<PaperTypeOverride paper={PAPER} />);
    await userEvent.click(screen.getByRole("combobox", { name: "Override paper type" }));
    await userEvent.click(await screen.findByRole("option", { name: "Proof / formal result" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("paper not found");
  });
});
