/**
 * The view contract, as the app sees it. The server owns every rule
 * (`robothor/views`); docs/VIEWS.md is the reference.
 */

export type RecordType =
  | "person" | "company" | "task" | "workspace" | "decision" | "agent" | "run" | "review_item";

export interface RecordRef {
  type: RecordType;
  id: string;
}

export type FilterOp = "eq" | "neq" | "gt" | "gte" | "lt" | "lte" | "in" | "contains" | "is_null";
export type CellValue = string | number | boolean | null;

export interface ViewFilter {
  field: string;
  op: FilterOp;
  value?: CellValue | CellValue[];
}

export interface ViewSort {
  field: string;
  dir: "asc" | "desc";
}

export interface ViewGroup {
  field?: string;
  measure?: "count" | "sum" | "avg" | "min" | "max";
  of?: string;
  bucket?: "day" | "week" | "month";
}

export interface QueryParams {
  filters?: ViewFilter[];
  sort?: ViewSort[];
  search?: string;
  limit?: number;
  offset?: number;
  group?: ViewGroup;
}

export interface ViewSource {
  name: string;
  params?: QueryParams;
}

/** One block: a live `source`, or fixed data in `props`. */
export interface ViewBlock {
  id: string;
  component: string;
  source?: ViewSource;
  props?: Record<string, unknown>;
  /** Which actions to offer; left out, every one this person may take. */
  actions?: string[];
}

export interface ViewSpec {
  version: 1;
  title: string;
  blocks: ViewBlock[];
}

export interface Option {
  value: string;
  label: string;
}

export interface ViewColumn {
  key: string;
  label: string;
  type: "text" | "number" | "date" | "boolean" | "badge";
  sortable: boolean;
  filterable: boolean;
  options?: Option[];
  /** Present when this person may change the cell in place. */
  edit?: { action: string; input: string };
}

export interface ViewRow {
  ref: RecordRef | null;
  /** Sent back as `expectedRev`; null when the record has none. */
  rev: number | null;
  cells: Record<string, CellValue>;
}

export interface ActionInput {
  key: string;
  label: string;
  type: "text" | "number" | "boolean" | "date" | "select";
  required: boolean;
  clearable: boolean;
  multiline: boolean;
  hint?: string;
  options?: Option[];
}

/** An action as the server describes it. The app never writes its own. */
export interface ViewAction {
  id: string;
  label: string;
  style: "primary" | "secondary" | "destructive";
  input: ActionInput[];
  confirm: { title: string; body: string; button: string } | null;
  /** The rows it fits; the server decides in the end. */
  when: { field: string; in: string[] } | null;
}

export interface QueryResult {
  source: string;
  columns: ViewColumn[];
  defaultColumns: string[];
  titleField: string;
  dateField: string;
  rows: ViewRow[];
  total: number;
  actions: ViewAction[];
}

export interface SavedViewSummary {
  id: string;
  title: string;
  visibility: "private" | "shared";
  state: "draft" | "saved";
  rev: number;
  ownerId: string;
  ownerName: string | null;
  mine: boolean;
  canEdit: boolean;
  /** Whether this person's role may keep views at all. */
  canSave: boolean;
  createdAt: string;
  updatedAt: string;
  link: string;
}

export interface SavedView extends SavedViewSummary {
  spec: ViewSpec;
}

/** What a chat message says about the screen: ids only, re-read by the server. */
export interface UiContext {
  place?: string;
  roomId?: string;
  viewId?: string;
  selection: RecordRef[];
}
