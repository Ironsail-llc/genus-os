/**
 * Client types and Bridge API calls for Review List workspaces (``rooms.kind = 'review'``).
 */
import { roomEndpoint, RoomRequestError } from "./api";
import { FetchRefused } from "@/lib/query/fetch-refused";

export type ReviewColumnType = "text" | "number" | "badge" | "date" | "link" | "boolean";
export type ReviewEditableType = "text" | "number" | "select" | "boolean";
export type ReviewActionStyle = "primary" | "secondary" | "destructive";

export interface ReviewColumn {
  key: string;
  label: string;
  type: ReviewColumnType;
  sortable?: boolean;
  filterable?: boolean;
  default_visible?: boolean;
  format?: string;
}

export interface ReviewStatus {
  id: string;
  label: string;
  needs_decision: boolean;
}

export interface ReviewEditableField {
  key: string;
  label: string;
  type: ReviewEditableType;
  options?: Array<string | number | boolean>;
}

export interface ReviewAction {
  id: string;
  label: string;
  style: ReviewActionStyle;
  next_status: string;
  requires_reason?: boolean;
  requires_fields?: string[];
  approves_action?: boolean;
  cancels_action?: boolean;
}

export interface ReviewSchema {
  item_kind: string;
  columns: ReviewColumn[];
  statuses: ReviewStatus[];
  editable_fields?: ReviewEditableField[];
  actions: ReviewAction[];
}

/** What this list calls a status. */
export function statusLabel(schema: ReviewSchema, statusId: string): string {
  return schema.statuses.find((s) => s.id === statusId)?.label ?? statusId;
}

export type ReviewSection =
  | { kind: "summary"; title?: string; text: string }
  | { kind: "reasons"; title?: string; items: string[] }
  | { kind: "evidence_links"; title?: string; links: Array<{ label: string; url: string; note?: string }> }
  | {
      kind: "draft_email";
      title?: string;
      from?: string;
      reply_to?: string;
      to?: string[];
      subject?: string;
      body: string;
      expires_at?: string;
    }
  | { kind: "metrics"; title?: string; items: Array<{ label: string; value: string; note?: string }> }
  | { kind: "key_value"; title?: string; rows: Array<{ label: string; value: string }> }
  | { kind: "markdown"; title?: string; content: string };

