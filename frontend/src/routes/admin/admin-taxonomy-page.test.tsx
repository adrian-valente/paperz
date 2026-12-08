/**
 * Admin taxonomy page tests (T25): the paper-type editor (description, summary schema as an
 * ordered field list, instructions, secondary fields), save -> new version, version history with
 * diff + activate, the citation-type editor, and the admin gate (member session, API 403).
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import type { components } from "@/api/schema";
import {
  ADMIN_USER,
  MEMBER_USER,
  fail,
  installDomStubs,
  makeCitationType,
  makePaperType,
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

type PaperTypeOut = components["schemas"]["PaperTypeOut"];
type CitationTypeOut = components["schemas"]["CitationTypeOut"];

interface CallOptions {
  params?: { path?: Record<string, string>; query?: Record<string, unknown> };
  body?: Record<string, unknown>;
}

interface TaxonomyDb {
  paperTypes: PaperTypeOut[];
  citationTypes: CitationTypeOut[];
}

/** Stateful fake of the taxonomy endpoints: PUT creates version + 1, activate switches it. */
function installTaxonomyApi(db: TaxonomyDb) {
  mockApi.GET.mockImplementation((path: string) => {
    // Return copies: React Query structural sharing would otherwise see the mutated fixture as
    // unchanged and not re-render.
    if (path === "/api/v1/admin/taxonomy/paper-types")
      return Promise.resolve(ok({ items: db.paperTypes.map((t) => ({ ...t })) }));
    if (path === "/api/v1/admin/taxonomy/citation-types")
      return Promise.resolve(ok({ items: db.citationTypes.map((t) => ({ ...t })) }));
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
  mockApi.PUT.mockImplementation((path: string, options?: CallOptions) => {
    const key = options?.params?.path?.key ?? "";
    const body = options?.body ?? {};
    if (path === "/api/v1/admin/taxonomy/paper-types/{key}") {
      const idx = db.paperTypes.findIndex((t) => t.key === key);
      const base = db.paperTypes[idx];
      if (!base) return Promise.resolve(fail(404, "unknown key"));
      const saved = {
        ...base,
        ...body,
        id: base.id,
        key: base.key,
        version: base.version + 1,
        active: true,
        created_at: "2026-11-28T10:00:00Z",
      } as PaperTypeOut;
      db.paperTypes[idx] = saved;
      return Promise.resolve(ok(saved));
    }
    if (path === "/api/v1/admin/taxonomy/citation-types/{key}") {
      const idx = db.citationTypes.findIndex((t) => t.key === key);
      const base = db.citationTypes[idx];
      if (!base) return Promise.resolve(fail(404, "unknown key"));
      const saved = {
        ...base,
        ...body,
        id: base.id,
        key: base.key,
        version: base.version + 1,
        active: true,
        created_at: "2026-11-28T10:00:00Z",
      } as CitationTypeOut;
      db.citationTypes[idx] = saved;
      return Promise.resolve(ok(saved));
    }
    return Promise.resolve(fail(404, `no fake for PUT ${path}`));
  });
  mockApi.POST.mockImplementation((path: string, options?: CallOptions) => {
    if (path.endsWith("/activate")) {
      const key = options?.params?.path?.key ?? "";
      const version = Number(options?.body?.version);
      const list = path.includes("paper-types") ? db.paperTypes : db.citationTypes;
      const base = list.find((t) => t.key === key);
      if (!base) return Promise.resolve(fail(404, "unknown key"));
      const saved = { ...base, version, active: true } as PaperTypeOut & CitationTypeOut;
      const idx = list.findIndex((t) => t.key === key);
      list[idx] = saved;
      return Promise.resolve(ok(saved));
    }
    return Promise.resolve(fail(404, `no fake for POST ${path}`));
  });
}

function makeDb(): TaxonomyDb {
  return {
    paperTypes: [
      makePaperType({ key: "observation", name: "Observation / new data" }),
      makePaperType(),
    ],
    citationTypes: [makeCitationType(), makeCitationType({ key: "background", name: "Background" })],
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchMe.mockResolvedValue(ADMIN_USER);
});

describe("AdminTaxonomyPage — paper-type editor", () => {
  it("lists the types and saves an edit as a new version (PUT body carries the schema)", async () => {
    const db = makeDb();
    installTaxonomyApi(db);
    renderAt("/admin/taxonomy");
    const user = userEvent.setup();

    // The list shows both paper types; select "method" and edit it.
    await user.click(await screen.findByRole("button", { name: /Method \/ tool \/ algorithm/ }));
    const editor = await screen.findByLabelText("Name");
    await user.clear(editor);
    await user.type(editor, "Method / tool");

    await user.click(screen.getByRole("button", { name: /Save \(creates a new version\)/ }));

    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const [path, options] = mockApi.PUT.mock.calls[0] as [string, CallOptions];
    expect(path).toBe("/api/v1/admin/taxonomy/paper-types/{key}");
    expect(options.params?.path?.key).toBe("method");
    const body = options.body as {
      name: string;
      summary_schema: {
        properties: Record<string, Record<string, unknown>>;
        required: string[];
      };
      secondary_fields: string[];
    };
    expect(body.name).toBe("Method / tool");
    // The schema was edited as a field list and serialized back, preserving display titles.
    expect(body.summary_schema.properties.problem).toMatchObject({
      type: "string",
      title: "Problem",
    });
    expect(body.summary_schema.properties.results?.type).toBe("array");
    expect(body.summary_schema.required).toContain("sample_size");
    expect(body.secondary_fields).toEqual(["results"]);

    // After the save the list refetched at v2 and the history shows v2 (active) and v1.
    expect(await screen.findByText(/Saved as version 2 \(now active\)/)).toBeInTheDocument();
    const history = await screen.findByLabelText("Version history");
    expect(within(history).getByText("v2")).toBeInTheDocument();
    expect(within(history).getByText("v1")).toBeInTheDocument();
    // The diff of v1 -> v2 shows the renamed name as an added line.
    const diff = within(history).getByLabelText("Diff of v1 to v2");
    // The renamed name appears as an added line in the diff.
    expect(within(diff).getByText(/"name": "Method \/ tool",/)).toBeInTheDocument();
  });

  it("edits the schema as an ordered field list: add a field, set its type, remove one", async () => {
    const db = makeDb();
    installTaxonomyApi(db);
    renderAt("/admin/taxonomy");
    const user = userEvent.setup();

    await screen.findByLabelText("Name");
    // Five fields from the fixture schema.
    expect(screen.getAllByLabelText(/Field \d+ name/)).toHaveLength(5);

    await user.click(screen.getByRole("button", { name: "Add field" }));
    const nameInputs = screen.getAllByLabelText(/Field \d+ name/);
    expect(nameInputs).toHaveLength(6);
    const newNameInput = nameInputs[5];
    if (!newNameInput) throw new Error("expected a sixth field input");
    await user.type(newNameInput, "limitations");
    await user.click(screen.getByLabelText("Field 6 type"));
    await user.click(await screen.findByRole("option", { name: "list of text" }));

    // Remove the first field; it also leaves the secondary-fields selection.
    await user.click(screen.getByLabelText("Remove field 1"));
    expect(screen.getAllByLabelText(/Field \d+ name/)).toHaveLength(5);

    await user.click(screen.getByRole("button", { name: /Save \(creates a new version\)/ }));
    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const body = (mockApi.PUT.mock.calls[0]?.[1] as CallOptions).body as {
      summary_schema: { properties: Record<string, Record<string, unknown>>; required: string[] };
      secondary_fields: string[];
    };
    expect(body.summary_schema.properties.limitations).toMatchObject({ type: "array" });
    expect(body.summary_schema.properties.problem).toBeUndefined();
    expect(body.summary_schema.required).not.toContain("problem");
    // "results" was secondary and survives; removed "problem" was not secondary anyway.
    expect(body.secondary_fields).toEqual(["results"]);
  });

  it("blocks saving with invalid field names and shows the errors", async () => {
    const db = makeDb();
    installTaxonomyApi(db);
    renderAt("/admin/taxonomy");
    const user = userEvent.setup();

    await screen.findByLabelText("Name");
    await user.click(screen.getByRole("button", { name: "Add field" }));
    const nameInputs = screen.getAllByLabelText(/Field \d+ name/);
    const newNameInput = nameInputs[5];
    if (!newNameInput) throw new Error("expected a sixth field input");
    await user.type(newNameInput, "Bad Name!");

    await user.click(screen.getByRole("button", { name: /Save \(creates a new version\)/ }));
    // The error sits under the field (its description), and the save bar points at it.
    await waitFor(() => expect(newNameInput).toHaveAccessibleDescription(/must match/));
    expect(newNameInput).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText(/Fix the field marked above/)).toBeInTheDocument();
    expect(mockApi.PUT).not.toHaveBeenCalled();
  });

  it("reorders fields with the move buttons (order is preserved in the saved schema)", async () => {
    const db = makeDb();
    installTaxonomyApi(db);
    renderAt("/admin/taxonomy");
    const user = userEvent.setup();

    await screen.findByLabelText("Name");
    await user.click(screen.getByLabelText("Move field 2 down"));
    await user.click(screen.getByRole("button", { name: /Save \(creates a new version\)/ }));
    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const body = (mockApi.PUT.mock.calls[0]?.[1] as CallOptions).body as {
      summary_schema: { properties: Record<string, unknown>; required: string[] };
    };
    expect(body.summary_schema.required.slice(0, 2)).toEqual(["problem", "results"]);
  });

  it("activates an older version from the history", async () => {
    const db = makeDb();
    installTaxonomyApi(db);
    renderAt("/admin/taxonomy");
    const user = userEvent.setup();

    // Save once to create v2, then activate v1 from the history.
    await user.click(await screen.findByRole("button", { name: /Method \/ tool \/ algorithm/ }));
    await screen.findByLabelText("Name");
    await user.click(screen.getByRole("button", { name: /Save \(creates a new version\)/ }));
    const history = await screen.findByLabelText("Version history");
    await waitFor(() => expect(within(history).getByText("v2")).toBeInTheDocument());
    // Wait for the refetched list to make v2 the active version, so v1 gets the Activate button
    // (re-query the row inside waitFor: the refetch re-renders it).
    const v1Row = () =>
      within(screen.getByLabelText("Version history")).getByText("v1").closest("li") as HTMLElement;
    await waitFor(() => expect(v1Row()).not.toHaveTextContent("active"));
    await user.click(within(v1Row()).getByRole("button", { name: "Activate" }));

    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith(
        "/api/v1/admin/taxonomy/paper-types/{key}/activate",
        expect.objectContaining({
          params: { path: { key: "method" } },
          body: { version: 1 },
        }),
      ),
    );
  });
});

