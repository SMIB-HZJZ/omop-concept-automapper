/** Confidence (1–10) against a vocabulary's threshold: how sure, read at a glance. */
export type ConfidenceBand = "strong" | "pass" | "near" | "low";

/** strong: 2+ above the threshold; pass: at it or 1 above; near: 1–2 below; low: further below. */
export function confidenceBand(value: number, threshold: number): ConfidenceBand {
  if (value >= threshold + 2) return "strong";
  if (value >= threshold) return "pass";
  if (value >= threshold - 2) return "near";
  return "low";
}

/** Bar fill per band: dark green, light green, amber, red. */
export const BAND_BAR: Record<ConfidenceBand, string> = {
  strong: "bg-success",
  pass: "bg-success/45",
  near: "bg-warning",
  low: "bg-destructive",
};

/** Small badges (Map term list) per band. */
export const BAND_BADGE: Record<ConfidenceBand, string> = {
  strong: "border-success/50 bg-success/15 text-success",
  pass: "border-success/30 bg-success/5 text-success/80",
  near: "border-warning/30 bg-warning/10 text-warning",
  low: "border-destructive/30 bg-destructive/10 text-destructive",
};

export const BAND_LABEL: Record<ConfidenceBand, string> = {
  strong: "well above the threshold",
  pass: "at or just above the threshold",
  near: "just below the threshold",
  low: "well below the threshold",
};
