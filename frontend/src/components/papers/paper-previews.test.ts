/**
 * The collapsed rows' previews (A3, slides 04, 05), computed from the paper detail alone.
 */
import type { AnnotationOut } from "@/components/annotations/use-annotations";
import {
  analysisOutputsMeta,
  analysisPreview,
  annotationsPreview,
  citedByPreview,
  detailsPreview,
  joinList,
  linksPreview,
  plural,
  processingPreview,
  readUnavailableReason,
  referencesPreview,
  summaryPreview,
} from "@/components/papers/paper-previews";
import { makeDetail, makePdfArtifact } from "@/components/papers/test-mocks";
import type { SummaryOut } from "@/components/papers/use-papers";

function annotation(page: number, note: string | null): AnnotationOut {
  return { page, note_md: note } as AnnotationOut;
}

const SUMMARY: SummaryOut = {
  type_key: "method",
  type_version: 1,
  version: 1,
  stale: false,
  tldr: "TL;DR.",
  contributions: ["A", "B", "C"],
  fields: [
    { key: "problem", label: "Problem", type: "string", value: "The problem." },
    { key: "key_idea", label: "Key idea", type: "string", value: "The key idea." },
    { key: "evaluation", label: "Evaluation", type: "object", value: '{"metrics": ["F1"]}' },
  ],
};

describe("text helpers", () => {
  it("pluralizes and joins lists the way the deck reads", () => {
    expect(plural(1, "field")).toBe("1 field");
    expect(plural(8, "field")).toBe("8 fields");
    expect(plural(2, "code repository", "code repositories")).toBe("2 code repositories");
    expect(joinList([1])).toBe("1");
    expect(joinList([1, 2])).toBe("1 and 2");
    expect(joinList([1, 2, 6])).toBe("1, 2 and 6");
  });
});

describe("Reading previews", () => {
  it("Summary: the key idea, and '3 fields · 3 contributions'", () => {
    expect(summaryPreview(SUMMARY)).toEqual({ preview: "The key idea.", meta: "3 fields · 3 contributions" });
    const withoutKeyIdea = { ...SUMMARY, fields: SUMMARY.fields?.filter((field) => field.key !== "key_idea") };
    expect(summaryPreview(withoutKeyIdea).preview).toBe("The problem.");
    expect(summaryPreview(null)).toEqual({ preview: null, meta: null });
  });

  it("References: in library, references, web, unresolved — zero parts omitted", () => {
    expect(referencesPreview({ total: 63, linked: 59, in_library: 59, unresolved: 4, by_type: {} })).toBe(
      "59 in library · 4 unresolved",
    );
    expect(referencesPreview({ total: 30, linked: 21, in_library: 14, unresolved: 9, by_type: {} })).toBe(
      "14 in library · 7 references · 9 unresolved",
    );
    expect(
      referencesPreview({ total: 66, linked: 59, in_library: 55, unresolved: 4, web: 3, by_type: {} }),
    ).toBe("55 in library · 4 references · 3 web · 4 unresolved");
    expect(referencesPreview({ total: 4, linked: 4, in_library: 4, unresolved: 0, web: 0, by_type: {} })).toBe(
      "4 in library",
    );
    expect(referencesPreview({ total: 2, linked: 0, in_library: 0, unresolved: 0, web: 2, by_type: {} })).toBe(
      "2 web",
    );
    expect(referencesPreview({ total: 0 })).toBe("No references recorded yet");
    expect(referencesPreview(undefined)).toBe("No references recorded yet");
  });

  it("References: while the background search runs, 'N unresolved (looking up M)'", () => {
    expect(
      referencesPreview({ total: 5, linked: 0, in_library: 0, unresolved: 3, web: 2, searching: 2, by_type: {} }),
    ).toBe("2 web · 3 unresolved (looking up 2)");
    expect(referencesPreview({ total: 3, linked: 0, in_library: 0, unresolved: 3, searching: 1, by_type: {} })).toBe(
      "3 unresolved (looking up 1)",
    );
    // Searched but not pending any more: the plain form.
    expect(referencesPreview({ total: 3, linked: 0, in_library: 0, unresolved: 3, searching: 0, by_type: {} })).toBe(
      "3 unresolved",
    );
  });

  it("Cited by", () => {
    expect(citedByPreview(0)).toBe("No paper in this library cites it yet");
    expect(citedByPreview(49)).toBe("Papers in this library that cite it");
  });
});

