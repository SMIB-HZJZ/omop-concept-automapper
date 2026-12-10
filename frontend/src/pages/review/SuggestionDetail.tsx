import { Check, ChevronLeft, ChevronRight, Info, X } from "lucide-react";
import type { KeyboardEvent } from "react";

import type { Suggestion } from "@/api/types";
import { ConceptLink } from "@/components/ConceptLink";
import { MatchTypeBadge } from "@/components/MatchTypeBadge";
import { Rationale } from "@/components/Rationale";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { formatDate } from "@/lib/format";
import { ConfidenceMeter } from "./ConfidenceMeter";
import { methodLabel } from "@/lib/methods";

export type DetailPosition = { id: number; index: number };

/** What happened to a suggestion while the window was open; "gone" when someone else decided it
 * meanwhile (nothing changed) */
export type Decided = "accept" | "reject" | "gone";

const DECIDED_LABEL: Record<Decided, { text: string; className: string }> = {
  accept: { text: "Accepted", className: "border-success/40 bg-success/10 text-success" },
  reject: {
    text: "Rejected: the term is back on the term list, with this pick as a hint",
    className: "border-destructive/30 bg-destructive/10 text-destructive",
  },
  gone: { text: "No longer waiting in Review (decided meanwhile)", className: "bg-muted text-muted-foreground" },
};

/** One suggestion in full (long source terms and reasons are cut in the table), with accept and
 * reject, and J/K or ←/→ to move without closing. It works on the page as it was when opened, so
 * the count and order stay put while you decide; decided ones stay, marked. */
