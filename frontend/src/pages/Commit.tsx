import type { ColumnDef, SortingState } from "@tanstack/react-table";
import { ClipboardCheck, Download, Trash2, Unlink, X } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, XAxis, YAxis } from "recharts";
import { toast } from "sonner";

import { errorMessage } from "@/api/client";
import { useDeleteVocabulary, useMapped, useMappedFacets, useMappingStats, useUnmap } from "@/api/queries";
import type { MappedRow, MappedSort } from "@/api/types";
import { useAuth } from "@/auth/useAuth";
import { ErrorAlert, PageHeader, StatCard } from "@/components/common";
import { PageControls } from "@/components/Pagination";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { DataTable } from "@/components/DataTable";
import { VocabularySelector } from "@/components/VocabularySelector";
import { useSelectedVocabulary } from "@/hooks/useSelectedVocabulary";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { useDebounce } from "@/hooks/useDebounce";
import { formatNumber } from "@/lib/format";
import { MappingDetailsDialog } from "./commit/MappingDetails";
import { MappingFlag } from "./commit/MappingFlag";
import { ReleasePanel } from "./commit/ReleasePanel";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { methodLabel } from "@/lib/methods";

const chartConfig = { count: { label: "Mappings", color: "var(--chart-1)" } } satisfies ChartConfig;

const rowId = (row: MappedRow) => `${row.source_id}:${row.concept_id}`;

const dash = <span className="text-muted-foreground">—</span>;

function columnsFor(openDetails: (row: MappedRow) => void): ColumnDef<MappedRow, unknown>[] {
  return [
    {
      id: "source_value",
      accessorKey: "source_value",
      header: "Source code",
      cell: ({ getValue }) => <span className="font-mono text-xs">{String(getValue())}</span>,
    },
    { id: "source_concept_name", accessorKey: "source_concept_name", header: "Source concept name" },
    {
      id: "concept_name",
      accessorKey: "concept_name",
      header: "OMOP concept name",
      cell: ({ row }) => (
        <button
          type="button"
          className="decoration-primary/40 hover:text-primary cursor-pointer text-left underline decoration-dotted underline-offset-4 transition-colors hover:decoration-solid"
          title="How this term was mapped"
          onClick={(e) => {
            e.stopPropagation();
            openDetails(row.original);
          }}
          onKeyDown={(e) => e.stopPropagation()}
        >
          {row.original.concept_name}
        </button>
      ),
    },
    { id: "concept_id", accessorKey: "concept_id", header: "Concept ID" },
    { id: "domain_id", accessorKey: "domain_id", header: "Domain" },
    {
      id: "match_type",
      accessorKey: "match_type",
      header: "Match",
      cell: ({ getValue }) => {
        const value = getValue() as string | null;
        if (!value) return dash;
        return value === "exact" ? value : <span className="text-amber-700 dark:text-amber-400">{value}</span>;
      },
    },
    {
      id: "method",
      accessorKey: "method",
      header: "How",
      cell: ({ getValue }) => {
        const value = getValue() as string | null;
        return value ? (
          methodLabel(value)
        ) : (
          <span
            className="text-muted-foreground"
            title="No record of how it was mapped: it came with the import file (or predates the audit trail)"
          >
            Imported
          </span>
        );
      },
    },
    {
      id: "confidence",
      accessorKey: "confidence",
      header: "Conf.",
      cell: ({ getValue }) => {
        const value = getValue() as number | null;
        return value == null ? dash : <span className="tabular-nums">{value}</span>;
      },
    },
    {
      id: "freq",
      accessorKey: "freq",
      header: "Freq",
      cell: ({ getValue }) => (getValue() as number | null)?.toLocaleString() ?? "—",
    },
    {
      id: "mapped_by",
      accessorKey: "mapped_by",
      header: "Mapped by",
      cell: ({ getValue }) => (getValue() as string | null) ?? "—",
    },
  ];
}

const ALL = "all";
// Rows without the value (backend mapping.NONE)
const NONE = "__none__";

type Filters = { domain: string; match_type: string; mapped_by: string; method: string };
const NO_FILTERS: Filters = { domain: ALL, match_type: ALL, mapped_by: ALL, method: ALL };

const SORT_LABEL: Record<MappedSort, string> = {
  freq: "frequency",
  source_value: "source code",
  source_concept_name: "source concept name",
  concept_name: "OMOP concept name",
  concept_id: "concept ID",
  domain_id: "domain",
  match_type: "match",
  mapped_by: "mapped by",
  mapped_at: "mapping date",
  method: "how it was mapped",
  confidence: "confidence",
};

