/** A bridge for the Inbox that keeps state, so what a test decides is gone from the next read. */
import { vi } from "vitest";

import type { Decision } from "@/lib/inbox/decisions";

export const id = (n: number) => `${String(n).padStart(8, "0")}-0000-4000-8000-000000000000`;
export const ALICE = id(901);
export const BOB = id(902);

export function decision(n: number, over: Partial<Decision> = {}): Decision {
  const kind = over.kind ?? "action";
  const title = over.title ?? `Note ${n}`;
  return {
    kind,
    id: id(n),
    title,
    ref: null,
    owner: { role: "admin" },
    backup: { role: "owner" },
    dueAt: "2099-01-01T13:00:00Z",
    expiresAt: "2099-01-01T13:00:00Z",
    groupKey: "action:acme.note",
    groupLabel: "Acme note",
    groupable: false,
    createdAt: "2026-06-15T11:30:00Z",
    state: "open",
    reason: null,
    rev: 0,
    link: `/?v=inbox&item=${kind}:${id(n)}`,
    actions: ["approve", "reject"],
    item: {
      kind,
      id: id(n),
      run_id: "",
      agent_id: "",
      action_kind: "acme.note",
      question: title,
      detail: `Text of ${title}`,
      envelope: {},
      options: [],
      expires_at: "2099-01-01T13:00:00Z",
      created_at: "2026-06-15T11:30:00Z",
    },
    ...over,
  };
}

export const task = (n: number, over: Partial<Decision> = {}) =>
  decision(n, {
    kind: "task",
    title: "Confirm the price list",
    groupKey: "task",
    groupLabel: "Tasks that need a person",
    ref: { type: "task", id: id(n) },
    expiresAt: null,
    actions: ["resolve", "answer"],
    item: { kind: "task", id: id(n), detail: "Two suppliers changed", task_status: "IN_PROGRESS" },
    ...over,
  });

export const reply = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

export interface Call {
  method: string;
  path: string;
  params: URLSearchParams;
  body: Record<string, unknown>;
}

type Handler = (call: Call) => Response | undefined | Promise<Response | undefined>;

export function bridge(rows: Decision[], options: { scope?: "tenant" | "own"; on?: Handler } = {}) {
  const store = new Map(rows.map((row) => [row.id, row]));
  const calls: Call[] = [];
  const settle = (row: string) => store.delete(row);

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const call: Call = {
      method: init?.method ?? "GET",
      path: url.pathname.replace("/api/bridge/api", ""),
      params: url.searchParams,
      body: init?.body ? JSON.parse(String(init.body)) : {},
    };
    calls.push(call);
    const own = await options.on?.(call);
    if (own) return own;

    if (call.path === "/auth/me") return reply({ id: ALICE });
    if (call.path === "/notifications") return reply({ notifications: [] });
    if (call.path === "/decisions/settings")
      return reply(call.method === "PUT" ? call.body : { dailySummary: false, hour: 8, timezone: "UTC" });
    if (call.path === "/decisions/people")
      return reply({ people: [{ userId: ALICE, name: "Alice", role: "admin" }, { userId: BOB, name: "Bob", role: "admin" }] });

    const all = [...store.values()];
    if (call.path === "/decisions") {
      const state = call.params.get("state") ?? "open";
      const owner = call.params.get("owner") ?? "all";
      const q = (call.params.get("q") ?? "").toLowerCase();
      const matching = all.filter(
        (d) =>
          d.state === state &&
          (owner !== "mine" || d.owner.userId === ALICE) &&
          (owner !== "unassigned" || !d.owner.userId) &&
          d.title.toLowerCase().includes(q),
      );
      const group = call.params.get("group");
      const listed = matching.filter((d) => !group || d.groupKey === group);
      const offset = Number(call.params.get("offset") ?? 0);
      const groups = [...new Set(matching.map((d) => d.groupKey))].map((key) => {
        const of = matching.filter((d) => d.groupKey === key);
        return { key, label: of[0].groupLabel, count: of.length, groupable: of.every((d) => d.groupable) };
      });
      const open = all.filter((d) => d.state === "open");
      return reply({
        decisions: listed.slice(offset, offset + Number(call.params.get("limit") ?? 50)),
        total: listed.length,
        groups,
        scope: options.scope ?? "tenant",
        counts: {
          open: open.length,
          mine: open.filter((d) => d.owner.userId === ALICE).length,
          unassigned: open.filter((d) => !d.owner.userId).length,
          overdue: 0,
          expired: all.filter((d) => d.state === "expired").length,
          practice: all.filter((d) => d.state === "practice").length,
        },
      });
    }
    const one = call.path.match(/^\/decisions\/item\/[a-z_]+\/([^/]+)(\/\w+)?$/);
    if (one) {
      const row = store.get(one[1]);
      if (!row) return reply({ message: "There is no such item here." }, 404);
      if (one[2] === "/dismiss") {
        settle(row.id);
        return reply({ dismissed: true });
      }
      if (one[2] === "/renew") {
        settle(row.id);
        const fresh = decision(777, { title: row.title });
        store.set(fresh.id, fresh);
        return reply(fresh);
      }
      if (one[2] === "/owner") {
        const user = (call.body.owner as { userId?: string } | null)?.userId;
        const next = {
          ...row,
          rev: row.rev + 1,
          owner: user ? { userId: user, name: user === ALICE ? "Alice" : "Bob" } : row.owner,
        };
        store.set(row.id, next);
        return reply(next);
      }
      return reply(row);
    }
    if (call.path === "/decisions/group/preview") {
      return reply({
        items: (call.body.ids as string[]).map((row) => ({
          kind: "action", id: row, ok: true, message: "", title: store.get(row)?.title,
          detail: `Text of ${store.get(row)?.title}`, envelope: {},
        })),
      });
    }
    if (call.path === "/decisions/group") {
      const ids = call.body.ids as string[];
      ids.forEach(settle);
      return reply({
        settled: ids.length,
        decision: call.body.approved ? "approved" : "rejected",
        results: ids.map((row) => ({ kind: "action", id: row, settled: true, message: "" })),
      });
    }
    if (call.path.startsWith("/approvals/")) {
      settle(call.path.split("/")[3]);
      return reply({ settled: true });
    }
    if (call.path.startsWith("/tasks/")) {
      settle(call.path.split("/")[2]);
      return reply({ success: true });
    }
    return reply({ error: "unexpected" }, 500);
  });
  return { fetchMock, calls, store };
}
