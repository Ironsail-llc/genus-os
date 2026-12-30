"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowUpRight, X } from "lucide-react";

import { RoomEmailApproval } from "@/components/rooms/room-email-approval";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  answerDecision,
  answerTask,
  dismissDecision,
  refLink,
  renewDecision,
  type Decision,
  type TaskVerb,
} from "@/lib/inbox/decisions";
import type { AnswerBody, AnswerOutcome, PendingItem, PendingKind } from "@/lib/inbox/pending";
import { readEmail } from "@/lib/rooms/email";
import { isPlainClick, navigateTo } from "@/lib/rooms/navigate";
import { kindName } from "./decision-list";
import { InboxCard } from "./inbox-card";
import { DecisionOwner } from "./owner-editor";

/** The item as the card reads it, with whatever the row left out filled in. */
function asPending(d: Decision): PendingItem {
  return {
    run_id: "",
    agent_id: "",
    question: d.title,
    detail: "",
    options: [],
    expires_at: d.expiresAt,
    created_at: d.createdAt,
    ...d.item,
    kind: d.kind as PendingKind,
    id: d.id,
  };
}

/** What a verdict is called once it is given. */
function settledAs(body: AnswerBody): string {
  if (body.approved === undefined) return "Answered";
  return body.approved ? "Approved" : "Rejected";
}

/**
 * One item, whole: what it is, whose it is, and what can be done about it.
 *
 * After a verdict the panel says so and offers the next item. It never puts
 * the next Approve button where the last one was: a second click would approve
 * something nobody read.
 */
