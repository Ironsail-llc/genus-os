/**
 * What the Inbox lists: `GET /api/decisions` (`crm/bridge/routers/decisions.py`),
 * and every call that changes one.
 *
 * One item is still settled where it always was: `POST /api/approvals/{kind}/{id}`
 * for an action, a question or a workflow approval, `POST /api/tasks/{id}/…` for
 * a task. Which of those the reader may use comes with each item (`actions`);
 * the bridge checks again.
 */
import { readBridgeReply } from "@/lib/bridge/read-reply";
import { roomLink } from "@/lib/rooms/room-id";
import { postApprovalAnswer } from "./answer";
import type { AnswerBody, AnswerOutcome, PendingItem, PendingKind } from "./pending";

const BASE = "/api/bridge/api";
export const DECISIONS_ENDPOINT = `${BASE}/decisions`;

export type DecisionState = "open" | "expired" | "practice" | "done";
export type OwnerFilter = "all" | "mine" | "unassigned";
export type DecisionAction =
  | "approve"
  | "reject"
  | "answer"
  | "resolve"
  | "dismiss"
  | "renew"
  | "open";

/** A person or a role. */
export interface Party {
  userId?: string;
  name?: string;
  role?: string;
}

/** A record to open, in the shape every screen shares. */
export interface RecordRef {
  type: string;
  id: string;
  label?: string;
}

export interface Decision {
  /** `action`, `question`, `workflow`, `task`, or a summary line's own kind. */
  kind: string;
  id: string;
  title: string;
  ref: RecordRef | null;
  owner: Party;
  backup: Party | null;
  dueAt: string | null;
  expiresAt: string | null;
  groupKey: string;
  groupLabel: string;
  groupable: boolean;
  createdAt: string | null;
  state: DecisionState;
  reason: string | null;
  /** Which version of owner, backup and due date was read. */
  rev: number;
  link: string;
  actions: DecisionAction[];
  /** The item itself, as `GET /api/approvals` lists it. */
  item: Partial<Omit<PendingItem, "kind">> & {
    kind: string;
    id: string;
    rationale?: string;
    task_title?: string;
    task_status?: string;
  };
}

export interface DecisionGroup {
  key: string;
  label: string;
  count: number;
  groupable: boolean;
}

export interface DecisionPage {
  decisions: Decision[];
  total: number;
  groups: DecisionGroup[];
  counts: Record<"open" | "mine" | "unassigned" | "overdue" | "expired" | "practice", number>;
  scope: "tenant" | "own";
}

export interface DecisionFilters {
  state: Exclude<DecisionState, "done">;
  owner: OwnerFilter;
  group: string;
  q: string;
}

export interface GroupPreviewItem {
  id: string;
  ok: boolean;
  message: string;
  title: string;
  detail: string;
  envelope: Record<string, string>;
}

export interface GroupOutcome {
  settled: number;
  decision: "approved" | "rejected";
  results: Array<{ id: string; settled: boolean; message: string }>;
}

export interface SummarySettings {
  dailySummary: boolean;
  hour: number;
  timezone: string;
}

/** A call that was refused, in the bridge's own words. */
export class DecisionRefused extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      cache: "no-store",
      ...init,
      ...(init.body ? { headers: { "Content-Type": "application/json" } } : {}),
    });
  } catch (err) {
    if (init.signal?.aborted) throw err;
    throw new DecisionRefused("The dashboard could not reach the server. Check your connection.", 0);
  }
  if (!res.ok) throw new DecisionRefused(await readBridgeReply(res), res.status);
  return (await res.json()) as T;
}

const send = <T>(method: "POST" | "PUT", path: string, body?: unknown) =>
  call<T>(path, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });

export const PAGE_SIZE = 50;

export function fetchDecisions(filters: DecisionFilters, offset: number, signal?: AbortSignal) {
  const params = new URLSearchParams({
    state: filters.state,
    owner: filters.owner,
    limit: String(PAGE_SIZE),
    offset: String(offset),
  });
  if (filters.group) params.set("group", filters.group);
  if (filters.q) params.set("q", filters.q);
  return call<DecisionPage>(`/decisions?${params}`, { signal });
}

