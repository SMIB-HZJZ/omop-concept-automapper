import { MATCH_TYPES, type MatchType } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

/** How the concept relates to the term, as the Guide explains it. */
const MATCH_TYPE_INFO: Record<MatchType, { label: string; hint: string }> = {
  exact: { label: "Exact", hint: "Same meaning as the source term." },
  broader: {
    label: "Broader",
    hint: "The concept is more general and drops a detail of the term (e.g. a stated stage or site).",
  },
  narrower: { label: "Narrower", hint: "The concept adds detail the term does not state." },
  related: { label: "Related", hint: "Associated with the term, but not the same thing." },
};

/** The match type of a pick: exact quietly, anything else marked to look at. Nothing for a
 * pick without one (older suggestions). */
export function MatchTypeBadge({ value, className }: { value: string | null | undefined; className?: string }) {
  if (!value) return null;
  // A value the app does not know (older data) is shown as it is, marked to look at
  const known = MATCH_TYPES.includes(value as MatchType);
  const type = known ? (value as MatchType) : null;
  const { label, hint } = type ? MATCH_TYPE_INFO[type] : { label: value, hint: "Not a known match type" };
  return (
    <Badge
      variant="outline"
      title={hint}
      className={cn(
        "cursor-help font-normal",
        type === "exact" ? "text-muted-foreground" : "border-warning/40 bg-warning/10 text-warning font-medium",
        className,
      )}
    >
      {label}
    </Badge>
  );
}