export interface ReviewItem {
  id: string;
  roomId: string;
  externalKey: string;
  itemKind: string;
  title: string;
  subtitle: string;
  status: string;
  needsDecision: boolean;
  priorityScore: number | null;
  fields: Record<string, unknown>;
  suggestedFields: Record<string, unknown>;
  sections: ReviewSection[];
  crmPersonId: string | null;
  crmCompanyId: string | null;
  operationActionId: string | null;
  rev: number;
  decidedBy: string | null;
  decidedAt: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface ReviewDecision {
  id: string;
  itemId: string;
  itemRev: number;
  actionId: string;
  fromStatus: string;
  toStatus: string;
  decidedBy: string;
  reason: string;
  fieldChanges: Record<string, unknown>;
  operationActionId: string | null;
  createdAt: string | null;
}

export interface ReviewFilter {
  field: string;
  op: "eq" | "neq" | "gt" | "gte" | "lt" | "lte" | "in" | "contains" | "is_null";
  value?: unknown;
}

export interface ReviewSort {
  field: string;
  dir: "asc" | "desc";
}

export interface ReviewView {
  id: string;
  roomId: string;
  name: string;
  filters: ReviewFilter[];
  sort: ReviewSort[];
  columns: string[];
  shared: boolean;
  isDefault: boolean;
  createdBy: string;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface LinkedOperationAction {
  id: string;
  kind: string;
  status: string;
  payload: Record<string, unknown>;
  expiresAt: string | null;
  decidedBy: string | null;
  decidedAt: string | null;
}

export interface SuggestedReviewView {
  filters: ReviewFilter[];
  sort: ReviewSort[];
  search: string;
  selectItemId: string | null;
  label: string;
  updatedAt?: string | null;
}

export interface DecidePayload {
  actionId: string;
  expectedRev: number;
  reason: string;
  fields: Record<string, unknown>;
}

export interface BulkDecideItemRef {
  itemId: string;
  expectedRev: number;
}

export interface BulkDecidePayload {
  items: BulkDecideItemRef[];
  actionId: string;
  reason?: string;
  fieldUpdates?: Record<string, unknown>;
}

export interface BulkDecidedEntry {
  itemId: string;
  item: ReviewItem;
  decision: ReviewDecision;
}

export interface BulkConflictEntry {
  itemId: string;
  expectedRev: number;
  currentRev: number;
}

export interface BulkErrorEntry {
  itemId: string;
  error: string;
}

export interface BulkDecideResult {
  decided: BulkDecidedEntry[];
  conflicts: BulkConflictEntry[];
  errors: BulkErrorEntry[];
}

async function getJson<T>(endpoint: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(endpoint, { signal, cache: "no-store" });
  if (!res.ok) throw new FetchRefused(endpoint, res.status);
  return (await res.json()) as T;
}

async function mutateJson<T>(endpoint: string, method: string, body?: unknown): Promise<T> {
  const res = await fetch(endpoint, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) throw new RoomRequestError(endpoint, res.status, data);
  return data as T;
}

export interface ReviewItemsPage {
  items: ReviewItem[];
  /** Every matching item, on this page or not. */
  total: number;
  /** The same, by status. */
  counts: Record<string, number>;
}

/** One page of a review list. An answer without totals is the whole list. */
export async function fetchReviewItems(
  roomId: string,
  opts: { filters?: ReviewFilter[]; sort?: ReviewSort[]; search?: string; offset?: number } = {},
  signal?: AbortSignal,
): Promise<ReviewItemsPage> {
  const params = new URLSearchParams();
  if (opts.filters?.length) params.set("filters", JSON.stringify(opts.filters));
  if (opts.sort?.length) params.set("sort", JSON.stringify(opts.sort));
  if (opts.search?.trim()) params.set("search", opts.search.trim());
  if (opts.offset) params.set("offset", String(opts.offset));
  const qs = params.toString();
  const data = await getJson<Partial<ReviewItemsPage>>(
    roomEndpoint(roomId, `/review/items${qs ? `?${qs}` : ""}`),
    signal,
  );
  const items = Array.isArray(data?.items) ? data.items : [];
  const counts: Record<string, number> = {};
  for (const item of items) counts[item.status] = (counts[item.status] ?? 0) + 1;
  return { items, total: data?.total ?? items.length, counts: data?.counts ?? counts };
}

export async function fetchReviewItem(
  roomId: string,
  itemId: string,
  signal?: AbortSignal,
): Promise<{
  item: ReviewItem;
  decisions: ReviewDecision[];
  linkedAction?: LinkedOperationAction | null;
}> {
  return getJson<{
    item: ReviewItem;
    decisions: ReviewDecision[];
    linkedAction?: LinkedOperationAction | null;
  }>(roomEndpoint(roomId, `/review/items/${encodeURIComponent(itemId)}`), signal);
}

export async function fetchSuggestedReviewView(
  roomId: string,
  signal?: AbortSignal,
): Promise<SuggestedReviewView | null> {
  const data = await getJson<{ suggestedView?: SuggestedReviewView | null }>(
    roomEndpoint(roomId, "/review/suggested-view"),
    signal,
  );
  return data?.suggestedView ?? null;
}

export async function clearSuggestedReviewView(roomId: string): Promise<void> {
  await mutateJson<{ cleared: boolean }>(roomEndpoint(roomId, "/review/suggested-view"), "DELETE");
}

export async function decideReviewItem(
  roomId: string,
  itemId: string,
  payload: DecidePayload,
): Promise<{ item: ReviewItem; decision: ReviewDecision }> {
  return mutateJson<{ item: ReviewItem; decision: ReviewDecision }>(
    roomEndpoint(roomId, `/review/items/${encodeURIComponent(itemId)}/decide`),
    "POST",
    payload,
  );
}

export async function bulkDecideReviewItems(
  roomId: string,
  payload: BulkDecidePayload,
): Promise<BulkDecideResult> {
  return mutateJson<BulkDecideResult>(
    roomEndpoint(roomId, "/review/items/bulk-decide"),
    "POST",
    payload,
  );
}

export async function fetchReviewViews(roomId: string, signal?: AbortSignal): Promise<ReviewView[]> {
  const data = await getJson<{ views?: ReviewView[] }>(roomEndpoint(roomId, "/review/views"), signal);
  return Array.isArray(data?.views) ? data.views : [];
}

export async function createReviewView(
  roomId: string,
  body: { name: string; filters: ReviewFilter[]; sort: ReviewSort[]; columns: string[]; shared?: boolean },
): Promise<ReviewView> {
  return mutateJson<ReviewView>(roomEndpoint(roomId, "/review/views"), "POST", body);
}

export async function deleteReviewView(roomId: string, viewId: string): Promise<void> {
  await mutateJson<{ deleted: string }>(
    roomEndpoint(roomId, `/review/views/${encodeURIComponent(viewId)}`),
    "DELETE",
  );
}
