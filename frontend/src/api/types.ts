import type { components, operations } from "./schema";

type S = components["schemas"];

export type User = S["UserOut"];
export type Role = User["role"];
export type Meta = S["Meta"];
export type Config = S["ConfigOut"];
export type ConfigUpdate = S["ConfigUpdate"];
export type ModelOptions = S["ModelOptions"];
export type VocabularyStatus = S["VocabularyStatus"];
export type Atc7Stats = S["Atc7Stats"];
export type SourceVocabulary = S["SourceVocabularyOut"];
export type SourceVocabularyUpdate = S["SourceVocabularyUpdate"];
export type UnmappedItem = S["UnmappedItem"];
export type UnmappedPage = S["UnmappedPage"];
export type MappedRow = S["MappedRow"];
/** Sort keys of the mapped list (a parameter, so not among the schemas) */
export type MappedSort = NonNullable<
  NonNullable<operations["mapped_api_source_vocabularies__vocabulary_id__mapped_get"]["parameters"]["query"]>["sort"]
>;
export type MappingDetails = S["MappingDetails"];
export type MappingStats = S["MappingStats"];
export type ReleaseState = S["ReleaseState"];
export type ReleaseInfo = S["ReleaseInfo"];
export type AuditStat = S["AuditStat"];
export type AuditEntry = S["AuditEntry"];
export type Concept = S["ConceptOut"];
export type ConceptDetails = S["ConceptDetails"];
export type RelatedConcept = S["RelatedConcept"];
export type ConceptExplanation = S["ConceptExplanation"];
export type SearchRequest = S["SearchRequest"];
export type DrugStructure = S["DrugStructure"];
export type DrugComponent = S["DrugComponent"];
export type DrugMatch = S["DrugMatchResponse"];
export type TermTranslation = S["TermTranslation"];
export type ConceptFacet = S["ConceptFacet"];
export type SearchResult = S["SearchResult"];
export type SearchResponse = S["SearchResponse"];
export type EmbeddingStatus = S["EmbeddingStatus"];
export type Task = S["TaskOut"];
export type TaskRef = S["TaskRef"];
export type Suggestion = S["SuggestionOut"];
export type SuggestionPage = S["SuggestionPage"];
export type AutomapRequest = S["AutomapRequest"];
export type SuggestRequest = S["SuggestRequest"];
export type SuggestResponse = S["SuggestResponse"];
export type WorkflowCatalog = S["WorkflowCatalog"];

/** How a mapped concept relates to the source term. */
export type MatchType = S["MapRequest"]["match_type"];
export const MATCH_TYPES: MatchType[] = ["exact", "broader", "narrower", "related"];
/** A match type from the API (a free string there), or ``fallback`` when it is not one. */
export const asMatchType = (value: string | null | undefined, fallback: MatchType = "exact"): MatchType =>
  MATCH_TYPES.find((t) => t === value) ?? fallback;
