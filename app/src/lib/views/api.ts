import type { QueryParams, QueryResult, RecordRef, SavedView, SavedViewSummary, ViewSpec } from "./types";

const BASE = "/api/bridge/api/views";

/** A refusal from the views API, with the words the server chose for it. */
export class ViewError extends Error {
  constructor(
    /** HTTP status; 0 when no answer came. */
    readonly status: number,
    message: string,
    readonly currentRev?: number,
  ) {
    super(message);
    this.name = "ViewError";
  }

  get stale(): boolean {
    return this.status === 409;
  }

  get noAccess(): boolean {
    return this.status === 401 || this.status === 403;
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, { headers: { "Content-Type": "application/json" }, ...init });
  } catch (err) {
    if (init?.signal?.aborted) throw err;
    throw new ViewError(0, "There was no answer. Check your connection and try again.");
  }
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = body?.detail;
    throw new ViewError(
      res.status,
      typeof detail?.message === "string" ? detail.message : "Something went wrong. Try again.",
      typeof detail?.currentRev === "number" ? detail.currentRev : undefined,
    );
  }
  if (body === null) throw new ViewError(0, "The answer could not be read. Try again.");
  return body as T;
}

const send = (method: string, body: unknown): RequestInit => ({ method, body: JSON.stringify(body) });

export function queryView(source: string, params: QueryParams, signal?: AbortSignal): Promise<QueryResult> {
  return call("/query", { ...send("POST", { source, params }), signal });
}

export function runViewAction(
  action: string,
  target: RecordRef,
  input: Record<string, unknown>,
  expectedRev?: number | null,
): Promise<{ ok: true; target: RecordRef; message: string }> {
  return call("/action", send("POST", { action, target, input, ...(expectedRev == null ? {} : { expectedRev }) }));
}

export const getView = (id: string, signal?: AbortSignal) =>
  call<SavedView>(`/${encodeURIComponent(id)}`, { signal });

export const listViews = async (signal?: AbortSignal) =>
  (await call<{ views: SavedViewSummary[] }>("", { signal })).views;

export const currentDraft = async (signal?: AbortSignal) =>
  (await call<{ view: SavedView | null }>("/current", { signal })).view;

const CLOCK_SLACK_MS = 10_000;

/** The view drawn since `since`, for a reply whose stream was lost on the way. */
export async function draftSince(since: Date): Promise<{ viewId: string; rev: number; title: string } | null> {
  const view = await currentDraft();
  if (!view || !(Date.parse(view.updatedAt) >= since.getTime() - CLOCK_SLACK_MS)) return null;
  return { viewId: view.id, rev: view.rev, title: view.title };
}

export const createView = (spec: ViewSpec, options: { title?: string; visibility?: "private" | "shared" } = {}) =>
  call<SavedView>("", send("POST", { spec, ...options }));

export const updateView = (
  id: string,
  expectedRev: number,
  changes: { spec?: ViewSpec; title?: string; visibility?: "private" | "shared"; save?: boolean },
) => call<SavedView>(`/${encodeURIComponent(id)}`, send("PUT", { expectedRev, ...changes }));

export const deleteView = (id: string, rev: number) =>
  call<void>(`/${encodeURIComponent(id)}?expectedRev=${rev}`, { method: "DELETE" });
