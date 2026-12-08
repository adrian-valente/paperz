/**
 * Tests for the paper page's Annotations row (`components/papers/annotations-section.tsx`,
 * planning T47, sprint 5): the preview ("1 highlight, 1 note · pages 1, 3 and 7"), the by-page
 * list linking to `/papers/$paperId/read?annotation=<id>` (annotations on a replaced PDF too),
 * and the empty states with and without a PDF.
 */
import { screen, waitFor } from "@testing-library/react";

import type { components } from "@/api/schema";
import { AnnotationsPreview, PaperAnnotationsPanel } from "@/components/papers/annotations-section";
import { renderInRouter } from "@/components/papers/test-router";
import {
  ARTIFACT_CURRENT,
  ARTIFACT_OTHER,
  installAnnotationsApi,
  makeAnnotation,
} from "@/components/annotations/annotations-test-utils";
import { installDomStubs, makeDetail, makePdfArtifact } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

type PaperDetail = components["schemas"]["PaperDetail"];

const A_PAGE1 = makeAnnotation({ id: "ann-p1", page: 1, quote: "Highlight on page one." });
const A_PAGE3 = makeAnnotation({
  id: "ann-p3",
  page: 3,
  quote: "Highlight on page three.",
  color: "pink",
  note_md: "A note on it.",
});
const A_OLD = makeAnnotation({
  id: "ann-old",
  artifact_id: ARTIFACT_OTHER,
  page: 7,
  quote: "On a replaced PDF.",
});

function paperWith(overrides: Partial<PaperDetail>): PaperDetail {
  // Spread after `makeDetail` (its `labels` override collides with the list row's chips, like in
  // the labels-section tests).
  return { ...makeDetail({ id: "paper-1", title: "A paper" }), ...overrides } as PaperDetail;
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  installAnnotationsApi({ annotations: [A_PAGE3, A_PAGE1, A_OLD], currentArtifactId: ARTIFACT_CURRENT });
});

describe("PaperAnnotationsPanel", () => {
  it("lists the annotations by page with reader deep links, replaced PDFs included", async () => {
    const paper = paperWith({
      annotation_count: 3,
      reader: { artifact_id: ARTIFACT_CURRENT, mime: "application/pdf", page_count: 9 },
    });
    await renderInRouter(<PaperAnnotationsPanel paper={paper} />);
    const p1 = await screen.findByTestId("paper-annotation-ann-p1");
    expect(p1.querySelector("a")).toHaveAttribute("href", "/papers/paper-1/read?annotation=ann-p1");
    expect(p1).toHaveTextContent("Highlight on page one.");
    expect(screen.getByTestId("paper-annotation-ann-p3")).toHaveTextContent("A note on it.");
    expect(screen.getByTestId("paper-annotation-ann-old").querySelector("a")).toHaveAttribute(
      "href",
      "/papers/paper-1/read?annotation=ann-old",
    );
    const items = screen.getAllByTestId(/^paper-annotation-/);
    expect(items.map((el) => el.getAttribute("data-testid"))).toEqual([
      "paper-annotation-ann-p1",
      "paper-annotation-ann-p3",
      "paper-annotation-ann-old",
    ]);
    expect(screen.getByRole("link", { name: "Open the reader" })).toHaveAttribute("href", "/papers/paper-1/read");
  });

  it("invites highlighting in the reader when the paper has a PDF but no annotations yet", async () => {
    installAnnotationsApi({ annotations: [], currentArtifactId: ARTIFACT_CURRENT });
    await renderInRouter(<PaperAnnotationsPanel paper={paperWith({ annotation_count: 0, artifacts: [makePdfArtifact()] })} />);
    await waitFor(() => expect(screen.getByText(/No annotations yet/)).toBeInTheDocument());
  });

  it("says a PDF is needed when there is none", async () => {
    installAnnotationsApi({ annotations: [], currentArtifactId: ARTIFACT_CURRENT });
    await renderInRouter(<PaperAnnotationsPanel paper={paperWith({ annotation_count: 0, artifacts: [], reader: null })} />);
    await waitFor(() => expect(screen.getByText(/Upload a PDF to read and annotate/)).toBeInTheDocument());
    expect(screen.queryByRole("link", { name: "Open the reader" })).not.toBeInTheDocument();
  });
});

describe("AnnotationsPreview", () => {
  it("counts highlights and notes and names the pages", async () => {
    await renderInRouter(<AnnotationsPreview paperId="paper-1" count={3} />);
    expect(await screen.findByText("2 highlights, 1 note · pages 1, 3 and 7")).toBeInTheDocument();
  });
});
