"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { TaskBoard } from "@/components/business/task-board";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { OpenAsWorkspace } from "@/components/rooms/open-as-workspace";
import { TasksView } from "@/components/views/tasks-view";
import { STATUS_LABELS, TaskList } from "@/components/work/task-list";
import { WorkSplit } from "@/components/work/work-split";
import { FilterSelect, FilterToggle, WorkError, WorkToolbar } from "@/components/work/work-toolbar";
import { useTasks, type Task } from "@/hooks/use-tasks";
import { FetchRefused } from "@/lib/query/fetch-refused";
import { useAppQueryClient } from "@/lib/query/query-client";

const LIMIT = 500;
const WEEK_MS = 7 * 86_400_000;
const STATUSES = [
  { value: "open", label: "Open" },
  ...Object.entries(STATUS_LABELS).map(([value, label]) => ({ value, label })),
  { value: "all", label: "Any status" },
];
const NO_FILTERS = { search: "", status: "open", person: false, old: false };
type Filters = typeof NO_FILTERS;

function matches(task: Task, { search, status, person, old }: Filters, now: number): boolean {
  const words = search.trim().toLowerCase();
  if (words && !`${task.title} ${task.body ?? ""} ${task.assignedToAgent ?? ""}`.toLowerCase().includes(words))
    return false;
  if (status === "open" ? task.status === "DONE" : status !== "all" && task.status !== status) return false;
  if (person && !task.requiresHuman) return false;
  if (old && !(task.createdAt && now - new Date(task.createdAt).getTime() > WEEK_MS)) return false;
  return true;
}

export interface TasksTabProps {
  /** On screen: only then does it follow the event stream. */
  active: boolean;
  taskId?: string;
  /** A task to open, or null to close the open one. */
  onSelect: (taskId: string | null) => void;
}

/** Tasks as a list or as the board, with one task open beside them. */
export function TasksTab({ active, taskId, onSelect }: TasksTabProps) {
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [board, setBoard] = useState(false);
  const [now] = useState(() => Date.now());
  const change = (next: Partial<Filters>) => setFilters((old) => ({ ...old, ...next }));

  // The board's columns are the statuses, so it takes them all.
  const effective = board ? { ...filters, status: "all" } : filters;
  const openOnly = effective.status !== "all" && effective.status !== "DONE";
  const { tasks, isLoading, error, refetch, approveTask, rejectTask, resolveTask, answerQuestion } = useTasks({
    live: active,
    openOnly,
    limit: LIMIT,
  });
  const shown = tasks.filter((task) => matches(task, effective, now));
  const actions = { onApprove: approveTask, onReject: rejectTask, onResolve: resolveTask, onAnswer: answerQuestion };

  let body;
  if (error) body = <WorkError what="Tasks" onRetry={() => void refetch()} />;
  else if (isLoading && tasks.length === 0)
    body = <ListSkeleton testId="tasks-loading" label="Loading tasks" className="px-4" />;
  else if (board) body = <TasksView visible tasks={shown} isLoading={isLoading} {...actions} />;
  else if (shown.length > 0) body = <TaskList tasks={shown} selectedId={taskId} onOpen={onSelect} />;
  else if (tasks.length === 0 && openOnly)
    body = <EmptyState title="No open tasks" description="Ask the agent in Chat to take something on, and it appears here." />;
  else
    body = (
      <EmptyState
        title="Nothing matches these filters"
        action={{ label: "Clear filters", onClick: () => setFilters(NO_FILTERS) }}
      />
    );

  return (
    <WorkSplit
      label="Task"
      backLabel="Back to tasks"
      onClose={() => onSelect(null)}
      detail={
        taskId ? (
          <TaskDetail
            key={taskId}
            taskId={taskId}
            listed={tasks.find((task) => task.id === taskId)}
            listRead={!isLoading}
            {...actions}
          />
        ) : null
      }
    >
      <WorkToolbar
        search={filters.search}
        onSearch={(search) => change({ search })}
        searchLabel="Search tasks"
        actions={
          <div className="flex gap-1" role="group" aria-label="View as">
            <FilterToggle label="List" on={!board} onChange={() => setBoard(false)} />
            <FilterToggle label="Board" on={board} onChange={() => setBoard(true)} />
          </div>
        }
      >
        {!board && (
          <FilterSelect
            label="Status"
            value={filters.status}
            onChange={(status) => change({ status })}
            options={STATUSES}
          />
        )}
        <FilterToggle label="Needs a person" on={filters.person} onChange={(person) => change({ person })} />
        <FilterToggle label="Older than a week" on={filters.old} onChange={(old) => change({ old })} />
      </WorkToolbar>
      <div className="min-h-0 flex-1 overflow-y-auto pb-6">
        {tasks.length >= LIMIT && (
          <p className="px-4 pb-2 text-xs text-muted-foreground" role="status">
            Showing the newest {LIMIT} tasks. Older ones are not in this list.
          </p>
        )}
        {body}
      </div>
    </WorkSplit>
  );
}

