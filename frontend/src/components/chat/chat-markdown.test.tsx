/**
 * The general-knowledge callout of a chat answer (harness rule 10): a blockquote starting with
 * `[!GENERAL]` renders as "General knowledge — not from your papers", the marker stripped; any other
 * blockquote stays a quote.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { ChatMarkdown } from "@/components/chat/chat-markdown";
import { installDomStubs } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

describe("ChatMarkdown general-knowledge callout", () => {
  it("renders > [!GENERAL] as a callout with the marker stripped", async () => {
    renderWithProviders(
      <ChatMarkdown
        content={"> [!GENERAL]\n> Backpropagation was popularized in 1986.\n\nRegular paragraph."}
        citations={{}}
      />,
    );
    const callout = await screen.findByLabelText("General knowledge, not from your papers");
    expect(callout).toHaveAttribute("data-general-knowledge");
    expect(callout).toHaveTextContent("Backpropagation was popularized in 1986.");
    expect(callout).not.toHaveTextContent("[!GENERAL]");
    expect(screen.getByText("Regular paragraph.")).toBeInTheDocument();
  });

  it("treats only other-origin links as external; same-origin links stay in the app (S1)", async () => {
    renderWithProviders(
      <ChatMarkdown
        content={"[proto-relative](//evil.example/a) [upper](HTTPS://EVIL.EXAMPLE/b) [internal](/library) [ext](https://ok.example/c)"}
        citations={{}}
      />,
    );
    const proto = await screen.findByRole("link", { name: "proto-relative" });
    expect(proto).toHaveAttribute("target", "_blank");
    expect(proto).toHaveAttribute("rel", "noopener noreferrer");
    const upper = screen.getByRole("link", { name: "upper" });
    expect(upper).toHaveAttribute("target", "_blank");
    expect(upper).toHaveAttribute("rel", "noopener noreferrer");
    const ext = screen.getByRole("link", { name: "ext" });
    expect(ext).toHaveAttribute("target", "_blank");
    const internal = screen.getByRole("link", { name: "internal" });
    expect(internal).not.toHaveAttribute("target");
    expect(internal.getAttribute("href")).toBe("/library"); // router-handled, no app reload
  });

  it("resolves links against the current URL; #anchors stay in place; blanked hrefs are text (item 4)", async () => {
    renderWithProviders(
      <ChatMarkdown
        content={"[anchor](#methods) [rel](read?page=4) [bad](javascript:alert(1)) [fn][^1]\n\n[^1]: note"}
        citations={{}}
      />,
    );
    const anchor = await screen.findByRole("link", { name: "anchor" });
    expect(anchor.getAttribute("href")).toBe("#methods"); // left to the browser, no router, no target
    expect(anchor).not.toHaveAttribute("target");
    const rel = screen.getByRole("link", { name: "rel" });
    // Resolved against location.href (http://localhost/), not the site root.
    expect(rel.getAttribute("href")).toBe("/read?page=4");
    expect(rel).not.toHaveAttribute("target");
    // A blanked javascript: href renders as plain text, never a link.
    expect(screen.queryByRole("link", { name: "bad" })).toBeNull();
    expect(screen.getByText("bad")).toBeInTheDocument();
  });

  it("same-origin links navigate through the router on a plain click only (S1)", async () => {
    // A minimal router with the target route registered.
    const rootRoute = createRootRoute({ component: () => <Outlet /> });
    const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: "/", component: () => <ChatMarkdown content={"[go](/library)"} citations={{}} /> });
    const libraryRoute = createRoute({ getParentRoute: () => rootRoute, path: "/library", component: () => <p>library page</p> });
    const router = createRouter({ routeTree: rootRoute.addChildren([indexRoute, libraryRoute]) });
    const queryClient = new QueryClient();
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );
    const link = await screen.findByRole("link", { name: "go" });
    expect(router.state.location.pathname).toBe("/");
    // A modifier click (new tab) is left to the browser.
    fireEvent.click(link, { metaKey: true });
    expect(router.state.location.pathname).toBe("/");
    // A plain click goes through the router.
    fireEvent.click(link);
    await waitFor(() => expect(router.state.location.pathname).toBe("/library"));
    expect(await screen.findByText("library page")).toBeInTheDocument();
  });

  it("keeps a normal blockquote a quote", async () => {
    renderWithProviders(<ChatMarkdown content={"> just a quote"} citations={{}} />);
    expect(await screen.findByText("just a quote")).toBeInTheDocument();
    expect(document.body.querySelector("blockquote")).not.toBeNull();
    expect(screen.queryByLabelText("General knowledge, not from your papers")).toBeNull();
  });
});
