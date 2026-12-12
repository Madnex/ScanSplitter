import { describe, expect, it } from "vitest";
import { visibleRange } from "./virtual";

describe("visibleRange", () => {
  it("renders only a window of a very large list", () => {
    const range = visibleRange(0, 600, 200, 5000, 2);
    expect(range).toEqual({ firstRow: 0, lastRow: 5 });
  });
  it("follows the scroll position and clamps at the end", () => {
    expect(visibleRange(10_000, 600, 200, 5000, 2)).toEqual({ firstRow: 48, lastRow: 55 });
    expect(visibleRange(999_000, 600, 200, 5000, 2).lastRow).toBe(4999);
  });
  it("handles an empty list", () => {
    expect(visibleRange(0, 600, 200, 0).lastRow).toBeLessThan(0);
  });
});