/** One filter of the mapped list: "All", then each value with its number of mappings. */
function FacetFilter({
  id,
  label,
  value,
  onChange,
  options,
  noneLabel,
  format = (v) => v,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: { value?: string | null; count: number }[] | undefined;
  noneLabel: string;
  format?: (value: string) => string;
}) {
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={id} className="w-44">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL}>All</SelectItem>
          {(options ?? []).map((o) => (
            <SelectItem key={o.value ?? NONE} value={o.value ?? NONE}>
              {o.value ? format(o.value) : noneLabel} ({o.count.toLocaleString()})
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

function MappedTable({
  vocabularyId,
  locked,
  actions,
}: {
  vocabularyId: number;
  locked: boolean;
  actions: (selection: ReactNode) => ReactNode;
}) {
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(50);
  const [query, setQuery] = useState("");
  const q = useDebounce(query.trim(), 400);
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  // Sorted on the server, as the list is paged; none chosen: by frequency, highest first
  const [sorting, setSorting] = useState<SortingState>([]);
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [detailsFor, setDetailsFor] = useState<number | null>(null);
  const sort = sorting[0];
  const pick = (value: string) => (value === ALL ? undefined : value);
  const mapped = useMapped(vocabularyId, {
    page,
    perPage,
    q,
    flagged: flaggedOnly,
    sort: (sort?.id as MappedSort | undefined) ?? "freq",
    order: sort && !sort.desc ? "asc" : "desc",
    domain: pick(filters.domain),
    match_type: pick(filters.match_type),
    mapped_by: pick(filters.mapped_by),
    method: pick(filters.method),
  });
  const facets = useMappedFacets(vocabularyId);
  const filtered = Object.values(filters).some((v) => v !== ALL);
  const setFilter = (key: keyof Filters) => (value: string) => {
    setFilters((f) => ({ ...f, [key]: value }));
    setPage(1);
  };
  const columns = useMemo<ColumnDef<MappedRow, unknown>[]>(
    () => [
      ...columnsFor((row) => setDetailsFor(row.source_id)),
      {
        id: "flag",
        header: "",
        size: 48,
        enableSorting: false,
        cell: ({ row }) => <MappingFlag row={row.original} vocabularyId={vocabularyId} />,
      },
    ],
    [vocabularyId],
  );
  const unmap = useUnmap(vocabularyId);
  const [selected, setSelected] = useState<string[]>([]);

  const selectedSources = useMemo(() => [...new Set(selected.map((id) => Number(id.split(":")[0])))], [selected]);
  const data = mapped.data;

  const onUnmap = () =>
    unmap.mutate(selectedSources, {
      onSuccess: () => {
        toast.success(`Unmapped ${selectedSources.length} concepts`);
        setSelected([]);
      },
      onError: (e) => toast.error(errorMessage(e)),
    });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-4">
        <div className="grid min-w-64 flex-1 gap-1.5">
          <Label htmlFor="mapped-search">Search mappings</Label>
          <Input
            id="mapped-search"
            placeholder="Source code or name, OMOP concept name or ID"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setPage(1);
            }}
          />
        </div>
        <div className="flex h-9 items-center gap-2">
          <Switch
            id="mapped-flagged"
            checked={flaggedOnly}
            onCheckedChange={(v) => {
              setFlaggedOnly(v);
              setPage(1);
            }}
          />
          <Label htmlFor="mapped-flagged" className="font-normal">
            Mappings with a question
          </Label>
        </div>
        <FacetFilter
          id="mapped-domain"
          label="Domain"
          value={filters.domain}
          onChange={setFilter("domain")}
          options={facets.data?.domains}
          noneLabel="None"
        />
        <FacetFilter
          id="mapped-match"
          label="Match"
          value={filters.match_type}
          onChange={setFilter("match_type")}
          options={facets.data?.match_types}
          noneLabel="Not given"
        />
        <FacetFilter
          id="mapped-method"
          label="How"
          value={filters.method}
          onChange={setFilter("method")}
          options={facets.data?.methods}
          noneLabel="No record (imported)"
          format={methodLabel}
        />
        <FacetFilter
          id="mapped-by"
          label="Mapped by"
          value={filters.mapped_by}
          onChange={setFilter("mapped_by")}
          options={facets.data?.mapped_by}
          noneLabel="No user"
        />
        {filtered && (
          <Button
            variant="ghost"
            size="sm"
            className="h-9"
            onClick={() => {
              setFilters(NO_FILTERS);
              setPage(1);
            }}
          >
            <X /> Clear filters
          </Button>
        )}
        <PageControls
          idPrefix="mapped"
          page={data?.page ?? page}
          pages={data?.pages ?? 1}
          perPage={perPage}
          onPageChange={setPage}
          onPerPageChange={setPerPage}
          itemLabel="Rows"
        />
      </div>
      <ErrorAlert error={mapped.error} title="Could not load mappings" />
      <div className="text-muted-foreground text-xs">
        Showing {formatNumber(data?.items.length)} of {formatNumber(data?.total)} mappings{q ? ` matching "${q}"` : ""}
        {filtered ? " (filtered)" : ""}, sorted by{" "}
        {sort
          ? `${SORT_LABEL[sort.id as MappedSort] ?? sort.id} (${sort.desc ? "descending" : "ascending"})`
          : "frequency"}
        . Click a column header to sort, and an OMOP concept name to see how the term was mapped.
        {selected.length > 0 && ` · ${selectedSources.length} source concept(s) selected (kept across pages)`}
      </div>
      <DataTable
        columns={columns}
        data={data?.items ?? []}
        getRowId={rowId}
        selection="multi"
        selected={selected}
        onSelectedChange={(ids) =>
          // Keep selections made on other pages
          setSelected((prev) => [...prev.filter((id) => !(data?.items ?? []).some((r) => rowId(r) === id)), ...ids])
        }
        sorting={sorting}
        onSortingChange={(next) => {
          setSorting(next);
          setPage(1);
        }}
        isLoading={mapped.isLoading}
        emptyText={
          filtered
            ? "No mappings match these filters."
            : flaggedOnly
              ? "No mapped term has an open question. Unmapped terms someone flagged are under Map concepts → Flagged."
              : q
                ? "No mappings match your search."
                : "No mapped concepts found for this vocabulary."
        }
        maxHeight="36rem"
      />
      <MappingDetailsDialog vocabularyId={vocabularyId} sourceId={detailsFor} onClose={() => setDetailsFor(null)} />
      {actions(
        <Button
          variant="secondary"
          disabled={selected.length === 0 || unmap.isPending || locked}
          title={locked ? "This vocabulary is released and locked" : undefined}
          onClick={onUnmap}
        >
          <Unlink /> Unmap selected {selectedSources.length > 0 && `(${selectedSources.length})`}
        </Button>,
      )}
    </div>
  );
}

