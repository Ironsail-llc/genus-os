"use client";

import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import type { ActionInput, CellValue } from "@/lib/views/types";
import { cn } from "@/lib/utils";

/** A record's value as a form field holds it. */
export function toInput(input: ActionInput, value: CellValue | undefined): string {
  if (value === null || value === undefined) return "";
  if (input.type === "boolean") return value ? "yes" : "no";
  if (input.type === "date") return String(value).slice(0, 10);
  return String(value);
}

/** What a form field holds, as the server takes it. */
export function toValue(input: ActionInput, text: string): CellValue {
  if (input.type === "boolean") return text === "yes";
  if (input.type === "number") return text.trim() === "" ? null : Number(text);
  return text;
}

export function InputField({
  input,
  value,
  onChange,
  label = input.label,
  id,
  autoFocus,
  compact,
  disabled,
  /** The empty choice of a list or yes/no field, when several records are changed at once. */
  blank,
}: {
  input: ActionInput;
  value: string;
  onChange: (value: string) => void;
  label?: string;
  id?: string;
  autoFocus?: boolean;
  compact?: boolean;
  disabled?: boolean;
  blank?: string;
}) {
  const shared = {
    id,
    value,
    disabled,
    autoFocus,
    required: input.required,
    ...(id ? {} : { "aria-label": label }),
  };
  if (input.type === "select" || input.type === "boolean") {
    const options =
      input.type === "boolean" ? [{ value: "yes", label: "Yes" }, { value: "no", label: "No" }] : (input.options ?? []);
    const known = options.some((o) => o.value === value);
    return (
      <NativeSelect {...shared} onChange={(e) => onChange(e.target.value)}>
        {(blank !== undefined || !known) && (
          <option value={known ? "" : value}>{blank ?? (value || "Choose")}</option>
        )}
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </NativeSelect>
    );
  }
  if (input.multiline && !compact) {
    return (
      <textarea
        {...shared}
        rows={3}
        placeholder={input.hint}
        onChange={(e) => onChange(e.target.value)}
        className="w-full rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 md:text-sm"
      />
    );
  }
  return (
    <Input
      {...shared}
      type={input.type === "text" ? "text" : input.type}
      min={input.type === "number" ? 0 : undefined}
      step={input.type === "number" ? 1 : undefined}
      placeholder={input.hint}
      onChange={(e) => onChange(e.target.value)}
      className={cn(compact && "h-7 min-w-32 md:text-sm")}
    />
  );
}
