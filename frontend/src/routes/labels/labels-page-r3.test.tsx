/**
 * R3 tests for the labels view (`/labels`, `LabelsPage.tsx`): manual pools (`auto_label = false`,
 * e.g. the seeded "My labels") are listed **first**, each with a "manual" badge, and their empty
 * state points at adding labels from a paper instead of waiting for LLM labelling.
 */
import { screen, within } from "@testing-library/react";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  makePool,
  makeReviewStatus,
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

// Names chosen so the API's name ordering (Organisms < Topics < Zebra) differs from the
// manual-first ordering the view applies.
const POOL_ORGANISMS = makePool({ id: "pool-org", name: "Organisms", label_count: 1 });
const POOL_TOPICS = makePool({ id: "pool-top", name: "Topics", label_count: 2 });
const POOL_ZEBRA = makePool({ id: "pool-zebra", name: "Zebra", label_count: 0 });
const POOL_MY_LABELS = makePool({
  id: "pool-mine",
  name: "My labels",
  auto_label: false,
  description: "Labels you put on papers yourself; never assigned automatically.",
  label_count: 1,
});

const LABEL_A = makeLabel({ id: "label-a", pool_id: POOL_TOPICS.id, name: "Transformers", paper_count: 2 });
const LABEL_B = makeLabel({ id: "label-b", pool_id: POOL_ORGANISMS.id, name: "E. coli", paper_count: 1 });
const LABEL_C = makeLabel({ id: "label-c", pool_id: POOL_ZEBRA.id, name: "Zebrafish", paper_count: 0 });
const LABEL_MINE = makeLabel({ id: "label-mine", pool_id: POOL_MY_LABELS.id, name: "AI Benchmark", created_by: "user", paper_count: 1 });

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    pools: [POOL_ORGANISMS, POOL_TOPICS, POOL_ZEBRA, POOL_MY_LABELS],
    labels: [LABEL_A, LABEL_B, LABEL_C, LABEL_MINE],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: makeReviewStatus(),
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
    ...overrides,
  };
}

describe("LabelsPage — manual pools first (R3)", () => {
  it("lists manual pools before auto-labelled ones, with a 'manual' badge", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    // All four pool sections render.
    const mine = await screen.findByRole("heading", { name: "My labels" });
    expect(await screen.findByRole("heading", { name: "Organisms" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Topics" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Zebra" })).toBeInTheDocument();

    // The manual badge sits in the "My labels" section header.
    const mineSection = mine.closest("section") as HTMLElement;
    expect(within(mineSection).getByText("manual")).toBeInTheDocument();
    const topicsSection = screen.getByRole("heading", { name: "Topics" }).closest("section") as HTMLElement;
    expect(within(topicsSection).queryByText("manual")).toBeNull();

    // Manual pools come first in the document order of the sections.
    const sections = Array.from(document.querySelectorAll("section[aria-label^='Pool ']"));
    expect(sections[0]).toHaveAttribute("aria-label", "Pool My labels");
  });

  it("shows the manual empty-state hint (add labels from a paper) for an empty manual pool", async () => {
    const emptyMine = makePool({ id: "pool-mine2", name: "My labels", auto_label: false, label_count: 0 });
    installLabelsApi(
      makeDb({
        pools: [POOL_TOPICS, emptyMine],
        labels: [LABEL_A],
      }),
    );
    renderAt("/labels");
    const mine = await screen.findByRole("heading", { name: "My labels" });
    const mineSection = mine.closest("section") as HTMLElement;
    expect(
      await within(mineSection).findByText(/add them from a paper's Labels section/i),
    ).toBeInTheDocument();
  });
});