export function SuggestionDetail({
  items,
  decided,
  position,
  onPositionChange,
  onClose,
  onDecide,
  onContinue,
  moreWaiting,
  busy,
  pending,
  threshold,
}: {
  items: Suggestion[];
  decided: Record<number, Decided>;
  position: DetailPosition | null;
  onPositionChange: (position: DetailPosition) => void;
  onClose: (id: number) => void;
  onDecide: (kind: "accept" | "reject", id: number) => void;
  /** Load the suggestions now waiting on the page, once all shown here are decided */
  onContinue: () => void;
  /** How many suggestions are waiting in all (the whole queue, not just this page) */
  moreWaiting: number;
  busy: boolean;
  pending: boolean;
  /** The vocabulary's "accept from", marked on the meter */
  threshold: number;
}) {
  const found = position ? items.findIndex((s) => s.id === position.id) : -1;
  const index = found >= 0 ? found : Math.min(position?.index ?? 0, items.length - 1);
  const s = position && index >= 0 ? items[index] : undefined;
  const done = items.filter((x) => decided[x.id]).length;
  const state = s ? decided[s.id] : undefined;
  const allDone = items.length > 0 && done === items.length;

  const go = (to: number) => {
    if (to >= 0 && to < items.length) onPositionChange({ id: items[to].id, index: to });
  };
  const decide = (kind: "accept" | "reject") => {
    if (!s || busy || state) return;
    onDecide(kind, s.id);
    // Move on to the next one still undecided (after this one, else before it)
    const rest = [...items.slice(index + 1), ...items.slice(0, index)];
    const next = rest.find((x) => !decided[x.id] && x.id !== s.id);
    if (next) onPositionChange({ id: next.id, index: items.indexOf(next) });
  };
  // Capture phase: concept links inside stop their key events from bubbling
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const key = e.key.toLowerCase();
    if (key === "j" || e.key === "ArrowDown" || e.key === "ArrowRight") go(index + 1);
    else if (key === "k" || e.key === "ArrowUp" || e.key === "ArrowLeft") go(index - 1);
    else if (pending && (key === "a" || key === "r")) decide(key === "a" ? "accept" : "reject");
    else return;
    e.preventDefault();
  };

  return (
    <Dialog open={!!s} onOpenChange={(open) => !open && s && onClose(s.id)}>
      {s && (
        <DialogContent className="sm:max-w-2xl" onKeyDownCapture={onKeyDown}>
          <DialogHeader>
            <DialogDescription>
              Suggestion {index + 1} of {items.length} on this page
              {pending && (
                <>
                  {" "}
                  · {done} decided · {moreWaiting.toLocaleString()} waiting in all
                </>
              )}
            </DialogDescription>
            <DialogTitle className="text-lg leading-snug break-words whitespace-pre-wrap">
              {s.source_concept_name}
            </DialogTitle>
            <div className="text-muted-foreground text-xs">
              <span className="font-mono break-all">{s.source_value}</span>
              {s.freq != null && <> · freq {s.freq.toLocaleString()}</>}
              {s.source_description && (
                <Tooltip>
                  {/* Not a tab stop, so opening the window does not focus it and pop the tooltip;
                      screen readers get the text from the hidden copy below */}
                  <TooltipTrigger asChild>
                    <span
                      aria-hidden="true"
                      className="hover:text-foreground ml-1.5 inline-flex cursor-help align-[-2px]"
                    >
                      <Info className="size-3.5" />
                    </span>
                  </TooltipTrigger>
                  <TooltipContent
                    side="bottom"
                    align="start"
                    collisionPadding={8}
                    className="max-w-sm text-left text-pretty whitespace-pre-wrap"
                  >
                    {s.source_description}
                  </TooltipContent>
                </Tooltip>
              )}
              {s.source_description && <span className="sr-only">Description: {s.source_description}</span>}
            </div>
          </DialogHeader>

          {state && (
            <div className={`rounded-lg border px-3 py-1.5 text-sm font-medium ${DECIDED_LABEL[state].className}`}>
              {DECIDED_LABEL[state].text}
            </div>
          )}
          <div className="max-h-[60vh] space-y-4 overflow-y-auto pr-1">
            <section className="rounded-xl border p-3">
              <div className="text-muted-foreground mb-1 text-xs font-medium tracking-wide uppercase">
                Suggested concept{(s.extra_concepts ?? []).length > 0 ? "s (mapped together)" : ""}
              </div>
              <ConceptLink conceptId={s.concept_id} className="font-semibold">
                {s.concept_name}
              </ConceptLink>
              <div className="text-muted-foreground text-xs">
                {s.domain_id} · {s.vocabulary_id} · {s.concept_class_id} · {s.concept_code} · ID {s.concept_id}
              </div>
              {(s.extra_concepts ?? []).map((c) => (
                <div key={c.concept_id} className="mt-2">
                  +{" "}
                  <ConceptLink conceptId={c.concept_id} className="font-semibold">
                    {c.concept_name}
                  </ConceptLink>
                  <div className="text-muted-foreground text-xs">{c.concept_class_id}</div>
                </div>
              ))}
              <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
                <ConfidenceMeter value={s.confidence} threshold={threshold} />
                <MatchTypeBadge value={s.match_type} />
              </div>
            </section>

            <section>
              <div className="text-muted-foreground mb-1 text-xs font-medium tracking-wide uppercase">Why</div>
              {s.rationale ? (
                <Rationale text={s.rationale} className="text-sm leading-relaxed break-words" />
              ) : (
                <p className="text-muted-foreground text-sm">No reason given.</p>
              )}
              {s.decision_path && (
                <p className="text-muted-foreground mt-1.5 text-xs" title="How the pipeline reached this pick">
                  Path: {s.decision_path}
                </p>
              )}
            </section>

            <div className="text-muted-foreground text-xs">
              {methodLabel(s.method)}
              {s.pipeline ? ` · ${s.pipeline}` : ""} · suggested {formatDate(s.created_at)}
              {s.decided_at && (
                <>
                  {" "}
                  · {s.status} by {s.decided_by ?? "—"} {formatDate(s.decided_at)}
                </>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 border-t pt-4">
            <Button variant="outline" size="sm" disabled={index <= 0} onClick={() => go(index - 1)}>
              <ChevronLeft /> Previous
            </Button>
            <Button variant="outline" size="sm" disabled={index >= items.length - 1} onClick={() => go(index + 1)}>
              Next <ChevronRight />
            </Button>
            {pending && allDone ? (
              <Button className="ml-auto" variant="cta" disabled={busy || moreWaiting === 0} onClick={onContinue}>
                {moreWaiting === 0 ? "All decided" : "Continue with the next suggestions"} <ChevronRight />
              </Button>
            ) : (
              pending && (
                <div className="ml-auto flex gap-2">
                  <Button
                    variant="outline"
                    disabled={busy || !!state}
                    onClick={() => decide("reject")}
                    title="Reject (R)"
                  >
                    <X /> Reject
                  </Button>
                  <Button variant="cta" disabled={busy || !!state} onClick={() => decide("accept")} title="Accept (A)">
                    <Check /> Accept
                  </Button>
                </div>
              )
            )}
          </div>
          <p className="text-muted-foreground -mt-2 text-[11px]">
            Keyboard: <b>J</b>/<b>K</b> or arrows move{pending ? " · A accept · R reject" : ""} · Esc close
          </p>
        </DialogContent>
      )}
    </Dialog>
  );
}