export function CommitPage() {
  const { isAdmin } = useAuth();
  const selection = useSelectedVocabulary();
  const vocabularyId = selection.vocabularyId;
  const vocabulary = selection.vocabulary;
  const stats = useMappingStats(vocabularyId);
  const deleteVocabulary = useDeleteVocabulary();

  const onDelete = () => {
    if (!vocabulary) return;
    deleteVocabulary.mutate(vocabulary.id, {
      onSuccess: (result) => {
        toast.success(`Deleted ${result.count} source concepts for vocabulary ID ${vocabulary.id}.`);
        selection.select(null);
      },
      onError: (e) => toast.error(errorMessage(e)),
    });
  };

  const s = stats.data;
  const coveragePct = s && s.total_frequency > 0 ? (s.mapped_frequency / s.total_frequency) * 100 : 0;

  const deleteButton = isAdmin && vocabulary && (
    <ConfirmDialog
      trigger={
        <Button variant="destructive" disabled={deleteVocabulary.isPending}>
          <Trash2 /> Delete source vocabulary
        </Button>
      }
      title={`Delete ${vocabulary.name}?`}
      destructive
      confirmLabel="Delete"
      confirmText={vocabulary.name}
      description={
        <>
          <p>
            This permanently deletes {formatNumber(vocabulary.concept_count)} source concepts of vocabulary ID{" "}
            {vocabulary.id}, together with their mappings, audit trail and suggestions.
          </p>
          {vocabulary.latest_release != null && (
            <p>
              <b>
                Its{" "}
                {vocabulary.latest_release === 1
                  ? "published release"
                  : `${vocabulary.latest_release} published releases`}{" "}
                and their source_to_concept_map history are deleted too.
              </b>
            </p>
          )}
          <p>Download the CSV (and each release's source_to_concept_map) first if you need them.</p>
        </>
      }
      onConfirm={onDelete}
    />
  );

  return (
    <div className="space-y-6">
      <PageHeader
        icon={ClipboardCheck}
        step={4}
        title="Verify & publish"
        description="Look over the final mappings, flag doubtful ones for review, publish them as a release and download them as CSV."
      />
      <VocabularySelector selection={selection} releaseNotice={false} />
      <ErrorAlert error={stats.error} title="Could not load mapping statistics" />
      {vocabularyId !== null && <ReleasePanel key={vocabularyId} vocabularyId={vocabularyId} />}

      {vocabularyId !== null && s && s.total_mappings === 0 && (
        <div className="space-y-4">
          <Alert>
            <AlertDescription>No mapped concepts found for this vocabulary.</AlertDescription>
          </Alert>
          {deleteButton}
        </div>
      )}

      {vocabularyId !== null && s && s.total_mappings > 0 && (
        <>
          <h2 className="text-lg font-semibold">Mapped concepts for {vocabulary?.name}</h2>
          <MappedTable
            key={vocabularyId}
            vocabularyId={vocabularyId}
            locked={vocabulary?.locked ?? false}
            actions={(unmapButton) => (
              <div className="flex flex-wrap items-center gap-2">
                {unmapButton}
                <a
                  href={`/api/source-vocabularies/${vocabularyId}/mapped.csv`}
                  download={`vocabulary_${vocabularyId}_mappings.csv`}
                  className={buttonVariants({ variant: "cta" })}
                >
                  <Download /> Download CSV
                </a>
                <a
                  href={`/api/source-vocabularies/${vocabularyId}/source_to_concept_map.csv`}
                  download={`source_to_concept_map_${vocabularyId}.csv`}
                  className={buttonVariants({ variant: "outline" })}
                  title={
                    vocabulary?.latest_release
                      ? `The OMOP SOURCE_TO_CONCEPT_MAP of release ${vocabulary.latest_release}, the official version: load it into your CDM's vocabulary schema`
                      : "The OMOP SOURCE_TO_CONCEPT_MAP table: load it into your CDM's vocabulary schema"
                  }
                >
                  <Download /> OMOP source_to_concept_map
                  {vocabulary?.latest_release ? ` (release ${vocabulary.latest_release})` : ""}
                </a>
              </div>
            )}
          />
          <div className="grid gap-4 sm:grid-cols-3">
            <StatCard label="Total mappings" value={formatNumber(s.total_mappings)} />
            <StatCard label="Unique OMOP concepts" value={formatNumber(s?.unique_concepts)} />
            <StatCard label="Total frequency coverage" value={formatNumber(s?.frequency_coverage)} />
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle>Mapping statistics</CardTitle>
              </CardHeader>
              <CardContent>
                <ChartContainer config={chartConfig} className="h-72 w-full">
                  <BarChart data={s?.by_domain ?? []} margin={{ left: 8, right: 8 }}>
                    <CartesianGrid vertical={false} />
                    <XAxis dataKey="domain_id" tickLine={false} axisLine={false} />
                    <YAxis allowDecimals={false} tickLine={false} axisLine={false} width={40} />
                    <ChartTooltip content={<ChartTooltipContent />} />
                    <Bar dataKey="count" fill="var(--color-count)" radius={4} />
                  </BarChart>
                </ChartContainer>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>Mapping coverage</CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                <div>
                  <div className="text-muted-foreground text-xs font-medium uppercase">Total frequency coverage</div>
                  <div className="text-3xl font-semibold tabular-nums">{formatNumber(s?.frequency_coverage)}</div>
                </div>
                <div className="space-y-1">
                  <div className="flex justify-between text-sm">
                    <span>Source frequency mapped</span>
                    <span className="tabular-nums">
                      {formatNumber(s?.mapped_frequency)} / {formatNumber(s?.total_frequency)} ({coveragePct.toFixed(1)}
                      %)
                    </span>
                  </div>
                  <Progress value={coveragePct} />
                </div>
                <div className="space-y-1">
                  <div className="flex justify-between text-sm">
                    <span>Source concepts mapped</span>
                    <span className="tabular-nums">
                      {formatNumber(s?.mapped)} / {formatNumber(s?.total)} ({(s?.percentage ?? 0).toFixed(1)}%)
                    </span>
                  </div>
                  <Progress value={s?.percentage ?? 0} />
                </div>
              </CardContent>
            </Card>
          </div>
          {deleteButton && (
            <div className="border-destructive/30 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-dashed p-4">
              <div className="text-sm">
                <div className="font-medium">Remove this source vocabulary</div>
                <div className="text-muted-foreground">
                  Deletes its terms, mappings, suggestions, audit trail and releases. Asks you to type its name.
                </div>
              </div>
              {deleteButton}
            </div>
          )}
        </>
      )}
    </div>
  );
}