describe("Yours previews", () => {
  it("Annotations: highlights, notes and pages", () => {
    expect(annotationsPreview([annotation(6, null), annotation(1, "n"), annotation(2, null), annotation(1, null)])).toBe(
      "3 highlights, 1 note · pages 1, 2 and 6",
    );
    expect(annotationsPreview([annotation(4, "note")])).toBe("1 note · page 4");
    expect(annotationsPreview([])).toBe("No annotations yet");
  });
});

describe("Record previews", () => {
  it("Links & files: the stored PDF, the external pages and the counted artifacts", () => {
    const paper = makeDetail({
      ids: { arxiv_id: "1810.04805", doi: "10.18653/v1/n19-1423", s2_id: "s2" },
      artifacts: [
        makePdfArtifact(),
        { id: "c1", kind: "code", url: "https://github.com/a", source: "llm_extracted" },
        { id: "c2", kind: "code", url: "https://github.com/b", source: "llm_extracted" },
      ],
    });
    expect(linksPreview(paper)).toBe("PDF · arXiv · DOI · Semantic Scholar · 2 code repositories");
    expect(linksPreview(makeDetail({ ids: {}, artifacts: [] }))).toBe("No links or files yet");
  });

  it("Details: identifiers, then the origin", () => {
    const paper = makeDetail({ ids: { arxiv_id: "2612.02442" }, in_library: true, created_at: "2026-12-05T09:41:00Z" });
    expect(detailsPreview(paper)).toMatch(/^arXiv 2612\.02442 · In your library, added /);
    expect(detailsPreview(makeDetail({ ids: {}, in_library: false }))).toBe("Reference");
  });

  it("Analysis: type, confidence and source, and the outputs' state", () => {
    const paper = makeDetail({
      classification: {
        primary: { key: "method", name: "Method / tool / algorithm" },
        confidence: 1,
        source: "llm",
        stale: false,
      },
    });
    expect(analysisPreview(paper)).toBe("Method · confidence 100% · LLM");
    expect(analysisPreview(makeDetail({ classification: null, analysis_status: "not_started" }))).toBe("Not analyzed yet");
    expect(analysisOutputsMeta([{ name: "type", exists: true, stale: false }])).toEqual({
      text: "All outputs current",
      stale: false,
    });
    expect(
      analysisOutputsMeta([
        { name: "type", exists: true, stale: false },
        { name: "citation_types", exists: true, stale: true },
      ]),
    ).toEqual({ text: "1 of 2 out of date", stale: true });
    expect(analysisOutputsMeta([])).toBeNull();
  });

  it("Processing: the queue state in words", () => {
    const queue = {
      item_id: "i",
      kind: "process" as const,
      priority: 40,
      attempts: 0,
      enqueued_at: "2026-12-07T10:00:00Z",
    };
    expect(processingPreview(makeDetail({ status: "ready", queue: null }))).toBe("Ready · nothing queued");
    expect(processingPreview(makeDetail({ queue: { ...queue, state: "queued", position: 3 } }))).toBe("Queued · position 3");
    expect(processingPreview(makeDetail({ queue: { ...queue, state: "running", current_step: "analyze" } }), "summarize")).toBe(
      "Analyzing · summary",
    );
    expect(processingPreview(makeDetail({ queue: { ...queue, state: "parked" } }))).toBe("Waiting for a PDF");
    expect(processingPreview(makeDetail({ queue: { ...queue, state: "failed", last_error: "boom" } }))).toBe("Failed · boom");
  });
});

describe("readUnavailableReason", () => {
  it("is null with a stored PDF, and explains otherwise by PDF status", () => {
    expect(readUnavailableReason(makeDetail())).toBeNull();
    expect(readUnavailableReason(makeDetail({ artifacts: [], pdf_status: "searching" }))).toMatch(/Looking for a PDF/);
    expect(readUnavailableReason(makeDetail({ artifacts: [], pdf_status: "not_found" }))).toMatch(/No PDF found/);
    expect(readUnavailableReason(makeDetail({ artifacts: [], pdf_status: "unknown" }))).toMatch(/No PDF stored yet/);
  });
});
