"use client";

import { useState } from "react";
import { ListX } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { Button } from "@/components/ui/button";
import { NativeSelect } from "@/components/ui/native-select";
import { formatCell } from "@/lib/views/format";
import { refKey } from "@/lib/views/record";
import type { QueryResult, ViewBlock, ViewColumn } from "@/lib/views/types";
import { cn } from "@/lib/utils";
import { BlockError, BlockHeading } from "./block-state";
import { editInput, isRecord, nameFrom, offered, useCellSave, type LiveBlockProps } from "./live-table";
import { ViewToolbar } from "./toolbar";
import { useViewPages, useViewQuery } from "./use-view-data";

const splitOf = (block: ViewBlock, data: QueryResult) =>
  data.columns.find((c) => c.key === block.props?.split) ??
  data.columns.find((c) => c.key === "status" && c.options) ??
  data.columns.find((c) => c.options);

/** Records in lanes, one for each value of a field. */
export function LiveBoard({ block, onChange, onOpen, openKey }: LiveBlockProps) {
  const source = block.source!;
  const params = source.params ?? {};
  const query = useViewPages(source.name, params);
  const saveCell = useCellSave();
  const [error, setError] = useState<string | null>(null);

  const data = query.data?.source === source.name ? query.data : undefined;
  const split = data && splitOf(block, data);
  const complete = !data || data.rows.length >= data.total;
  // The lanes of a part of the list say nothing about how many there are, so
  // the database counts them, with the same filters and search.
  const counted = useViewQuery(
    source.name,
    { filters: params.filters, search: params.search, group: { field: split?.key ?? "", measure: "count" } },
    !complete && split !== undefined,
  );
  if (query.isError && !query.isFetchNextPageError) return <BlockError error={query.error} onRetry={() => void query.refetch()} />;
  if (!data) return <div aria-busy="true"><ListSkeleton testId="view-skeleton" label="Loading the list" rows={5} /></div>;

  if (!split) return <EmptyState title="This cannot be shown as a board" description="Ask for a table instead." />;
  const nameOf = nameFrom(data);
  const actions = offered(block, data.actions);
  const details = ((block.props?.columns as string[] | undefined) ?? data.defaultColumns)
    .map((key) => data.columns.find((c) => c.key === key))
    .filter((c): c is ViewColumn => !!c && c.key !== data.titleField && c.key !== split.key);
  const known = new Set(split.options!.map((o) => o.value));
  const laneOf = (value: unknown) => (known.has(String(value ?? "")) ? String(value) : "");
  const cardsIn = (lane: string) => data.rows.filter((r) => laneOf(r.cells[split.key]) === lane);
  const totals = !complete && counted.data && !counted.isPlaceholderData ? counted.data.rows : undefined;
  const totalIn = (lane: string): number | undefined =>
    complete
      ? cardsIn(lane).length
      : totals?.filter((r) => laneOf(r.cells[split.key]) === lane).reduce((n, r) => n + Number(r.cells.value ?? 0), 0);
  const lanes = [
    ...split.options!,
    ...(cardsIn("").length > 0 || totalIn("") ? [{ value: "", label: "Not set" }] : []),
  ];

  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="live-board">
      <BlockHeading title={block.props?.title} />
      <ViewToolbar label={source.name} columns={data.columns} shown={[]} params={params} onParams={(next) => onChange({ params: next })} />
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {data.rows.length === 0 ? (
        <EmptyState testId="view-empty" icon={ListX} title="Nothing to show" description="Try fewer filters or another search." />
      ) : (
        <div className="flex gap-3 overflow-x-auto pb-2">
          {lanes.map((lane) => {
            const cards = cardsIn(lane.value);
            const total = totalIn(lane.value);
            return (
              <section key={lane.value} aria-label={lane.label} className="flex w-60 shrink-0 flex-col gap-2">
                <h4 className="text-xs font-medium text-muted-foreground">
                  {lane.label} <span className="tabular-nums">{total === undefined ? `${cards.length} loaded` : total.toLocaleString()}</span>
                </h4>
                {cards.map((row, i) => {
                  const input = editInput(split, actions, row);
                  const key = row.ref ? refKey(row.ref) : String(i);
                  return (
                    <article key={key} className={cn("flex flex-col gap-1 rounded-md border border-border bg-card p-2.5 text-sm", key === openKey && "border-ring")}>
                      <button
                        type="button"
                        className="rounded-sm text-left font-medium hover:underline focus-visible:outline-2 focus-visible:outline-ring"
                        onClick={() => row.ref && onOpen(row.ref)}
                      >
                        {nameOf(row)}
                      </button>
                      {details.map((c) => {
                        const text = formatCell(c, row.cells[c.key]);
                        return text ? <span key={c.key} className="truncate text-xs text-muted-foreground">{c.label}: {text}</span> : null;
                      })}
                      {input && isRecord(row) && (
                        <NativeSelect
                          aria-label={`Move ${nameOf(row)}`}
                          className="h-7 w-full text-xs"
                          wrapperClassName="mt-1 w-full"
                          value={lane.value}
                          onChange={(e) => {
                            setError(null);
                            void saveCell(split, row, e.target.value).then((refused) => setError(refused && `${nameOf(row)}: ${refused}`));
                          }}
                        >
                          {!input.options?.some((o) => o.value === lane.value) && <option value={lane.value}>{lane.label}</option>}
                          {input.options?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                        </NativeSelect>
                      )}
                    </article>
                  );
                })}
              </section>
            );
          })}
        </div>
      )}
      {!complete && (
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span role="status" className="tabular-nums">{data.rows.length.toLocaleString()} of {data.total.toLocaleString()} loaded</span>
          {query.hasNextPage && (
            <Button size="xs" variant="outline" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
              {query.isFetchingNextPage ? "Loading" : query.isFetchNextPageError ? "Try again" : "Load more"}
            </Button>
          )}
        </div>
      )}
    </section>
  );
}
