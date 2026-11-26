/** Unit tests for the pure metadata helpers (source labels, external-id and artifact links). */
import {
  artifactHref,
  artifactLabel,
  externalIdLinks,
  s2PaperUrl,
  sourceLabel,
} from "@/components/papers/meta";
import { makePdfArtifact } from "@/components/papers/test-mocks";

describe("sourceLabel", () => {
  it("maps every SourceName to a display label", () => {
    expect(sourceLabel("s2")).toBe("Semantic Scholar");
    expect(sourceLabel("arxiv")).toBe("arXiv");
    expect(sourceLabel("upload")).toBe("Uploaded by a user");
  });

  it("returns null for missing sources", () => {
    expect(sourceLabel(null)).toBeNull();
    expect(sourceLabel(undefined)).toBeNull();
  });
});

describe("s2PaperUrl", () => {
  it("builds the Semantic Scholar paper page URL", () => {
    expect(s2PaperUrl("abc123")).toBe("https://www.semanticscholar.org/paper/abc123");
  });
});

describe("externalIdLinks", () => {
  it("builds links for every present identifier", () => {
    const links = externalIdLinks({
      doi: "10.1/x",
      arxiv_id: "2401.00001",
      pmid: "12345",
      pmcid: "PMC999",
      s2_id: "s2id",
    });
    expect(links.map((link) => link.url)).toEqual([
      "https://doi.org/10.1/x",
      "https://arxiv.org/abs/2401.00001",
      "https://pubmed.ncbi.nlm.nih.gov/12345/",
      "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC999/",
      "https://www.semanticscholar.org/paper/s2id",
    ]);
  });

  it("omits absent identifiers and empty strings", () => {
    expect(externalIdLinks({})).toEqual([]);
    expect(externalIdLinks({ doi: "", s2_id: "x" }).map((link) => link.label)).toEqual([
      "Semantic Scholar",
    ]);
  });
});

describe("artifactHref / artifactLabel", () => {
  it("prefers the external URL", () => {
    expect(artifactHref({ id: "a", kind: "landing_url", url: "https://x.example", source: "arxiv" })).toBe(
      "https://x.example",
    );
  });

  it("serves stored files from the files route by artifact id", () => {
    expect(artifactHref(makePdfArtifact({ id: "art-1" }))).toBe("/api/v1/files/art-1");
  });

  it("returns null when there is nowhere to open", () => {
    expect(artifactHref({ id: "a", kind: "other", source: "human" })).toBeNull();
  });

  it("labels artifacts by kind when no label is set", () => {
    expect(artifactLabel({ id: "a", kind: "pdf", source: "unpaywall" })).toBe("PDF");
    expect(artifactLabel({ id: "a", kind: "landing_url", source: "arxiv" })).toBe("Landing page");
    expect(artifactLabel({ id: "a", kind: "dataset", label: "GEO GSE1", source: "human" })).toBe(
      "GEO GSE1",
    );
  });
});
