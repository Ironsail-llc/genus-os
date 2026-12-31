/**
 * The one place that builds and reads a link to a record.
 *
 * A record has exactly one link, so a list, the canvas, the inbox and a chat
 * message all lead to the same screen. Nothing else in the app may assemble one
 * of these query strings by hand; `openRecord` is how a button follows one.
 *
 * Reading is strict: a link that names no record this file knows reads as
 * `null`, and an id reaches the server only in a shape the server accepts.
 */

export const RECORD_TYPES = [
  "person",
  "company",
  "task",
  "workspace",
  "decision",
  "agent",
  "run",
  "review_item",
] as const;

export type RecordType = (typeof RECORD_TYPES)[number];

/**
 * A record by type and id. Two ids carry their parent, because their link
 * needs it: a decision's is `<kind>:<id>`, a review item's `<roomId>:<itemId>`.
 */
export interface RecordRef {
  type: RecordType;
  id: string;
  /**
   * A person's or company's organization (tenant), when it is not the one the
   * reader acts in: a parent organization lists the records of those below it.
   */
  org?: string;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_ID = 200;
const MAX_ORG = 255;

function validId(type: RecordType, id: string): boolean {
  if (!id || id.length > MAX_ID) return false;
  if (type === "person" || type === "company") return UUID.test(id);
  if (type === "decision" || type === "review_item") return /^[^:]+:.+$/.test(id);
  return true;
}

function params(ref: RecordRef): [string, string][] {
  switch (ref.type) {
    case "person":
    case "company":
      return [["v", "records"], ["type", ref.type], ["id", ref.id], ...(ref.org ? [["org", ref.org] as [string, string]] : [])];
    case "task":
      return [["v", "work"], ["tab", "tasks"], ["task", ref.id]];
    case "workspace":
      return [["v", "work"], ["room", ref.id]];
    case "decision":
      return [["v", "inbox"], ["item", ref.id]];
    case "agent":
      return [["v", "agents"], ["agent", ref.id]];
    case "run":
      return [["v", "admin"], ["tab", "runs"], ["run", ref.id]];
    case "review_item": {
      const cut = ref.id.indexOf(":");
      return [["v", "work"], ["room", ref.id.slice(0, cut)], ["item", ref.id.slice(cut + 1)]];
    }
  }
}

/** The record's link, as a query string (`?v=…`). Throws for an id no link can carry. */
export function recordHref(ref: RecordRef): string {
  if (!validId(ref.type, ref.id)) throw new Error(`Not a ${ref.type} id: ${ref.id}`);
  const query = params(ref).map(([k, v]) => `${k}=${encodeURIComponent(v).replace(/%3A/g, ":")}`);
  return `?${query.join("&")}`;
}

/** The same link as a path, for an `href`; null when no link can carry the id. */
export function recordLink(ref: { type: string; id: string }): string | null {
  const known = RECORD_TYPES.find((type) => type === ref.type);
  return known && validId(known, ref.id) ? `/${recordHref({ type: known, id: ref.id })}` : null;
}

function read(q: URLSearchParams): RecordRef | null {
  const get = (key: string) => q.get(key) ?? "";
  switch (q.get("v")) {
    case "records": {
      const type = get("type");
      if (type !== "person" && type !== "company") return null;
      const org = get("org").slice(0, MAX_ORG);
      return { type, id: get("id"), ...(org ? { org } : {}) };
    }
    case "work":
      if (q.has("task")) return { type: "task", id: get("task") };
      if (q.has("item")) return { type: "review_item", id: `${get("room")}:${get("item")}` };
      return { type: "workspace", id: get("room") };
    case "inbox":
      return { type: "decision", id: get("item") };
    case "agents":
      return { type: "agent", id: get("agent") };
    case "admin":
      return { type: "run", id: get("run") };
    default:
      return null;
  }
}

/** The record a query string names, or `null` when it names none. */
export function parseRecordHref(search: string): RecordRef | null {
  const ref = read(new URLSearchParams(search));
  return ref && validId(ref.type, ref.id) ? ref : null;
}

/** Go to a place in the app by its query string, telling whoever reads the URL. */
export function followHref(href: string): void {
  if (window.location.search !== href) {
    window.history.pushState(null, "", `${window.location.pathname}${href}`);
  }
  window.dispatchEvent(new PopStateEvent("popstate"));
}

/** Open a record from anywhere: its link becomes the page's, and Back returns. */
export function openRecord(ref: RecordRef): void {
  followHref(recordHref(ref));
}
