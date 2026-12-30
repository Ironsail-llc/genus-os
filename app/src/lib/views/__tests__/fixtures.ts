import { vi } from "vitest";
import type { QueryResult, SavedView, ViewAction, ViewSpec } from "../types";

/** What the server answers for a list of tasks, as docs/VIEWS.md describes it. */
export const COMPLETE: ViewAction = {
  id: "task.complete",
  label: "Complete",
  style: "primary",
  input: [{ key: "note", label: "Note", type: "text", required: false, clearable: true, multiline: true }],
  confirm: { title: "Complete this task?", body: "It moves to Done.", button: "Complete" },
  when: { field: "status", in: ["TODO", "IN_PROGRESS"] },
};
const STATUS = [
  { value: "TODO", label: "To do" },
  { value: "IN_PROGRESS", label: "In progress" },
  { value: "DONE", label: "Done" },
];
export const UPDATE: ViewAction = {
  id: "task.update",
  label: "Edit",
  style: "secondary",
  input: [
    { key: "title", label: "Title", type: "text", required: false, clearable: false, multiline: false },
    { key: "status", label: "Status", type: "select", required: false, clearable: false, multiline: false, options: STATUS.slice(0, 2) },
  ],
  confirm: null,
  when: null,
};

export const taskRow = (n: number, cells: Record<string, string | number | null> = {}) => ({
  ref: { type: "task" as const, id: `t${n}` },
  rev: 100 + n,
  cells: { id: `t${n}`, title: `Task ${n}`, status: "TODO", owner: "sample-agent", due_at: null, created_at: "2026-01-02T09:00:00+00:00", ...cells },
});

export function tasks(overrides: Partial<QueryResult> = {}): QueryResult {
  const rows = overrides.rows ?? [taskRow(1), taskRow(2, { status: "DONE" })];
  return {
    source: "tasks",
    columns: [
      { key: "title", label: "Title", type: "text", sortable: true, filterable: true, edit: { action: "task.update", input: "title" } },
      { key: "status", label: "Status", type: "badge", sortable: true, filterable: true, options: STATUS, edit: { action: "task.update", input: "status" } },
      { key: "owner", label: "Owner", type: "text", sortable: true, filterable: true },
      { key: "due_at", label: "Due", type: "date", sortable: true, filterable: true },
    ],
    defaultColumns: ["title", "status", "owner"],
    titleField: "title",
    dateField: "created_at",
    total: rows.length,
    actions: [COMPLETE, UPDATE],
    ...overrides,
    rows,
  };
}

export const TASK_SPEC: ViewSpec = {
  version: 1,
  title: "Open tasks",
  blocks: [{ id: "b1", component: "render_data_table", source: { name: "tasks", params: { filters: [], sort: [], search: "", limit: 50, offset: 0 } }, props: {} }],
};

export const savedView = (overrides: Partial<SavedView> = {}): SavedView => ({
  id: "v1",
  title: "Open tasks",
  visibility: "private",
  state: "draft",
  rev: 1,
  ownerId: "u1",
  ownerName: "Sample Person",
  mine: true,
  canEdit: true,
  canSave: true,
  createdAt: "2026-01-02T09:00:00+00:00",
  updatedAt: "2026-01-02T09:00:00+00:00",
  link: "/?v=work&tab=views&view=v1",
  spec: TASK_SPEC,
  ...overrides,
});

type Answer = unknown | ((body: Record<string, unknown>, url: string) => unknown);
export const refusal = (status: number, message: string, extra: Record<string, unknown> = {}) =>
  new Response(JSON.stringify({ detail: { error: "refused", message, ...extra } }), { status });

/** A stand-in for `/api/views`; keys are `"POST /query"`, `"GET /v1"`. */
export function mockViews(answers: Record<string, Answer>) {
  const sent: { route: string; body: Record<string, unknown> }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace("/api/bridge/api/views", "");
    const route = `${init?.method ?? "GET"} ${path.split("?")[0]}`.trim();
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    sent.push({ route, body });
    const answer = answers[route];
    if (answer === undefined) return refusal(404, "not found");
    const value = typeof answer === "function" ? await answer(body, path) : answer;
    return value instanceof Response ? value : new Response(JSON.stringify(value), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return {
    sent,
    answers,
    calls: (route: string) => sent.filter((s) => s.route === route).map((s) => s.body),
  };
}
