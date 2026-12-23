"use client";

import { useEffect, useId, useRef } from "react";
import { FilePenLine, GitCompare, Loader2 } from "lucide-react";

import {
  ChangedMeanwhile,
  CharacterCount,
  Comparison,
  DiscardButton,
  LineDiff,
  VersionHistory,
} from "@/components/business/kept-text";
import { LineEditor } from "@/components/business/line-editor";
import { Button } from "@/components/ui/button";
import { ago, Who } from "@/components/views/automations/who";
import { changeUrl } from "@/lib/automations/workflow-state";
import {
  WORKFLOW_MAX_CHARS,
  type WorkflowTextDoc,
  type WorkflowTextState,
  type WorkflowVersion,
} from "@/lib/automations/workflow-text";
import { useKeptText, type TextChange } from "@/lib/bridge/kept-text";
import { absoluteTime } from "@/lib/inbox/pending";

/**
 * A workflow's text, for an owner or admin: change it, see who changed it and
 * when, go back to an earlier version or to the one it ships with.
 *
 * A save is refused when the text would not run, and names the line; what was
 * typed stays in the box. The bridge and the engine each decide again who may.
 *
 * The row shows whose edit is in use (`TextState`) and has the buttons
 * (`TextButtons`). What they open (`WorkflowText`) is rendered by the list, not
 * by the row's controls, so that what was typed outlasts them.
 */

/** What is open of a workflow's text. */
export interface TextParts {
  editor: boolean;
  /** The comparison with the shipped version. */
  shipped: boolean;
  /** How often one of them was opened. Each time shows the text as it is by then. */
  times: number;
}

type Part = "editor" | "shipped";

export type OpenPart = (part: Part, open: boolean) => void;

export const CLOSED: TextParts = { editor: false, shipped: false, times: 0 };

export function withPart(parts: TextParts, part: Part, open: boolean): TextParts {
  return { ...parts, [part]: open, times: parts.times + (open ? 1 : 0) };
}

const OUTSIDE = "Changed outside Genus";

/** Whose edit is in use, and whether an update brought something newer under it. */
export function TextState({ text, you }: { text: WorkflowTextState; you: string }) {
  const { edited, newer_shipped } = text;
  if (!edited) return null;
  return (
    <div className="flex flex-col gap-0.5">
      {edited.by ? (
        <Who did="Edited" mark={edited} you={you} />
      ) : (
        <span title={absoluteTime(edited.at)}>
          {[OUTSIDE, ago(edited.at)].filter(Boolean).join(", ")}
        </span>
      )}
      {newer_shipped ? (
        <span className="text-foreground">
          An update brought a newer shipped version. The edit stays in use.
        </span>
      ) : null}
    </div>
  );
}

export function TextButtons({
  text,
  open,
  onOpen,
}: {
  text: WorkflowTextState;
  open: TextParts;
  onOpen: OpenPart;
}) {
  return (
    <>
      <Button
        variant={text.error ? "outline" : "ghost"}
        size="xs"
        aria-expanded={open.editor}
        onClick={() => onOpen("editor", !open.editor)}
      >
        <FilePenLine aria-hidden />
        {text.locked ? "Show text" : "Edit"}
      </Button>
      {text.edited ? (
        <Button
          variant={text.newer_shipped ? "outline" : "ghost"}
          size="xs"
          aria-expanded={open.shipped}
          onClick={() => onOpen("shipped", !open.shipped)}
        >
          <GitCompare aria-hidden />
          Compare with the shipped version
        </Button>
      ) : null}
    </>
  );
}

/** Who saved a version and when. Nobody's name on one that nobody saved here. */
function savedBy({ actor, at, shipped }: WorkflowVersion): string {
  const nobody = shipped ? "The shipped version" : OUTSIDE;
  const somebody = shipped ? `${actor} went back to the shipped version` : actor;
  return [actor ? somebody : nobody, absoluteTime(at)].filter(Boolean).join(" · ");
}

function changedBy({ edited, last_change: last }: WorkflowTextDoc): string {
  const moment = absoluteTime(last?.at);
  const at = moment ? ` on ${moment}` : "";
  if (last?.actor) return `${last.actor} changed this workflow${at}`;
  return edited ? `This workflow was changed outside Genus${at}` : "An update changed this workflow";
}

