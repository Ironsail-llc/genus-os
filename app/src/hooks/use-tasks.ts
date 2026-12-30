"use client";

import { useCallback, useEffect, useMemo, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { DECISIONS_QUERY_KEY } from "@/lib/inbox/pending";
import { useAppQueryClient } from "@/lib/query/query-client";
import { executeTool, refusalOf } from "@/lib/query/fetch-refused";
import { useEventStream } from "@/lib/event-bus/use-event-stream";

export interface Task {
  id: string;
  title: string;
  status: "TODO" | "IN_PROGRESS" | "REVIEW" | "DONE";
  body?: string;
  dueAt?: string;
  priority?: string;
  assignedToAgent?: string;
  createdByAgent?: string;
  tags?: string[];
  slaDeadlineAt?: string;
  parentTaskId?: string;
  resolution?: string;
  requiresHuman?: boolean;
  escalationCount?: number;
  startedAt?: string;
  updatedAt?: string;
  createdAt?: string;
  // Phase 4 — planner-set fields surfaced for the operator.
  objective?: string;
  nextAction?: string;
  nextActionAgent?: string;
  questionForOperator?: string;
}

interface UseTasksOptions {
  agentFilter?: string;
  priorityFilter?: string;
  live?: boolean;
  /** Leave finished tasks out, so they do not use up the limit. */
  openOnly?: boolean;
  /** How many of the newest to read; 100 when not given. */
  limit?: number;
}

const STALE_MS = 30_000; // a reader mounting within 30s paints from cache

type TaskScope = Pick<UseTasksOptions, "openOnly" | "limit">;

/** The cache entry for one filtered board, shared by every reader of it. */
export function tasksQueryKey(agentFilter?: string, priorityFilter?: string, scope: TaskScope = {}) {
  return [
    "tasks",
    {
      agentFilter: agentFilter ?? null,
      priorityFilter: priorityFilter ?? null,
      // Left out of the key when not given.
      ...scope,
    },
  ] as const;
}

async function fetchTaskList(
  signal: AbortSignal,
  agentFilter?: string,
  priorityFilter?: string,
  scope: TaskScope = {}
): Promise<Task[]> {
  // What is undefined is not sent.
  const params = {
    assignedToAgent: agentFilter || undefined,
    priority: priorityFilter || undefined,
    excludeResolved: scope.openOnly ? "true" : undefined,
    limit: String(scope.limit ?? 100),
  };
  const json = await executeTool("list_tasks", params, signal);
  return json.data?.tasks || [];
}

const TASK_EVENTS = ["created", "updated", "resolved", "answered", "approved", "rejected"].map((name) => `task.${name}`);

/** Every task list there is: a change to one task can move it in any of them. */
const ALL_TASKS = { queryKey: ["tasks"] };

/**
 * Hook for fetching tasks with optional SSE live updates.
 *
 * Every reader of the same filters shares one cache entry and one request
 * (the shell's badges, the home metrics and the board). When `live=true`, the
 * reader subscribes to the agent event stream and refreshes the shared entry
 * on any task event (`TASK_EVENTS`). A tab that
 * comes back after the entry went stale reads it again once.
 */
export function useTasks(options: UseTasksOptions = {}) {
  const { agentFilter, priorityFilter, live = false, openOnly, limit } = options;
  const client = useAppQueryClient();
  const queryKey = useMemo(
    () => tasksQueryKey(agentFilter, priorityFilter, { openOnly, limit }),
    [agentFilter, priorityFilter, openOnly, limit]
  );
  const query = useQuery(
    {
      queryKey,
      queryFn: ({ signal }) => fetchTaskList(signal, agentFilter, priorityFilter, { openOnly, limit }),
      staleTime: STALE_MS,
    },
    client
  );
  const tasks = useMemo(() => query.data ?? [], [query.data]);
  // A refused fetch must be reportable: an empty board and an unreachable
  // board look identical to the operator otherwise.
  const error = refusalOf(query.error);
  const isLoading = query.isFetching || query.isPending;

  const { refetch: refetchQuery } = query;
  const fetchTasks = useCallback(async () => {
    await refetchQuery();
  }, [refetchQuery]);

  /** Write the shared entry, so every reader moves at once. */
  const setTasks = useCallback(
    (next: Task[] | ((prev: Task[]) => Task[])) => {
      client.setQueryData<Task[]>(queryKey, (prev) =>
        typeof next === "function" ? next(prev ?? []) : next
      );
    },
    [client, queryKey]
  );

  // SSE live updates
  const { events } = useEventStream({
    streams: ["agent"],
    enabled: live,
    maxEvents: 20,
  });

  // Refetch when task events arrive
  const lastEventIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (!live || events.length === 0) return;
    const latest = events[0];
    if (latest.id !== lastEventIdRef.current && TASK_EVENTS.includes(latest.type)) {
      lastEventIdRef.current = latest.id;
      void client.invalidateQueries(ALL_TASKS);
    }
  }, [events, live, client]);

  /**
   * One write to one task: the board moves at once, and goes back if the
   * server refuses it or never answers. Says whether the server took it.
   */
  const write = useCallback(
    async (taskId: string, change: Partial<Task>, tool: string, params: Record<string, unknown>): Promise<boolean> => {
      const previousTasks = tasks;
      setTasks((prev) => prev.map((t) => (t.id === taskId ? { ...t, ...change } : t)));
      try {
        const res = await fetch("/api/actions/execute", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tool, params }),
        });
        if (res.ok) {
          void client.invalidateQueries(ALL_TASKS);
          // The Inbox lists the tasks that need a person.
          void client.invalidateQueries({ queryKey: DECISIONS_QUERY_KEY });
          return true;
        }
      } catch {
        // No answer: rolled back below, like a refusal.
      }
      setTasks(previousTasks);
      return false;
    },
    [client, tasks, setTasks]
  );

  const updateTaskStatus = useCallback(
    async (taskId: string, newStatus: string, resolution?: string) => {
      const status = newStatus as Task["status"];
      await write(taskId, { status }, "update_task", { task_id: taskId, status, resolution });
    },
    [write]
  );

  // Approve a REVIEW task (moves to DONE)
  const approveTask = useCallback(
    async (taskId: string, resolution: string) => {
      await write(taskId, { status: "DONE" }, "approve_task", { task_id: taskId, resolution });
    },
    [write]
  );

  // Reject a REVIEW task (moves back to IN_PROGRESS)
  const rejectTask = useCallback(
    async (taskId: string, reason: string) => {
      await write(taskId, { status: "IN_PROGRESS" }, "reject_task", { task_id: taskId, reason });
    },
    [write]
  );

  // Resolve any non-DONE task with a resolution note
  const resolveTask = useCallback(
    async (taskId: string, resolution: string) => {
      await write(taskId, { status: "DONE" }, "resolve_task", { task_id: taskId, resolution });
    },
    [write]
  );

  // Phase 4 — answer a planner-set question_for_operator. Clears the
  // question, resets escalation_count, optionally advances status. Returns
  // whether the POST succeeded, so the caller can keep the operator's typed
  // answer for retry when it didn't.
  const answerQuestion = useCallback(
    (taskId: string, answer: string, advanceTo?: Task["status"]): Promise<boolean> =>
      write(
        taskId,
        {
          questionForOperator: undefined,
          requiresHuman: false,
          escalationCount: 0,
          ...(advanceTo ? { status: advanceTo } : {}),
        },
        "answer_question",
        { task_id: taskId, answer, advanceTo, channel: "helm" }
      ),
    [write]
  );

  return {
    tasks,
    isLoading,
    error,
    refetch: fetchTasks,
    updateTaskStatus,
    approveTask,
    rejectTask,
    resolveTask,
    answerQuestion,
  };
}
