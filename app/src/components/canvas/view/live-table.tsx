"use client";

import { useEffect, useState } from "react";
import { ArrowDown, ArrowUp, ListX, X } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { Button } from "@/components/ui/button";
import { NativeSelect } from "@/components/ui/native-select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatCell } from "@/lib/views/format";
import { refKey } from "@/lib/views/record";
import type { CellValue, QueryParams, QueryResult, RecordRef, ViewAction, ViewBlock, ViewColumn, ViewRow } from "@/lib/views/types";
import type { BlockChange } from "@/lib/views/edits";
import { cn } from "@/lib/utils";
import { ActionDialog, fits, needsForm, useRunAction, type ActionResult, type RecordRow } from "./action-form";
import { BlockError, BlockHeading } from "./block-state";
import { CellText, EditableCell } from "./cell";
import { ViewToolbar } from "./toolbar";
import { useViewQuery } from "./use-view-data";

/** Below this width a row stacks its fields under its name. */
const STACK_BELOW = 520;
const PAGE = 50;

export interface LiveBlockProps {
  block: ViewBlock;
  /** The width the block has to draw in. */
  width: number;
  onChange: (change: BlockChange) => void;
  onOpen: (ref: RecordRef) => void;
  openKey: string | null;
  onSelect: (refs: RecordRef[]) => void;
}

/** The actions this block offers: the server's, less any the view leaves out. */
export const offered = (block: Pick<ViewBlock, "actions">, actions: ViewAction[]): ViewAction[] =>
  actions.filter((a) => a.id !== "open" && (!block.actions || block.actions.includes(a.id)));

export const isRecord = (row: ViewRow): row is RecordRow => row.ref !== null;

export const nameFrom = (data: QueryResult) => {
  const column = data.columns.find((c) => c.key === data.titleField);
  return (row: ViewRow): string => formatCell(column, row.cells[data.titleField]) || "Untitled";
};

/** Saves one cell through the action the server names for it. */
export function useCellSave() {
  const run = useRunAction();
  return async (column: ViewColumn, row: RecordRow, value: CellValue): Promise<string | null> => {
    if (!column.edit) return "This cannot be changed here.";
    const result = await run(column.edit.action, [row], { [column.edit.input]: value });
    return result.failed[0]?.message ?? null;
  };
}

/** The form field behind an editable column, when this view offers its action. */
export function editInput(column: ViewColumn, actions: ViewAction[], row: ViewRow) {
  const action = column.edit && actions.find((a) => a.id === column.edit?.action);
  return action && fits(action, row) ? action.input.find((f) => f.key === column.edit?.input) : undefined;
}

