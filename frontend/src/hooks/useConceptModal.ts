import { createContext, useContext } from "react";

import type { Concept } from "@/api/types";

export type OpenConceptOptions = {
  /** Start the AI explanation right away (for explicit "Explain" buttons) */
  explain?: boolean;
};

/** Lets the concept window add a concept to the mapping being edited (the Map panel sets one). */
export type ConceptPicker = {
  pick: (concept: Concept) => void;
  /** Why this concept cannot be picked here, or null */
  blocked?: (concept: Concept) => string | null;
};

export type ConceptModalApi = {
  openConcept: (conceptId: number, options?: OpenConceptOptions) => void;
  setPicker: (picker: ConceptPicker | null) => void;
};

export const ConceptModalContext = createContext<ConceptModalApi | null>(null);

/** Opens the concept details modal (hierarchy, related concepts, AI explanation on request). */
export function useConceptModal(): ConceptModalApi {
  const ctx = useContext(ConceptModalContext);
  // Outside the provider (e.g. in a unit test) opening is a no-op
  return ctx ?? { openConcept: () => {}, setPicker: () => {} };
}

/** Why a concept cannot be a mapping target at all, or null. */
export function notMappable(concept: Concept): string | null {
  if (concept.invalid_reason) return "Invalid concepts cannot be mapped to";
  if (concept.standard_concept !== "S") return "Only standard concepts can be mapped to";
  return null;
}
