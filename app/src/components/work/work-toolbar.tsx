import type { ReactNode } from "react";
import { AlertTriangle, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";

/** The one row of controls above every list in Work: search, filters, then actions. */
export function WorkToolbar({
  search,
  onSearch,
  searchLabel,
  children,
  actions,
}: {
  search: string;
  onSearch: (value: string) => void;
  searchLabel: string;
  /** Filters. */
  children?: ReactNode;
  /** Views and buttons, at the far end. */
  actions?: ReactNode;
}) {
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-2 px-4 py-3" role="group" aria-label="Search and filters">
      <span className="relative w-full sm:w-56">
        <Search aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          type="search"
          aria-label={searchLabel}
          placeholder={searchLabel}
          value={search}
          onChange={(e) => onSearch(e.target.value)}
          className="h-8 pl-8"
        />
      </span>
      {children}
      {actions && <div className="flex flex-wrap items-center gap-2 sm:ml-auto">{actions}</div>}
    </div>
  );
}

export function FilterSelect({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: ReadonlyArray<{ value: string; label: string }>;
}) {
  return (
    <NativeSelect aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </NativeSelect>
  );
}

/** A filter that is on or off. */
export function FilterToggle({ label, on, onChange }: { label: string; on: boolean; onChange: (on: boolean) => void }) {
  return (
    <Button
      type="button"
      size="sm"
      variant="outline"
      aria-pressed={on}
      onClick={() => onChange(!on)}
      className={on ? "border-primary/40 bg-primary/10 text-primary hover:bg-primary/15 hover:text-primary" : ""}
    >
      {label}
    </Button>
  );
}

/** A list that could not be read: says so, and how to try again. */
export function WorkError({ what, onRetry }: { what: string; onRetry: () => void }) {
  return (
    <div
      role="alert"
      data-testid="work-error"
      className="mx-4 flex flex-wrap items-center gap-2 rounded-md border border-destructive/25 bg-destructive/10 px-3 py-2 text-sm text-destructive"
    >
      <AlertTriangle aria-hidden className="size-4 shrink-0" />
      <span className="min-w-0 flex-1">{what} could not be loaded. Nothing has been changed.</span>
      <Button type="button" size="xs" variant="outline" onClick={onRetry}>
        Try again
      </Button>
    </div>
  );
}
