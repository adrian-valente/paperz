/**
 * Tests for the `/graph` search-param validation (`graph-search.ts`): the frozen route table calls
 * `validateGraphSearch`, so `center` and `hops` arrive typed in the page.
 */

import { describe, expect, it } from "vitest";

import { validateGraphSearch } from "@/routes/graph/graph-search";

describe("validateGraphSearch", () => {
  it("returns an empty search for no params", () => {
    expect(validateGraphSearch({})).toEqual({ center: undefined, hops: undefined });
  });

  it("accepts a center id and numeric or string hops", () => {
    expect(validateGraphSearch({ center: "abc-123", hops: 2 })).toEqual({ center: "abc-123", hops: 2 });
    expect(validateGraphSearch({ center: "abc-123", hops: "1" })).toEqual({ center: "abc-123", hops: 1 });
  });

  it("drops an empty center and out-of-range hops", () => {
    expect(validateGraphSearch({ center: "", hops: 5 })).toEqual({
      center: undefined,
      hops: undefined,
    });
    expect(validateGraphSearch({ center: "abc", hops: "3" })).toEqual({
      center: "abc",
      hops: undefined,
    });
    expect(validateGraphSearch({ center: 42, hops: "yes" })).toEqual({
      center: undefined,
      hops: undefined,
    });
  });
});
