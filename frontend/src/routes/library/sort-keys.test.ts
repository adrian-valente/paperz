/** Unit tests for the sort keys shared by the library's headings and the reference lists
 * (follow-up S1): family names, the first author of a written-out list, letter headings and the
 * comparison (Latin initials A–Z, then the others, missing last). */
import {
  compareByAuthor,
  compareSortText,
  familyName,
  firstWrittenAuthorFamily,
  letterGroup,
} from "@/routes/library/sort-keys";

describe("familyName", () => {
  it("is the last word, or the part before a comma, without its punctuation", () => {
    expect(familyName("Jacob Devlin")).toBe("Devlin");
    expect(familyName("Devlin, Jacob")).toBe("Devlin");
    expect(familyName("  Émilie du Châtelet ")).toBe("Châtelet");
    expect(familyName("Radford")).toBe("Radford");
    // Initials-only names sort by their last token too.
    expect(familyName("J. W.")).toBe("W");
  });

  it("is null for a missing or blank name", () => {
    expect(familyName(undefined)).toBeNull();
    expect(familyName(null)).toBeNull();
    expect(familyName("   ")).toBeNull();
    expect(familyName("…")).toBeNull();
  });
});

describe("firstWrittenAuthorFamily", () => {
  it("reads the display form of unresolved references (initials, et al.)", () => {
    expect(firstWrittenAuthorFamily("A. Radford, J. W. Kim et al.")).toBe("Radford");
    expect(firstWrittenAuthorFamily("A. Radford, J. W. Kim")).toBe("Radford");
    expect(firstWrittenAuthorFamily("A. Radford et al.")).toBe("Radford");
    expect(firstWrittenAuthorFamily("J. W. Kim")).toBe("Kim");
  });

  it("reads the usual written forms: family first with initials, Vancouver, and/&", () => {
    expect(firstWrittenAuthorFamily("Radford, A., Kim, J. W.")).toBe("Radford");
    expect(firstWrittenAuthorFamily("Radford, A., Kim, J. W., et al.")).toBe("Radford");
    expect(firstWrittenAuthorFamily("Radford A, Kim JW")).toBe("Radford");
    expect(firstWrittenAuthorFamily("Radford A., Kim J.W., et al")).toBe("Radford");
    expect(firstWrittenAuthorFamily("Alec Radford and Jong Wook Kim")).toBe("Radford");
    expect(firstWrittenAuthorFamily("Radford & Kim")).toBe("Radford");
    expect(firstWrittenAuthorFamily("Radford; Kim")).toBe("Radford");
  });

  it("initials only sort by their last token; nothing written is null", () => {
    expect(firstWrittenAuthorFamily("J. W.")).toBe("W");
    expect(firstWrittenAuthorFamily("et al.")).toBeNull();
    expect(firstWrittenAuthorFamily("")).toBeNull();
    expect(firstWrittenAuthorFamily(null)).toBeNull();
  });
});

describe("letterGroup", () => {
  it("is the first letter, accents and case ignored", () => {
    expect(letterGroup("attention")).toBe("A");
    expect(letterGroup("Émile")).toBe("E");
    expect(letterGroup("ørsted")).toBe("O");
    expect(letterGroup("Žižek")).toBe("Z");
    expect(letterGroup("ﬁne-tuning")).toBe("F");
  });

  it("is # for digits, punctuation, other scripts and nothing", () => {
    expect(letterGroup("3D Gaussian splatting")).toBe("#");
    expect(letterGroup('"Why should I trust you?"')).toBe("#");
    expect(letterGroup("Ζήτα")).toBe("#");
    expect(letterGroup("")).toBe("#");
    expect(letterGroup(null)).toBe("#");
  });
});

describe("compareSortText", () => {
  const sorted = (texts: (string | null)[]) => [...texts].sort(compareSortText);

  it("ignores case, lets accents only break ties, and puts the others after Z, missing last", () => {
    expect(
      sorted([null, "zebra", "3D", "Émile and the machines", "Ζήτα", "attention", "Emile Zola", "BERT", "  "]),
    ).toEqual(["attention", "BERT", "Émile and the machines", "Emile Zola", "zebra", "3D", "Ζήτα", null, "  "]);
  });
});

describe("compareByAuthor", () => {
  it("orders by family name, then title; no author last", () => {
    const keys = [
      { family: null, title: "Anonymous" },
      { family: "Radford", title: "Whisper" },
      { family: "radford", title: "CLIP" },
      { family: "Devlin", title: "BERT" },
      { family: "Παπαδόπουλος", title: "Greek" },
    ];
    expect([...keys].sort(compareByAuthor).map((key) => key.title)).toEqual([
      "BERT",
      "CLIP",
      "Whisper",
      "Greek",
      "Anonymous",
    ]);
  });
});
