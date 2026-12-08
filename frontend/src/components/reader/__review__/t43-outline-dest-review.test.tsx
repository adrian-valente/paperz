/**
 * Adversarial review test for the T43 outline navigation: pdf.js outline nodes have
 * `dest: string | Array<any> | null` (pdfjs-dist `OutlineNode`), and `getDestination(id)` rejects
 * non-string ids ("Invalid destination request", pdf.mjs). Entries with an *explicit* destination
 * (array `dest` — common in real PDFs) must still navigate (via `getPageIndex(dest[0])`); the
 * viewer's `goToDestination` only handles named (string) destinations.
 *
 * This file uses its own minimal `@/lib/pdfjs` mock that is faithful to pdf.js on this point
 * (non-string `getDestination` rejects), unlike the shared fake which accepts anything.
 */

import { useEffect, type ReactNode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import PdfViewer, { GAP_BASE } from "@/components/reader/PdfViewer";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import { computePageLayout } from "@/components/reader/zoom";
import { readerGeometry } from "@/components/reader/reader-geometry";

interface FakeDoc {
  numPages: number;
  getPage(pageNumber: number): Promise<{ getViewport(o: { scale: number }): { width: number; height: number } }>;
  getOutline(): Promise<unknown[]>;
  getDestination(id: unknown): Promise<unknown[]>;
  getPageIndex(ref: unknown): Promise<number>;
}

const NUM_PAGES = 3;
// pdf.js: explicit destinations are arrays like [{ num, gen }, { name: "XYZ" } ...]; `num` is the
// page reference — here page ref 2 is the third page (index 2).
const EXPLICIT_DEST = [{ num: 2, gen: 0 }, { name: "XYZ" }];

function makeDoc(): FakeDoc {
  return {
    numPages: NUM_PAGES,
    async getPage() {
      return { getViewport: ({ scale }: { scale: number }) => ({ width: 612 * scale, height: 792 * scale }) };
    },
    async getOutline() {
      return [
        { title: "Named chapter", dest: "ch1" },
        { title: "Explicit-dest section", dest: EXPLICIT_DEST },
      ];
    },
    async getDestination(id: unknown) {
      // faithful to pdf.js (pdf.mjs: getDestination rejects non-string ids)
      if (typeof id !== "string") return Promise.reject(new Error("Invalid destination request."));
      return [{ dest: id }];
    },
    async getPageIndex(ref: unknown) {
      if (typeof ref === "object" && ref != null && "dest" in ref && typeof (ref as { dest: unknown }).dest === "string") {
        return (ref as { dest: string }).dest === "ch1" ? 1 : 0;
      }
      if (Array.isArray(ref) && ref[0] != null && (ref[0] as { num: number }).num === 2) return 2;
      return 0;
    },
  };
}

vi.mock("@/lib/pdfjs", () => {
  function Document({
    file,
    onLoadSuccess,
    loading,
    children,
  }: {
    file?: string;
    onLoadSuccess?: (doc: FakeDoc) => void;
    loading?: ReactNode;
    children?: ReactNode;
  }) {
    useEffect(() => {
      onLoadSuccess?.(makeDoc());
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
    useEffect(() => {
      onRenderSuccess?.({ pageNumber });
    }, [pageNumber, scale, onRenderSuccess]);
    return (
      <div className="react-pdf__Page" style={{ position: "relative", width: 612 * scale, height: 792 * scale }}>
        <canvas data-testid={`page-canvas-${pageNumber}`} />
        <div className="textLayer">
          <span>{`Text of page ${pageNumber}.`}</span>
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

function expectedLayout() {
  const sizes = Array.from({ length: NUM_PAGES }, () => ({ width: 612, height: 792 }));
  const scale = readerGeometry(800, sizes).fit;
  return computePageLayout(sizes, scale, GAP_BASE * scale);
}

describe("outline navigation with explicit (array) destinations", () => {
  it("navigates to the destination page of an array dest (as pdf.js outline nodes carry)", async () => {
    render(<PdfViewer file="/api/v1/files/a" />);
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument());
    await userEvent.click(screen.getByTestId("outline-toggle"));
    // control: the named destination navigates to page 2
    await userEvent.click(await screen.findByRole("button", { name: "Named chapter" }));
    await waitFor(() => expect(screen.getByTestId("reader-scroll").scrollTop).toBeCloseTo(expectedLayout().entries.at(1)!.top, 5));
    // the explicit (array) destination points at page 3 (ref num 2) and must navigate there too
    await userEvent.click(screen.getByRole("button", { name: "Explicit-dest section" }));
    await waitFor(() =>
      expect(screen.getByTestId("reader-scroll").scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5),
    );
  });
});
