/**
 * "Read" button tests (planning T43 entry point): on the paper page header, shown when the paper
 * has a stored PDF (kind `pdf` with a `storage_key`, the same rule the reader uses), linking to
 * `/papers/$paperId/read`; hidden otherwise (no artifacts, or a pdf artifact without a
 * `storage_key`).
 */

import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";

import { ReadButton } from "@/components/papers/read-button";
import { installDomStubs, makeDetail } from "@/components/papers/test-mocks";

beforeAll(() => {
  installDomStubs();
});

function renderButton(paper: Parameters<typeof ReadButton>[0]["paper"]) {
  const rootRoute = createRootRoute({ component: () => <ReadButton paper={paper} /> });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  return render(<RouterProvider router={router} />);
}

describe("ReadButton", () => {
  it("links to the reader when the paper has a stored PDF", async () => {
    renderButton(makeDetail({ id: "seed-1" }));
    const button = await screen.findByTestId("read-button");
    expect(button).toHaveTextContent("Read");
    expect(button).toHaveAttribute("href", "/papers/seed-1/read");
  });

  it("renders nothing when the paper has no artifacts", () => {
    const { container } = renderButton(makeDetail({ id: "seed-2", artifacts: [] }));
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when the pdf artifact has no storage key", () => {
    const paper = makeDetail({
      id: "seed-3",
      artifacts: [
        {
          id: "artifact-x",
          kind: "pdf",
          storage_key: null,
          source: "unpaywall",
        },
      ],
    });
    const { container } = renderButton(paper);
    expect(container).toBeEmptyDOMElement();
  });
});
