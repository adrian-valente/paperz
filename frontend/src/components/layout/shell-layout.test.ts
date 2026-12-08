/**
 * Which pages the shell lays out full-bleed: the graph's canvas and the reader (sprint 5, slides
 * 06 and 08); every other page keeps the padded, scrolling layout.
 */

import { shellLayoutFor } from "@/components/layout/shell-layout";

describe("shellLayoutFor", () => {
  it("lays the graph and the reader out full-bleed", () => {
    expect(shellLayoutFor("/graph")).toBe("full-bleed");
    expect(shellLayoutFor("/papers/0f3c2b9e-1d2a-4c55-9b6e-2a1d3c4b5e6f/read")).toBe("full-bleed");
    expect(shellLayoutFor("/papers/abc/read/")).toBe("full-bleed");
  });

  it("keeps the paper page and every other page as a scrolling page", () => {
    expect(shellLayoutFor("/papers/abc")).toBe("page");
    expect(shellLayoutFor("/papers/abc/reading")).toBe("page");
    expect(shellLayoutFor("/papers/read")).toBe("page");
    expect(shellLayoutFor("/library")).toBe("page");
    expect(shellLayoutFor("/graph/x")).toBe("page");
  });
});
