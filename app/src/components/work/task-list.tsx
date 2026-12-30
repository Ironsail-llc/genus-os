"use client";

import { useState } from "react";
import { ArrowDown, ArrowUp } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { Task } from "@/hooks/use-tasks";

export const STATUS_LABELS: Record<Task["status"], string> = {
  TODO: "To do",
  IN_PROGRESS: "In progress",
  REVIEW: "Review",
  DONE: "Done",
};
const STATUS_RANK = Object.keys(STATUS_LABELS);
const PRIORITY_RANK = ["urgent", "high", "normal", "low"];

type SortKey = "title" | "status" | "priority" | "owner" | "due" | "created";
type Sort = { key: SortKey; down: boolean };

const time = (value?: string) => (value ? new Date(value).getTime() || null : null);
const SORT_VALUE: Record<SortKey, (task: Task) => string | number | null> = {
  title: (task) => task.title.toLowerCase(),
  status: (task) => STATUS_RANK.indexOf(task.status),
  priority: (task) => {
    const rank = PRIORITY_RANK.indexOf(task.priority ?? "normal");
    return rank < 0 ? PRIORITY_RANK.length : rank;
  },
  owner: (task) => task.assignedToAgent?.toLowerCase() || null,
  due: (task) => time(task.dueAt),
  created: (task) => time(task.createdAt),
};

/** Sorted by one column; tasks with nothing in it come last either way round. */
export function sortTasks(tasks: Task[], { key, down }: Sort): Task[] {
  const value = SORT_VALUE[key];
  return [...tasks].sort((a, b) => {
    const [x, y] = [value(a), value(b)];
    if (x === y) return 0;
    if (x === null) return 1;
    if (y === null) return -1;
    return (x < y ? -1 : 1) * (down ? -1 : 1);
  });
}

// Narrow lists keep what tells tasks apart; the rest is in the task itself.
const WIDE = "hidden @[40rem]:table-cell";
const COLUMNS: Array<{ key: SortKey; label: string; className?: string }> = [
  { key: "title", label: "Title" },
  { key: "status", label: "Status" },
  { key: "priority", label: "Priority", className: WIDE },
  { key: "owner", label: "Owner", className: WIDE },
  { key: "due", label: "Due", className: WIDE },
  { key: "created", label: "Created", className: WIDE },
];

const day = (value?: string) => (time(value) ? new Date(value!).toLocaleDateString() : "");

export function TaskList({
  tasks,
  selectedId,
  onOpen,
}: {
  tasks: Task[];
  selectedId?: string;
  onOpen: (taskId: string) => void;
}) {
  const [sort, setSort] = useState<Sort>({ key: "created", down: true });
  const toggle = (key: SortKey) =>
    setSort((now) => (now.key === key ? { key, down: !now.down } : { key, down: key === "created" }));

  return (
    <div className="@container px-4">
      <table className="w-full table-fixed text-sm">
        <thead>
          <tr className="border-b border-border text-left text-xs text-muted-foreground">
            {COLUMNS.map(({ key, label, className = "" }) => {
              const active = sort.key === key;
              const Arrow = sort.down ? ArrowDown : ArrowUp;
              return (
                <th
                  key={key}
                  scope="col"
                  aria-sort={active ? (sort.down ? "descending" : "ascending") : "none"}
                  className={`py-1 font-medium ${key === "title" ? "w-3/5 @[40rem]:w-2/5" : ""} ${className}`}
                >
                  <button
                    type="button"
                    onClick={() => toggle(key)}
                    className="inline-flex items-center gap-1 rounded px-2 py-1 hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                  >
                    {label}
                    {active && <Arrow aria-hidden className="size-3" />}
                  </button>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sortTasks(tasks, sort).map((task) => (
            <tr
              key={task.id}
              onClick={() => onOpen(task.id)}
              aria-current={task.id === selectedId ? "true" : undefined}
              className={`cursor-pointer border-b border-border transition-colors hover:bg-muted/60 ${
                task.id === selectedId ? "bg-primary/10" : ""
              }`}
            >
              <td className="px-2 py-2">
                <button
                  type="button"
                  onClick={(event) => {
                    event.stopPropagation();
                    onOpen(task.id);
                  }}
                  className="block max-w-full truncate rounded text-left font-medium focus-visible:outline-2 focus-visible:outline-ring"
                >
                  {task.title}
                </button>
                {task.requiresHuman && (
                  <Badge variant="secondary" className="mt-1">
                    Needs a person
                  </Badge>
                )}
              </td>
              <td className="px-2 py-2">{STATUS_LABELS[task.status] ?? task.status}</td>
              <td className={`px-2 py-2 capitalize ${WIDE}`}>{task.priority}</td>
              <td className={`truncate px-2 py-2 ${WIDE}`}>{task.assignedToAgent || "Nobody"}</td>
              <td className={`px-2 py-2 tabular-nums ${WIDE}`}>{day(task.dueAt)}</td>
              <td className={`px-2 py-2 tabular-nums ${WIDE}`}>{day(task.createdAt)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
