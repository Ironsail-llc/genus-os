"use client";

import { useState, type ReactNode } from "react";
import { CalendarClock, Pause, Play, Rocket } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Who } from "@/components/views/automations/who";
import { TextState } from "@/components/views/automations/workflow-text";
import { cronIsValid, describeCron } from "@/lib/agents/manifests";
import {
  changeUrl,
  type WorkflowSchedule,
  type WorkflowState,
} from "@/lib/automations/workflow-state";
import { useRowActions } from "@/lib/bridge/row-actions";
import { absoluteTime, relativeTime } from "@/lib/inbox/pending";

/**
 * What an owner or admin can do to one workflow, under its row: pause it,
 * resume it, run it now and give it another schedule. Who did what and when is
 * written beside it. The bridge and the engine each decide again who may.
 */

/** What the form holds; `written_from` is the schedule that was in force when it was opened. */
type ScheduleEdit = { cron: string; timezone: string; written_from: string };

const inWords = (s: { cron: string; timezone: string }) => `${describeCron(s.cron)} (${s.timezone})`;

export function WorkflowControls({
  state,
  you,
  onChange,
  children,
}: {
  state: WorkflowState;
  /** The signed-in account, so that the row can say "by you". */
  you: string;
  /** Something may have changed: read the list and what is set again. */
  onChange: () => void;
  /** More buttons beside its own. */
  children?: ReactNode;
}) {
  const id = state.workflow_id;
  const { busyRow, rowErrors, rowNotes, setRowNote, act } = useRowActions();
  const [edit, setEdit] = useState<ScheduleEdit | null>(null);
  const busy = busyRow !== null;
  const { paused, resumed, waiting, schedule, text } = state;
  // The schedule to go back to is the one in the text in use.
  const edited = Boolean(text?.edited);

  const change = (method: string, action: string, note: string, body?: unknown) =>
    act(
      id,
      changeUrl(id, action),
      { method, ...(body ? { body: JSON.stringify(body) } : {}) },
      (answer) => {
        const run = answer as { status?: string; error_message?: string | null } | null;
        const failed = run?.error_message
          ? `The run failed: ${run.error_message}`
          : "The run failed. It is listed under Runs.";
        setRowNote(id, run?.status === "failed" ? failed : note);
        setEdit(null);
        onChange();
      },
      onChange
    );

  return (
    <div className="mt-2 flex flex-col gap-2 text-xs text-muted-foreground">
      {paused ? (
        <div
          data-testid={`workflow-paused-${id}`}
          className="flex flex-col gap-0.5 rounded-md border border-warning/30 bg-warning/5 p-2"
        >
          <span className="font-medium text-foreground">
            {paused.reason ? `Held: ${paused.reason}.` : <Who did="Paused" mark={paused} you={you} />}
          </span>
          <span>
            {text?.error && !paused.reason ? `Its text does not load: ${text.error.msg}. ` : ""}
            Nothing starts it until {text?.error ? "its text is put right" : "it is resumed"}.
            Events that arrive wait and run {text?.error ? "after that" : "once it is resumed"}.
            {schedule ? " A scheduled time that passes meanwhile is not made up." : ""}
          </span>
        </div>
      ) : null}

      <Waiting state={state} />
      {!paused && resumed ? <Who did="Resumed" mark={resumed} you={you} /> : null}
      {schedule ? (
        <Schedule schedule={schedule} edited={edited} paused={paused !== null} you={you} />
      ) : null}
      {text ? <TextState text={text} you={you} /> : null}

      <div className="flex flex-wrap items-center gap-1.5">
        {text?.error ? null : paused ? (
          <Button
            variant="outline"
            size="xs"
            disabled={busy}
            onClick={() =>
              void change(
                "POST",
                "resume",
                waiting?.count ? "Resumed. The waiting events run first." : "Resumed."
              )
            }
          >
            <Play aria-hidden />
            Resume
          </Button>
        ) : (
          <Button
            variant="outline"
            size="xs"
            disabled={busy}
            onClick={() =>
              void change("POST", "pause", "Paused. A run that is going now still finishes.")
            }
          >
            <Pause aria-hidden />
            Pause
          </Button>
        )}
        <Button
          variant="outline"
          size="xs"
          disabled={busy || paused !== null}
          onClick={() => void change("POST", "run", "Started. The run is listed under Runs.")}
        >
          <Rocket aria-hidden />
          Run now
        </Button>
        {schedule && !schedule.managed ? (
          <Button
            variant="ghost"
            size="xs"
            aria-expanded={edit !== null}
            onClick={() => {
              const { cron, timezone, stamp } = schedule;
              setEdit(edit ? null : { cron, timezone, written_from: stamp });
            }}
          >
            <CalendarClock aria-hidden />
            Schedule
          </Button>
        ) : null}
        {children}
      </div>

      {edit && schedule ? (
        <ScheduleForm
          id={id}
          edit={edit}
          edited={edited}
          busy={busy}
          onEdit={setEdit}
          onSave={() => void change("PUT", "schedule", "Schedule saved.", edit)}
          onShipped={
            schedule.set
              ? () =>
                  void change("DELETE", "schedule", `${backTo(edited)}.`, {
                    written_from: edit.written_from,
                  })
              : null
          }
        />
      ) : null}

      {rowNotes[id] ? <span aria-live="polite">{rowNotes[id]}</span> : null}
      {rowErrors[id] ? (
        <span role="alert" className="text-destructive">
          {rowErrors[id]}
        </span>
      ) : null}
    </div>
  );
}

