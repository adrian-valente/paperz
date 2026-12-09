/**
 * Tests for the per-page annotation overlay (`annotation-overlay.tsx`): each
 * annotation of the page on the current PDF is drawn at `x0 * width`, `y0 * height`, … in its
 * color (correct at any zoom, since the rects are normalized); annotations on another artifact
 * or another page are not drawn; hover shows author + note (`title`); click selects.
 */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { AnnotationOverlay } from "@/components/annotations/annotation-overlay";
import { ARTIFACT_CURRENT, ARTIFACT_OTHER, makeAnnotation } from "@/components/annotations/annotations-test-utils";
import type { PageRenderInfo } from "@/components/reader/reader-types";

const PAGE: PageRenderInfo = { pageNumber: 1, width: 800, height: 1000, scale: 1.3 };

const ON_PAGE = makeAnnotation({
  id: "ann-on-page",
  artifact_id: ARTIFACT_CURRENT,
  page: 1,
  rects: [
    { x0: 0.1, y0: 0.2, x1: 0.6, y1: 0.22 },
    { x0: 0.1, y0: 0.24, x1: 0.4, y1: 0.26 },
  ],
  color: "green",
  note_md: "worth re-reading",
  author: { id: "u1", name: "Ada" },
});
const OTHER_ARTIFACT = makeAnnotation({ id: "ann-other-pdf", artifact_id: ARTIFACT_OTHER, page: 1 });
const OTHER_PAGE = makeAnnotation({ id: "ann-other-page", artifact_id: ARTIFACT_CURRENT, page: 2 });

function renderOverlay(overrides: Partial<Parameters<typeof AnnotationOverlay>[0]> = {}) {
  const onSelect = vi.fn();
  render(
    <AnnotationOverlay
      page={PAGE}
      annotations={[ON_PAGE, OTHER_ARTIFACT, OTHER_PAGE]}
      artifactId={ARTIFACT_CURRENT}
      selectedId={null}
      flashId={null}
      onSelect={onSelect}
      {...overrides}
    />,
  );
  return { onSelect };
}

describe("AnnotationOverlay", () => {
  it("draws each rect of the page's annotations at x*width, y*height in the annotation's color", () => {
    renderOverlay();
    const first = screen.getByTestId("annotation-rect-ann-on-page-0");
    expect(first.style.left).toBe("80px"); // 0.1 * 800
    expect(first.style.top).toBe("200px"); // 0.2 * 1000
    expect(first.style.width).toBe("400px"); // (0.6 - 0.1) * 800
    expect(first.style.height).toBe("20px"); // (0.22 - 0.2) * 1000
    expect(first.style.backgroundColor).toBe("rgb(168, 213, 177)"); // green, multiplied over the page
    expect(screen.getByTestId("annotation-rect-ann-on-page-1").style.top).toBe("240px");
  });

  it("scales with the page size (zoom-independent geometry)", () => {
    renderOverlay({ page: { pageNumber: 1, width: 320, height: 400, scale: 0.52 } });
    const first = screen.getByTestId("annotation-rect-ann-on-page-0");
    expect(first.style.left).toBe("32px"); // 0.1 * 320
    expect(first.style.top).toBe("80px"); // 0.2 * 400
    expect(first.style.width).toBe("160px");
    expect(first.style.height).toBe("8px");
  });

  it("does not draw annotations of another artifact or another page", () => {
    renderOverlay();
    expect(screen.queryByTestId("annotation-ann-other-pdf")).not.toBeInTheDocument();
    expect(screen.queryByTestId("annotation-ann-other-page")).not.toBeInTheDocument();
    expect(screen.getByTestId("annotation-ann-on-page")).toBeInTheDocument();
  });

  it("draws the boxes as non-pointer-capturing divs and selects via a narrow handle button", async () => {
    const { onSelect } = renderOverlay();
    const box = screen.getByTestId("annotation-rect-ann-on-page-0");
    // The box covers the highlighted text but must not capture pointer events over it, so the
    // text layer stays selectable.
    expect(box.tagName).toBe("DIV");
    expect(box.className).toContain("pointer-events-none");
    expect(box.className).not.toContain("pointer-events-auto");
    // The click affordance is a small keyboard-accessible handle at the left edge of the first
    // rect, not covering the text.
    const handle = screen.getByTestId("annotation-handle-ann-on-page");
    expect(handle.tagName).toBe("BUTTON");
    expect(handle.className).toContain("pointer-events-auto");
    expect(handle).toHaveAttribute("aria-label", "Select annotation by Ada");
    expect(Number.parseFloat(handle.style.left)).toBeCloseTo(0.1 * 800, 3);
    expect(Number.parseFloat(handle.style.width)).toBeLessThanOrEqual(10);
    await userEvent.click(handle);
    expect(onSelect).toHaveBeenCalledWith("ann-on-page");
  });

  it("shows author + note preview (truncated) on the handle tooltip", () => {
    renderOverlay();
    expect(screen.getByTestId("annotation-handle-ann-on-page")).toHaveAttribute(
      "title",
      "Ada — worth re-reading",
    );
  });

  it("truncates a long note in the tooltip to ~200 chars", () => {
    const longNote = "x".repeat(500);
    renderOverlay({
      annotations: [makeAnnotation({ id: "ann-long", artifact_id: ARTIFACT_CURRENT, page: 1, note_md: longNote, author: { id: "u1", name: "Ada" } })],
    });
    const title = screen.getByTestId("annotation-handle-ann-long").getAttribute("title") ?? "";
    expect(title.length).toBeLessThanOrEqual("Ada — ".length + 200 + 1);
    expect(title.endsWith("…")).toBe(true);
  });

  it("marks the selected annotation", () => {
    renderOverlay({ selectedId: "ann-on-page" });
    expect(screen.getByTestId("annotation-rect-ann-on-page-0")).toHaveAttribute("data-selected", "true");
    expect(screen.getByTestId("annotation-rect-ann-on-page-0").className).toContain("ring-2");
    expect(screen.getByTestId("annotation-handle-ann-on-page")).toHaveAttribute("data-selected", "true");
  });
});
