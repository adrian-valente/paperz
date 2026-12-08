/**
 * The user menu (sprint 5): the Appearance item (U0a: Light / Dark / Auto, the current choice
 * checked, the menu kept open on a change, the theme applied and stored) and, U1, the trigger
 * with initials, name and role, and the Account / Settings and admin / Keyboard shortcuts /
 * Log out items.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { UserMenu } from "@/components/layout/UserMenu";
import { installDomStubs } from "@/components/papers/test-mocks";
import { getThemeStore, THEME_STORAGE_KEY } from "@/lib/theme";

vi.mock("@tanstack/react-router", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-router")>();
  return { ...actual, useNavigate: () => vi.fn() };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  getThemeStore().setPreference("auto");
  window.localStorage.clear();
});

afterAll(() => {
  getThemeStore().setPreference("auto");
});

function renderMenu() {
  const client = new QueryClient();
  return render(
    <QueryClientProvider client={client}>
      <UserMenu
        user={{
          id: "u1",
          name: "Adrian Valente",
          email: "adrian@example.org",
          role: "admin",
          created_at: "2026-11-26T09:00:00Z",
        }}
      />
    </QueryClientProvider>,
  );
}

describe("UserMenu appearance", () => {
  it("shows Light, Dark and Auto with the current choice checked", async () => {
    renderMenu();
    await userEvent.click(screen.getByRole("button", { name: /Adrian Valente/ }));
    const group = await screen.findByRole("group", { name: "Appearance" });
    const auto = within(group).getByRole("menuitemradio", { name: "Auto" });
    expect(auto).toHaveAttribute("aria-checked", "true");
    expect(within(group).getByRole("menuitemradio", { name: "Light" })).toHaveAttribute("aria-checked", "false");
    expect(within(group).getByText(/System: (Light|Dark)/)).toBeInTheDocument();
  });

  it("switches the theme, stores it and keeps the menu open", async () => {
    renderMenu();
    await userEvent.click(screen.getByRole("button", { name: /Adrian Valente/ }));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "Dark" }));

    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("menu")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("menuitemradio", { name: "Light" }));
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
  });

  it("shows the name and role, and keeps Account, Settings and admin, Keyboard shortcuts and Log out", async () => {
    renderMenu();
    const trigger = screen.getByRole("button", { name: "Adrian Valente, Admin: account menu" });
    expect(within(trigger).getByText("AV")).toBeInTheDocument();
    await userEvent.click(trigger);
    expect(await screen.findByRole("menuitem", { name: "Account" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Settings and admin" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /Keyboard shortcuts/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /Log out/ })).toBeInTheDocument();
    expect(screen.getByText("adrian@example.org")).toBeInTheDocument();
  });

  it("offers members their account without the admin entry", async () => {
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <UserMenu
          user={{ id: "u2", name: "Bob", email: "bob@example.org", role: "member", created_at: "2026-11-26T09:00:00Z" }}
        />
      </QueryClientProvider>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Bob, Member: account menu" }));
    expect(await screen.findByRole("menuitem", { name: "Account" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Settings and admin" })).not.toBeInTheDocument();
  });

  it("folds to the initials in the rail", () => {
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <UserMenu
          compact
          user={{ id: "u1", name: "Adrian Valente", email: "a@example.org", role: "admin", created_at: "2026-11-26T09:00:00Z" }}
        />
      </QueryClientProvider>,
    );
    const trigger = screen.getByRole("button", { name: "Adrian Valente, Admin: account menu" });
    expect(trigger).toHaveTextContent(/^AV$/);
  });
});
