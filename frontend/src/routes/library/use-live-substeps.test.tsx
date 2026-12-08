/** The live analysis sub-step store: `analysis.substep` events name a paper's running sub-step,
 * a `paper.status` event clears it, and only the affected row re-renders. */
import { act, render, screen } from "@testing-library/react";

import {
  applySubstepEvent,
  resetLiveSubsteps,
  substepNoun,
  useLiveSubstep,
} from "@/routes/library/use-live-substeps";

function Probe({ paperId, onRender }: { paperId: string; onRender?: () => void }) {
  onRender?.();
  const substep = useLiveSubstep(paperId);
  return <span data-testid={paperId}>{substep ?? "none"}</span>;
}

afterEach(() => {
  act(() => resetLiveSubsteps());
});

describe("useLiveSubstep", () => {
  it("follows a paper's sub-steps and forgets them when its status moves on", () => {
    const renders = vi.fn();
    render(
      <>
        <Probe paperId="p-1" />
        <Probe paperId="p-2" onRender={renders} />
      </>,
    );
    expect(screen.getByTestId("p-1")).toHaveTextContent("none");
    const before = renders.mock.calls.length;
    act(() =>
      applySubstepEvent({ type: "analysis.substep", item_id: "i", paper_id: "p-1", substep: "summarize" }),
    );
    expect(screen.getByTestId("p-1")).toHaveTextContent("summarize");
    // The other row did not re-render.
    expect(renders.mock.calls.length).toBe(before);
    act(() => applySubstepEvent({ type: "paper.status", paper_id: "p-1", status: "ready" }));
    expect(screen.getByTestId("p-1")).toHaveTextContent("none");
  });

  it("names the sub-steps as the deck's nouns", () => {
    expect(substepNoun("summarize")).toBe("summary");
    expect(substepNoun("classify_type")).toBe("type");
    expect(substepNoun("extract_artifacts")).toBe("artifacts");
    expect(substepNoun("something_new")).toBe("something new");
  });
});