export function LiveTable({ block, width, onChange, onOpen, openKey, onSelect }: LiveBlockProps) {
  const source = block.source!;
  const params: QueryParams = source.params ?? {};
  const query = useViewQuery(source.name, params);
  // The rows picked, as last seen: a pick stays while the person pages on.
  const [picked, setPicked] = useState<Map<string, RecordRow>>(new Map());
  const [dialog, setDialog] = useState<ViewAction | null>(null);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);
  const [running, setRunning] = useState(false);
  const saveCell = useCellSave();
  const run = useRunAction();

  const data = query.data?.source === source.name ? query.data : undefined;
  const keys = [...picked.keys()].join(" ");
  useEffect(() => {
    onSelect([...picked.values()].map((row) => row.ref));
    // Reports when the pick changes, not when its rows are read again.
  }, [keys]); // eslint-disable-line react-hooks/exhaustive-deps

  const title = typeof block.props?.title === "string" ? block.props.title : undefined;
  if (query.isError) {
    return (
      <section className="flex flex-col gap-2">
        <BlockHeading title={title} />
        <BlockError error={query.error} onRetry={() => void query.refetch()} />
      </section>
    );
  }
  if (!data) {
    return (
      <section className="flex flex-col gap-2" aria-busy="true" data-testid="view-loading-rows">
        <BlockHeading title={title} />
        <ListSkeleton testId="view-skeleton" label="Loading the list" rows={5} />
      </section>
    );
  }

  const wanted = (block.props?.columns as string[] | undefined) ?? data.defaultColumns;
  const byKey = new Map(data.columns.map((c) => [c.key, c]));
  const shown = wanted.map((k) => byKey.get(k)).filter((c): c is ViewColumn => c !== undefined);
  const titleColumn = byKey.get(data.titleField);
  const lead = shown.find((c) => c.key === data.titleField) ?? shown[0] ?? titleColumn;
  const stacked = width > 0 && width < STACK_BELOW;
  const drawn = stacked && lead ? [lead] : shown;
  const beneath = stacked ? shown.filter((c) => c !== lead) : [];
  const actions = offered(block, data.actions);
  const nameOf = nameFrom(data);
  const rows = data.rows;
  const latest = new Map(rows.filter(isRecord).map((row) => [refKey(row.ref), row]));
  const selected = [...picked].map(([key, row]) => latest.get(key) ?? row);
  const bulk = actions.filter((a) => selected.length > 0 && selected.every((row) => fits(a, row)));
  const sort = params.sort?.[0];
  const offset = params.offset ?? 0;
  const limit = params.limit ?? PAGE;
  const narrowed = (params.filters?.length ?? 0) > 0 || Boolean(params.search);
  const selectable = rows.some(isRecord);
  const allPicked = latest.size > 0 && [...latest.keys()].every((key) => picked.has(key));

  const setParams = (next: QueryParams) => onChange({ params: next });
  const sortBy = (key: string) =>
    setParams({
      ...params,
      sort: [{ field: key, dir: sort?.field === key && sort.dir === "asc" ? "desc" : "asc" }],
      offset: 0,
    });
  const pick = (entries: [string, RecordRow][], on: boolean) => {
    setNotice(null);
    setPicked((all) => {
      const next = new Map(all);
      for (const [key, row] of entries) {
        if (on) next.set(key, row);
        else next.delete(key);
      }
      return next;
    });
  };
  const finish = (result: ActionResult) => {
    // What is done leaves the selection; what failed stays, to be looked at.
    pick(result.done.map((row) => [refKey(row.ref), row]), false);
    const failed = result.failed.length;
    if (failed > 0) {
      const first = result.failed[0];
      setNotice({
        bad: true,
        text: `${result.done.length ? `${result.done.length} done. ` : ""}${failed === 1 ? `${nameOf(first.row)} was not changed` : `${failed} were not changed`}: ${first.message}`,
      });
    } else {
      setNotice({ bad: false, text: result.done.length > 1 ? `${result.done.length} records updated` : result.message });
    }
  };
  const start = async (action: ViewAction) => {
    if (needsForm(action)) return setDialog(action);
    setRunning(true);
    const result = await run(action.id, selected, {});
    setRunning(false);
    finish(result);
  };

  const cell = (column: ViewColumn, row: ViewRow) => {
    const text = <CellText column={column} value={row.cells[column.key]} />;
    const body =
      column === lead && isRecord(row) ? (
        <button
          type="button"
          className="max-w-full truncate rounded-sm text-left font-medium text-foreground underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-ring"
          onClick={() => onOpen(row.ref)}
        >
          {formatCell(column, row.cells[column.key]) || "Untitled"}
        </button>
      ) : (
        text
      );
    const input = isRecord(row) ? editInput(column, actions, row) : undefined;
    return input && isRecord(row) ? (
      <EditableCell column={column} value={row.cells[column.key]} input={input} onSave={(value) => saveCell(column, row, value)}>
        {body}
      </EditableCell>
    ) : (
      body
    );
  };

  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="live-table" aria-label={title ?? source.name}>
      <BlockHeading title={title} />
      <ViewToolbar
        label={title ?? source.name}
        columns={data.columns}
        shown={shown.map((c) => c.key)}
        params={params}
        onParams={setParams}
        onColumns={(columns) => onChange({ columns })}
      />
      {stacked && (
        <NativeSelect
          aria-label="Sort by"
          wrapperClassName="self-start"
          value={sort ? `${sort.field} ${sort.dir}` : ""}
          onChange={(e) => {
            const [field, dir] = e.target.value.split(" ");
            setParams({ ...params, sort: field ? [{ field, dir: dir as "asc" | "desc" }] : [], offset: 0 });
          }}
        >
          <option value="">Usual order</option>
          {data.columns.filter((c) => c.sortable).flatMap((c) => [
            <option key={`${c.key} asc`} value={`${c.key} asc`}>{c.label}, first to last</option>,
            <option key={`${c.key} desc`} value={`${c.key} desc`}>{c.label}, last to first</option>,
          ])}
        </NativeSelect>
      )}
      {selected.length > 0 && (
        <div
          role="group"
          aria-label="Selected records"
          className="sticky top-0 z-10 flex flex-wrap items-center gap-2 rounded-md border border-border bg-accent px-3 py-2 text-sm"
          data-testid="selection-bar"
        >
          <span className="font-medium">{selected.length} selected</span>
          {bulk.map((action) => (
            <Button
              key={action.id}
              size="sm"
              variant={action.style === "destructive" ? "destructive" : action.style === "primary" ? "default" : "outline"}
              disabled={running}
              onClick={() => void start(action)}
            >
              {action.label}
            </Button>
          ))}
          <span className="text-xs text-muted-foreground">The assistant can see your selection</span>
          <Button size="icon-xs" variant="ghost" className="ml-auto" aria-label="Clear selection" onClick={() => setPicked(new Map())}>
            <X aria-hidden />
          </Button>
        </div>
      )}
      <p
        role={notice?.bad ? "alert" : "status"}
        className={cn("text-sm", notice?.bad ? "text-destructive" : "text-muted-foreground", !notice && "sr-only")}
      >
        {notice?.text}
      </p>
      {rows.length === 0 ? (
        narrowed || offset > 0 ? (
          <EmptyState
            testId="view-empty"
            icon={ListX}
            title={offset > 0 ? "Nothing on this page" : "Nothing matches"}
            description={offset > 0 ? "The list is shorter now." : "Try fewer filters or another search."}
            action={{
              label: offset > 0 ? "Back to the first page" : "Clear filters",
              onClick: () => setParams(offset > 0 ? { ...params, offset: 0 } : { ...params, filters: [], search: "", offset: 0 }),
            }}
          />
        ) : (
          <EmptyState testId="view-empty" icon={ListX} title="Nothing here yet" description="Ask the assistant to add the first one." />
        )
      ) : (
        <div className={cn("rounded-md border border-border transition-opacity", query.isPlaceholderData && "opacity-60")} aria-busy={query.isFetching}>
          <Table className={stacked ? "table-fixed" : undefined}>
            <TableHeader>
              <TableRow>
                {selectable && (
                  <TableHead className="w-10">
                    <input
                      type="checkbox"
                      className="size-4 align-middle accent-primary"
                      aria-label="Select every row on this page"
                      checked={allPicked}
                      onChange={() => pick([...latest], !allPicked)}
                    />
                  </TableHead>
                )}
                {drawn.map((column) => {
                  const dir = sort?.field === column.key ? sort.dir : null;
                  const Arrow = dir === "desc" ? ArrowDown : ArrowUp;
                  return (
                    <TableHead key={column.key} aria-sort={dir ? (dir === "asc" ? "ascending" : "descending") : undefined}>
                      {column.sortable ? (
                        <button
                          type="button"
                          className="inline-flex items-center gap-1 rounded-sm hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                          onClick={() => sortBy(column.key)}
                        >
                          {column.label}
                          {dir && <Arrow aria-hidden className="size-3" />}
                        </button>
                      ) : (
                        column.label
                      )}
                    </TableHead>
                  );
                })}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row, i) => {
                const key = row.ref ? refKey(row.ref) : String(i);
                const on = picked.has(key);
                return (
                  <TableRow
                    key={key}
                    data-state={on || key === openKey ? "selected" : undefined}
                    aria-selected={selectable ? on : undefined}
                    className={isRecord(row) ? "cursor-pointer" : undefined}
                    onClick={(e) => {
                      if (isRecord(row) && !(e.target as Element).closest("button, input, select, textarea, form, a, label")) onOpen(row.ref);
                    }}
                  >
                    {selectable && (
                      <TableCell className="w-10 align-top">
                        {isRecord(row) && (
                          <input
                            type="checkbox"
                            className="size-4 align-middle accent-primary"
                            aria-label={`Select ${nameOf(row)}`}
                            checked={on}
                            onChange={() => pick([[key, row]], !on)}
                          />
                        )}
                      </TableCell>
                    )}
                    {drawn.map((column) => (
                      <TableCell key={column.key} className={cn("align-top", stacked ? "whitespace-normal" : "max-w-72 truncate")}>
                        {cell(column, row)}
                        {stacked && beneath.length > 0 && (
                          <dl className="mt-1 flex flex-col gap-0.5 text-xs">
                            {beneath
                              .filter((c) => formatCell(c, row.cells[c.key]))
                              .map((c) => (
                                <div key={c.key} className="flex gap-2">
                                  <dt className="shrink-0 text-muted-foreground">{c.label}</dt>
                                  <dd className="min-w-0 truncate">{formatCell(c, row.cells[c.key])}</dd>
                                </div>
                              ))}
                          </dl>
                        )}
                      </TableCell>
                    ))}
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      {(data.total > rows.length || offset > 0) && rows.length > 0 && (
        <nav aria-label="Pages" className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span className="tabular-nums">
            {offset + 1} to {offset + rows.length} of {data.total.toLocaleString()}
          </span>
          <span className="flex gap-2">
            <Button size="xs" variant="outline" disabled={offset === 0} onClick={() => setParams({ ...params, offset: Math.max(0, offset - limit) })}>
              Previous
            </Button>
            <Button size="xs" variant="outline" disabled={offset + rows.length >= data.total} onClick={() => setParams({ ...params, offset: offset + limit })}>
              Next
            </Button>
          </span>
        </nav>
      )}
      {dialog && (
        <ActionDialog
          action={dialog}
          rows={selected}
          nameOf={nameOf}
          onClose={() => setDialog(null)}
          onDone={(result) => {
            setDialog(null);
            finish(result);
          }}
        />
      )}
    </section>
  );
}