function Waiting({ state: { workflow_id, paused, waiting } }: { state: WorkflowState }) {
  if (waiting && waiting.count === 0 && !paused) return null;
  return (
    <span data-testid={`workflow-waiting-${workflow_id}`} className="text-foreground">
      {waiting === null
        ? "How many events wait is not known right now."
        : `${waiting.count} waiting${waiting.since ? ` since ${absoluteTime(waiting.since)}` : ""}`}
    </span>
  );
}

function Schedule({
  schedule,
  edited,
  paused,
  you,
}: {
  schedule: WorkflowSchedule;
  /** The text in use is somebody's edit, not the shipped one. */
  edited: boolean;
  paused: boolean;
  you: string;
}) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-foreground">{inWords(schedule)}</span>
      {schedule.next_run && !paused ? (
        <span title={absoluteTime(schedule.next_run)}>
          Next run {relativeTime(schedule.next_run)}
        </span>
      ) : null}
      {schedule.set ? (
        <span>
          <Who did="Set" mark={schedule.set} you={you} />.{" "}
          {`${edited ? "In its text" : "Shipped with"}: ${inWords(schedule.shipped)}`}
        </span>
      ) : null}
      {schedule.managed ? <span>This schedule is set by the deployment.</span> : null}
    </div>
  );
}

/** The button that takes the schedule set here away, and what is said once it is. */
const backTo = (edited: boolean) =>
  edited ? "Back to the schedule in its text" : "Back to the shipped schedule";

function ScheduleForm({
  id,
  edit,
  edited,
  busy,
  onEdit,
  onSave,
  onShipped,
}: {
  id: string;
  edit: ScheduleEdit;
  edited: boolean;
  busy: boolean;
  onEdit: (edit: ScheduleEdit | null) => void;
  onSave: () => void;
  /** Go back to the schedule in the workflow's text; null when that is in force. */
  onShipped: (() => void) | null;
}) {
  const valid = cronIsValid(edit.cron) && edit.timezone.trim() !== "";
  return (
    <form
      className="flex flex-col gap-1.5 rounded-md border border-border bg-background p-2.5"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && !busy) onSave();
      }}
    >
      <label className="text-[11px] uppercase tracking-[0.08em]">
        Cron
        <Input
          className="mt-1"
          aria-label={`Cron expression for ${id}`}
          value={edit.cron}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => onEdit({ ...edit, cron: event.target.value })}
        />
      </label>
      <label className="text-[11px] uppercase tracking-[0.08em]">
        Time zone
        <Input
          className="mt-1"
          aria-label={`Time zone for ${id}`}
          value={edit.timezone}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => onEdit({ ...edit, timezone: event.target.value })}
        />
      </label>
      <span className={valid ? "" : "text-destructive"}>{describeCron(edit.cron)}</span>
      <div className="flex flex-wrap items-center gap-1.5">
        <Button type="submit" size="xs" disabled={!valid || busy}>
          Save schedule
        </Button>
        {onShipped ? (
          <Button type="button" variant="outline" size="xs" disabled={busy} onClick={onShipped}>
            {backTo(edited)}
          </Button>
        ) : null}
        <Button type="button" variant="ghost" size="xs" onClick={() => onEdit(null)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
