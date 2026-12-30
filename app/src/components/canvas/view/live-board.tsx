"use client";

import { useState } from "react";
import { ListX } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { NativeSelect } from "@/components/ui/native-select";
import { formatCell } from "@/lib/views/format";
import { refKey } from "@/lib/views/record";
import type { ViewColumn } from "@/lib/views/types";
import { cn } from "@/lib/utils";
import { BlockError, BlockHeading } from "./block-state";
import { editInput, isRecord, nameFrom, offered, useCellSave, type LiveBlockProps } from "./live-table";
import { ViewToolbar } from "./toolbar";
import { useViewQuery } from "./use-view-data";

/** Records in lanes, one for each value of a field. */
export function LiveBoard({ block, onChange, onOpen, openKey }: LiveBlockProps) {
  const source = block.source!;
  const params = source.params ?? {};
  const query = useViewQuery(source.name, params);
  const saveCell = useCellSave();
  const [error, setError] = useState<string | null>(null);

  const data = query.data?.source === source.name ? query.data : undefined;
  if (query.isError) return <BlockError error={query.error} onRetry={() => void query.refetch()} />;
  if (!data) return <div aria-busy="true"><ListSkeleton testId="view-skeleton" label="Loading the list" rows={5} /></div>;

  const split =
    data.columns.find((c) => c.key === block.props?.split) ??
    data.columns.find((c) => c.key === "status" && c.options) ??
    data.columns.find((c) => c.options);
  if (!split) return <EmptyState title="This cannot be shown as a board" description="Ask for a table instead." />;
  const nameOf = nameFrom(data);
  const actions = offered(block, data.actions);
  const details = ((block.props?.columns as string[] | undefined) ?? data.defaultColumns)
    .map((key) => data.columns.find((c) => c.key === key))
    .filter((c): c is ViewColumn => !!c && c.key !== data.titleField && c.key !== split.key);
  const known = new Set(split.options!.map((o) => o.value));
  const lanes = [
    ...split.options!,
    ...(data.rows.some((r) => !known.has(String(r.cells[split.key] ?? ""))) ? [{ value: "", label: "Not set" }] : []),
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
            const cards = data.rows.filter((r) => {
              const value = String(r.cells[split.key] ?? "");
              return lane.value === "" ? !known.has(value) : value === lane.value;
            });
            return (
              <section key={lane.value} aria-label={lane.label} className="flex w-60 shrink-0 flex-col gap-2">
                <h4 className="text-xs font-medium text-muted-foreground">
                  {lane.label} <span className="tabular-nums">{cards.length}</span>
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
      {data.total > data.rows.length && (
        <p className="text-xs text-muted-foreground">
          Showing {data.rows.length} of {data.total.toLocaleString()}. Search or filter to see the rest.
        </p>
      )}
    </section>
  );
}
