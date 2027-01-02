"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { AssistantError } from "@/lib/assistant/api";
import { argumentsIn, decide, makesNew, useFate, valuesOf, type Change, type ChangeSet, type Decision } from "@/lib/assistant/changes";
import { signInPage } from "@/lib/assistant/connections";
import { leaveInNewTab } from "@/lib/assistant/leave";
import { useAppQueryClient } from "@/lib/query/query-client";
import { cn } from "@/lib/utils";
import { Notice } from "./notice";
import { SheetBody, SheetFoot, SheetHead } from "./sheet";
import type { SheetProps } from "./sheet-kinds";

const count = (set: ChangeSet, n: number) => `${n} ${n === 1 ? set.noun.one : set.noun.many}`;

function outcome(set: ChangeSet): string {
  if (set.status === "cancelled") return "Cancelled. Nothing was done.";
  const of = (outcome: Change["outcome"]) => set.items.filter((i) => i.outcome === outcome).length;
  const [done, unknown] = [of("done"), of("unknown")];
  const failed = of("failed") + unknown;
  if (!done && failed && !unknown) {
    const all = failed === 1 ? `the ${set.noun.one}` : `all ${count(set, failed)}`;
    return `${set.app} refused ${all}. Nothing was ${makesNew(set) ? "made" : "changed"}.`;
  }
  if (!done && failed) return `No ${set.noun.one} is known to be done in ${set.app}.`;
  // Not "were not done": of some nobody knows, and each says so itself.
  const others = failed === 1 ? " Look at the other one." : failed ? ` Look at the other ${failed}.` : "";
  return `${count(set, done)} done in ${set.app}.${others}`;
}

const RESULT = {
  done: ["Done", "text-[color-mix(in_oklch,var(--success),var(--foreground)_35%)]"],
  failed: ["Not done", "text-destructive"],
  unknown: ["Look at this", "text-destructive"],
  skipped: ["Left out", "text-muted-foreground"],
  making: ["Being made", "text-muted-foreground"],
} as const;

/** What the person is told before they approve. */
const before = (set: ChangeSet) =>
  makesNew(set)
    ? `Nothing is saved yet. These will show in ${set.app} as created by you.`
    : `Nothing is done yet. This will be done in ${set.app} as you.`;

