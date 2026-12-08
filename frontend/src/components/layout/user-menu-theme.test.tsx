/**
 * The Appearance item of the user menu (sprint 5, U0a): Light / Dark / Auto, the current choice
 * checked, the menu kept open on a change, and the theme applied and stored.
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

  it("keeps the account and log out items", async () => {
    renderMenu();
    await userEvent.click(screen.getByRole("button", { name: /Adrian Valente/ }));
    expect(await screen.findByRole("menuitem", { name: "Account settings" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /Log out/ })).toBeInTheDocument();
  });
});
