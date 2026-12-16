import { render, screen } from "@testing-library/react";

import { ChatPage } from "@/routes/chat/ChatPage";

vi.mock("@tanstack/react-router", () => ({ useParams: () => ({}) }));

describe("ChatPage placeholder", () => {
  it("says chat is coming", () => {
    render(<ChatPage />);
    expect(screen.getByRole("heading", { level: 1, name: "Chat" })).toBeInTheDocument();
    expect(screen.getByText(/coming soon/)).toBeInTheDocument();
  });
});