/** A list of changes that waits for an OK, item by item. */
export function ChangesSheet({ chatId, item, onAskForChange }: SheetProps) {
  const set = item as ChangeSet;
  const client = useAppQueryClient();
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const { deciding, problem, signIn, change: setFate, isDeciding } = useFate(set.id);
  const waiting = set.status === "waiting";
  const ticked = set.items.filter((i) => !left.has(i.id));

  const flip = (id: string) =>
    setLeft((was) => {
      const next = new Set(was);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  const send = async (decision: Decision) => {
    if (isDeciding()) return;
    setFate({ deciding: true, problem: null, signIn: "no" });
    try {
      await decide(client, chatId, set, decision, (words) => setFate({ problem: words }));
      setFate({ deciding: false, problem: null });
    } catch (error) {
      const { status = 0, said = null, code = null } = error instanceof AssistantError ? error : {};
      setFate({
        deciding: false,
        // It goes on waiting: once signed in, the same press works, and is what to say.
        ...(code === "not_connected" && { signIn: "needed" }),
        problem: code === "not_connected" ? null
          : status === 0 || status >= 500
            ? `There was no answer, and nothing shows as done. Look in ${set.app} before you try again.`
            : `Nothing was done.${said ? ` ${said}` : ""}`,
      });
    }
  };

  const button = `${set.verb} ${count(set, ticked.length)}`;
  const trouble = problem ?? (signIn === "needed" ? `Nothing was done. Sign in to ${set.app} again, then press ${button} again.` : null);

  const signInAgain = async () => {
    const tab = leaveInNewTab();
    try {
      tab.go(await signInPage(set.app));
      setFate({ problem: null, signIn: "begun" });
    } catch (error) {
      tab.close();
      setFate({ problem: (error instanceof AssistantError && error.said) || `The sign-in to ${set.app} could not be started.` });
    }
  };

  return (
    <>
      <SheetHead title={set.title} sub={`For ${set.app}${set.account ? `, as ${set.account}` : ""}`} />
      <SheetBody className="md:px-2.5">
        <table className="block w-full border-collapse md:table">
          <thead className="hidden md:table-header-group">
            <tr className="border-b border-border text-left text-[13px] text-muted-foreground [&>th]:px-3 [&>th]:py-2.5 [&>th]:font-medium">
              <th className="w-5"><span className="sr-only">{waiting ? "Include" : "Result"}</span></th>
              <th className="first-letter:uppercase">{set.noun.one}</th>
              {set.columns.map((column) => <th key={column}>{column}</th>)}
            </tr>
          </thead>
          <tbody className="block md:table-row-group">
            {set.items.map((change) => {
              const [word, tone] = RESULT[change.outcome ?? "making"];
              const label = `change-${set.id}-${change.id}`;
              return (
                <tr key={change.id} className="flex items-start gap-3.5 border-b border-border py-3.5 md:table-row md:py-0 [&>td]:md:h-[52px] [&>td]:md:px-3 [&>td]:md:py-2">
                  <td>
                    {waiting ? (
                      <input
                        id={label}
                        type="checkbox"
                        aria-label={[change.title, ...argumentsIn(change.detail).map((lines) => lines.join(" ")), ...valuesOf(set.columns, change)].join(", ")}
                        checked={!left.has(change.id)}
                        disabled={deciding}
                        onChange={() => flip(change.id)}
                        className="mt-1 size-5 accent-primary md:mt-0 md:size-[18px]"
                      />
                    ) : set.status === "running" || change.outcome ? (
                      <span className={cn("whitespace-nowrap text-[13px]", tone)}>{word}</span>
                    ) : null}
                  </td>
                  <td className="min-w-0 flex-1">
                    <label htmlFor={label} className="block break-words font-medium">{change.title}</label>
                    <div className="break-words text-xs leading-[17px] text-muted-foreground">
                      {argumentsIn(change.detail).map(([first, ...further], n) => (
                        <div key={n}>
                          <div>{first}</div>
                          {further.length > 0 && (
                            <div data-further className="ml-1 border-l-2 border-border pl-2">
                              {further.map((line, m) => <div key={m} className="min-h-[17px]">{line}</div>)}
                            </div>
                          )}
                        </div>
                      ))}
                      {valuesOf(set.columns, change).map((value, n) => <div key={n} className="md:hidden">{value}</div>)}
                    </div>
                    {change.error && <div className="text-xs leading-[17px] text-destructive">{change.error}</div>}
                  </td>
                  {set.columns.map((column, n) => <td key={column} className="hidden md:table-cell">{change.values[n]}</td>)}
                </tr>
              );
            })}
          </tbody>
        </table>
      </SheetBody>
      <SheetFoot>
        {waiting ? (
          <>
            <div className="min-w-0 md:flex-1">
              {before(set)}
              {trouble && (
                <Notice className="mt-1" retry="Sign in again" onRetry={signIn === "needed" ? () => void signInAgain() : undefined}>{trouble}</Notice>
              )}
              {signIn === "begun" && <p role="status" className="mt-1">Sign in on the page that opened, then come back and press {button} again.</p>}
            </div>
            <Button variant="ghost" disabled={deciding} onClick={() => void send({ decision: "cancel" })} className="order-3 h-11 rounded-[9px] md:order-none">
              Cancel
            </Button>
            <Button
              disabled={deciding || ticked.length === 0}
              onClick={() => void send({ decision: "approve", itemIds: ticked.map((i) => i.id) })}
              className="h-11 rounded-[9px] px-[17px]"
            >
              {button}
            </Button>
            <Button variant="outline" onClick={onAskForChange} className="h-11 rounded-[9px] bg-card md:hidden">
              Ask for a change
            </Button>
          </>
        ) : (
          <p role="status" className="min-h-11 content-center">{set.status === "running" ? "Working on it" : outcome(set)}</p>
        )}
      </SheetFoot>
    </>
  );
}
