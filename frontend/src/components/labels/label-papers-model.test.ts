/** The order and preview of a label's papers: kept papers oldest first, removed ones last. */
import { papersPreview, sortLabelPapers } from "@/components/labels/label-papers-model";
import { makeLabeledPaper, makePaper } from "@/components/labels/test-mocks";
import { labelPaperEntries } from "@/components/labels/use-labels";

const fang = makePaper({ id: "f", title: "On design optimization", authors: [{ id: "1", name: "Jianguang Fang" }], year: 2017 });
const olovsson = makePaper({ id: "o", title: "Selective mass scaling", authors: [{ id: "2", name: "Lars Olovsson" }], year: 2005 });
const undated = makePaper({ id: "u", title: "Undated work", authors: [], year: null });
const removed = makePaper({ id: "r", title: "Removed one", authors: [{ id: "3", name: "Ann Lee" }], year: 1990 });

describe("label papers", () => {
  it("merges a paper's LLM and human rows into one entry", () => {
    const entries = labelPaperEntries([
      makeLabeledPaper(removed, { source: "llm" }),
      makeLabeledPaper(removed, { source: "human", rejected: true }),
      makeLabeledPaper(fang),
    ]);
    expect(entries).toHaveLength(2);
    expect(entries[0]?.llm?.source).toBe("llm");
    expect(entries[0]?.human?.rejected).toBe(true);
  });

  it("sorts kept papers oldest first (undated last), removed ones at the end, and previews them", () => {
    const entries = sortLabelPapers(
      labelPaperEntries([
        makeLabeledPaper(fang),
        makeLabeledPaper(removed, { source: "human", rejected: true }),
        makeLabeledPaper(undated),
        makeLabeledPaper(olovsson),
      ]),
    );
    expect(entries.map((entry) => entry.paper.id)).toEqual(["o", "f", "u", "r"]);
    expect(papersPreview(entries)).toBe("Olovsson 2005 · Fang 2017 · Undated work");
  });
});
