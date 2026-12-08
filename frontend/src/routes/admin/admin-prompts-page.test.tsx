/**
 * Admin prompts page tests (T25): per-task system/user template editor (monospace), the
 * template variables referenced by the template, save -> new version (PUT), version history from
 * `GET /prompts/{task}/versions` with diff and activate.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import type { components } from "@/api/schema";
import {
  ADMIN_USER,
  fail,
  installDomStubs,
  makePrompt,
  mockApi,
  ok,
} from "@/components/admin/admin-test-mocks";
import { renderAt } from "@/components/admin/admin-test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/admin/admin-test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);

type PromptTemplateOut = components["schemas"]["PromptTemplateOut"];
type LlmTask = components["schemas"]["LlmTask"];

interface CallOptions {
  params?: { path?: Record<string, string> };
  body?: Record<string, unknown>;
}

/** Stateful fake of the prompt endpoints: PUT creates version + 1, versions lists both. */
function installPromptsApi(templates: PromptTemplateOut[]) {
  mockApi.GET.mockImplementation((path: string, options?: CallOptions) => {
    if (path === "/api/v1/admin/prompts")
      return Promise.resolve(ok({ items: templates.filter((t) => t.active).map((t) => ({ ...t })) }));
    if (path === "/api/v1/admin/prompts/{task}/versions") {
      const task = options?.params?.path?.task as LlmTask;
      return Promise.resolve(
        ok({ items: templates.filter((t) => t.task === task).map((t) => ({ ...t })) }),
      );
    }
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
  mockApi.PUT.mockImplementation((_path: string, options?: CallOptions) => {
    const task = options?.params?.path?.task as LlmTask;
    const base = templates.find((t) => t.task === task && t.active) ?? templates.find((t) => t.task === task);
    if (!base) return Promise.resolve(fail(404, "unknown task"));
    const saved: PromptTemplateOut = {
      ...base,
      system: String(options?.body?.system ?? base.system),
      user: String(options?.body?.user ?? base.user),
      version: base.version + 1,
      active: true,
      created_at: "2026-11-28T11:00:00Z",
    };
    base.active = false;
    templates.push(saved);
    return Promise.resolve(ok({ ...saved }));
  });
  mockApi.POST.mockImplementation((path: string, options?: CallOptions) => {
    if (path.endsWith("/activate")) {
      const task = options?.params?.path?.task as LlmTask;
      const version = Number(options?.body?.version);
      const target = templates.find((t) => t.task === task && t.version === version);
      if (!target) return Promise.resolve(fail(404, "unknown version"));
      for (const t of templates.filter((t) => t.task === task)) t.active = t === target;
      return Promise.resolve(ok({ ...target }));
    }
    return Promise.resolve(fail(404, `no fake for POST ${path}`));
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchMe.mockResolvedValue(ADMIN_USER);
});

describe("AdminPromptsPage", () => {
  it("lists the tasks, shows the editor with template variables, saves a new version and diffs it", async () => {
    const templates = [
      makePrompt("classify_type", 1),
      makePrompt("summarize", 2, true, {
        user: "Write a summary following the schema of {{ type_key }}.\n\nFull text:\n{{ full_text }}",
      }),
      makePrompt("summarize", 1, false),
    ];
    installPromptsApi(templates);
    renderAt("/admin/prompts");
    const user = userEvent.setup();

    // Task list shows both tasks with their active version.
    const taskList = await screen.findByLabelText("Prompt tasks");
    expect(within(taskList).getByText("classify_type")).toBeInTheDocument();
    await user.click(within(taskList).getByText("summarize").closest("button") as HTMLElement);

    // The editor shows the active (v2) template in monospace textareas.
    const userEditor = await screen.findByLabelText("User prompt");
    expect((userEditor as HTMLTextAreaElement).value).toContain("{{ type_key }}");
    expect(screen.getByLabelText("System prompt")).toHaveClass("font-mono");
    // Variables referenced by the template are listed as badges.
    const variables = screen.getByRole("region", { name: "Template variables" });
    expect(within(variables).getByText("type_key")).toBeInTheDocument();
    expect(within(variables).getByText("full_text")).toBeInTheDocument();

    // Edit the user prompt and save -> PUT creates version 3.
    await user.clear(userEditor);
    await user.type(userEditor, "Write a tight summary of the type schema. Text follows.");
    await user.click(screen.getByRole("button", { name: /Save \(creates a new version\)/ }));

    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const [path, options] = mockApi.PUT.mock.calls[0] as [string, CallOptions];
    expect(path).toBe("/api/v1/admin/prompts/{task}");
    expect(options.params?.path?.task).toBe("summarize");
    expect(options.body).toMatchObject({
      user: "Write a tight summary of the type schema. Text follows.",
    });
    expect(options.body?.system).toEqual(templates.find((t) => t.task === "summarize")?.system);

    // The new version is active; the history (refetched from /versions) lists v3, v2, v1.
    expect(await screen.findByText(/Saved as version 3 \(now active\)/)).toBeInTheDocument();
    const history = await screen.findByLabelText("Version history");
    await waitFor(() => expect(within(history).getByText("v3")).toBeInTheDocument());
    expect(within(history).getByText("v2")).toBeInTheDocument();
    expect(within(history).getByText("v1")).toBeInTheDocument();
    // The diff of v2 -> v3 shows the changed user-prompt line as an added line.
    const diff = within(history).getByLabelText("Diff of v2 to v3");
    expect(within(diff).getByText(/Write a tight summary/)).toBeInTheDocument();
  });

  it("activates an older version from the history", async () => {
    const templates = [makePrompt("classify_type", 2, true), makePrompt("classify_type", 1, false)];
    installPromptsApi(templates);
    renderAt("/admin/prompts");
    const user = userEvent.setup();

    const history = await screen.findByLabelText("Version history");
    await waitFor(() => expect(within(history).getByText("v2")).toBeInTheDocument());
    const v1Row = () =>
      within(screen.getByLabelText("Version history")).getByText("v1").closest("li") as HTMLElement;
    await waitFor(() => expect(v1Row()).not.toHaveTextContent("active"));
    await user.click(within(v1Row()).getByRole("button", { name: "Activate" }));

    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith(
        "/api/v1/admin/prompts/{task}/activate",
        expect.objectContaining({
          params: { path: { task: "classify_type" } },
          body: { version: 1 },
        }),
      ),
    );
  });

  it("flags an empty template under its field and disables Save", async () => {
    installPromptsApi([makePrompt("classify_type", 2, true)]);
    renderAt("/admin/prompts");
    const user = userEvent.setup();

    const userEditor = await screen.findByLabelText("User prompt");
    await user.clear(userEditor);
    expect(userEditor).toHaveAccessibleDescription("The user template cannot be empty.");
    expect(userEditor).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: /Save \(creates a new version\)/ })).toBeDisabled();
    expect(mockApi.PUT).not.toHaveBeenCalled();
  });

  it("shows 'not allowed' when the API answers 403", async () => {
    mockApi.GET.mockImplementation(() => Promise.resolve(fail(403, "admin role required")));
    renderAt("/admin/prompts");
    expect(await screen.findByText("Not allowed")).toBeInTheDocument();
  });
});
