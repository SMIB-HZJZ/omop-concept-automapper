import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { api, errorMessage, unwrap } from "@/api/client";
import { keys } from "@/api/queries";
import type { SourceVocabulary } from "@/api/types";
import type { DomainMode } from "@/hooks/useDomainMode";

/** A source vocabulary's target filters, set in the Auto-map settings. The Map panel starts from
 * them; locked, mappers cannot change them (and AI suggest applies them on the server). */
export type VocabularyFilters = {
  domains: string[];
  vocabularies: string[];
  domainMode: DomainMode;
  locked: boolean;
  /** "Accept from": confidence (1–10) from which auto-map accepts a pick (and AI suggest calls it
   * accepted); commit mode maps from it */
  threshold: number;
  /** "Review from": picks under the threshold still wait in Review from this confidence on */
  reviewFrom: number;
};

/** The server's defaults for a vocabulary. */
export const DEFAULT_THRESHOLD = 8;
export const DEFAULT_REVIEW_FROM = 5;

// One empty list, so effects that depend on the filters do not rerun on every render
const NONE: string[] = [];

export function vocabularyFilters(v: SourceVocabulary | null | undefined): VocabularyFilters {
  return {
    domains: v?.target_domains ?? NONE,
    vocabularies: v?.target_vocabularies ?? NONE,
    domainMode: v?.domain_mode ?? "prefer",
    locked: v?.filters_locked ?? false,
    threshold: v?.confidence_threshold ?? DEFAULT_THRESHOLD,
    reviewFrom: v?.review_from ?? DEFAULT_REVIEW_FROM,
  };
}

/** What the Map panel's search starts from: nothing with "All" (every domain is searched). */
export function searchFilters(f: VocabularyFilters): { domains: string[]; vocabularies: string[] } {
  return f.domainMode === "all"
    ? { domains: NONE, vocabularies: NONE }
    : { domains: f.domains, vocabularies: f.vocabularies };
}

const MUTATION_KEY = ["vocabulary-filters"];

/** Saves a change to the vocabulary's filters at once, shown before the server answers. */
export function useSaveVocabularyFilters(vocabularyId: number) {
  const qc = useQueryClient();
  const mutation = useMutation({
    mutationKey: MUTATION_KEY,
    // One after another: each change sends a whole list, so an earlier one must not land last
    scope: { id: `vocabulary-filters-${vocabularyId}` },
    mutationFn: async (change: Partial<VocabularyFilters>) =>
      unwrap(
        await api.PATCH("/api/source-vocabularies/{vocabulary_id}", {
          params: { path: { vocabulary_id: vocabularyId } },
          body: {
            target_domains: change.domains,
            target_vocabularies: change.vocabularies,
            domain_mode: change.domainMode,
            filters_locked: change.locked,
            confidence_threshold: change.threshold,
            review_from: change.reviewFrom,
          },
        }),
      ),
    onMutate: async (change) => {
      await qc.cancelQueries({ queryKey: keys.sourceVocabularies });
      qc.setQueryData<SourceVocabulary[]>(keys.sourceVocabularies, (list) =>
        list?.map((v) =>
          v.id !== vocabularyId
            ? v
            : {
                ...v,
                target_domains: change.domains ?? v.target_domains,
                target_vocabularies: change.vocabularies ?? v.target_vocabularies,
                domain_mode: change.domainMode ?? v.domain_mode,
                filters_locked: change.locked ?? v.filters_locked,
                confidence_threshold: change.threshold ?? v.confidence_threshold,
                review_from: change.reviewFrom ?? v.review_from,
              },
        ),
      );
    },
    onError: (err) => toast.error(`Filters not saved: ${errorMessage(err)}`),
    // Refetch once the last of several quick changes is done, so an earlier answer does not undo a later one
    onSettled: (_data, _error, change) => {
      // What waits in Review follows the threshold: its lists and counts change with it
      if (change.threshold !== undefined || change.reviewFrom !== undefined)
        void qc.invalidateQueries({ queryKey: keys.vocab(vocabularyId) });
      if (qc.isMutating({ mutationKey: MUTATION_KEY }) <= 1)
        void qc.invalidateQueries({ queryKey: keys.sourceVocabularies });
    },
  });
  return (change: Partial<VocabularyFilters>) => mutation.mutate(change);
}

/** A new "accept from", lowering "review from" with it when it would end up above. */
export function acceptFromChange(threshold: number, current: VocabularyFilters): Partial<VocabularyFilters> {
  return current.reviewFrom > threshold ? { threshold, reviewFrom: threshold } : { threshold };
}
