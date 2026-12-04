import { describe, expect, it } from "vitest";

import { acceptFromChange, vocabularyFilters } from "./useVocabularyFilters";

describe("acceptFromChange", () => {
  const current = { ...vocabularyFilters(null), threshold: 8, reviewFrom: 5 };

  it("changes only the threshold while review from stays under it", () => {
    expect(acceptFromChange(6, current)).toEqual({ threshold: 6 });
    expect(acceptFromChange(5, current)).toEqual({ threshold: 5 });
  });

  it("lowers review from with a threshold below it", () => {
    expect(acceptFromChange(4, current)).toEqual({ threshold: 4, reviewFrom: 4 });
  });
});
