/**
 * Tests for the paper page's "Human notes" card (`components/papers/notes-section.tsx`,
 * follow-up round R5; design §4.6 `user_paper_state.note_md`): the empty state, view mode
 * rendering Markdown (no raw HTML, via the annotations' renderer), edit with Write/Preview tabs,
 * Save (button and Cmd/Ctrl+Enter) sending `PUT /api/v1/papers/{paper_id}/notes`, the character
 * counter against the 100 000 limit, "Saved <relative time>", the confirm before discarding
 * unsaved changes on Cancel, and an inline save error that keeps the draft. The API client is
 * mocked (`test-mocks`' `mockApi`, plus a `PUT` added here — the shared mock has no PUT).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { PaperNotesSection } from "@/components/papers/notes-section";
import { fail, installDomStubs, mockApi, ok } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

/** `MAX_NOTE_MD_CHARS` in `backend/paperz/schemas/papers.py` (the component's copy). */
const MAX_NOTE_MD_CHARS = 100_000;

/** The shared `mockApi` has no `PUT`; add one for this file's mock. */
const mockApiWithPut = mockApi as typeof mockApi & { PUT: ReturnType<typeof vi.fn> };

interface NoteState {
  note_md: string | null;
  updated_at: string | null;
}

let noteState: NoteState;

const NOTES_PATH = "/api/v1/papers/{paper_id}/notes";

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockApiWithPut.PUT = vi.fn();
  noteState = { note_md: null, updated_at: null };
  mockApi.GET.mockImplementation((path: string) => {
    if (path === NOTES_PATH) return Promise.resolve(ok(noteState));
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
  mockApiWithPut.PUT.mockImplementation(
    (_path: string, options: { params: { path: { paper_id: string } }; body: { note_md: string } }) => {
      // Mirror the API: whitespace-only clears the note.
      noteState = {
        note_md: options.body.note_md.trim() === "" ? null : options.body.note_md,
        updated_at: new Date().toISOString(),
      };
      return Promise.resolve(ok(noteState));
    },
  );
});

function renderSection(paperId = "paper-1") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <PaperNotesSection paperId={paperId} />
    </QueryClientProvider>,
  );
}

async function startEditing() {
  const button = await screen.findByRole("button", { name: /^(Add notes|Edit)$/ });
  await userEvent.click(button);
  return screen.getByTestId("note-textarea") as HTMLTextAreaElement;
}