const itemPath = ({ kind, id }: { kind: string; id: string }) =>
  `/decisions/item/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`;

export const fetchDecision = (key: { kind: string; id: string }, signal?: AbortSignal) =>
  call<Decision>(itemPath(key), { signal });

export const fetchPeople = (signal?: AbortSignal) =>
  call<{ people: Array<{ userId: string; name: string; role: string }> }>("/decisions/people", {
    signal,
  }).then((body) => body.people);

/** Only what is named changes; null goes back to the default. */
export interface OwnerChange {
  owner?: Party | null;
  backup?: Party | null;
  dueAt?: string | null;
}

export const assignDecision = (d: Decision, change: OwnerChange) =>
  send<Decision>("PUT", `${itemPath(d)}/owner`, { ...change, expectedRev: d.rev });
export const dismissDecision = (d: Decision) => send<unknown>("POST", `${itemPath(d)}/dismiss`);
export const renewDecision = (d: Decision) => send<Decision>("POST", `${itemPath(d)}/renew`);

export const previewGroup = (groupKey: string, ids: string[]) =>
  send<{ items: GroupPreviewItem[] }>("POST", "/decisions/group/preview", { groupKey, ids }).then(
    (body) => body.items,
  );
export const decideGroup = (groupKey: string, ids: string[], approved: boolean) =>
  send<GroupOutcome>("POST", "/decisions/group", { groupKey, ids, approved });

export const fetchSummarySettings = (signal?: AbortSignal) =>
  call<SummarySettings>("/decisions/settings", { signal });
export const saveSummarySettings = (settings: SummarySettings) =>
  send<SummarySettings>("PUT", "/decisions/settings", settings);

/** Answer an action, a question or a workflow approval. */
export const answerDecision = (id: string, kind: PendingKind, body: AnswerBody): Promise<AnswerOutcome> =>
  postApprovalAnswer(id, kind, body);

export type TaskVerb = "approve" | "reject" | "answer" | "resolve";

/** Settle a task through its own routes. A refusal comes back as words. */
export async function answerTask(id: string, verb: TaskVerb, note: string): Promise<AnswerOutcome> {
  const body = {
    approve: { resolution: note || "Approved" },
    resolve: { resolution: note || "Done" },
    reject: { reason: note },
    // The second of two people answering at once is refused, not recorded over the first.
    answer: { answer: note, onlyIfWaiting: true },
  }[verb];
  try {
    await send("POST", `/tasks/${encodeURIComponent(id)}/${verb}`, body);
    return { settled: true, message: null };
  } catch (err) {
    if (err instanceof DecisionRefused) return { settled: false, message: err.message };
    throw err;
  }
}

/** The item a `?item=<kind>:<id>` names, or null. */
export function itemOf(search: string): { kind: string; id: string } | null {
  const params = new URLSearchParams(search);
  if (params.get("v") !== "inbox") return null;
  const found = /^([a-z_]+):([\w-]+)$/.exec(params.get("item") ?? "");
  return found ? { kind: found[1], id: found[2] } : null;
}

const ROLE_NAMES: Record<string, string> = { admin: "Administrators", owner: "Owner" };

export function partyName(party: Party | null | undefined): string {
  if (!party) return "Nobody";
  if (party.userId) return party.name || "A teammate";
  return ROLE_NAMES[party.role ?? ""] ?? party.role ?? "Nobody";
}

/**
 * Where a record opens. The label says what the link does today: Tasks and Runs
 * open as pages, and the address already names the record for when they read it.
 */
export function refLink(ref: RecordRef | null): { href: string; label: string } | null {
  if (ref?.type === "workspace") return { href: roomLink(ref.id), label: "Open workspace" };
  if (ref?.type === "task")
    return { href: `/?v=tasks&task=${encodeURIComponent(ref.id)}`, label: "Go to Tasks" };
  if (ref?.type === "run")
    return { href: `/?v=runs&run=${encodeURIComponent(ref.id)}`, label: "Go to Runs" };
  return null;
}
