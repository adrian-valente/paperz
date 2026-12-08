/**
 * Author–year citations (A7): surnames, the "and" / "et al." forms, no-year and no-author
 * fallbacks, a / b for two papers that would read the same, and the readable form of a key no
 * paper resolves (`surnameYearFirstword`, `pipeline/citation_keys.py`).
 */
import {
  authorPart,
  citationLabel,
  citationLabels,
  parseCitationKey,
  surnameOf,
  unresolvedCitationLabel,
} from "@/components/reviews/author-year";
import { makePaper } from "@/components/labels/test-mocks";

const people = (...names: string[]) => names.map((name, index) => ({ id: `a${index}`, name }));

describe("author–year labels", () => {
  it("takes the surname before a comma, else the last word", () => {
    expect(surnameOf("Lars Olovsson")).toBe("Olovsson");
    expect(surnameOf("Olovsson, Lars")).toBe("Olovsson");
    expect(surnameOf("  ")).toBe("");
  });

  it("reads one author, two authors and more", () => {
    expect(authorPart(people("Kaiming He"))).toBe("He");
    expect(authorPart(people("Kaiming He", "Jian Sun"))).toBe("He and Sun");
    expect(authorPart(people("Jacob Devlin", "Ming-Wei Chang", "Kenton Lee"))).toBe("Devlin et al.");
    expect(authorPart([])).toBeNull();
  });

  it("falls back to n.d. without a year and to the title without authors", () => {
    expect(citationLabel({ authors: people("Kaiming He"), year: null, title: "x" })).toBe("He, n.d.");
    expect(citationLabel({ authors: [], year: 2020, title: "Attention Is All You Need" })).toBe("“Attention Is All…”, 2020");
  });

  it("tells apart two papers that read the same, in citation-key order", () => {
    const a = makePaper({ id: "p1", citation_key: "he2016deep", authors: people("Kaiming He"), year: 2016 });
    const b = makePaper({ id: "p2", citation_key: "he2016identity", authors: people("Kaiming He"), year: 2016 });
    const c = makePaper({ id: "p3", citation_key: "vaswani2017attention", year: 2017 });
    const labels = citationLabels(new Map([[a.citation_key!, a], [b.citation_key!, b], [c.citation_key!, c]]));
    expect(labels.get("he2016deep")).toBe("He, 2016a");
    expect(labels.get("he2016identity")).toBe("He, 2016b");
    expect(labels.get("vaswani2017attention")).toBe("Vaswani, 2017");
  });

  it("reads a key no paper resolves as a name and a year", () => {
    expect(parseCitationKey("olovsson2005selective")).toEqual({ surname: "olovsson", year: 2005 });
    expect(parseCitationKey("smith2021grapha")).toEqual({ surname: "smith", year: 2021 });
    expect(parseCitationKey("anon2020paper")).toBeNull();
    expect(parseCitationKey("not-a-key")).toBeNull();
    expect(unresolvedCitationLabel("olovsson2005selective")).toBe("Olovsson, 2005");
    expect(unresolvedCitationLabel("weird")).toBe("weird");
  });
});
