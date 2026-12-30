"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  DecisionRefused,
  assignDecision,
  fetchPeople,
  partyName,
  type Decision,
  type OwnerChange,
  type Party,
} from "@/lib/inbox/decisions";
import { absoluteTime, relativeTime } from "@/lib/inbox/pending";
import { useAppQueryClient } from "@/lib/query/query-client";

const valueOf = (party: Party | null) =>
  party?.userId ? `user:${party.userId}` : party?.role ? `role:${party.role}` : "";
function partyOf(value: string): Party | null {
  const [type, id] = value.split(":");
  return type === "user" ? { userId: id } : id ? { role: id } : null;
}
/** An instant as a `datetime-local` value, in the reader's own time. */
function localValue(iso: string | null): string {
  const at = new Date(iso ?? "");
  if (Number.isNaN(at.getTime())) return "";
  return new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

/** Whose it is, who steps in, and by when; an operator can change all three. */
export function DecisionOwner({
  decision,
  canEdit,
  onSaved,
  onStale,
}: {
  decision: Decision;
  canEdit: boolean;
  onSaved: (d: Decision) => void;
  /** Refused because the item moved on: say why, and read it again. */
  onStale: (why: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  if (editing)
    return (
      <OwnerForm
        decision={decision}
        onStale={(why) => {
          setEditing(false);
          onStale(why);
        }}
        onClose={() => setEditing(false)}
        onSaved={(d) => {
          setEditing(false);
          onSaved(d);
        }}
      />
    );
  return (
    <div className="flex items-start gap-2">
      <dl className="grid flex-1 grid-cols-[4.5rem_1fr] gap-x-2 gap-y-1 text-xs">
        <dt className="text-muted-foreground">Owner</dt>
        <dd data-testid="decision-owner">{partyName(decision.owner)}</dd>
        <dt className="text-muted-foreground">Backup</dt>
        <dd data-testid="decision-backup">{partyName(decision.backup)}</dd>
        {decision.dueAt && (
          <>
            <dt className="text-muted-foreground">Due</dt>
            <dd data-testid="decision-due" title={absoluteTime(decision.dueAt)}>
              {relativeTime(decision.dueAt)}
            </dd>
          </>
        )}
      </dl>
      {canEdit && (
        <Button size="xs" variant="outline" data-testid="decision-edit-owner" onClick={() => setEditing(true)}>
          Change
        </Button>
      )}
    </div>
  );
}

function OwnerForm({
  decision,
  onSaved,
  onClose,
  onStale,
}: {
  decision: Decision;
  onSaved: (d: Decision) => void;
  onClose: () => void;
  onStale: (why: string) => void;
}) {
  const client = useAppQueryClient();
  const people = useQuery(
    { queryKey: ["inbox", "decisions", "people"], queryFn: ({ signal }) => fetchPeople(signal), staleTime: 60_000 },
    client,
  );
  const was = { owner: valueOf(decision.owner), backup: valueOf(decision.backup), due: localValue(decision.dueAt) };
  const [form, setForm] = useState(was);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function save() {
    // Only what was changed is sent, so the rest keeps following its default.
    const change: OwnerChange = {
      ...(form.owner !== was.owner ? { owner: partyOf(form.owner) } : {}),
      ...(form.backup !== was.backup ? { backup: partyOf(form.backup) } : {}),
      ...(form.due !== was.due ? { dueAt: form.due ? new Date(form.due).toISOString() : null } : {}),
    };
    if (Object.keys(change).length === 0) return onClose();
    setBusy(true);
    setProblem(null);
    try {
      onSaved(await assignDecision(decision, change));
    } catch (err) {
      const why = err instanceof Error ? err.message : "That could not be saved. Try again.";
      // The reload replaces this form with what is there now, so the reason is
      // said outside it. Any other refusal keeps what was chosen.
      if (err instanceof DecisionRefused && err.status === 409) onStale(why);
      else setProblem(why);
    } finally {
      setBusy(false);
    }
  }

  const known = people.data ?? [];
  const current = (party: Party | null) =>
    party?.userId && !known.some((p) => p.userId === party.userId) ? party : null;
  const choices = (party: Party | null) => {
    const missing = current(party);
    return (
      <>
        <option value="role:admin">Administrators</option>
        <option value="role:owner">Owner</option>
        {missing && <option value={valueOf(missing)}>{partyName(missing)}</option>}
        {known.map((p) => (
          <option key={p.userId} value={`user:${p.userId}`}>
            {p.name}
          </option>
        ))}
      </>
    );
  };

  return (
    <form
      className="flex flex-col gap-2 rounded-lg border border-border p-3 text-xs"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <label className="flex flex-col gap-1">
        Owner
        <NativeSelect value={form.owner} onChange={(e) => setForm({ ...form, owner: e.target.value })} className="w-full">
          {choices(decision.owner)}
        </NativeSelect>
      </label>
      <label className="flex flex-col gap-1">
        Backup
        <NativeSelect value={form.backup} onChange={(e) => setForm({ ...form, backup: e.target.value })} className="w-full">
          {choices(decision.backup)}
        </NativeSelect>
      </label>
      <label className="flex flex-col gap-1">
        Due
        <Input type="datetime-local" value={form.due} onChange={(e) => setForm({ ...form, due: e.target.value })} />
      </label>
      {people.isError && <p className="text-muted-foreground">The list of people could not be read. Roles still work.</p>}
      {problem && (
        <p role="alert" className="text-destructive">
          {problem}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button type="button" size="xs" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" size="xs" disabled={busy}>
          Save
        </Button>
      </div>
    </form>
  );
}
