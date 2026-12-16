/**
 * The scope of the chat from the route (sprint 7): a paper's page and its reader give that paper;
 * every other page gives the library.
 */

import { chatScopeFromPath } from "@/components/chat/chat-scope";

describe("chatScopeFromPath", () => {
  it("is the paper on the paper page and in the reader", () => {
    expect(chatScopeFromPath("/papers/abc-123")).toEqual({ scope: "paper", paperId: "abc-123" });
    expect(chatScopeFromPath("/papers/abc-123/read")).toEqual({ scope: "paper", paperId: "abc-123" });
    expect(chatScopeFromPath("/papers/abc-123/")).toEqual({ scope: "paper", paperId: "abc-123" });
  });

  it("decodes the paper id", () => {
    expect(chatScopeFromPath("/papers/a%20b")).toEqual({ scope: "paper", paperId: "a b" });
  });

  it("is the library everywhere else", () => {
    for (const path of ["/library", "/chat", "/chat/xyz", "/graph", "/queue", "/search", "/labels", "/settings", "/"]) {
      expect(chatScopeFromPath(path)).toEqual({ scope: "library", paperId: null });
    }
  });
});
