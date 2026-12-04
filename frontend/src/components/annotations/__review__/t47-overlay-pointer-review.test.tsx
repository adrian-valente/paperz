/**
 * Adversarial review test for T47 `annotation-overlay.tsx` — text selection over an existing
 * highlight. The overlay slot sits ABOVE the text layer (`page-slot.tsx`: the container is
 * `pointer-events-none absolute inset-0 z-10` over the pdf.js `Page`). If a highlight box
 * re-enables pointer events over the whole rect, the box (a `<button>`, and form controls are
 * not mouse-selectable in any major browser) swallows the mousedown: the user can no longer
 * select the text that overlaps the highlight — they can neither copy it nor start a new
 * selection/annotation there. The task requires that they can.
 *
 * Structural proxy in jsdom (no hit-testing): the rect boxes themselves must not capture
 * pointer events; clicking an annotation must go through a smaller affordance that leaves the
 * text layer selectable.
 */
import { render, screen } from "@testing-library/react";

import { AnnotationOverlay } from "@/components/annotations/annotation-overlay";
import { ARTIFACT_CURRENT, makeAnnotation } from "@/components/annotations/annotations-test-utils";
import type { PageRenderInfo } from "@/components/reader/reader-types";

const PAGE: PageRenderInfo = { pageNumber: 1, width: 800, height: 1000, scale: 1.3 };

const ANN = makeAnnotation({
  id: "ann-1",
  artifact_id: ARTIFACT_CURRENT,
  page: 1,
  rects: [{ x0: 0.1, y0: 0.2, x1: 0.6, y1: 0.22 }],
});

describe("T47 review: overlay boxes must not block text selection", () => {
  it("the overlay slot container is pointer-events-none (the text layer stays reachable)", () => {
    // Rendered inside the viewer's slot; assert the boxes do not opt back in over the text.
    render(
      <div className="pointer-events-none absolute inset-0 z-10" data-testid="page-overlay-1">
        <AnnotationOverlay
          page={PAGE}
          annotations={[ANN]}
          artifactId={ARTIFACT_CURRENT}
          selectedId={null}
          flashId={null}
          onSelect={() => {}}
        />
      </div>,
    );
    const box = screen.getByTestId("annotation-rect-ann-1-0");
    // The box covers the highlighted text; it must not capture mouse events over it.
    expect(box.className).not.toContain("pointer-events-auto");
  });

  it("the box is not a mouse-selectable-blocking control covering the whole rect", () => {
    render(
      <AnnotationOverlay
        page={PAGE}
        annotations={[ANN]}
        artifactId={ARTIFACT_CURRENT}
        selectedId={null}
        flashId={null}
        onSelect={() => {}}
      />,
    );
    const box = screen.getByTestId("annotation-rect-ann-1-0");
    // A <button> with pointer-events-auto over the text layer blocks starting a selection on
    // the highlighted text in Chrome/Firefox/Safari (form controls are not drag-selectable).
    expect(box.tagName).not.toBe("BUTTON");
    expect(box.className).not.toContain("pointer-events-auto");
  });
});
