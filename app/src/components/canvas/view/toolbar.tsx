"use client";

import { useState } from "react";
import { Columns3, ListFilter, Search, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { filterText, opLabel, opsFor } from "@/lib/views/format";
import type { CellValue, FilterOp, QueryParams, ViewColumn, ViewFilter } from "@/lib/views/types";
import { Menu } from "./menu";
import { useSettled } from "./use-view-data";

const SEARCH_DELAY_MS = 300;

/** Search, filters and columns: the one toolbar every live list has. */
export function ViewToolbar({
  label,
  columns,
  shown,
  params,
  onParams,
  onColumns,
}: {
  label: string;
  columns: ViewColumn[];
  shown: string[];
  params: QueryParams;
  onParams: (params: QueryParams) => void;
  onColumns?: (columns: string[]) => void;
}) {
  const filters = params.filters ?? [];
  const search = params.search ?? "";
  const [text, setText] = useState(search);
  // The search that `text` started from: when the view's own search changes
  // (the assistant narrowed it), the box follows.
  const [from, setFrom] = useState(search);
  if (search !== from) {
    setFrom(search);
    setText(search);
  }
  useSettled(text, SEARCH_DELAY_MS, (value) => {
    if (value !== search) onParams({ ...params, search: value, offset: 0 });
  });

  const setFilters = (next: ViewFilter[]) => onParams({ ...params, filters: next, offset: 0 });

  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="view-toolbar">
      <span className="relative min-w-40 flex-1 @md:max-w-64">
        <Search aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          type="search"
          aria-label={`Search ${label.toLowerCase()}`}
          placeholder="Search"
          value={text}
          maxLength={200}
          onChange={(e) => setText(e.target.value)}
          className="h-8 pl-8"
        />
      </span>
      <FilterMenu columns={columns.filter((c) => c.filterable)} onAdd={(filter) => setFilters([...filters, filter])} />
      {onColumns && (
        <Menu
          label="Columns"
          trigger={
            <Button variant="outline" size="sm">
              <Columns3 aria-hidden /> Columns
            </Button>
          }
        >
          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1 font-medium">Columns</legend>
            {columns.map((column) => {
              const on = shown.includes(column.key);
              return (
                <label key={column.key} className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    className="size-4 accent-primary"
                    checked={on}
                    disabled={on && shown.length === 1}
                    onChange={() => onColumns(on ? shown.filter((k) => k !== column.key) : [...shown, column.key])}
                  />
                  {column.label}
                </label>
              );
            })}
          </fieldset>
        </Menu>
      )}
      {filters.length > 0 && (
        <ul className="flex w-full flex-wrap gap-1.5" aria-label="Filters">
          {filters.map((filter, i) => {
            const words = filterText(filter, columns);
            return (
              <li key={i} className="inline-flex items-center gap-1 rounded-md border border-border bg-secondary py-0.5 pl-2 pr-0.5 text-xs text-secondary-foreground">
                {words}
                <Button variant="ghost" size="icon-xs" aria-label={`Remove filter: ${words}`} onClick={() => setFilters(filters.filter((_, at) => at !== i))}>
                  <X aria-hidden />
                </Button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

function FilterMenu({ columns, onAdd }: { columns: ViewColumn[]; onAdd: (filter: ViewFilter) => void }) {
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState("");
  const [op, setOp] = useState<FilterOp | "">("");
  const [value, setValue] = useState("");
  const column = columns.find((c) => c.key === key) ?? columns[0];
  if (!column) return null;
  const ops = opsFor(column);
  const chosen = op && ops.includes(op) ? op : ops[0];
  const options =
    column.type === "boolean" ? [{ value: "yes", label: "Yes" }, { value: "no", label: "No" }] : column.options;
  const current = options ? (options.some((o) => o.value === value) ? value : options[0].value) : value;

  const add = (e: React.FormEvent) => {
    e.preventDefault();
    let typed: CellValue = current;
    if (chosen === "is_null") typed = true;
    else if (column.type === "boolean") typed = current === "yes";
    else if (column.type === "number") typed = Number(current);
    onAdd({ field: column.key, op: chosen, value: typed });
    setValue("");
    setOpen(false);
  };

  return (
    <Menu
      label="Add a filter"
      open={open}
      onOpenChange={setOpen}
      trigger={
        <Button variant="outline" size="sm">
          <ListFilter aria-hidden /> Filter
        </Button>
      }
    >
      <form onSubmit={add} className="flex flex-col gap-2">
        <NativeSelect aria-label="Field" wrapperClassName="w-full" className="w-full" value={column.key} onChange={(e) => { setKey(e.target.value); setValue(""); }}>
          {columns.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
        </NativeSelect>
        <NativeSelect aria-label="Condition" wrapperClassName="w-full" className="w-full" value={chosen} onChange={(e) => setOp(e.target.value as FilterOp)}>
          {ops.map((o) => <option key={o} value={o}>{opLabel(o, column)}</option>)}
        </NativeSelect>
        {chosen !== "is_null" &&
          (options ? (
            <NativeSelect aria-label="Value" wrapperClassName="w-full" className="w-full" value={current} onChange={(e) => setValue(e.target.value)}>
              {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </NativeSelect>
          ) : (
            <Input
              aria-label="Value"
              required
              type={column.type === "number" ? "number" : column.type === "date" ? "date" : "text"}
              step={column.type === "number" ? "any" : undefined}
              maxLength={500}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              className="h-8"
            />
          ))}
        <Button type="submit" size="sm">Add filter</Button>
      </form>
    </Menu>
  );
}
