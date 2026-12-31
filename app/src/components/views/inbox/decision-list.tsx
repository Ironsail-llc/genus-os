"use client";

import { Fragment, type KeyboardEvent } from "react";
import { ChevronRight } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { partyName, type Decision, type DecisionGroup } from "@/lib/inbox/decisions";
import { absoluteTime, isPast, relativeTime } from "@/lib/inbox/pending";
import { cn } from "@/lib/utils";
import { decisionKey } from "./use-decisions";

const KIND_NAMES: Record<string, string> = {
  action: "Proposal",
  question: "Question",
  workflow: "Approval",
  task: "Task",
  review_summary: "Review list",
};
export const kindName = (kind: string) => KIND_NAMES[kind] ?? "Item";

/** Up, Down, Home and End move between rows; Enter opens one, as on any button. */
function moveFocus(event: KeyboardEvent<HTMLElement>) {
  const rows = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-decision-row]")];
  const at = rows.indexOf(document.activeElement as HTMLElement);
  if (at < 0) return;
  const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: rows.length - 1 }[event.key];
  if (to === undefined) return;
  event.preventDefault();
  rows[Math.max(0, Math.min(to, rows.length - 1))].focus();
}

export function DecisionList({
  decisions,
  groups,
  openKey,
  selected,
  onOpen,
  onSelect,
}: {
  decisions: Decision[];
  groups: DecisionGroup[];
  openKey: string | null;
  /** The chosen items, all of one group. */
  selected: { group: string; ids: string[] };
  onOpen: (d: Decision) => void;
  onSelect: (group: string, ids: string[]) => void;
}) {
  return (
    <div onKeyDown={moveFocus} className="flex flex-col gap-1">
      {decisions.map((d, index) => {
        const starts = index === 0 || decisions[index - 1].groupKey !== d.groupKey;
        const group = groups.find((g) => g.key === d.groupKey);
        const ids = selected.group === d.groupKey ? selected.ids : [];
        const key = decisionKey(d);
        return (
          <Fragment key={key}>
            {starts && (
              <h3
                data-testid={`decision-group-${d.groupKey}`}
                className="mt-3 flex items-center gap-2 px-1 text-xs font-medium text-muted-foreground first:mt-0"
              >
                {d.groupLabel}
                <Badge variant="secondary">{group?.count ?? 1}</Badge>
              </h3>
            )}
            <div
              className={cn(
                "flex items-center gap-2 rounded-lg border border-border bg-card pl-3 transition-colors hover:bg-accent/50",
                openKey === key && "border-ring bg-accent",
              )}
            >
              {d.groupable && (
                <input
                  type="checkbox"
                  aria-label={`Select ${d.title}`}
                  data-testid={`decision-select-${d.id}`}
                  className="size-4 shrink-0 accent-primary"
                  checked={ids.includes(d.id)}
                  onChange={(event) =>
                    onSelect(d.groupKey, event.target.checked ? [...ids, d.id] : ids.filter((id) => id !== d.id))
                  }
                />
              )}
              <button
                type="button"
                data-decision-row=""
                data-testid={`decision-row-${d.id}`}
                aria-current={openKey === key ? "true" : undefined}
                onClick={() => onOpen(d)}
                className="flex min-w-0 flex-1 items-center gap-3 rounded-lg py-2.5 pr-3 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className="min-w-0 flex-1">
                  <span className="line-clamp-2 text-sm font-medium text-foreground wrap-anywhere">{d.title}</span>
                  <span className="mt-0.5 flex flex-wrap gap-x-2 text-xs text-muted-foreground">
                    <span>{kindName(d.kind)}</span>
                    {d.state !== "practice" && <span>{partyName(d.owner)}</span>}
                    <When d={d} />
                  </span>
                </span>
                <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
              </button>
            </div>
          </Fragment>
        );
      })}
    </div>
  );
}

function When({ d }: { d: Decision }) {
  if (d.state === "practice") return <span title={absoluteTime(d.createdAt)}>{relativeTime(d.createdAt)}</span>;
  const at = d.state === "expired" ? d.expiresAt : d.dueAt;
  if (!at) return null;
  if (d.state === "expired") return <span title={absoluteTime(at)}>Expired {relativeTime(at)}</span>;
  const late = isPast(at);
  return (
    <span title={absoluteTime(at)} className={late ? "text-warning" : undefined}>
      {late ? "Was due" : "Due"} {relativeTime(at)}
    </span>
  );
}
