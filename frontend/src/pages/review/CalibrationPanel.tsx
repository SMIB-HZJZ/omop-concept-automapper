import { useQuery } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import { toast } from "sonner";

import { api, unwrap } from "@/api/client";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/auth/useAuth";
import { useSelectedVocabulary } from "@/hooks/useSelectedVocabulary";
import { acceptFromChange, useSaveVocabularyFilters, vocabularyFilters } from "@/hooks/useVocabularyFilters";
import { methodLabel } from "@/lib/methods";

const percent = (x: number | null | undefined) => (x == null ? "—" : `${Math.round(x * 100)}%`);

/** How often AI picks were right per confidence level (accepted in Review, or confirmed / overridden by a
 * mapping made by hand in Map, also under the threshold), and the threshold that keeps
 * at least 99% of auto-accepted mappings correct, counted over at least 300 decisions from it on. */
export function CalibrationPanel({ vocabularyId }: { vocabularyId: number | null }) {
  const { isAdmin } = useAuth();
  // The Review page's vocabulary (the same selection) and its threshold
  const filters = vocabularyFilters(useSelectedVocabulary().vocabulary);
  const { threshold } = filters;
  const saveFilters = useSaveVocabularyFilters(vocabularyId ?? 0);
  const calibration = useQuery({
    queryKey: ["calibration", vocabularyId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/suggestions/calibration", {
          params: { query: { vocabulary_id: vocabularyId ?? undefined } },
        }),
      ),
  });
  const data = calibration.data;
  // The numbers from 20 decisions on; the recommendation needs min_sample of them
  if (!data || data.decided < 20) return null; // too few decisions to say anything

  const recommended = data.recommended_threshold;
  return (
    <Alert>
      <Gauge />
      <AlertDescription className="space-y-1">
        <div>
          From {data.decided.toLocaleString()} decisions (Review, and terms mapped by hand in Map):{" "}
          {recommended ? (
            <>
              suggestions with confidence ≥ <b>{recommended}</b> were right in at least {percent(data.target_precision)}{" "}
              of cases.
            </>
          ) : data.decided < data.min_sample ? (
            <>
              a recommendation needs at least {data.min_sample} decisions ({data.decided.toLocaleString()} so far).
            </>
          ) : (
            <>
              no confidence level was right in {percent(data.target_precision)} of at least {data.min_sample} decisions
              yet, so there is no recommendation.
            </>
          )}{" "}
          This vocabulary accepts from <b>{threshold}</b>.
          {isAdmin && vocabularyId !== null && recommended && recommended !== threshold && (
            <Button
              size="sm"
              variant="link"
              className="h-auto px-1"
              onClick={() => {
                saveFilters(acceptFromChange(recommended, filters));
                toast.success(`Accept from set to ${recommended}`);
              }}
            >
              use {recommended}
            </Button>
          )}
        </div>
        <div className="text-muted-foreground text-xs">
          Precision by method:{" "}
          {data.methods
            .map((m) => `${methodLabel(m.method)} ${percent(m.precision)} (${m.accepted + m.rejected})`)
            .join(" · ")}
        </div>
      </AlertDescription>
    </Alert>
  );
}
