import { Bot, Settings2 } from "lucide-react";
import { useState } from "react";

import { api, unwrap } from "@/api/client";
import { useConceptFacets, useMeta } from "@/api/queries";
import { taskVocabularyId } from "@/api/taskResults";
import type { Task } from "@/api/types";
import { MultiSelect } from "@/components/MultiSelect";
import { TaskProgress } from "@/components/TaskProgress";
import { DrugModeNote } from "@/components/VocabularyTypeSwitch";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Slider } from "@/components/ui/slider";
import { Checkbox } from "@/components/ui/checkbox";
import { DOMAIN_MODES, type DomainMode } from "@/hooks/useDomainMode";
import { usePersistentState } from "@/hooks/usePersistentState";
import { useSelectedVocabulary } from "@/hooks/useSelectedVocabulary";
import { useStartTask } from "@/hooks/useStartTask";
import {
  acceptFromChange,
  DEFAULT_REVIEW_FROM,
  DEFAULT_THRESHOLD,
  useSaveVocabularyFilters,
  vocabularyFilters,
} from "@/hooks/useVocabularyFilters";
import { facetOptions } from "@/lib/conceptFacets";
import { useLatestTask } from "@/hooks/useTasks";
import { AutomapDoneLine, AutomapResult } from "./AutomapResult";

const RECENT_MS = 30 * 60_000;

function isRecent(task: Task) {
  if (!task.is_terminal) return true;
  const finished = task.finished_at ? Date.parse(task.finished_at) : NaN;
  return Number.isFinite(finished) && Date.now() - finished < RECENT_MS;
}

