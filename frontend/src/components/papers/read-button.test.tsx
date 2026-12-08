/**
 * "Read" button tests (planning T43 entry point; sprint 5 A2): the filled button of the paper
 * header. With a stored PDF (kind `pdf` with a `storage_key`, the same rule the reader uses) it
 * links to `/papers/$paperId/read`; without one it stays in place, disabled, and says why (by
 * PDF status) in its tooltip and accessible description.
 */
import { screen } from "@testing-library/react";

import { ReadButton } from "@/components/papers/read-button";
import { renderInRouter } from "@/components/papers/test-router";
import { installDomStubs, makeDetail } from "@/components/papers/test-mocks";

beforeAll(() => {
  installDomStubs();
});

describe("ReadButton", () => {
  it("links to the reader when the paper has a stored PDF", async () => {
    await renderInRouter(<ReadButton paper={makeDetail({ id: "seed-1" })} />);
    const button = screen.getByTestId("read-button");
    expect(button).toHaveTextContent("Read");
    expect(button).toHaveAttribute("href", "/papers/seed-1/read");
  });

  it("is disabled with the reason when the paper has no PDF", async () => {
    await renderInRouter(<ReadButton paper={makeDetail({ id: "seed-2", artifacts: [], pdf_status: "not_found" })} />);
    expect(screen.queryByTestId("read-button")).not.toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Read" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("No PDF found. Upload one from More (…)");
    expect(button.parentElement).toHaveAttribute("title", "No PDF found. Upload one from More (…)");
  });

  it("is disabled while the PDF is being looked for, or when the PDF artifact has no stored file", async () => {
    const searching = await renderInRouter(
      <ReadButton paper={makeDetail({ id: "seed-3", artifacts: [], pdf_status: "searching" })} />,
    );
    expect(screen.getByRole("button", { name: "Read" })).toHaveAccessibleDescription(/Looking for a PDF/);
    searching.unmount();

    const paper = makeDetail({
      id: "seed-4",
      pdf_status: "found",
      artifacts: [{ id: "artifact-x", kind: "pdf", storage_key: null, source: "unpaywall" }],
    });
    await renderInRouter(<ReadButton paper={paper} />);
    expect(screen.getByRole("button", { name: "Read" })).toBeDisabled();
  });
});
