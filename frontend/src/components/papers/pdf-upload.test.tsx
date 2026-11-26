/**
 * Component test for the PDF upload control (acceptance: "component tests for … the upload"):
 * idle → uploading (progress bar) → success, and the error state, plus that the file is sent as
 * multipart `file` to `POST /api/v1/papers/{id}/pdf`. The API client is mocked.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { PdfUpload } from "@/components/papers/pdf-upload";
import { installDomStubs, mockApi, ok } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

function renderUpload(paperId = "paper-1") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <PdfUpload paperId={paperId} />
    </QueryClientProvider>,
  );
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe("PdfUpload", () => {
  it("sends the selected file as multipart and shows progress, then success", async () => {
    let resolveUpload!: (value: unknown) => void;
    const uploadPromise = new Promise((resolve) => {
      resolveUpload = resolve;
    });
    mockApi.POST.mockImplementation(() => uploadPromise);
    renderUpload("paper-42");
    const input = screen.getByLabelText("Choose a PDF file");
    const file = new File(["%PDF-1.4"], "thesis.pdf", { type: "application/pdf" });

    await userEvent.upload(input, file);

    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(1));
    const [path, options] = mockApi.POST.mock.calls[0] as [
      string,
      { params: { path: { paper_id: string } }; body: FormData },
    ];
    expect(path).toBe("/api/v1/papers/{paper_id}/pdf");
    expect(options.params.path.paper_id).toBe("paper-42");
    expect((options.body.get("file") as File).name).toBe("thesis.pdf");

    expect(screen.getByRole("progressbar", { name: "PDF upload progress" })).toBeInTheDocument();
    expect(screen.getByText(/Uploading thesis\.pdf/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Uploading/ })).toBeDisabled();

    resolveUpload(ok({ artifact: { id: "a1" }, paper: {} }));
    expect(await screen.findByText(/thesis\.pdf uploaded — the paper resumes processing/)).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("shows the server error and lets the user retry with another file", async () => {
    mockApi.POST.mockResolvedValueOnce({
      data: undefined,
      error: { detail: "file too large" },
      response: new Response(JSON.stringify({ detail: "file too large" }), { status: 413 }),
    });
    renderUpload();
    await userEvent.upload(
      screen.getByLabelText("Choose a PDF file"),
      new File(["x"], "big.pdf", { type: "application/pdf" }),
    );
    expect(await screen.findByText(/Upload failed for big\.pdf: file too large/)).toBeInTheDocument();

    // A second attempt succeeds.
    mockApi.POST.mockResolvedValueOnce(ok({ artifact: { id: "a2" }, paper: {} }));
    await userEvent.upload(
      screen.getByLabelText("Choose a PDF file"),
      new File(["%PDF-1.4"], "small.pdf", { type: "application/pdf" }),
    );
    expect(await screen.findByText(/small\.pdf uploaded/)).toBeInTheDocument();
    expect(mockApi.POST).toHaveBeenCalledTimes(2);
  });

  it("does nothing when the file picker is cancelled", async () => {
    renderUpload();
    const input = screen.getByLabelText("Choose a PDF file");
    await userEvent.upload(input, []);
    expect(mockApi.POST).not.toHaveBeenCalled();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });
});
