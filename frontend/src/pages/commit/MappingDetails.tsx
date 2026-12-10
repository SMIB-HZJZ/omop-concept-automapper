import {
  AlertTriangle,
  Bot,
  CircleCheck,
  CircleX,
  Clock,
  Hand,
  History,
  Loader2,
  RefreshCw,
  Unlink,
} from "lucide-react";
import type { ReactNode } from "react";

import { useMappingDetails } from "@/api/queries";
import type { MappingDetails } from "@/api/types";
import { ErrorAlert } from "@/components/common";
import { ConceptLink } from "@/components/ConceptLink";
import { MatchTypeBadge } from "@/components/MatchTypeBadge";
import { Rationale } from "@/components/Rationale";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { formatDate } from "@/lib/format";
import { methodLabel } from "@/lib/methods";

type Pick = MappingDetails["suggestions"][number];
type Write = MappingDetails["history"][number];

type Step = {
  key: string;
  at: string | null | undefined;
  icon: ReactNode;
  title: ReactNode;
  body?: ReactNode;
};

const time = (at: string | null | undefined) => (at ? new Date(at).getTime() : 0);

function confidenceText(value: number | null | undefined) {
  return value == null ? null : `confidence ${Number(value)} of 10`;
}

/** What the decision on a pick was and where it was made. */
function decisionText(pick: Pick): string | null {
  const who = pick.decided_by ?? "an unknown user";
  // prior_status: the pick was decided by a mapping made by hand, not in Review
  const where = pick.prior_status ? "when the term was mapped by hand" : "in Review";
  if (pick.status === "accepted") return `Accepted by ${who} ${where}`;
  if (pick.status === "rejected") return `Rejected by ${who} ${where}`;
  return null;
}

function pickTitle(pick: Pick) {
  const extra = pick.extra_concepts ?? [];
  return (
    <>
      {methodLabel(pick.method)} suggested{" "}
      <ConceptLink conceptId={pick.concept_id} className="font-medium">
        {pick.concept_name}
      </ConceptLink>
      {extra.map((c) => (
        <span key={c.concept_id}>
          {" + "}
          <ConceptLink conceptId={c.concept_id} className="font-medium">
            {c.concept_name}
          </ConceptLink>
        </span>
      ))}
    </>
  );
}

function pickBody(pick: Pick) {
  const facts = [confidenceText(pick.confidence), pick.pipeline && `pipeline ${pick.pipeline}`].filter(Boolean);
  return (
    <div className="space-y-1">
      <div className="text-muted-foreground flex flex-wrap items-center gap-2 text-xs">
        {facts.join(" · ")}
        <MatchTypeBadge value={pick.match_type} />
      </div>
      {pick.decision_path && (
        <div className="text-muted-foreground text-xs" title="How the pipeline reached this pick">
          Path: {pick.decision_path}
        </div>
      )}
      {pick.rationale && <Rationale text={pick.rationale} className="text-sm leading-relaxed break-words" />}
    </div>
  );
}

function writeTitle(write: Write) {
  const concept = (
    <ConceptLink conceptId={write.concept_id} className="font-medium">
      {write.concept_name}
    </ConceptLink>
  );
  if (write.method === "vocab_removed") return <>Mapping to {concept} removed by a vocabulary update</>;
  if (write.method === "unmapped")
    return (
      <>
        Unmapped from {concept} by {write.created_by ?? "an unknown user"}
      </>
    );
  return (
    <>
      Mapped to {concept}
      {write.method === "manual" ? ` by hand by ${write.created_by ?? "an unknown user"}` : ""}
      {write.method !== "manual" && write.created_by ? ` · accepted by ${write.created_by}` : ""}
    </>
  );
}

function writeBody(write: Write) {
  const facts = [
    write.method !== "manual" && write.method !== "unmapped" && methodLabel(write.method),
    confidenceText(write.confidence),
    write.pipeline && `pipeline ${write.pipeline}`,
  ].filter(Boolean);
  // An AI pick's reason is shown with the pick; only other writes (e.g. a vocabulary update) say why here
  const ownReason = write.method === "auto_vocab_update" || write.method === "vocab_removed";
  if (facts.length === 0 && !write.match_type && !(ownReason && write.rationale)) return undefined;
  return (
    <div className="space-y-1">
      <div className="text-muted-foreground flex flex-wrap items-center gap-2 text-xs">
        {facts.join(" · ")}
        <MatchTypeBadge value={write.match_type} />
      </div>
      {ownReason && write.rationale && <p className="text-sm">{write.rationale}</p>}
    </div>
  );
}