describe("AdminTaxonomyPage — citation-type editor", () => {
  it("switches to the citation-types tab and saves description + prompt hint as a new version", async () => {
    const db = makeDb();
    installTaxonomyApi(db);
    renderAt("/admin/taxonomy");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("tab", { name: "Citation types" }));
    expect(await screen.findByRole("button", { name: /Uses method/ })).toBeInTheDocument();

    const hint = screen.getByLabelText("Prompt hint");
    await user.clear(hint);
    await user.type(hint, "Look for 'we adopt' or 'following X'.");
    await user.click(screen.getByRole("button", { name: /Save \(creates a new version\)/ }));

    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const [path, options] = mockApi.PUT.mock.calls[0] as [string, CallOptions];
    expect(path).toBe("/api/v1/admin/taxonomy/citation-types/{key}");
    expect(options.params?.path?.key).toBe("uses_method");
    expect(options.body).toMatchObject({ prompt_hint: "Look for 'we adopt' or 'following X'." });
    expect(await screen.findByText(/Saved as version 2 \(now active\)/)).toBeInTheDocument();
  });
});

describe("AdminTaxonomyPage — admin gate", () => {
  it("shows 'not allowed' to a signed-in member without calling the admin API", async () => {
    mockFetchMe.mockResolvedValue(MEMBER_USER);
    installTaxonomyApi(makeDb());
    renderAt("/admin/taxonomy");
    expect(await screen.findByText("Not allowed")).toBeInTheDocument();
    expect(mockApi.GET).not.toHaveBeenCalledWith(
      expect.stringContaining("/api/v1/admin/"),
      expect.anything(),
    );
  });

  it("shows 'not allowed' when the API answers 403", async () => {
    mockApi.GET.mockImplementation(() => Promise.resolve(fail(403, "admin role required")));
    renderAt("/admin/taxonomy");
    expect(await screen.findByText("Not allowed")).toBeInTheDocument();
  });
});