export function WorkflowText({
  id,
  open,
  onOpen,
  onChange,
}: {
  id: string;
  open: TextParts;
  onOpen: OpenPart;
  /** Another text can bring another schedule and lift a hold: read the list again. */
  onChange: () => void;
}) {
  const testId = `workflow-text-${id}`;
  const isOpen = open.editor || open.shipped;
  const kept = useKeptText<WorkflowTextDoc, WorkflowVersion>(
    changeUrl(id, "text"),
    "the workflow's text",
    isOpen && open.times
  );
  const { saved, text, unsaved, busy, error, notice, newer, compared } = kept;
  const errorId = useId();
  const outcome = useRef<HTMLDivElement>(null);

  // An earlier version is restored from the end of a long list: show what came of it.
  useEffect(() => {
    if (error || notice || newer) outcome.current?.scrollIntoView?.({ block: "nearest" });
  }, [error, notice, newer]);

  async function put(change: TextChange<WorkflowTextDoc>): Promise<boolean> {
    const inUse = await kept.change(change);
    onChange();
    return inUse;
  }

  const save = () =>
    put({ method: "PUT", body: { text }, text, done: () => "Saved. The next run uses it." });

  const restore = (version: { stamp: string; text: string }) =>
    put({
      method: "POST",
      path: "/restore",
      body: { version: version.stamp },
      text: version.text,
      done: () => "Restored. The next run uses it.",
    });

  async function backToShipped({ shipped_text }: WorkflowTextDoc) {
    const done = () => "The next run uses the shipped version.";
    if (await put({ method: "DELETE", body: {}, text: shipped_text, done })) {
      onOpen("shipped", false);
    }
  }

  const locked = saved?.locked ?? "";
  // What is wrong with the text in the box, for as long as it is that text.
  const refused = unsaved ? (error?.text === text ? error : null) : (saved?.error ?? null);
  const wrong =
    error?.msg ??
    (saved?.error
      ? `The saved text does not load, so nothing starts the workflow: ${saved.error.msg}.`
      : null);
  if (!isOpen && !unsaved && !notice) return null;

  return (
    <div className="mt-2 flex flex-col gap-2 text-xs" data-testid={`${testId}-panel`}>
      {open.shipped && saved ? (
        <div className="rounded-md border border-border bg-background p-3">
          <Comparison
            testId={`${testId}-shipped`}
            intro="What using the shipped version would change in the text in use:"
            before={saved.text}
            after={saved.shipped_text}
            action="Use the shipped version"
            busy={busy}
            onAct={saved.edited && !locked ? () => void backToShipped(saved) : null}
            onClose={() => onOpen("shipped", false)}
          />
        </div>
      ) : null}

      {open.editor && saved ? (
        <>
          <p className="text-[11px] text-muted-foreground">
            {locked
              ? `Read only: ${locked}.`
              : "A change applies from the next run; a run in progress finishes on the text it began with. Updates never change an edited text."}
          </p>
          {locked && !text ? (
            <p>Its text cannot be shown here.</p>
          ) : (
            <LineEditor
              testId={testId}
              label={`Text of ${id}`}
              text={text}
              refused={refused}
              readOnly={locked !== ""}
              describedBy={wrong ? errorId : undefined}
              onType={kept.type}
            />
          )}
          {saved.problems.length > 0 ? (
            <ul className="flex flex-col gap-0.5 text-warning">
              {saved.problems.map((problem) => (
                <li key={problem}>{problem}</li>
              ))}
            </ul>
          ) : null}
          {locked ? null : (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="xs"
                disabled={busy || !unsaved || text.length > WORKFLOW_MAX_CHARS}
                onClick={() => void save()}
              >
                {busy ? <Loader2 aria-hidden className="animate-spin" /> : null}
                Save
              </Button>
              <DiscardButton kept={kept} />
              <CharacterCount text={text} limit={WORKFLOW_MAX_CHARS} testId={`${testId}-count`} />
            </div>
          )}
        </>
      ) : null}

      <div ref={outcome} className="flex flex-col gap-2 empty:hidden">
        {isOpen && !saved && !error ? (
          <p className="text-muted-foreground">Reading the text…</p>
        ) : null}
        {isOpen && wrong ? (
          <p id={errorId} role="alert" className="break-words text-destructive">
            {wrong}
          </p>
        ) : null}
        {notice ? (
          <p aria-live="polite" className="text-success">
            {notice}
          </p>
        ) : null}
        {unsaved && !open.editor && !notice ? (
          <p className="text-foreground">What you typed in the text is kept here, not saved.</p>
        ) : null}
        {isOpen && newer && (newer !== saved || unsaved) ? (
          <ChangedMeanwhile
            testId={testId}
            who={`${changedBy(newer)}, after you opened it here. Nothing was saved${
              unsaved ? ", and what you typed is still in the box" : ""
            }.`}
            onShow={newer === saved ? null : kept.showNewer}
          >
            <p className="text-muted-foreground">
              What Save would change in the text in use now. History keeps both.
            </p>
            <div className="w-full">
              <LineDiff before={newer.text} after={text} testId={`${testId}-newer`} />
            </div>
          </ChangedMeanwhile>
        ) : null}
      </div>

      {open.editor && saved ? (
        <VersionHistory
          testId={testId}
          open={kept.historyOpen}
          onToggle={kept.toggleHistory}
          versions={kept.history}
          title={savedBy}
          onCompare={(stamp) => void kept.compare(stamp)}
        >
          {compared ? (
            <Comparison
              testId={testId}
              intro="What restoring this version would change in the text in use:"
              before={saved.text}
              after={compared.text}
              action="Restore this version"
              busy={busy}
              onAct={locked ? null : () => void restore(compared)}
              onClose={kept.closeCompared}
            />
          ) : null}
        </VersionHistory>
      ) : null}
    </div>
  );
}
