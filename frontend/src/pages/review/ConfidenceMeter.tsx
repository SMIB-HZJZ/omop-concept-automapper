import { BAND_BAR, BAND_LABEL, confidenceBand } from "@/lib/confidence";

/** Confidence 1-10 as a number and a bar coloured against the vocabulary's threshold: dark green 2+
 * above, light green at or just above, amber just below, red further below. */
export function ConfidenceMeter({ value, threshold }: { value: number; threshold: number }) {
  const band = confidenceBand(value, threshold);
  return (
    <div
      className="flex items-center gap-2"
      title={`Confidence ${value} of 10 · threshold ${threshold} · ${BAND_LABEL[band]}`}
    >
      <span className="w-5 text-sm font-semibold tabular-nums">{value}</span>
      <div className="bg-muted h-1.5 w-14 overflow-hidden rounded-full">
        <div className={`${BAND_BAR[band]} h-full rounded-full`} style={{ width: `${value * 10}%` }} />
      </div>
    </div>
  );
}
