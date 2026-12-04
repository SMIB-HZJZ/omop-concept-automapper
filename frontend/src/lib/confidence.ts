/** Confidence (1–10) on a fixed scale, the same whatever a vocabulary's threshold: how sure the AI
 * was, read at a glance. The threshold only decides what waits in Review. */
export type ConfidenceBand = "strong" | "pass" | "near" | "low";

/** strong: 8–10; pass: 6–7; near: 4–5; low: 1–3. */
export function confidenceBand(value: number): ConfidenceBand {
  if (value >= 8) return "strong";
  if (value >= 6) return "pass";
  if (value >= 4) return "near";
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
  strong: "high",
  pass: "fairly high",
  near: "middling",
  low: "low",
};
