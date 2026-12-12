/** Unit tests for the reading-list row rules: the authors line and the "exceptions only"
 * status (slide 02, note 5). */
import { makeAuthor } from "@/components/papers/test-mocks";
import type { PaperStatus, PdfStatus } from "@/components/papers/use-papers";
import { authorsLine, hasPdf, rowException } from "@/routes/library/reading-row-model";

const paper = (status: PaperStatus, pdf_status: PdfStatus = "found") => ({ status, pdf_status });

describe("authorsLine", () => {
  it("shows three authors, then +N", () => {
    const names = ["A", "B", "C", "D", "E"].map((name) => makeAuthor(name));
    expect(authorsLine(names)).toBe("A, B, C +2");
    expect(authorsLine(names.slice(0, 3))).toBe("A, B, C");
    expect(authorsLine(names.slice(0, 1))).toBe("A");
    expect(authorsLine([])).toBe("");
  });
});

describe("rowException", () => {
  it("a ready paper with a PDF says nothing", () => {
    expect(rowException(paper("ready", "found"))).toBeNull();
    expect(rowException(paper("ready", "uploaded"))).toBeNull();
  });

  it("names live steps, with the analysis sub-step when known", () => {
    expect(rowException(paper("analyzing"))).toEqual({ tone: "live", text: "Analyzing" });
    expect(rowException(paper("analyzing"), "summarize")).toEqual({ tone: "live", text: "Analyzing · summary" });
    expect(rowException(paper("analyzing"), "classify_citations")?.text).toBe("Analyzing · citations");
    expect(rowException(paper("pdf_search", "searching"))).toEqual({ tone: "live", text: "Searching PDF" });
    expect(rowException(paper("resolving"))?.tone).toBe("live");
    expect(rowException(paper("parsing"))?.tone).toBe("live");
    expect(rowException(paper("fetching_references"))?.text).toBe("Fetching references");
    expect(rowException(paper("unprocessed"))?.text).toBe("Reference");
  });

  it("flags what needs attention", () => {
    expect(rowException(paper("needs_pdf", "not_found"))).toEqual({ tone: "amber", text: "Needs PDF" });
    expect(rowException(paper("failed"))).toEqual({ tone: "danger", text: "Failed" });
    expect(rowException(paper("queued"))).toEqual({ tone: "waiting", text: "Queued" });
    expect(rowException(paper("ready", "not_found"))).toEqual({ tone: "muted", text: "No PDF" });
  });

  it("reads a stored PDF from the PDF status", () => {
    expect(hasPdf({ pdf_status: "found" })).toBe(true);
    expect(hasPdf({ pdf_status: "uploaded" })).toBe(true);
    expect(hasPdf({ pdf_status: "searching" })).toBe(false);
    expect(hasPdf({ pdf_status: "not_found" })).toBe(false);
  });
});
