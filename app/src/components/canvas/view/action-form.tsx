"use client";

import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { runViewAction, ViewError } from "@/lib/views/api";
import { refKey } from "@/lib/views/record";
import type { RecordRef, ViewAction, ViewRow } from "@/lib/views/types";
import { InputField, toInput, toValue } from "./input-field";
import { useRefreshViews } from "./use-view-data";

/** A row an action can be taken on: a grouped row names no record. */
export type RecordRow = ViewRow & { ref: RecordRef };

export interface ActionResult {
  done: RecordRow[];
  failed: { row: RecordRow; message: string }[];
  message: string;
}

export const fits = (action: ViewAction, row: ViewRow): boolean =>
  !action.when || action.when.in.includes(String(row.cells[action.when.field] ?? ""));

export const needsForm = (action: ViewAction): boolean => action.input.length > 0 || action.confirm !== null;

/** Takes one action on each record in turn, then reads the lists again. */
export function useRunAction() {
  const refresh = useRefreshViews();
  return async (action: string, rows: RecordRow[], input: Record<string, unknown>): Promise<ActionResult> => {
    const result: ActionResult = { done: [], failed: [], message: "" };
    for (const row of rows) {
      try {
        const answer = await runViewAction(action, row.ref, input, row.rev);
        result.done.push(row);
        result.message = answer.message;
      } catch (err) {
        const message = err instanceof ViewError ? err.message : "Something went wrong. Try again.";
        result.failed.push({ row, message });
      }
    }
    await refresh();
    return result;
  };
}

/**
 * An action's own form. Fields, words and the confirmation come from the
 * server. With one record it starts from what is there and sends what changed;
 * with several it sends only what was filled in.
 */
export function ActionForm({
  action,
  rows,
  nameOf,
  onDone,
  onCancel,
}: {
  action: ViewAction;
  rows: RecordRow[];
  nameOf: (row: ViewRow) => string;
  onDone: (result: ActionResult) => void;
  onCancel?: () => void;
}) {
  const id = useId();
  const run = useRunAction();
  const [initial] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      action.input.map((f) => [f.key, rows.length === 1 && f.key in rows[0].cells ? toInput(f, rows[0].cells[f.key]) : ""]),
    ),
  );
  const [values, setValues] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<ActionResult["failed"]>([]);
  // A retry goes only to the records still waiting, as they are by then.
  const [waiting, setWaiting] = useState<Set<string> | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const changed = action.input.filter((f) => values[f.key] !== initial[f.key]);
    setBusy(true);
    const result = await run(
      action.id,
      waiting ? rows.filter((row) => waiting.has(refKey(row.ref))) : rows,
      Object.fromEntries(changed.map((f) => [f.key, toValue(f, values[f.key])])),
    );
    setBusy(false);
    setFailed(result.failed);
    if (result.failed.length === 0) onDone(result);
    else setWaiting(new Set(result.failed.map((f) => refKey(f.row.ref))));
  };

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3" data-testid="action-form">
      {action.input.map((field, i) => (
        <div key={field.key} className="flex flex-col gap-1">
          <label htmlFor={`${id}-${field.key}`} className="text-sm text-muted-foreground">
            {field.label}
            {field.required && <span className="text-xs"> (required)</span>}
          </label>
          <InputField
            id={`${id}-${field.key}`}
            input={field}
            value={values[field.key]}
            onChange={(value) => setValues((all) => ({ ...all, [field.key]: value }))}
            autoFocus={i === 0 && onCancel !== undefined}
            disabled={busy}
            blank={initial[field.key] === "" && !field.required ? "No change" : undefined}
          />
        </div>
      ))}
      {failed.length > 0 && (
        <div role="alert" className="rounded-md border border-destructive/25 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {rows.length > 1 && <p>{failed.length === 1 ? "1 was not changed" : `${failed.length} were not changed`}</p>}
          <ul>
            {failed.slice(0, 5).map(({ row, message }) => (
              <li key={refKey(row.ref)}>{rows.length > 1 ? `${nameOf(row)}: ${message}` : message}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        {onCancel && (
          <Button type="button" variant="outline" size="sm" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
        )}
        <Button type="submit" size="sm" variant={action.style === "destructive" ? "destructive" : "default"} disabled={busy}>
          {busy ? "Working…" : (action.confirm?.button ?? (action.label === "Edit" ? "Save" : action.label))}
        </Button>
      </div>
    </form>
  );
}

export function ActionDialog({
  action,
  rows,
  nameOf,
  onClose,
  onDone,
}: {
  action: ViewAction;
  rows: RecordRow[];
  nameOf: (row: ViewRow) => string;
  onClose: () => void;
  onDone: (result: ActionResult) => void;
}) {
  const subject = rows.length === 1 ? nameOf(rows[0]) : `${rows.length} records`;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{action.confirm && rows.length === 1 ? action.confirm.title : `${action.label}: ${subject}`}</DialogTitle>
          <DialogDescription>
            {action.confirm ? `${subject}. ${action.confirm.body}` : rows.length > 1 ? "This applies to every record you selected." : subject}
          </DialogDescription>
        </DialogHeader>
        <ActionForm action={action} rows={rows} nameOf={nameOf} onDone={onDone} onCancel={onClose} />
      </DialogContent>
    </Dialog>
  );
}
