/**
 * Adversarial review tests (T35, focus (d)): schedule-form validation. The hour input is
 * `type=number step=1`, but jsdom (and browsers) keep values like "3.5" or "3e1" in the field,
 * and `Number.parseInt` silently truncates them ("3.5" → 3, "3e1" → 3) — the form must reject
 * anything that is not a whole number 0–23, not save a truncated hour.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  installDomStubs,
  installLabelsApi,
  makeReviewStatus,
  mockApi,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";
import { ReviewScheduleForm } from "@/components/reviews/review-schedule-admin";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
});

const SCHEDULE = { enabled: true, hour: 5, timezone: "Europe/Paris" } as const;

function makeDb(): LabelsDb {
  return {
    pools: [],
    labels: [],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: makeReviewStatus({ schedule: { ...SCHEDULE } }),
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
  };
}

describe("ReviewScheduleForm hour validation (adversarial)", () => {
  it("rejects a fractional hour (3.5) instead of silently saving 3", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<ReviewScheduleForm schedule={{ ...SCHEDULE }} />);
    const hourInput = await screen.findByLabelText(/Hour/);
    fireEvent.change(hourInput, { target: { value: "3.5" } });
    expect(await screen.findByText(/whole number between 0 and 23/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save schedule" })).toBeDisabled();
    expect(mockApi.PUT).not.toHaveBeenCalled();
  });

  it("rejects a scientific-notation hour (3e1 = 30, out of range) instead of saving 3", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<ReviewScheduleForm schedule={{ ...SCHEDULE }} />);
    const hourInput = await screen.findByLabelText(/Hour/);
    fireEvent.change(hourInput, { target: { value: "3e1" } });
    expect(await screen.findByText(/whole number between 0 and 23/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save schedule" })).toBeDisabled();
    expect(mockApi.PUT).not.toHaveBeenCalled();
  });

  it("rejects out-of-range (25, -1) and empty hours", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<ReviewScheduleForm schedule={{ ...SCHEDULE }} />);
    const hourInput = await screen.findByLabelText(/Hour/);
    for (const value of ["25", "-1", ""]) {
      fireEvent.change(hourInput, { target: { value } });
      expect(await screen.findByText(/whole number between 0 and 23/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Save schedule" })).toBeDisabled();
    }
    expect(mockApi.PUT).not.toHaveBeenCalled();
  });

  it("accepts a whole hour and saves the full schedule object", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderWithProviders(<ReviewScheduleForm schedule={{ ...SCHEDULE }} />);
    const user = userEvent.setup();
    const hourInput = await screen.findByLabelText(/Hour/);
    fireEvent.change(hourInput, { target: { value: "7" } });
    await user.click(screen.getByRole("button", { name: "Save schedule" }));
    await waitFor(() =>
      expect(mockApi.PUT).toHaveBeenCalledWith("/api/v1/reviews/schedule", {
        body: { enabled: true, hour: 7, timezone: "Europe/Paris" },
      }),
    );
  });
});
