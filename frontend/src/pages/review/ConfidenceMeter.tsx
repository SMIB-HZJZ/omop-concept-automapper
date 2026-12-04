import { BAND_BAR, BAND_LABEL, confidenceBand } from "@/lib/confidence";

/** Confidence 1-10 as a number and a bar on a fixed colour scale (dark green 8–10, light green 6–7,
 * amber 4–5, red 1–3). A tick marks the vocabulary's threshold, which decides what waits in Review. */
export function ConfidenceMeter({ value, threshold }: { value: number; threshold: number }) {
  const band = confidenceBand(value);
  return (
    <div
      className="flex items-center gap-2"
      title={`Confidence ${value} of 10 (${BAND_LABEL[band]}) · Review threshold ${threshold}`}
    >
      <span className="w-5 text-sm font-semibold tabular-nums">{value}</span>
      <div className="bg-muted relative h-1.5 w-14 rounded-full">
        <div className={`${BAND_BAR[band]} h-full rounded-full`} style={{ width: `${value * 10}%` }} />
        {/* The threshold, between threshold − 1 and threshold: a bar that crosses it waits in Review */}
        <div
          aria-hidden
          className="bg-foreground/60 absolute -top-0.5 h-2.5 w-px"
          style={{ left: `${(threshold - 0.5) * 10}%` }}
        />
      </div>
    </div>
  );
}
