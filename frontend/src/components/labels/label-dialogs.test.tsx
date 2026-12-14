/**
 * Label dialog tests (design §9.5): rename sends `PATCH /labels/{id}` with the new name (the old
 * name becomes an alias in the fake) and shows the alias note; merge offers any other non-merged
 * label of the vocabulary as target (through a searchable picker), explains what a merge does,
 * and posts `{into}` to `POST /labels/{id}/merge`, calling `onMerged` with the target; create
 * posts to `POST /labels` with name and surfaces a 409 collision.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  mockApi,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";
import { CreateLabelDialog, MergeLabelDialog, RenameLabelDialog } from "@/components/labels/label-dialogs";
import type { LabelOut } from "@/components/labels/use-labels";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
});

const LABEL_A = makeLabel({ id: "label-a", name: "Transformers", paper_count: 3 });
const LABEL_B = makeLabel({ id: "label-b", name: "Diffusion models", created_by: "user", paper_count: 5 });
const LABEL_MERGED = makeLabel({ id: "label-m", name: "Old name", merged_into: "label-b" });

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    labels: [LABEL_A, LABEL_B, LABEL_MERGED],
    papers: [],
    paperLabels: { [LABEL_A.id]: [], [LABEL_B.id]: [] },
    reviewPages: {},
    revisions: {},
    status: { labels_pending: 0, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
    ...overrides,
  };
}

describe("RenameLabelDialog", () => {
  it("sends PATCH with the new name; the old name becomes an alias; closes on success", async () => {
    const db = makeDb();
    installLabelsApi(db);
    const onOpenChange = vi.fn();
    renderWithProviders(<RenameLabelDialog label={LABEL_A} open onOpenChange={onOpenChange} />);
    const user = userEvent.setup();

    const dialog = await screen.findByRole("dialog");
    // The alias note is shown.
    expect(within(dialog).getByText(/old name as an alias/i)).toBeInTheDocument();
    // Save is disabled until something changes.
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeDisabled();

    const nameInput = within(dialog).getByLabelText("Name");
    await user.clear(nameInput);
    await user.type(nameInput, "Self-attention");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/labels/{label_id}", {
        params: { path: { label_id: LABEL_A.id } },
        body: { name: "Self-attention", description: undefined },
      }),
    );
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    const renamed = db.labels.find((l) => l.id === LABEL_A.id) as LabelOut;
    expect(renamed.name).toBe("Self-attention");
    expect(renamed.aliases).toContain("Transformers");
  });

  it("shows the API's 409 message on a name collision", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderWithProviders(<RenameLabelDialog label={LABEL_A} open onOpenChange={vi.fn()} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    const nameInput = within(dialog).getByLabelText("Name");
    await user.clear(nameInput);
    await user.type(nameInput, "Diffusion models"); // collides with LABEL_B
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/name collision/i);
  });
});

describe("MergeLabelDialog", () => {
  it("offers any other non-merged label of the vocabulary (searchable), explains the merge, posts {into} and reports the target", async () => {
    const db = makeDb();
    installLabelsApi(db);
    const onMerged = vi.fn();
    const onOpenChange = vi.fn();
    renderWithProviders(
      <MergeLabelDialog label={LABEL_A} open onOpenChange={onOpenChange} onMerged={onMerged} />,
    );
    const user = userEvent.setup();

    const dialog = await screen.findByRole("dialog");
    // The confirm text explains what a merge does.
    expect(within(dialog).getByText(/repoints all of/i)).toBeInTheDocument();
    expect(within(dialog).getByText(/full rebuild/i)).toBeInTheDocument();

    // The target picker lists the other non-merged labels of the vocabulary; the merged one
    // and the source itself are not offered. It is searchable by name and alias.
    const search = await within(dialog).findByLabelText("Search the label to merge into");
    expect(await within(dialog).findByRole("option", { name: /Diffusion models/ })).toBeInTheDocument();
    expect(within(dialog).queryByRole("option", { name: /Old name/ })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("option", { name: /Transformers/ })).not.toBeInTheDocument();
    await user.type(search, "diff");
    expect(within(dialog).getAllByRole("option")).toHaveLength(1);
    expect(within(dialog).getByRole("option", { name: /Diffusion models/ })).toBeInTheDocument();

    await user.click(within(dialog).getByRole("option", { name: /Diffusion models/ }));
    // The paper count note for the merge.
    expect(within(dialog).getByText(/3 papers will move/i)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: /Merge into Diffusion models/ }));

    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labels/{label_id}/merge", {
        params: { path: { label_id: LABEL_A.id } },
        body: { into: LABEL_B.id },
      }),
    );
    await waitFor(() => expect(onMerged).toHaveBeenCalledTimes(1));
    expect(onMerged.mock.calls[0]?.[0]).toMatchObject({ id: LABEL_B.id });
    expect(onOpenChange).toHaveBeenCalledWith(false);
    // The fake applied the merge: X merged into Y, aliases added.
    const source = db.labels.find((l) => l.id === LABEL_A.id) as LabelOut;
    expect(source.merged_into).toBe(LABEL_B.id);
    const target = db.labels.find((l) => l.id === LABEL_B.id) as LabelOut;
    expect(target.aliases).toContain("Transformers");
  });
});

describe("CreateLabelDialog", () => {
  it("creates a label in the vocabulary (POST /labels) and closes on success", async () => {
    const db = makeDb();
    installLabelsApi(db);
    const onOpenChange = vi.fn();
    renderWithProviders(<CreateLabelDialog open onOpenChange={onOpenChange} />);
    const user = userEvent.setup();

    const dialog = await screen.findByRole("dialog");
    // No pool step: disabled until a name is set.
    expect(within(dialog).queryByLabelText("Pool")).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Create label" })).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Name"), "Graph neural networks");
    await user.click(within(dialog).getByRole("button", { name: "Create label" }));

    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labels", {
        body: { name: "Graph neural networks", description: null },
      }),
    );
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(db.labels.some((l) => l.name === "Graph neural networks" && l.created_by === "user")).toBe(true);
  });

  it("surfaces the API's 409 when the vocabulary already has that name", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderWithProviders(<CreateLabelDialog open onOpenChange={vi.fn()} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Name"), "Transformers");
    await user.click(within(dialog).getByRole("button", { name: "Create label" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/already has a label or alias/i);
  });
});
