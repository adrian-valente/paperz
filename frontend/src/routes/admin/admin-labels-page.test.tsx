/**
 * Labelling admin page tests (`/admin/labels`, retitled "Labelling"): the guidance + budget form
 * (saving a real change warns that every paper's labelling goes out of date and bumps `version`),
 * the coverage line (`current_papers` of `library_papers`), the "Label existing papers" backfill
 * dialog (estimate shown before enqueueing, then the enqueued count), the link to the labels
 * overview, the review status card, and the admin gate for members.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installLabelsApi,
  makeLabelling,
  makeReviewStatus,
  MEMBER_USER,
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

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    labels: [],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: makeReviewStatus(),
    labelling: makeLabelling({ guidance: "Short names.", max_labels_per_paper: 10, version: 3, library_papers: 17, current_papers: 12 }),
    backfill: { papers: 5, calls: 5, cost: 0.03 },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
    ...overrides,
  };
}

describe("AdminLabelsPage — Labelling", () => {
  it("shows the guidance, the budget and the coverage line, and links to label management", async () => {
    installLabelsApi(makeDb());
    renderAt("/admin/labels");
    expect(await screen.findByRole("heading", { level: 1, name: "Labelling" })).toBeInTheDocument();
    expect(await screen.findByLabelText("Guidance for the LLM")).toHaveValue("Short names.");
    expect(await screen.findByLabelText(/Label budget/)).toHaveValue(10);
    expect(screen.getByTestId("labelling-coverage")).toHaveTextContent("12 of 17 papers current · v3");
    expect(screen.getByRole("link", { name: /Manage labels/ })).toHaveAttribute("href", "/labels");
    // The review status card is still there.
    expect(await screen.findByText("Review builds")).toBeInTheDocument();
  });

  it("saving a changed guidance warns, bumps the version and marks the labellings stale", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderAt("/admin/labels");
    const user = userEvent.setup();
    const guidance = await screen.findByLabelText("Guidance for the LLM");
    // No warning while nothing changed (the page description's own wording is not the alert).
    expect(screen.queryByText("Saving marks every paper's labelling out of date")).not.toBeInTheDocument();
    await user.clear(guidance);
    await user.type(guidance, "Short, reusable, Title Case names.");
    // The stale warning appears before saving.
    expect(await screen.findByText("Saving marks every paper's labelling out of date")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/labelling", {
        body: { guidance: "Short, reusable, Title Case names.", max_labels_per_paper: undefined },
      }),
    );
    // The version bumped and the coverage dropped to 0 current.
    await waitFor(() => expect(screen.getByTestId("labelling-coverage")).toHaveTextContent("0 of 17 papers current · v4"));
  });

  it("does not save (or warn) when nothing changed", async () => {
    installLabelsApi(makeDb());
    renderAt("/admin/labels");
    await screen.findByLabelText("Guidance for the LLM");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.queryByText("Saving marks every paper's labelling out of date")).not.toBeInTheDocument();
  });

  it("rejects an out-of-range budget and keeps Save disabled", async () => {
    installLabelsApi(makeDb());
    renderAt("/admin/labels");
    const user = userEvent.setup();
    const budget = await screen.findByLabelText(/Label budget/);
    await user.clear(budget);
    await user.type(budget, "25");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await user.clear(budget);
    await user.type(budget, "6");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/labelling", {
        body: { guidance: undefined, max_labels_per_paper: 6 },
      }),
    );
  });

  it("Label existing papers: shows the estimate first, then enqueues on confirm", async () => {
    installLabelsApi(makeDb({ backfill: { papers: 5, calls: 5, cost: 0.03 } }));
    renderAt("/admin/labels");
    const user = userEvent.setup();
    await screen.findByLabelText("Guidance for the LLM");
    await user.click(screen.getByRole("button", { name: "Label existing papers…" }));
    const dialog = await screen.findByRole("dialog", { name: "Label existing papers" });
    // The estimate is fetched on open (estimate_only=true).
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labelling/label-papers", {
        body: { estimate_only: true },
      }),
    );
    await waitFor(() => expect(dialog).toHaveTextContent("5 papers will be labelled"));
    expect(dialog).toHaveTextContent("5 LLM calls");
    expect(dialog).toHaveTextContent("$0.03");
    // Confirm: estimate_only=false, then the enqueued count.
    await user.click(within(dialog).getByRole("button", { name: "Label 5 papers" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labelling/label-papers", {
        body: { estimate_only: false },
      }),
    );
    await waitFor(() => expect(within(dialog).getByText("Enqueued")).toBeInTheDocument());
    expect(dialog).toHaveTextContent("5 papers enqueued");
  });

  it("hides the editors from members (admin gate)", async () => {
    mockFetchMe.mockResolvedValue(MEMBER_USER);
    installLabelsApi(makeDb());
    renderAt("/admin/labels");
    expect(await screen.findByRole("heading", { level: 1, name: "Labelling" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByLabelText("Guidance for the LLM")).not.toBeInTheDocument());
  });
});