export function useAutomapControls({ vocabularyId, isDrug }: { vocabularyId: number; isDrug: boolean }) {
  const meta = useMeta();
  const { run, busy } = useStartTask();
  const selection = useSelectedVocabulary();
  // The vocabulary's own filters (saved on it, for everyone): the Map panel starts from them
  const filters = vocabularyFilters(selection.vocabulary);
  const saveFilters = useSaveVocabularyFilters(vocabularyId);
  const { domains, vocabularies, domainMode } = filters;
  const setDomains = (next: string[]) => saveFilters({ domains: next });
  const setVocabularies = (next: string[]) => saveFilters({ vocabularies: next });
  const setDomainMode = (next: DomainMode) => saveFilters({ domainMode: next });
  const facets = useConceptFacets().data ?? [];
  // Vocabularies with standard concepts in the chosen domains (as the Search filters)
  const vocabularyOptions = facetOptions(facets, "vocabularies", { domains, vocabularies, conceptClasses: [] });
  // Shown while the slider is dragged; saved on release (each save changes what waits in Review)
  const [dragged, setDragged] = useState<number | null>(null);
  const threshold = dragged ?? filters.threshold;
  const [draggedReview, setDraggedReview] = useState<number | null>(null);
  // At most the threshold (shown so while the threshold slider is dragged below it)
  const reviewFrom = Math.min(draggedReview ?? filters.reviewFrom, threshold);
  // Drug mode comes from the vocabulary type (set on the vocabulary bar)
  const drugSpecific = isDrug;
  const [limit, setLimit] = useState("");
  // Not remembered: a re-run of the whole Review queue is a deliberate, one-off choice
  const [rerunReview, setRerunReview] = useState(false);
  const [open, setOpen] = useState(false);
  // A released vocabulary is locked until an admin starts the next release
  const locked = selection.vocabulary?.locked ?? false;
  // The last finished run the user closed (its result line stays hidden)
  const [dismissed, setDismissed] = usePersistentState<string | null>("automap-dismissed", null);

  const latest = useLatestTask("automap.run", (t: Task) => taskVocabularyId(t) === vocabularyId);

  const rxnormOnly =
    isDrug &&
    domainMode === "restrict" &&
    vocabularies.includes("RxNorm") &&
    !vocabularies.includes("RxNorm Extension");

  // Nothing chosen: every mode searches everything, so the choice would do nothing. With "All" it
  // stays usable: the domain and vocabulary fields are disabled then, and this is the way back
  const modeIdle = domains.length === 0 && vocabularies.length === 0 && domainMode !== "all";

  const submit = async () => {
    const allDomains = domainMode === "all";
    const started = await run(
      async () =>
        unwrap(
          await api.POST("/api/source-vocabularies/{vocabulary_id}/automap", {
            params: { path: { vocabulary_id: vocabularyId } },
            body: {
              domains: allDomains ? [] : domains,
              vocabularies: allDomains ? [] : vocabularies,
              domain_mode: domainMode,
              // The vocabulary's threshold
              threshold: null,
              drug_specific: drugSpecific,
              // The only mode: every pick goes to Review
              mode: "review",
              // The default pipeline for the vocabulary type (drug or general)
              pipeline: null,
              limit: limit ? Number(limit) : null,
              rerun_review: rerunReview,
            },
          }),
        ),
      "Auto-mapping",
    );
    if (started) {
      setOpen(false);
      setRerunReview(false); // one run only
    }
  };

  return {
    trigger: (
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            variant="cta"
            className="gap-2"
            disabled={locked}
            title={locked ? "This vocabulary is released and locked" : undefined}
          >
            <Bot className="size-4" /> Auto-map with AI
            <Settings2 className="size-4 opacity-70" />
          </Button>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          side="bottom"
          collisionPadding={12}
          className="max-h-(--radix-popover-content-available-height) w-96 space-y-4 overflow-y-auto"
        >
          <div className="font-medium">Auto-mapping configuration</div>
          <p className="text-muted-foreground -mt-2 text-xs">
            Domains, vocabularies and how they apply are saved for this vocabulary: everyone&apos;s Map panel starts
            from them.
          </p>
          <div className="grid gap-1.5">
            <Label htmlFor="automap-domains">Target domains</Label>
            <MultiSelect
              id="automap-domains"
              options={meta.data?.domains ?? []}
              value={domains}
              onChange={setDomains}
              placeholder="Any domain"
              disabled={domainMode === "all"}
            />
            {domainMode === "all" ? (
              <p className="text-muted-foreground text-xs">Not used: every domain and vocabulary is searched.</p>
            ) : (
              domains.length === 0 && (
                <p className="text-muted-foreground text-xs">
                  Every domain is searched. Choosing the domains of this list usually gives better picks.
                </p>
              )
            )}
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="automap-vocabularies">Target vocabularies</Label>
            <MultiSelect
              id="automap-vocabularies"
              options={vocabularyOptions}
              value={vocabularies}
              onChange={setVocabularies}
              placeholder="Any vocabulary"
              disabled={domainMode === "all"}
            />
            {rxnormOnly && (
              <p className="text-warning text-xs">
                Only RxNorm leaves out RxNorm Extension, where many European drugs are; structure matches there are not
                accepted.
              </p>
            )}
          </div>
          <div className="grid gap-1.5">
            <Label id="domain-mode-label">Domains and vocabularies are</Label>
            <RadioGroup
              aria-labelledby="domain-mode-label"
              value={domainMode}
              onValueChange={(v) => setDomainMode(v as DomainMode)}
              disabled={modeIdle}
              className={modeIdle ? "opacity-50" : undefined}
            >
              {DOMAIN_MODES.map((m) => (
                <div key={m.value} className="flex items-start gap-2">
                  <RadioGroupItem value={m.value} id={`domain-mode-${m.value}`} className="mt-0.5" />
                  <Label htmlFor={`domain-mode-${m.value}`} className="grid gap-0.5 font-normal">
                    <span className="font-medium">{m.label}</span>
                    <span className="text-muted-foreground text-xs">{m.hint}</span>
                  </Label>
                </div>
              ))}
            </RadioGroup>
            {modeIdle && (
              <p className="text-muted-foreground text-xs">Applies once you choose domains or vocabularies.</p>
            )}
          </div>
          <div className="flex items-start gap-2">
            <Checkbox
              id="filters-locked"
              className="mt-0.5"
              checked={filters.locked}
              onCheckedChange={(v) => saveFilters({ locked: !!v })}
            />
            <Label htmlFor="filters-locked" className="grid gap-0.5 font-normal">
              <span className="font-medium">Lock these filters for mappers</span>
              <span className="text-muted-foreground text-xs">
                Mappers cannot change them: their search is limited to them (also with &ldquo;Preferred&rdquo;) and AI
                suggest uses them. Admins still can. Not used with &ldquo;All&rdquo;.
              </span>
            </Label>
          </div>
          <div className="grid gap-2">
            <Label>
              Accept from: <span className="tabular-nums">{threshold}</span>
            </Label>
            <Slider
              thumbLabel="Accept from"
              min={1}
              max={10}
              step={1}
              value={[threshold]}
              onValueChange={(v) => setDragged(v[0] ?? DEFAULT_THRESHOLD)}
              onValueCommit={(v) => {
                setDragged(null);
                saveFilters(acceptFromChange(v[0] ?? DEFAULT_THRESHOLD, filters));
              }}
            />
            <p className="text-muted-foreground text-xs">
              Confidence (1–10) from which the AI counts a pick as accepted; under it, it first tries harder (rewritten
              search, agent). Everyone&apos;s AI suggest judges by it, and Review marks it on the bar.
            </p>
          </div>
          <div className="grid gap-2">
            <Label>
              Review from: <span className="tabular-nums">{reviewFrom}</span>
            </Label>
            {/* With "accept from" 1 there is nothing to choose (and a 1–1 slider cannot be drawn) */}
            {threshold > 1 && (
              <Slider
                thumbLabel="Review from"
                min={1}
                max={threshold}
                step={1}
                value={[reviewFrom]}
                onValueChange={(v) => setDraggedReview(v[0] ?? DEFAULT_REVIEW_FROM)}
                onValueCommit={(v) => {
                  setDraggedReview(null);
                  saveFilters({ reviewFrom: v[0] ?? DEFAULT_REVIEW_FROM });
                }}
              />
            )}
            <p className="text-muted-foreground text-xs">
              Picks under &ldquo;accept from&rdquo; still wait in Review from this confidence on; lower ones stay in the
              term list as hints. Takes effect at once for earlier runs too; nothing is mapped by it.
            </p>
          </div>
          <DrugModeNote isDrug={drugSpecific} />
          <p className="text-muted-foreground text-xs">
            Every pick goes to Review; nothing is mapped until someone accepts it there.
          </p>
          <div className="grid gap-1.5">
            <Label htmlFor="automap-limit">Limit (for a trial run)</Label>
            <Input
              id="automap-limit"
              type="number"
              min={1}
              placeholder="All unmapped concepts"
              value={limit}
              onChange={(e) => setLimit(e.target.value)}
            />
          </div>
          <div className="flex items-start gap-2">
            <Checkbox
              id="automap-rerun-review"
              className="mt-0.5"
              checked={rerunReview}
              onCheckedChange={(v) => setRerunReview(!!v)}
            />
            <Label htmlFor="automap-rerun-review" className="grid gap-0.5 font-normal">
              <span className="font-medium">Also re-run terms waiting in Review</span>
              <span className="text-muted-foreground text-xs">
                The new pick replaces the waiting one, also when it is weaker (the term may then leave Review); the old
                pick is not counted as rejected. A term the run finds no pick for keeps its pick. Use it after changing
                the settings or the prompts.
              </span>
            </Label>
          </div>
          <Button variant="cta" className="w-full gap-2" onClick={() => void submit()} disabled={busy}>
            <Bot className="size-4" /> Start auto mapping
          </Button>
        </PopoverContent>
      </Popover>
    ),
    // A running run, or one that finished in the last 30 minutes (older results are in the audit trail)
    progress:
      latest.data && isRecent(latest.data) && dismissed !== latest.data.id ? (
        latest.data.status === "SUCCESS" ? (
          <AutomapDoneLine task={latest.data} onDismiss={() => setDismissed(latest.data!.id)} />
        ) : (
          <TaskProgress task={latest.data} renderResult={(t) => <AutomapResult task={t} />} />
        )
      ) : null,
  };
}
