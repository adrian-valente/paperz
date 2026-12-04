/**
 * Tests for `readerArtifact` (`components/reader/pdf-source.ts`): T47's switch to T40's
 * `PaperDetail.reader` — the `reader` field wins when present; the artifacts lookup (a `pdf`
 * artifact with a `storage_key`) stays as the fallback for details that predate the field.
 */
import { describe, expect, it } from "vitest";

import { hasStoredPdf, readerArtifact, readerFileUrl } from "@/components/reader/pdf-source";
import { makeDetail, makePdfArtifact } from "@/components/papers/test-mocks";

const PDF_ARTIFACT = makePdfArtifact({ id: "artifact-from-list" });

describe("readerArtifact", () => {
  it("prefers PaperDetail.reader when present", () => {
    const paper = makeDetail({
      artifacts: [PDF_ARTIFACT],
      reader: { artifact_id: "artifact-from-reader", mime: "application/pdf", page_count: 12 },
    });
    expect(readerArtifact(paper)).toEqual({ id: "artifact-from-reader" });
    expect(hasStoredPdf(paper)).toBe(true);
  });

  it("falls back to the stored pdf artifact when reader is absent", () => {
    const paper = makeDetail({ artifacts: [PDF_ARTIFACT] });
    expect(readerArtifact(paper)?.id).toBe("artifact-from-list");
  });

  it("ignores pdf artifacts without a storage key and non-pdf artifacts", () => {
    const paper = makeDetail({
      artifacts: [
        makePdfArtifact({ id: "no-key", storage_key: null }),
        { id: "landing", kind: "landing_url", url: "https://example.org", source: "arxiv" },
      ],
    });
    expect(readerArtifact(paper)).toBeNull();
    expect(hasStoredPdf(paper)).toBe(false);
  });

  it("returns null when the paper has no PDF at all", () => {
    expect(readerArtifact(makeDetail({ artifacts: [] }))).toBeNull();
    expect(readerArtifact(makeDetail({ artifacts: [], reader: null }))).toBeNull();
  });

  it("readerFileUrl serves the artifact through the files route", () => {
    expect(readerFileUrl({ id: "abc" })).toBe("/api/v1/files/abc");
  });
});