describe("PaperNotesSection", () => {
  it("shows the privacy hint and the empty state when there is no note", async () => {
    renderSection();
    expect(await screen.findByTestId("notes-section")).toBeInTheDocument();
    expect(screen.getByText("Only you can see these notes.")).toBeInTheDocument();
    expect(await screen.findByText(/No notes yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add notes" })).toBeInTheDocument();
    expect(screen.queryByText(/Saved/)).not.toBeInTheDocument();
  });

  it("view mode renders the note as Markdown, never raw HTML, and shows 'Saved <relative>'", async () => {
    noteState = {
      note_md: "**Bold claim**\n\n<script>alert(1)</script><img src=x onerror=alert(1)>",
      updated_at: new Date().toISOString(),
    };
    const { container } = renderSection();
    const strong = await screen.findByText("Bold claim");
    expect(strong.tagName).toBe("STRONG");
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(screen.getByText(/^Saved /)).toBeInTheDocument();
  });

  it("edits with Write/Preview tabs and saves via the Save button (PUT body carries the draft)", async () => {
    renderSection();
    const textarea = await startEditing();
    fireEvent.change(textarea, { target: { value: "hello **world**" } });
    expect(screen.getByTestId("note-char-counter")).toHaveTextContent(
      `15 / ${MAX_NOTE_MD_CHARS}`,
    );

    // Preview renders the draft as Markdown.
    await userEvent.click(screen.getByRole("tab", { name: "Preview" }));
    expect(await screen.findByText("world").then((el) => el.tagName)).toBe("STRONG");
    await userEvent.click(screen.getByRole("tab", { name: "Write" }));

    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mockApiWithPut.PUT).toHaveBeenCalledTimes(1));
    const [path, options] = mockApiWithPut.PUT.mock.calls[0] as [
      string,
      { params: { path: { paper_id: string } }; body: { note_md: string } },
    ];
    expect(path).toBe(NOTES_PATH);
    expect(options.params.path.paper_id).toBe("paper-1");
    expect(options.body.note_md).toBe("hello **world**");

    // Back in view mode: the saved note is rendered and "Saved …" shows.
    expect(await screen.findByText("hello")).toBeInTheDocument();
    expect(screen.getByText(/^Saved /)).toBeInTheDocument();
    expect(screen.queryByTestId("note-textarea")).not.toBeInTheDocument();
  });

  it("saves with Cmd/Ctrl+Enter in the textarea", async () => {
    renderSection();
    const textarea = await startEditing();
    fireEvent.change(textarea, { target: { value: "quick note" } });
    fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(mockApiWithPut.PUT).toHaveBeenCalledTimes(1));
    const [, options] = mockApiWithPut.PUT.mock.calls[0] as [string, { body: { note_md: string } }];
    expect(options.body.note_md).toBe("quick note");
  });

  it("a whitespace-only save clears the note back to the empty state", async () => {
    noteState = { note_md: "old note", updated_at: "2026-12-01T10:00:00Z" };
    renderSection();
    const textarea = await startEditing();
    fireEvent.change(textarea, { target: { value: "   \n " } });
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/No notes yet/)).toBeInTheDocument();
    const [, options] = mockApiWithPut.PUT.mock.calls[0] as [string, { body: { note_md: string } }];
    expect(options.body.note_md).toBe("   \n ");
  });

  it("Cancel without changes returns to view without a confirm", async () => {
    noteState = { note_md: "saved note", updated_at: "2026-12-01T10:00:00Z" };
    renderSection();
    await startEditing();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("saved note")).toBeInTheDocument();
    expect(screen.queryByText("Discard unsaved changes?")).not.toBeInTheDocument();
    expect(mockApiWithPut.PUT).not.toHaveBeenCalled();
  });

  it("Cancel with unsaved changes asks for confirmation; discarding shows the saved note, keeping editing keeps the draft", async () => {
    noteState = { note_md: "saved note", updated_at: "2026-12-01T10:00:00Z" };
    renderSection();
    const textarea = await startEditing();
    fireEvent.change(textarea, { target: { value: "unsaved draft" } });
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    // The confirm dialog appears; "Keep editing" keeps the draft.
    const dialog = await screen.findByText("Discard unsaved changes?");
    expect(dialog).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    expect((screen.getByTestId("note-textarea") as HTMLTextAreaElement).value).toBe("unsaved draft");

    // "Discard changes" drops the draft and shows the saved note.
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(await screen.findByRole("button", { name: "Discard changes" }));
    expect(await screen.findByText("saved note")).toBeInTheDocument();
    expect(screen.queryByTestId("note-textarea")).not.toBeInTheDocument();
    expect(mockApiWithPut.PUT).not.toHaveBeenCalled();
  });

  it("a failed save shows the error inline and keeps the draft", async () => {
    renderSection();
    const textarea = await startEditing();
    fireEvent.change(textarea, { target: { value: "keep me" } });
    mockApiWithPut.PUT.mockResolvedValueOnce(fail(500, "server exploded"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    const alert = await screen.findByTestId("note-save-error");
    expect(alert).toHaveTextContent("server exploded");
    // Still editing, draft intact.
    expect((screen.getByTestId("note-textarea") as HTMLTextAreaElement).value).toBe("keep me");
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
  });

  it("the character counter turns destructive above the limit and Save is disabled", async () => {
    renderSection();
    const textarea = await startEditing();
    fireEvent.change(textarea, { target: { value: "x".repeat(MAX_NOTE_MD_CHARS + 1) } });
    const counter = screen.getByTestId("note-char-counter");
    expect(counter).toHaveTextContent(`${MAX_NOTE_MD_CHARS + 1} / ${MAX_NOTE_MD_CHARS}`);
    expect(counter.className).toContain("text-destructive");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    // Exactly at the limit is still saveable.
    fireEvent.change(textarea, { target: { value: "x".repeat(MAX_NOTE_MD_CHARS) } });
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });
});
