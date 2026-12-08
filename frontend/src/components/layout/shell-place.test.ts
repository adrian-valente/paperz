/**
 * The sidebar's "here" (A1): from the URL, and on a paper page (or its reader) from the list the
 * paper was opened from (slide 04 keeps the library raised under BERT). F1: one Library entry
 * for every origin; a label view keeps its label.
 */
import { rememberPaperList } from "@/components/papers/paper-list-context";
import { paperListLocation, shellLocation } from "@/components/layout/shell-place";

beforeEach(() => {
  window.sessionStorage.clear();
});

describe("shellLocation", () => {
  it("maps the library (any origin), a label and the other places", () => {
    expect(shellLocation("/library", {})).toEqual({ place: "library", labelId: null });
    expect(shellLocation("/library", { seed: "explored" })).toEqual({ place: "library", labelId: null });
    expect(shellLocation("/library", { seed: "all", q: "bert" })).toEqual({ place: "library", labelId: null });
    expect(shellLocation("/library", { seed: "seed" })).toEqual({ place: "library", labelId: null });
    expect(shellLocation("/library", { label_id: "l-1", seed: "all" })).toEqual({ place: "label", labelId: "l-1" });
    expect(shellLocation("/needs-pdf", {})).toEqual({ place: "needs-pdf", labelId: null });
    expect(shellLocation("/labels", {})).toEqual({ place: "labels", labelId: null });
    // A label's page: the label itself in the sidebar (slide 09).
    expect(shellLocation("/labels/l-2", {})).toEqual({ place: "labels", labelId: "l-2" });
    expect(shellLocation("/papers/p-1", {})).toEqual({ place: null, labelId: null });
  });
});

describe("paperListLocation", () => {
  it("is the library when no list was recorded, or the paper is not in it", () => {
    expect(paperListLocation("p-1")).toEqual({ place: "library", labelId: null });
    rememberPaperList({ ids: ["p-2"], label: "Seeds", href: "/library" });
    expect(paperListLocation("p-1")).toEqual({ place: "library", labelId: null });
  });

  it("is the place of the recorded list: the library, a label, Needs PDF, Search, Graph", () => {
    rememberPaperList({ ids: ["p-1"], label: "All papers", href: "/library?seed=all" });
    expect(paperListLocation("p-1")).toEqual({ place: "library", labelId: null });
    rememberPaperList({ ids: ["p-1"], label: "Transformers", href: "/library?label_id=l-9" });
    expect(paperListLocation("p-1")).toEqual({ place: "label", labelId: "l-9" });
    rememberPaperList({ ids: ["p-1"], label: "Needs PDF", href: "/needs-pdf" });
    expect(paperListLocation("p-1")).toEqual({ place: "needs-pdf", labelId: null });
    rememberPaperList({ ids: ["p-1"], label: "Search", href: "/search?q=bert" });
    expect(paperListLocation("p-1")).toEqual({ place: "search", labelId: null });
    rememberPaperList({ ids: ["p-1"], label: "Graph", href: "/graph?center=p-0&hops=1" });
    expect(paperListLocation("p-1")).toEqual({ place: "graph", labelId: null });
  });

  it("is nowhere when the list is another paper's references", () => {
    rememberPaperList({ ids: ["p-1"], label: "BERT", href: "/papers/p-0" });
    expect(paperListLocation("p-1")).toEqual({ place: null, labelId: null });
  });
});
