import { useQuery } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import { toast } from "sonner";

import { api, unwrap } from "@/api/client";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/auth/useAuth";
import { useSelectedVocabulary } from "@/hooks/useSelectedVocabulary";
import { useSaveVocabularyFilters, vocabularyFilters } from "@/hooks/useVocabularyFilters";
import { methodLabel } from "@/lib/methods";

const percent = (x: number | null | undefined) => (x == null ? "—" : `${Math.round(x * 100)}%`);

/** How often AI picks were right per confidence level (accepted in Review, or confirmed / overridden by a
 * mapping made by hand in Map, also under the threshold), and the threshold that keeps
 * at least 95% of auto-accepted mappings correct. */
export function CalibrationPanel({ vocabularyId }: { vocabularyId: number | null }) {
  const { isAdmin } = useAuth();
  // The Review page's vocabulary (the same selection) and its threshold
  const { threshold } = vocabularyFilters(useSelectedVocabulary().vocabulary);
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
          ) : (
            <>
              no confidence level was right in {percent(data.target_precision)} of cases yet, so there is no
              recommendation.
            </>
          )}{" "}
          This vocabulary&apos;s threshold: <b>{threshold}</b>.
          {isAdmin && vocabularyId !== null && recommended && recommended !== threshold && (
            <Button
              size="sm"
              variant="link"
              className="h-auto px-1"
              onClick={() => {
                saveFilters({ threshold: recommended });
                toast.success(
                  recommended < threshold
                    ? `Threshold set to ${recommended}: earlier picks with that confidence now wait in Review`
                    : `Threshold set to ${recommended}`,
                );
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
