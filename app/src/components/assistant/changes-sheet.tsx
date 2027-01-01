"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { AssistantError } from "@/lib/assistant/api";
import { decide, type Change, type ChangeSet, type Decision } from "@/lib/assistant/changes";
import { useAppQueryClient } from "@/lib/query/query-client";
import { cn } from "@/lib/utils";
import { Notice } from "./notice";
import { SheetBody, SheetFoot, SheetHead } from "./sheet";
import type { SheetProps } from "./sheet-kinds";

const count = (set: ChangeSet, n: number) => `${n} ${n === 1 ? set.noun.one : set.noun.many}`;

function outcome(set: ChangeSet): string {
  if (set.status === "cancelled") return "Cancelled. Nothing was done.";
  const of = (result: Change["result"]) => set.items.filter((i) => i.result === result).length;
  const failed = of("failed");
  return `${count(set, of("done"))} done in ${set.app}.${failed ? ` ${failed} ${failed === 1 ? "was" : "were"} not.` : ""}`;
}

const RESULT = {
  done: ["Done", "text-[color-mix(in_oklch,var(--success),var(--foreground)_35%)]"],
  failed: ["Not done", "text-destructive"],
  skipped: ["Left out", "text-muted-foreground"],
} as const;

/** A list of changes that waits for an OK, item by item. */
export function ChangesSheet({ chatId, item, onAskForChange }: SheetProps) {
  const set = item as ChangeSet;
  const client = useAppQueryClient();
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const [deciding, setDeciding] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const waiting = set.status === "waiting";
  const ticked = set.items.filter((i) => !left.has(i.id));

  const flip = (id: string) =>
    setLeft((was) => {
      const next = new Set(was);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  const send = async (decision: Decision) => {
    if (deciding) return;
    setDeciding(true);
    setProblem(null);
    try {
      await decide(client, chatId, set, decision);
    } catch (error) {
      const { status = 0, said = null } = error instanceof AssistantError ? error : {};
      setProblem(
        status === 0 || status >= 500
          ? `There was no answer, and nothing shows as done. Look in ${set.app} before you try again.`
          : `Nothing was done.${said ? ` ${said}` : ""}`,
      );
    } finally {
      setDeciding(false);
    }
  };

  return (
    <>
      <SheetHead title={set.title} sub={`For ${set.app}`} />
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
              const [word, tone] = RESULT[change.result ?? "skipped"];
              const label = `change-${set.id}-${change.id}`;
              return (
                <tr key={change.id} className="flex items-start gap-3.5 border-b border-border py-3.5 md:table-row md:py-0 [&>td]:md:h-[52px] [&>td]:md:px-3 [&>td]:md:py-2">
                  <td>
                    {waiting ? (
                      <input
                        id={label}
                        type="checkbox"
                        aria-label={[change.title, change.detail].filter(Boolean).join(", ")}
                        checked={!left.has(change.id)}
                        disabled={deciding}
                        onChange={() => flip(change.id)}
                        className="mt-1 size-5 accent-primary md:mt-0 md:size-[18px]"
                      />
                    ) : set.status === "done" ? (
                      <span className={cn("whitespace-nowrap text-[13px]", tone)}>{word}</span>
                    ) : null}
                  </td>
                  <td className="min-w-0 flex-1">
                    <label htmlFor={label} className="block break-words font-medium">{change.title}</label>
                    <div className="break-words text-xs leading-[17px] text-muted-foreground">
                      {change.detail}
                      <span className="md:hidden">
                        {change.values.filter(Boolean).map((value, n) => `${change.detail || n ? ", " : ""}${value}`).join("")}
                      </span>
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
              Nothing is saved yet. These will show in {set.app} as created by you.
              {problem && <Notice className="mt-1">{problem}</Notice>}
            </div>
            <Button variant="ghost" disabled={deciding} onClick={() => void send({ decision: "cancel" })} className="order-3 h-11 rounded-[9px] md:order-none">
              Cancel
            </Button>
            <Button
              disabled={deciding || ticked.length === 0}
              onClick={() => void send({ decision: "approve", itemIds: ticked.map((i) => i.id) })}
              className="h-11 rounded-[9px] px-[17px]"
            >
              {set.verb} {count(set, ticked.length)}
            </Button>
            <Button variant="outline" onClick={onAskForChange} className="h-11 rounded-[9px] bg-card md:hidden">
              Ask for a change
            </Button>
          </>
        ) : (
          <p role="status" className="min-h-11 content-center">{outcome(set)}</p>
        )}
      </SheetFoot>
    </>
  );
}
