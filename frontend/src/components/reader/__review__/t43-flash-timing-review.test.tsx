/**
 * Adversarial review test for the T43 passage flash vs react-pdf's render ordering. In react-pdf
 * 11, `Page`'s `onRenderSuccess` fires when the CANVAS render task resolves (Page/Canvas.js), while
 * the text layer fills later and independently: `TextLayer` loads `page.getTextContent()` in a
 * `useEffect` and renders its spans afterwards (Page/TextLayer.js). `PageSlot` sets `rendered` from
 * `onRenderSuccess` and then runs the flash — if the text layer is still empty at that moment, the
 * passage cannot be found and the page edge flashes instead of the passage.
 *
 * This file's `@/lib/pdfjs` mock reproduces that ordering faithfully: the text layer starts empty
 * and is filled a tick after `onRenderSuccess` fires (as `getTextContent` would).
 */

import { useEffect, useState, type ReactNode } from "react";
import { render, screen, waitFor } from "@testing-library/react";

import PdfViewer from "@/components/reader/PdfViewer";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";

const NUM_PAGES = 3;
const SPANS = ["Alpha beta gamma delta epsilon.", "Text of page 2 with alpha beta gamma inside.", "Text of page 3."];

vi.mock("@/lib/pdfjs", () => {
  function Document({
    file,
    onLoadSuccess,
    loading,
    children,
  }: {
    file?: string;
    onLoadSuccess?: (doc: unknown) => void;
    loading?: ReactNode;
    children?: ReactNode;
  }) {
    useEffect(() => {
      onLoadSuccess?.({
        numPages: NUM_PAGES,
        async getPage() {
          return { getViewport: ({ scale }: { scale: number }) => ({ width: 612 * scale, height: 792 * scale }) };
        },
        async getOutline() {
          return null;
        },
        async getDestination() {
          return [];
        },
        async getPageIndex() {
          return 0;
        },
      });
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [file]);
    return <div className="react-pdf__Document">{children ?? loading}</div>;
  }

  function Page({
    pageNumber,
    scale = 1,
    onRenderSuccess,
  }: {
    pageNumber: number;
    scale?: number;
    onRenderSuccess?: (args: { pageNumber: number }) => void;
  }) {
    // The text layer starts empty and fills asynchronously — like react-pdf's TextLayer, which
    // awaits page.getTextContent() after the canvas render already succeeded.
    const [textReady, setTextReady] = useState(false);
    useEffect(() => {
      onRenderSuccess?.({ pageNumber });
      const timer = setTimeout(() => setTextReady(true), 10);
      return () => clearTimeout(timer);
    }, [pageNumber, scale, onRenderSuccess]);
    return (
      <div className="react-pdf__Page" style={{ position: "relative", width: 612 * scale, height: 792 * scale }}>
        <canvas data-testid={`page-canvas-${pageNumber}`} />
        <div className="textLayer">
          {textReady ? <span>{SPANS[pageNumber - 1]}</span> : null}
        </div>
      </div>
    );
  }

  return {
    Document,
    Page,
    Outline: () => null,
    Thumbnail: () => null,
    pdfjs: { GlobalWorkerOptions: { workerSrc: "" } },
    pdfDocumentOptions: Object.freeze({}),
  };
});

beforeAll(() => {
  installReaderDomStubs();
});

describe("passage flash when the text layer renders after the canvas (react-pdf ordering)", () => {
  it("still highlights the passage on the deep-linked page, not the page edge", async () => {
    render(<PdfViewer file="/api/v1/files/a" initialPage={2} passageQuery="alpha beta gamma" />);
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument());
    const page2 = document.querySelector('[data-reader-page="2"]') as HTMLElement;
    // the passage exists on page 2 (once the text layer has rendered) and must be highlighted…
    await waitFor(() => expect(page2.querySelectorAll("mark.passage-flash").length).toBeGreaterThan(0), {
      timeout: 3000,
    });
    // …and the page edge must not have flashed instead
    expect(page2).not.toHaveClass("page-flash");
  });
});
