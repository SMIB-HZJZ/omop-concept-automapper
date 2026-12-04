import { describe, expect, it } from "vitest";

import { confidenceBand } from "./confidence";

describe("confidenceBand", () => {
  it("is a fixed scale", () => {
    const bands = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((v) => confidenceBand(v));
    expect(bands).toEqual(["low", "low", "low", "near", "near", "pass", "pass", "strong", "strong", "strong"]);
  });
});