/** Every recorded step, oldest first: AI picks, their decisions, and mapping writes. */
function timeline(d: MappingDetails): Step[] {
  const steps: Step[] = [];
  for (const pick of d.suggestions) {
    steps.push({
      key: `pick-${pick.id}`,
      at: pick.created_at,
      icon: <Bot className="size-4" />,
      title: pickTitle(pick),
      body: pickBody(pick),
    });
    const decision = decisionText(pick);
    if (decision) {
      steps.push({
        key: `decision-${pick.id}`,
        at: pick.decided_at,
        icon:
          pick.status === "accepted" ? (
            <CircleCheck className="size-4 text-emerald-600 dark:text-emerald-400" />
          ) : (
            <CircleX className="text-destructive size-4" />
          ),
        title: decision,
      });
    } else {
      steps.push({
        key: `waiting-${pick.id}`,
        at: pick.created_at,
        icon: <Clock className="size-4" />,
        // Whether a below-threshold pick waits in Review depends on the current levels: not said here
        title: "Not decided yet",
      });
    }
  }
  for (const write of d.history) {
    steps.push({
      key: `write-${write.audit_id}`,
      at: write.created_at,
      icon:
        write.method === "manual" ? (
          <Hand className="size-4" />
        ) : write.method === "unmapped" ? (
          <Unlink className="size-4" />
        ) : write.method === "auto_vocab_update" || write.method === "vocab_removed" ? (
          <RefreshCw className="size-4" />
        ) : (
          <History className="size-4" />
        ),
      title: writeTitle(write),
      body: writeBody(write),
    });
  }
  // A decision and the mapping it made share a moment: the decision comes first
  const order = (key: string) => (key.startsWith("write-") ? 1 : 0);
  return steps.sort((a, b) => time(a.at) - time(b.at) || order(a.key) - order(b.key));
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h3 className="text-muted-foreground mb-1.5 text-xs font-medium tracking-wide uppercase">{title}</h3>
      {children}
    </section>
  );
}

function Details({ d }: { d: MappingDetails }) {
  const steps = timeline(d);
  const t = d.term;
  return (
    <div className="space-y-5">
      {t.source_description && (
        <Section title="Description">
          <p className="text-sm whitespace-pre-wrap">{t.source_description}</p>
        </Section>
      )}
      {t.flag && (
        <div className="border-warning/40 bg-warning/10 rounded-lg border px-3 py-2 text-sm">
          <span className="font-medium">Flagged ({t.flag})</span>
          {t.flagged_by && ` by ${t.flagged_by}`}
          {t.flagged_at && `, ${formatDate(t.flagged_at)}`}
          {t.flag_note && <p className="mt-1 whitespace-pre-wrap">{t.flag_note}</p>}
        </div>
      )}

      <Section title="Mapped to">
        {d.concepts.length === 0 ? (
          <p className="text-muted-foreground text-sm">Not mapped now (it was unmapped meanwhile).</p>
        ) : (
          <ul className="space-y-2">
            {d.concepts.map((c) => (
              <li key={c.concept_id} className="bg-muted/40 rounded-lg border p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <ConceptLink conceptId={c.concept_id} className="font-semibold">
                    {c.concept_name}
                  </ConceptLink>
                  <MatchTypeBadge value={c.match_type} />
                </div>
                <div className="text-muted-foreground text-xs">
                  {c.domain_id} · {c.vocabulary_id} · {c.concept_class_id} · {c.concept_code} · ID {c.concept_id}
                </div>
                <div className="text-muted-foreground mt-1 text-xs">
                  Mapped {c.mapped_by ? `by ${c.mapped_by} ` : ""}
                  {formatDate(c.mapped_at)}
                </div>
                {(c.standard_concept !== "S" || c.invalid_reason) && (
                  <div className="text-destructive mt-1 flex items-center gap-1 text-xs">
                    <AlertTriangle className="size-3.5" /> No longer a valid standard concept
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="How it got there">
        {steps.length === 0 ? (
          <p className="text-muted-foreground text-sm">
            No steps recorded: the mapping came with the import file (or was made before the audit trail started).
          </p>
        ) : (
          <ol className="relative space-y-3 border-l pl-5">
            {steps.map((step) => (
              <li key={step.key} className="relative">
                <span className="bg-background text-muted-foreground absolute top-0.5 -left-[1.95rem] flex size-5 items-center justify-center rounded-full border">
                  {step.icon}
                </span>
                <div className="text-sm leading-snug">{step.title}</div>
                <div className="text-muted-foreground text-xs">{formatDate(step.at)}</div>
                {step.body && <div className="mt-1">{step.body}</div>}
              </li>
            ))}
          </ol>
        )}
      </Section>
    </div>
  );
}

/** A mapped term's details (Verify & publish): what it is mapped to and every recorded step that
 * got it there. */
export function MappingDetailsDialog({
  vocabularyId,
  sourceId,
  onClose,
}: {
  vocabularyId: number;
  sourceId: number | null;
  onClose: () => void;
}) {
  const details = useMappingDetails(vocabularyId, sourceId);
  const d = details.data;
  return (
    <Dialog open={sourceId !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogDescription>How this term was mapped</DialogDescription>
          <DialogTitle className="text-lg leading-snug break-words">
            {d?.term.source_concept_name ?? "Loading…"}
          </DialogTitle>
          {d && (
            <div className="text-muted-foreground text-xs">
              <span className="font-mono break-all">{d.term.source_value}</span>
              {d.term.freq != null && <> · freq {d.term.freq.toLocaleString()}</>} · {d.term.vocabulary_name}
            </div>
          )}
        </DialogHeader>
        <ErrorAlert error={details.error} title="Could not load the mapping details" />
        {details.isLoading && (
          <div className="text-muted-foreground flex items-center gap-2 text-sm" role="status">
            <Loader2 className="size-4 animate-spin" /> Loading…
          </div>
        )}
        {d && <Details d={d} />}
      </DialogContent>
    </Dialog>
  );
}
