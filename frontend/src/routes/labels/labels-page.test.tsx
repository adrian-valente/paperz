/**
 * Labels view tests (`/labels`): pools → label cards with counts, creator badges and aliases;
 * the client-side filter; the "recently created" feed with LLM-created labels highlighted and
 * the creating paper linked; the empty state when there are no pools yet (with the admin link
 * for admins). Rendered through the real router with the mocked API.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installLabelsApi,
  makeDetail,
  makeLabel,
  makeLabeledPaper,
  makePaper,
  makePool,
  mockApi,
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

const POOL = makePool({ id: "pool-0001", name: "Topics", label_count: 2 });
const PAPER = makePaper({ id: "paper-0001", citation_key: "vaswani2017attention", title: "Attention Is All You Need" });
const LABEL_TRANSFORMERS = makeLabel({
  id: "label-t",
  pool_id: POOL.id,
  name: "Transformers",
  created_by: "llm",
  created_from_paper_id: PAPER.id,
  aliases: ["Attention models"],
  paper_count: 3,
  created_at: "2026-12-01T09:30:00Z",
});
const LABEL_DIFFUSION = makeLabel({
  id: "label-d",
  pool_id: POOL.id,
  name: "Diffusion models",
  created_by: "user",
  paper_count: 5,
  created_at: "2026-12-01T08:00:00Z",
});

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    pools: [POOL],
    labels: [LABEL_TRANSFORMERS, LABEL_DIFFUSION],
    papers: [makeDetail({ id: PAPER.id, title: PAPER.title, citation_key: PAPER.citation_key })],
    paperLabels: {
      [LABEL_TRANSFORMERS.id]: [makeLabeledPaper(PAPER)],
      [LABEL_DIFFUSION.id]: [],
    },
    reviewPages: {},
    revisions: {},
    status: { schedule: { enabled: true, hour: 3, timezone: "Europe/Paris" }, labels_pending: 0, last_run_cost_usd: null, next_run_at: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
    ...overrides,
  };
}

describe("LabelsPage", () => {
  it("renders pools with their labels (counts, creator, aliases) and links to label pages", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");

    const poolSection = await screen.findByRole("region", { name: "Pool Topics" });
    expect(within(poolSection).getByText("2 labels")).toBeInTheDocument();
    const transformers = await within(poolSection).findByRole("link", { name: "Transformers" });
    expect(transformers).toHaveAttribute("href", "/labels/label-t");
    expect(within(poolSection).getByText(/3 papers/)).toBeInTheDocument();
    expect(within(poolSection).getByText(/aliases: Attention models/)).toBeInTheDocument();
    // Creator badges: LLM and user.
    expect(within(poolSection).getByText("LLM")).toBeInTheDocument();
    expect(within(poolSection).getByText("user")).toBeInTheDocument();
    expect(within(poolSection).getByRole("link", { name: "Diffusion models" })).toHaveAttribute("href", "/labels/label-d");
  });

  it("filters labels by name/alias/description as you type", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    const user = userEvent.setup();
    const poolSection = await screen.findByRole("region", { name: "Pool Topics" });
    await within(poolSection).findByRole("link", { name: "Transformers" });
    expect(within(poolSection).getAllByRole("link", { name: /Transformers|Diffusion models/ })).toHaveLength(2);

    await user.type(await screen.findByLabelText("Filter labels"), "diffusion");
    await waitFor(() =>
      expect(within(poolSection).queryByRole("link", { name: "Transformers" })).not.toBeInTheDocument(),
    );
    expect(within(poolSection).getByRole("link", { name: "Diffusion models" })).toBeInTheDocument();
    // Aliases match too.
    await user.clear(screen.getByLabelText("Filter labels"));
    await user.type(screen.getByLabelText("Filter labels"), "attention models");
    expect(await within(poolSection).findByRole("link", { name: "Transformers" })).toBeInTheDocument();
  });

  it("shows the recently created feed, highlighting LLM-created labels with their creating paper", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    const feed = await screen.findByRole("region", { name: "Recently created labels" });
    // Newest first: Transformers (LLM, 09:30) before Diffusion (user, 08:00).
    const items = within(feed).getAllByRole("listitem");
    expect(within(items[0] as HTMLElement).getByText("LLM")).toBeInTheDocument();
    expect(within(items[0] as HTMLElement).getByRole("link", { name: "Transformers" })).toHaveAttribute("href", "/labels/label-t");
    // The LLM label links the paper that created it.
    const paperLink = within(items[0] as HTMLElement).getByRole("link", { name: /created while labelling/ });
    expect(paperLink).toHaveAttribute("href", "/papers/paper-0001");
    await waitFor(() => expect(paperLink).toHaveTextContent("Attention Is All You Need"));
    expect(within(items[1] as HTMLElement).getByText("user")).toBeInTheDocument();
  });

  it("shows the empty state (with the admin link for admins) when there are no pools", async () => {
    installLabelsApi(makeDb({ pools: [], labels: [], paperLabels: {} }));
    renderAt("/labels");
    expect(await screen.findByText("No label pools yet")).toBeInTheDocument();
    const adminLink = screen.getByRole("link", { name: /Create your first pool/ });
    expect(adminLink).toHaveAttribute("href", "/admin/labels");
    // The create button is disabled without pools.
    expect(screen.getByRole("button", { name: /Create label/ })).toBeDisabled();
  });

  it("opens the rename dialog from a label card and saves a rename", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    const user = userEvent.setup();
    const poolSection = await screen.findByRole("region", { name: "Pool Topics" });
    const card = (await within(poolSection).findByRole("link", { name: "Transformers" })).closest("li") as HTMLElement;
    await user.click(within(card).getByRole("button", { name: "Rename" }));
    const dialog = await screen.findByRole("dialog");
    const nameInput = within(dialog).getByLabelText("Name");
    await user.clear(nameInput);
    await user.type(nameInput, "Self-attention");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/labels/{label_id}", {
        params: { path: { label_id: "label-t" } },
        body: { name: "Self-attention", description: undefined },
      }),
    );
  });
});
