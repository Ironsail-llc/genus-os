"use client";

import { useRef, useState } from "react";
import { Check, Pencil, X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatCell } from "@/lib/views/format";
import type { ActionInput, CellValue, ViewColumn } from "@/lib/views/types";
import { InputField, toInput, toValue } from "./input-field";

export function CellText({ column, value }: { column: ViewColumn; value: CellValue | undefined }) {
  const text = formatCell(column, value);
  if (!text) return <span className="text-muted-foreground" aria-label="Empty">–</span>;
  if (column.type === "badge") return <Badge variant="secondary">{text}</Badge>;
  return <>{text}</>;
}

/**
 * A cell this person may change where it stands. Enter or the tick saves,
 * Escape or the cross puts it back. The server has the last word: what it
 * refuses is said here and the old value stays.
 */
export function EditableCell({
  column,
  value,
  input,
  onSave,
  children,
}: {
  column: ViewColumn;
  value: CellValue | undefined;
  input: ActionInput;
  onSave: (value: CellValue) => Promise<string | null>;
  children: React.ReactNode;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pencil = useRef<HTMLButtonElement>(null);

  const close = () => {
    setDraft(null);
    setError(null);
    requestAnimationFrame(() => pencil.current?.focus());
  };
  const save = async () => {
    if (draft === null || saving) return;
    if (draft === toInput(input, value)) return close();
    setSaving(true);
    const refused = await onSave(toValue(input, draft));
    setSaving(false);
    if (refused) setError(refused);
    else close();
  };

  if (draft === null) {
    return (
      <span className="group/cell flex min-w-0 items-center gap-1">
        <span className="min-w-0 truncate">{children}</span>
        <Button
          ref={pencil}
          variant="ghost"
          size="icon-xs"
          aria-label={`Edit ${column.label.toLowerCase()}`}
          className="shrink-0 opacity-0 group-hover/cell:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100"
          onClick={() => setDraft(toInput(input, value))}
        >
          <Pencil aria-hidden />
        </Button>
      </span>
    );
  }
  return (
    <form
      className="flex flex-col gap-1"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          close();
        }
      }}
    >
      <span className="flex items-center gap-1">
        <InputField input={input} value={draft} onChange={setDraft} label={column.label} autoFocus compact disabled={saving} />
        <Button type="submit" variant="ghost" size="icon-xs" aria-label="Save" disabled={saving}>
          <Check aria-hidden />
        </Button>
        <Button type="button" variant="ghost" size="icon-xs" aria-label="Cancel" disabled={saving} onClick={close}>
          <X aria-hidden />
        </Button>
      </span>
      {error && (
        <span role="alert" className="text-xs text-destructive whitespace-normal">
          {error}
        </span>
      )}
    </form>
  );
}