type TaskActions = Pick<
  React.ComponentProps<typeof TaskBoard>,
  "onApprove" | "onReject" | "onResolve" | "onAnswer"
>;

async function fetchTask(taskId: string, signal: AbortSignal): Promise<Task> {
  const endpoint = `/api/bridge/api/tasks/${encodeURIComponent(taskId)}`;
  const res = await fetch(endpoint, { signal, cache: "no-store" });
  if (!res.ok) throw new FetchRefused(endpoint, res.status);
  return (await res.json()) as Task;
}

/** One task in full. A link may name one the list does not hold; it is read by itself. */
function TaskDetail({
  taskId,
  listed,
  listRead,
  ...actions
}: TaskActions & { taskId: string; listed?: Task; listRead: boolean }) {
  const client = useAppQueryClient();
  const queryKey = ["tasks", "one", taskId];
  const query = useQuery(
    { queryKey, queryFn: ({ signal }) => fetchTask(taskId, signal), enabled: !listed && listRead, retry: false },
    client,
  );
  const task = listed ?? query.data;

  if (!task) {
    if (query.isError) {
      const gone = query.error instanceof FetchRefused && [403, 404].includes(query.error.status);
      return gone ? (
        <EmptyState title="This task isn't available" description="It may have been deleted. Close it to go on." />
      ) : (
        <div className="py-4">
          <WorkError what="This task" onRetry={() => void query.refetch()} />
        </div>
      );
    }
    return <ListSkeleton testId="task-loading" label="Loading the task" rows={1} className="p-4" />;
  }

  // The optimistic change is made in the list, so a task outside it is read again.
  const thenReread =
    <A extends unknown[], R>(act?: (...args: A) => R) =>
    (...args: A) => {
      const result = act?.(...args);
      if (!listed) void Promise.resolve(result).then(() => client.invalidateQueries({ queryKey }));
      return result as R;
    };
  const facts: Array<[string, string | undefined]> = [
    ["Status", STATUS_LABELS[task.status]],
    ["Created", task.createdAt && new Date(task.createdAt).toLocaleString()],
    ["Updated", task.updatedAt && new Date(task.updatedAt).toLocaleString()],
    ["Outcome", task.resolution],
  ];
  return (
    <div className="flex flex-col gap-4 p-4">
      <TaskBoard
        single
        tasks={[task]}
        onApprove={thenReread(actions.onApprove)}
        onReject={thenReread(actions.onReject)}
        onResolve={thenReread(actions.onResolve)}
        onAnswer={thenReread(actions.onAnswer)}
        renderActions={() => <OpenAsWorkspace taskId={task.id} />}
      />
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 px-1 text-sm">
        {facts.map(
          ([label, value]) =>
            value && (
              <div key={label} className="contents">
                <dt className="text-muted-foreground">{label}</dt>
                <dd className="wrap-anywhere">{value}</dd>
              </div>
            ),
        )}
      </dl>
    </div>
  );
}