export function DecisionDetail({
  decision,
  loading,
  problem,
  covering,
  canManage,
  next,
  onOpen,
  onClose,
  onChanged,
  onSaved,
  onReload,
  onOpenRuns,
}: {
  decision: Decision | undefined;
  loading: boolean;
  /** Why there is nothing to show, in the server's words. */
  problem: string | null;
  /** Over the list rather than beside it. */
  covering: boolean;
  /** An operator: may change whose it is. */
  canManage: boolean;
  next: Decision | undefined;
  onOpen: (d: Decision) => void;
  onClose: () => void;
  onChanged: () => void;
  onSaved: (d: Decision) => void;
  onReload: () => void;
  onOpenRuns: (runId: string) => void;
}) {
  const [settled, setSettled] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const panel = useRef<HTMLElement>(null);
  const nextButton = useRef<HTMLButtonElement>(null);

  // The reader is taken to what they opened, and to what they can do next.
  useEffect(() => panel.current?.focus({ preventScroll: true }), []);
  useEffect(() => {
    if (settled) (nextButton.current ?? panel.current)?.focus({ preventScroll: true });
  }, [settled]);

  function done(label: string) {
    setSettled(label);
    onChanged();
  }

  async function answer(id: string, kind: PendingKind, body: AnswerBody): Promise<AnswerOutcome> {
    const outcome = await answerDecision(id, kind, body);
    if (outcome.settled) done(settledAs(body));
    return outcome;
  }

  async function act(run: () => Promise<void>) {
    setBusy(true);
    setRefused(null);
    try {
      await run();
    } catch (err) {
      setRefused(err instanceof Error ? err.message : "That did not work. Try again.");
    } finally {
      setBusy(false);
    }
  }

  const link = decision ? refLink(decision.ref) : null;
  const email = decision?.state === "open" ? readEmail(decision.item.email) : null;
  const can = (action: Decision["actions"][number]) => decision?.actions.includes(action) ?? false;

  return (
    <section
      ref={panel}
      tabIndex={-1}
      aria-label={decision ? decision.title : "Decision"}
      data-testid="decision-detail"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) onClose();
      }}
      className="flex h-full min-w-0 flex-col gap-3 overflow-y-auto p-4 outline-none"
    >
      <div className="flex items-center gap-2">
        {covering ? (
          <Button size="sm" variant="ghost" data-testid="decision-back" onClick={onClose}>
            <ArrowLeft aria-hidden />
            Back
          </Button>
        ) : (
          <Button size="sm" variant="ghost" aria-label="Close" className="order-last ml-auto" onClick={onClose}>
            <X aria-hidden />
          </Button>
        )}
        {decision?.kind === "task" && <Badge variant="outline">{kindName(decision.kind)}</Badge>}
      </div>

      {settled ? (
        <div className="flex flex-col items-start gap-3" data-testid="decision-settled" role="status">
          <p className="text-sm font-medium">{settled}</p>
          <div className="flex gap-2">
            {next && (
              <Button ref={nextButton} size="sm" data-testid="decision-next" onClick={() => onOpen(next)}>
                Next item
              </Button>
            )}
            <Button size="sm" variant="outline" onClick={onClose}>
              Back to the list
            </Button>
          </div>
        </div>
      ) : !decision ? (
        <p className="text-sm text-muted-foreground" role="status">
          {loading ? "Loading this item…" : (problem ?? "This item could not be read.")}
        </p>
      ) : (
        <>
          {/* The card and the email below name themselves. */}
          {decision.kind === "task" && <h3 className="text-sm font-semibold wrap-anywhere">{decision.title}</h3>}
          {decision.reason && (
            <p className="rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs" data-testid="decision-reason">
              {decision.reason}
            </p>
          )}
          {decision.state === "practice" ? (
            <p className="text-xs text-muted-foreground">
              Practice activity. This shows what would have been proposed. Nothing was done and there is nothing to
              decide.
            </p>
          ) : (
            <DecisionOwner
              key={decision.rev}
              decision={decision}
              canEdit={canManage && decision.state === "open"}
              onSaved={(d) => {
                setRefused(null);
                onSaved(d);
              }}
              onStale={(why) => {
                setRefused(why);
                onReload();
              }}
            />
          )}
          {refused && (
            <p role="alert" className="text-xs text-destructive">
              {refused}
            </p>
          )}
          {link && (
            <a
              href={link.href}
              onClick={(event) => {
                if (!isPlainClick(event)) return;
                event.preventDefault();
                navigateTo(link.href);
              }}
              className="inline-flex items-center gap-1 self-start text-xs text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring"
            >
              {link.label}
              <ArrowUpRight aria-hidden className="size-3" />
            </a>
          )}
          {decision.item.rationale && (
            <p className="text-xs text-muted-foreground wrap-anywhere">Why: {decision.item.rationale}</p>
          )}
          {decision.kind === "task" ? (
            <TaskPanel decision={decision} onDone={done} />
          ) : email ? (
            <RoomEmailApproval item={asPending(decision)} email={email} onAnswer={answer} />
          ) : (
            <InboxCard
              item={asPending(decision)}
              canWrite={can("approve") || can("answer")}
              onAnswer={answer}
              onOpenRuns={() => onOpenRuns(decision.item.run_id ?? "")}
            />
          )}
          {(can("renew") || can("dismiss")) && (
            <div className="flex flex-wrap gap-2">
              {can("renew") && (
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() =>
                    void act(async () => {
                      const fresh = await renewDecision(decision);
                      onChanged();
                      onOpen(fresh);
                    })
                  }
                >
                  Propose again
                </Button>
              )}
              {can("dismiss") && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() =>
                    void act(async () => {
                      await dismissDecision(decision);
                      done("Dismissed");
                    })
                  }
                >
                  Dismiss
                </Button>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}

const VERBS: Record<TaskVerb, { label: string; done: string; needsNote: boolean }> = {
  approve: { label: "Approve", done: "Approved", needsNote: false },
  resolve: { label: "Mark done", done: "Done", needsNote: false },
  answer: { label: "Send answer", done: "Answered", needsNote: true },
  reject: { label: "Send back", done: "Sent back. The task stays here until it is finished.", needsNote: true },
};

/** A task that waits on a person, settled with the task's own four verbs. */
function TaskPanel({ decision, onDone }: { decision: Decision; onDone: (label: string) => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const verbs = (Object.keys(VERBS) as TaskVerb[]).filter((verb) => decision.actions.includes(verb));
  const written = note.trim();

  async function settle(verb: TaskVerb) {
    setBusy(true);
    setMessage(null);
    try {
      const outcome = await answerTask(decision.id, verb, written);
      if (outcome.settled) onDone(VERBS[verb].done);
      else setMessage(outcome.message);
    } finally {
      setBusy(false);
    }
  }

  const { task_title: title, detail } = decision.item;
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border bg-card p-3 text-xs">
      {title && title !== decision.title && <p className="font-medium wrap-anywhere">{title}</p>}
      {detail && <p className="whitespace-pre-wrap text-muted-foreground wrap-anywhere">{detail}</p>}
      {verbs.length > 0 && (
        <>
          <label className="flex flex-col gap-1">
            Your note
            <Input value={note} disabled={busy} autoComplete="off" onChange={(event) => setNote(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-2">
            {verbs.map((verb, index) => (
              <Button
                key={verb}
                size="xs"
                variant={index === 0 ? "default" : "outline"}
                disabled={busy || (VERBS[verb].needsNote && !written)}
                onClick={() => void settle(verb)}
              >
                {VERBS[verb].label}
              </Button>
            ))}
          </div>
          {verbs.some((verb) => VERBS[verb].needsNote) && !written && (
            <p className="text-muted-foreground">Write a note to answer or send it back.</p>
          )}
        </>
      )}
      {message && (
        <p role="alert" className="text-destructive">
          {message}
        </p>
      )}
    </div>
  );
}
