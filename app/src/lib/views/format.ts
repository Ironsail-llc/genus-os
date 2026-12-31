import type { CellValue, FilterOp, ViewColumn, ViewFilter } from "./types";

const DAY = /^\d{4}-\d{2}-\d{2}$/;

export function formatDate(value: string): string {
  const date = new Date(DAY.test(value) ? `${value}T00:00` : value);
  if (Number.isNaN(date.getTime())) return value;
  const sameYear = date.getFullYear() === new Date().getFullYear();
  const midnightUtc = /T00:00:00(\.0+)?(\+00:00|Z)$/.test(value);
  return date.toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    ...(sameYear ? {} : { year: "numeric" }),
    ...(DAY.test(value) || midnightUtc
      ? { timeZone: midnightUtc ? "UTC" : undefined }
      : { hour: "numeric", minute: "2-digit" }),
  });
}

/** `now-30d`, as a saved filter keeps it, in words. */
function relativeDay(value: string): string | null {
  const [, base, sign, count] = /^(now|today)(?:([+-])(\d+)d)?$/.exec(value) ?? [];
  if (!base) return null;
  if (!count) return base;
  const days = `${Number(count)} ${Number(count) === 1 ? "day" : "days"}`;
  return sign === "-" ? `${days} ago` : `${days} from now`;
}

/** A cell as text; "" when there is nothing in it. */
export function formatCell(column: ViewColumn | undefined, value: CellValue | undefined): string {
  if (value === null || value === undefined || value === "") return "";
  const option = column?.options?.find((o) => o.value === value);
  if (option) return option.label;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (column?.type === "date" && typeof value === "string") return relativeDay(value) ?? formatDate(value);
  if (typeof value === "number") return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (column?.type === "badge") {
    const words = String(value).replace(/_/g, " ").toLowerCase();
    return words.charAt(0).toUpperCase() + words.slice(1);
  }
  return String(value);
}

const TEXT_OPS: FilterOp[] = ["contains", "eq", "neq", "is_null"];

/** The operators the filter form offers. The server takes a few more. */
export function opsFor(column: ViewColumn): FilterOp[] {
  if (column.type === "boolean") return ["eq"];

  if (column.type === "number" || column.type === "date") return ["gte", "lte", "eq", "is_null"];
  return column.options ? ["eq", "neq", "is_null"] : TEXT_OPS;
}

export function opLabel(op: FilterOp, column: ViewColumn): string {
  const date = column.type === "date";
  return {
    eq: "is",
    neq: "is not",
    contains: "contains",
    gt: date ? "is after" : "is more than",
    gte: date ? "is on or after" : "is at least",
    lt: date ? "is before" : "is less than",
    lte: date ? "is on or before" : "is at most",
    in: "is one of",
    is_null: "is empty",
  }[op];
}

export function filterText(filter: ViewFilter, columns: ViewColumn[]): string {
  const column = columns.find((c) => c.key === filter.field);
  // An id is no word for a person: say what it picks out.
  if (filter.field === "company_id") {
    if (filter.op === "is_null") return filter.value === false ? "Linked to a company" : "Not linked to a company";
    return filter.op === "neq" ? "Not at one company" : "At one company";
  }
  if (!column) return "One record";
  if (filter.op === "is_null") return `${column.label} ${filter.value === false ? "is not empty" : "is empty"}`;
  const values = Array.isArray(filter.value) ? filter.value : [filter.value ?? null];
  return `${column.label} ${opLabel(filter.op, column)} ${values.map((v) => formatCell(column, v)).join(", ")}`;
}
