import { describe, expect, it } from "vitest";

import { confidenceBand } from "./confidence";

describe("confidenceBand", () => {
  it("grades against the threshold", () => {
    const bands = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((v) => confidenceBand(v, 6));
    expect(bands).toEqual(["low", "low", "low", "near", "near", "pass", "pass", "strong", "strong", "strong"]);
  });

  it("follows the threshold when it moves", () => {
    expect(confidenceBand(8, 8)).toBe("pass");
    expect(confidenceBand(10, 8)).toBe("strong");
    expect(confidenceBand(7, 8)).toBe("near");
    expect(confidenceBand(5, 8)).toBe("low");
  });
});
