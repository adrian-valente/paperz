/**
 * Label page tests (`/labels/$labelId`): the header (name, pool, aliases, creator), the review
 * section (rendered Markdown with `[@key]` citation links, the updated-by/pending meta, the
 * Update now / Full rebuild buttons, the empty state for a label without a page yet), and the
 * papers table (title link, source, confidence, from-abstract basis, removed-by-user badge).
 */
import { screen, within } from "@testing-library/react";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  makeLabeledPaper,
  makePaper,
  makePool,
  makeReviewPage,
  makeRevision,
  TEST_USER,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderAt } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

const POOL = makePool({ id: "pool-0001", name: "Topics" });
const LABEL = makeLabel({
  id: "label-0001",
  pool_id: POOL.id,
  name: "Transformers",
  created_by: "llm",
  aliases: ["Attention models"],
  paper_count: 2,
});
const PAPER_A = makePaper({ id: "paper-a", citation_key: "vaswani2017attention", title: "Attention Is All You Need", year: 2017 });
const PAPER_B = makePaper({
  id: "paper-b",
  citation_key: "he2016resnet",
  title: "Deep Residual Learning",
  year: 2016,
  primary_type: { key: "method", name: "Method / tool / algorithm" },
});

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    pools: [POOL],
    labels: [LABEL],
    papers: [],
    paperLabels: {
      [LABEL.id]: [
        makeLabeledPaper(PAPER_A, { source: "llm", confidence: 0.92, basis: "full_text" }),
        makeLabeledPaper(PAPER_B, { source: "human", confidence: null, basis: "abstract", rejected: true, rationale: "Removed by a user" }),
      ],
    },
    reviewPages: {
      [LABEL.id]: makeReviewPage(LABEL.id, {
        content_md: "# Transformers\n\nAttention changed NLP [@vaswani2017attention]; see also [@he2016resnet] and [@invented2024key].",
        pending_papers: 2,
        needs_full_rebuild: true,
        updated_by: "llm",
        updated_by_model: "mistral-large-4",
      }),
    },
    revisions: {
      [LABEL.id]: [makeRevision(LABEL.id, { id: "rev-1", trigger: "nightly" })],
    },
    status: { labels_pending: 1, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 2, calls: 1, cost: 0.05 },
    ...overrides,
  };
}

describe("LabelPage", () => {
  it("renders the header (name, pool, aliases, creator) and the papers table", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);

    expect(await screen.findByRole("heading", { level: 1, name: "Transformers" })).toBeInTheDocument();
    expect(within(screen.getByRole("main")).getByText("Topics")).toBeInTheDocument();
    expect(screen.getByText(/aliases: Attention models/)).toBeInTheDocument();
    expect(screen.getByText("created by LLM")).toBeInTheDocument();

    const papersCard = await screen.findByRole("table");
    const rows = within(papersCard).getAllByRole("row");
    // Header + 2 papers.
    expect(rows).toHaveLength(3);
    const linkA = within(papersCard).getByRole("link", { name: "Attention Is All You Need" });
    expect(linkA).toHaveAttribute("href", "/papers/paper-a");
    expect(within(papersCard).getByText("2017")).toBeInTheDocument();
    expect(within(papersCard).getByText("Method / tool / algorithm")).toBeInTheDocument();
    // Source badges: llm and human.
    expect(within(papersCard).getByText("llm")).toBeInTheDocument();
    expect(within(papersCard).getByText("human")).toBeInTheDocument();
    // Confidence and the from-abstract hint; the rejected row is marked.
    expect(within(papersCard).getByText("92%")).toBeInTheDocument();
    expect(within(papersCard).getByText("from abstract")).toBeInTheDocument();
    expect(within(papersCard).getByText("removed by user")).toBeInTheDocument();
  });

  it("renders the review page Markdown with citation links (known keys link, unknown stay text) and the meta line", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);

    const heading = await screen.findByRole("heading", { level: 1, name: "Transformers" });
    expect(heading).toBeInTheDocument();
    // Citation links inside the rendered review.
    const link = await screen.findByRole("link", { name: "@vaswani2017attention" });
    expect(link).toHaveAttribute("href", "/papers/paper-a");
    expect(screen.getByRole("link", { name: "@he2016resnet" })).toHaveAttribute("href", "/papers/paper-b");
    // The invented key renders as plain text.
    expect(screen.getByText(/\[@invented2024key\]/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "@invented2024key" })).not.toBeInTheDocument();

    // Meta line: updated by LLM (model), pending papers, needs-full-rebuild hint.
    expect(screen.getByText(/Updated by LLM/)).toHaveTextContent("mistral-large-4");
    expect(screen.getByText("2 papers pending since the last build")).toBeInTheDocument();
    expect(screen.getByText("needs a full rebuild")).toBeInTheDocument();
    // Rebuild buttons.
    expect(screen.getByRole("button", { name: "Update now" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Full rebuild" })).toBeInTheDocument();
    // Tabs: View / Edit / History.
    expect(screen.getByRole("tab", { name: "View" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Edit" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "History" })).toBeInTheDocument();
  });

  it("shows the create-page state for a label without a page yet (R2: opt-in pages)", async () => {
    installLabelsApi(makeDb({ reviewPages: {} }));
    renderAt(`/labels/${LABEL.id}`);
    expect(await screen.findByText("No review page yet")).toBeInTheDocument();
    // Without a page there is no "Update now"/"Full rebuild" — only the create button.
    expect(screen.getByRole("button", { name: "Create review page" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Update now" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Full rebuild" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "View" })).not.toBeInTheDocument();
    expect(screen.getByText(/pages are only built when you ask/i)).toBeInTheDocument();
  });

  it("offers Update now / Full rebuild once the label has a page", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);
    expect(await screen.findByRole("button", { name: "Update now" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Full rebuild" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create review page" })).not.toBeInTheDocument();
  });

  it("shows 'not found' for an unknown label id", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels/does-not-exist");
    expect(await screen.findByRole("heading", { name: "Label not found" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to labels" })).toHaveAttribute("href", "/labels");
  });
});
