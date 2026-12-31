"use client";

import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import type { CompanyRecord, PersonRecord, SaveOutcome } from "@/lib/records/api";

export type FormValues = Record<string, string | boolean>;

export interface FieldSpec {
  name: string;
  label: string;
  type?: "text" | "email" | "tel" | "number" | "date" | "textarea" | "checkbox";
  /** What to say when it is left empty; a field without this may be empty. */
  required?: string;
}

const TEXTAREA =
  "min-h-24 w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm outline-none " +
  "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 aria-invalid:border-destructive";

function changed(fields: FieldSpec[], from: FormValues, to: FormValues): FormValues {
  return Object.fromEntries(fields.filter((f) => from[f.name] !== to[f.name]).map((f) => [f.name, to[f.name]]));
}

/**
 * Every form on the Records screen: a dialog that keeps what was typed until it
 * is saved or cancelled on purpose. A click outside does not throw a draft away.
 *
 * With `valuesOf` it is an edit. Only the fields that changed are sent, with
 * the version they were changed from, and a record someone else saved meanwhile
 * comes back to be compared instead of being overwritten.
 */
export function RecordForm({
  title,
  description,
  submitLabel,
  fields,
  initial,
  expected = null,
  valuesOf,
  save,
  onSaved,
  onClose,
  children,
  ready = true,
}: {
  title: string;
  description?: string;
  submitLabel: string;
  fields: FieldSpec[];
  initial: FormValues;
  expected?: string | null;
  valuesOf?: (current: PersonRecord | CompanyRecord) => FormValues;
  save: (values: FormValues, expected: string | null) => Promise<SaveOutcome>;
  onSaved: (id: string) => void;
  onClose: () => void;
  /** Anything the fields cannot say, drawn above them. */
  children?: ReactNode;
  ready?: boolean;
}) {
  const formId = useId();
  const formRef = useRef<HTMLFormElement>(null);
  const [start, setStart] = useState(initial);
  const [values, setValues] = useState(initial);
  const [version, setVersion] = useState(expected);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [message, setMessage] = useState<string | null>(null);
  const [conflict, setConflict] = useState<FormValues | null>(null);
  const [busy, setBusy] = useState(false);
  const dirty = Object.keys(changed(fields, start, values)).length > 0;

  useEffect(() => {
    if (Object.keys(errors).length) {
      formRef.current?.querySelector<HTMLElement>("[aria-invalid=true]")?.focus();
    }
  }, [errors]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const missing = Object.fromEntries(
      fields.filter((f) => f.required && !String(values[f.name] ?? "").trim()).map((f) => [f.name, f.required!]),
    );
    setErrors(missing);
    setMessage(null);
    if (Object.keys(missing).length) return;
    const toSend = valuesOf ? changed(fields, start, values) : values;
    if (valuesOf && !Object.keys(toSend).length) return onClose();
    setBusy(true);
    const outcome = await save(toSend, version);
    setBusy(false);
    if (outcome.ok) return onSaved(outcome.id);
    if (outcome.current && valuesOf) {
      setConflict(valuesOf(outcome.current));
      setVersion(outcome.current.updatedAt);
      return;
    }
    const known = Object.fromEntries(
      Object.entries(outcome.fields ?? {}).filter(([name]) => fields.some((f) => f.name === name)),
    );
    setErrors(known);
    if (!Object.keys(known).length) setMessage(outcome.message);
  }

  const theirs = conflict ? fields.filter((f) => conflict[f.name] !== start[f.name]) : [];

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent
        className="max-h-[90dvh] overflow-y-auto"
        onInteractOutside={(e) => dirty && e.preventDefault()}
        onEscapeKeyDown={(e) => dirty && e.preventDefault()}
        {...(description ? {} : { "aria-describedby": undefined })}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          {description && <DialogDescription>{description}</DialogDescription>}
        </DialogHeader>
        <form ref={formRef} id={formId} onSubmit={(e) => void submit(e)} noValidate className="space-y-3">
          {conflict && (
            <div role="alert" className="space-y-2 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
              <p>Someone else changed this record while you were editing. Your changes are still here.</p>
              {theirs.map((f) => (
                <p key={f.name}>
                  {typeof conflict[f.name] === "boolean"
                    ? `${f.label} is now ${conflict[f.name] ? "on" : "off"}.`
                    : `${f.label} is now ${conflict[f.name] || "empty"}.`}
                </p>
              ))}
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  setStart(conflict);
                  setValues(conflict);
                  setConflict(null);
                }}
              >
                Discard mine and use the current version
              </Button>
            </div>
          )}
          {children}
          {fields.map((f, i) => {
            const id = `${formId}-${f.name}`;
            const error = errors[f.name];
            const common = {
              id,
              autoFocus: i === 0,
              "aria-invalid": error ? true : undefined,
              "aria-describedby": error ? `${id}-error` : undefined,
            };
            const set = (value: string | boolean) => setValues((prev) => ({ ...prev, [f.name]: value }));
            return (
              <div key={f.name} className={f.type === "checkbox" ? "flex items-center gap-2" : "space-y-1"}>
                {f.type === "checkbox" && (
                  <input
                    {...common}
                    type="checkbox"
                    checked={Boolean(values[f.name])}
                    onChange={(e) => set(e.target.checked)}
                  />
                )}
                <label htmlFor={id} className="text-sm">
                  {f.label}
                </label>
                {f.type === "textarea" ? (
                  <textarea
                    {...common}
                    className={TEXTAREA}
                    value={String(values[f.name] ?? "")}
                    onChange={(e) => set(e.target.value)}
                  />
                ) : (
                  f.type !== "checkbox" && (
                    <Input
                      {...common}
                      type={f.type ?? "text"}
                      min={f.type === "number" ? 0 : undefined}
                      value={String(values[f.name] ?? "")}
                      onChange={(e) => set(e.target.value)}
                    />
                  )
                )}
                {error && (
                  <p id={`${id}-error`} className="text-xs text-destructive">
                    {error}
                  </p>
                )}
              </div>
            );
          })}
          {message && (
            <p role="alert" className="text-sm text-destructive">
              {message}
            </p>
          )}
        </form>
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form={formId} disabled={busy || !ready}>
            {busy && <Loader2 aria-hidden className="animate-spin" />}
            {conflict ? "Save my changes" : submitLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
