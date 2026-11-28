/**
 * Grouped artifacts tests (design §4.1, §6.4; planning T23): the paper page renders the API's
 * `artifacts_by_kind` as sections in a fixed order (PDF, landing page, datasets, code,
 * supplementary, other), falling back to grouping the flat `artifacts` list client-side when
 * the grouped map is absent.
 */
import { render, screen } from "@testing-library/react";

import { GroupedArtifacts } from "@/components/papers/artifacts-grouped";
import { groupArtifacts } from "@/components/papers/artifact-groups";
import { makePdfArtifact } from "@/components/papers/test-mocks";
import type { ArtifactOut } from "@/components/papers/use-papers";

function artifact(kind: ArtifactOut["kind"], label: string, id: string): ArtifactOut {
  return {
    id,
    kind,
    url: `https://example.org/${id}`,
    source: "llm_extracted",
    label,
  };
}

describe("groupArtifacts", () => {
  it("groups the flat list in the fixed order and drops empty groups", () => {
    const groups = groupArtifacts([
      artifact("code", "Repo", "a3"),
      artifact("pdf", "PDF", "a1"),
      artifact("dataset", "Zenodo", "a2"),
    ]);
    expect(groups.map((group) => group.kind)).toEqual(["pdf", "dataset", "code"]);
    expect(groups.map((group) => group.label)).toEqual(["PDF", "Datasets", "Code"]);
    expect(groups[0]?.items[0]?.id).toBe("a1");
  });

  it("prefers the API's artifacts_by_kind when present", () => {
    const groups = groupArtifacts([artifact("pdf", "PDF", "a1")], {
      dataset: [artifact("dataset", "Zenodo", "a2")],
    });
    expect(groups.map((group) => group.kind)).toEqual(["dataset"]);
  });

  it("returns no groups for no artifacts", () => {
    expect(groupArtifacts([])).toEqual([]);
    expect(groupArtifacts(null, null)).toEqual([]);
  });
});

describe("GroupedArtifacts", () => {
  it("renders one section per group with the artifact links inside", () => {
    render(
      <GroupedArtifacts
        artifacts={[
          makePdfArtifact({ id: "pdf-1", label: "Publisher PDF" }),
          artifact("landing_url", null as unknown as string, "land-1"),
          artifact("dataset", "WikiText (Zenodo)", "ds-1"),
          artifact("code", "Reference implementation", "code-1"),
          artifact("supplementary", "Appendix", "sup-1"),
        ]}
      />,
    );
    for (const heading of ["PDF", "Landing page", "Datasets", "Code", "Supplementary material"]) {
      expect(screen.getByRole("heading", { name: heading })).toBeInTheDocument();
    }
    expect(screen.getByRole("link", { name: /Publisher PDF/ })).toHaveAttribute(
      "href",
      "/api/v1/files/pdf-1",
    );
    expect(screen.getByRole("link", { name: /WikiText \(Zenodo\)/ })).toHaveAttribute(
      "href",
      "https://example.org/ds-1",
    );
    expect(screen.getByRole("link", { name: /Reference implementation/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Appendix/ })).toBeInTheDocument();
    // landing page without a label gets the default label
    expect(screen.getByRole("link", { name: "Landing page" })).toBeInTheDocument();
  });

  it("shows the empty state when there are no artifacts", () => {
    render(<GroupedArtifacts artifacts={[]} />);
    expect(screen.getByText("No artifacts yet.")).toBeInTheDocument();
  });
});
