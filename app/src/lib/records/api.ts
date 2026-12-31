/**
 * The Records screen's reads and writes on the bridge, through the BFF proxy.
 *
 * A refused read throws `FetchRefused`, so the screen can tell "no access" from
 * "nothing there". A write never throws: it answers with an outcome the form
 * shows, because a form that loses what was typed is worse than a failed save.
 */
import { FetchRefused } from "@/lib/query/fetch-refused";
import { readBridgeReply } from "@/lib/bridge/read-reply";

const BASE = "/api/bridge/api";

export interface CompanyLink {
  companyId: string;
  companyName: string;
  role: string;
}

export interface PersonRecord {
  id: string;
  name: { firstName: string; lastName: string };
  emails: { primaryEmail: string };
  phones: { primaryPhoneNumber: string };
  jobTitle: string;
  city: string;
  linkedinUrl: string;
  company: { id: string | null; name: string } | null;
  doNotContact: boolean;
  updatedAt: string | null;
  createdAt: string | null;
}

export interface PersonRow extends PersonRecord {
  affiliations: CompanyLink[];
  lastActivityAt: string | null;
  possibleDuplicate: boolean;
}

export interface CompanyRecord {
  id: string;
  name: string;
  domainName: string;
  employees: number | null;
  address: string;
  linkedinUrl: string;
  parentCompanyId: string | null;
  updatedAt: string | null;
  createdAt: string | null;
}

export interface CompanyRow extends CompanyRecord {
  parentName: string | null;
  peopleCount: number;
  possibleDuplicate: boolean;
}

export interface CompanyStructure {
  company: CompanyRecord;
  parent: CompanyRecord | null;
  children: CompanyRecord[];
}

export interface Affiliation extends CompanyLink {
  id: string;
  personId: string;
  isActive: boolean;
  since: string | null;
  until: string | null;
}

export interface RecordTask {
  id: string;
  title: string;
  status: string;
  due_at: string | null;
}

export interface RecordNote {
  id: string;
  title: string;
  body: string;
  /** Snake case on a person's notes, camel case on a company's. */
  updated_at?: string | null;
  updatedAt?: string | null;
}

export interface Activity {
  id: number;
  occurred_at: string;
  activity_type: string;
  source_table?: string | null;
  source_id?: string | null;
  direction?: string | null;
  title?: string | null;
  snippet?: string | null;
  metadata?: Record<string, unknown> | null;
  person_id?: string | null;
  person_name?: string | null;
}

export interface RecordMessage {
  id: string;
  channel: string;
  direction: string | null;
  subject: string | null;
  body_text: string | null;
  snippet: string | null;
  occurred_at: string;
}

export interface Duplicate {
  id: string;
  name: string;
  reasons: string[];
}

export interface Page<T> {
  rows: T[];
  total: number;
  offset: number;
  hasMore: boolean;
}

export type RecordKind = "people" | "companies";

/** What a list shows: everything a saved view has to remember. */
export interface RecordsQuery {
  kind: RecordKind;
  search: string;
  /** People only. */
  role: string;
  /** People only. A company to narrow to, or `"none"` for people linked to no company. */
  company: { id: string; name: string } | "none" | null;
  /** People only: days since the last contact, or null for any time. */
  activeWithinDays: number | null;
  /** Companies only: keep companies nobody is linked to. */
  withoutPeople: boolean;
  sort: string;
  direction: "asc" | "desc";
}

export const PAGE_SIZE = 50;

export function defaultQuery(kind: RecordKind): RecordsQuery {
  return {
    kind,
    search: "",
    role: "",
    company: null,
    activeWithinDays: null,
    withoutPeople: false,
    sort: "updated",
    direction: "desc",
  };
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const endpoint = `${BASE}${path}`;
  let res: Response;
  try {
    res = await fetch(endpoint, { signal, cache: "no-store" });
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new FetchRefused(endpoint, 0);
  }
  if (!res.ok) throw new FetchRefused(endpoint, res.status);
  try {
    return (await res.json()) as T;
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new FetchRefused(endpoint, 0);
  }
}

export function pageParams(query: RecordsQuery, offset: number, limit = PAGE_SIZE): URLSearchParams {
  const params = new URLSearchParams({
    sort: query.sort,
    direction: query.direction,
    limit: String(limit),
    offset: String(offset),
  });
  if (query.search.trim()) params.set("search", query.search.trim());
  if (query.kind === "companies") {
    if (query.withoutPeople) params.set("withoutPeople", "true");
    return params;
  }
  if (query.role) params.set("role", query.role);
  if (query.company === "none") params.set("unaffiliated", "true");
  else if (query.company) params.set("companyId", query.company.id);
  if (query.activeWithinDays) params.set("activeWithinDays", String(query.activeWithinDays));
  return params;
}

type RawPage<K extends string, T> = Record<K, T[]> & { total: number; offset: number; hasMore: boolean };

export async function fetchPeoplePage(
  query: RecordsQuery,
  offset: number,
  signal?: AbortSignal,
  limit?: number,
): Promise<Page<PersonRow>> {
  const reply = await getJson<RawPage<"people", PersonRow>>(
    `/people/page?${pageParams(query, offset, limit)}`,
    signal,
  );
  return { rows: reply.people, total: reply.total, offset: reply.offset, hasMore: reply.hasMore };
}

export async function fetchCompaniesPage(
  query: RecordsQuery,
  offset: number,
  signal?: AbortSignal,
  limit?: number,
): Promise<Page<CompanyRow>> {
  const reply = await getJson<RawPage<"companies", CompanyRow>>(
    `/companies/page?${pageParams(query, offset, limit)}`,
    signal,
  );
  return { rows: reply.companies, total: reply.total, offset: reply.offset, hasMore: reply.hasMore };
}

export const fetchRoles = async (signal?: AbortSignal) =>
  (await getJson<{ roles?: { role: string; count: number }[] }>("/affiliations/roles", signal)).roles ?? [];

export const fetchPerson = (id: string, signal?: AbortSignal) => getJson<PersonRecord>(`/people/${id}`, signal);

export const fetchStructure = (id: string, signal?: AbortSignal) =>
  getJson<CompanyStructure>(`/companies/${id}/structure`, signal);

export const fetchAffiliations = async (personId: string, signal?: AbortSignal) =>
  (await getJson<{ affiliations?: Affiliation[] }>(`/people/${personId}/affiliations?activeOnly=false`, signal))
    .affiliations ?? [];

const plural = (type: "person" | "company") => (type === "person" ? "people" : "companies");

export const fetchDuplicates = async (type: "person" | "company", id: string, signal?: AbortSignal) =>
  (await getJson<{ duplicates?: Duplicate[] }>(`/${plural(type)}/${id}/duplicates`, signal)).duplicates ?? [];

export const fetchRecordTasks = async (type: "person" | "company", id: string, signal?: AbortSignal) =>
  (await getJson<{ tasks?: RecordTask[] }>(`/${plural(type)}/${id}/tasks`, signal)).tasks ?? [];

export const fetchRecordNotes = async (type: "person" | "company", id: string, signal?: AbortSignal) =>
  (
    await getJson<{ notes?: RecordNote[] }>(
      type === "person" ? `/people/${id}/notes` : `/notes?companyId=${id}`,
      signal,
    )
  ).notes ?? [];

export async function fetchHistory(
  type: "person" | "company",
  id: string,
  limit: number,
  signal?: AbortSignal,
): Promise<{ rows: Activity[]; limited: boolean }> {
  const reply = await getJson<{ activities?: Activity[]; limited?: boolean }>(
    `/${plural(type)}/${id}/timeline?limit=${limit}`,
    signal,
  );
  return { rows: reply.activities ?? [], limited: reply.limited === true };
}

export const fetchMessages = async (personId: string, limit: number, signal?: AbortSignal) =>
  (await getJson<{ messages?: RecordMessage[] }>(`/people/${personId}/messages?limit=${limit}`, signal)).messages ??
  [];

/* ── Writes ─────────────────────────────────────────────────────────────── */

export type SaveOutcome =
  | { ok: true; id: string }
  | {
      ok: false;
      message: string;
      /** A reason for a single field, by the bridge's name for it. */
      fields?: Record<string, string>;
      /** The record as it is now, when someone else changed it first. */
      current?: PersonRecord | CompanyRecord;
    };

/** The service did not say whether it saved: sending again could do it twice. */
export const UNCONFIRMED = "The service did not confirm this. Check whether it was saved before trying again.";

async function send(method: "POST" | "PATCH", path: string, body: object): Promise<SaveOutcome> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    return { ok: false, message: UNCONFIRMED };
  }
  const reply = (await res.clone().json().catch(() => null)) as Record<string, unknown> | null;
  if (res.ok) return { ok: true, id: String(reply?.id ?? "") };
  if (res.status === 403) return { ok: false, message: "Your role can read records but not change them." };
  if (res.status >= 500) return { ok: false, message: UNCONFIRMED };
  return {
    ok: false,
    message: await readBridgeReply(res),
    fields: (reply?.fields as Record<string, string>) ?? undefined,
    current: res.status === 409 ? (reply?.current as PersonRecord | CompanyRecord) : undefined,
  };
}

export type RecordFields = Record<string, string | number | boolean>;

export const createRecord = (kind: RecordKind, body: RecordFields) => send("POST", `/${kind}`, body);

/** Send only the fields that changed, and the copy they were changed from. */
export const updateRecord = (kind: RecordKind, id: string, changes: RecordFields, expected: string | null) =>
  send("PATCH", `/${kind}/${id}`, { ...changes, ...(expected ? { expectedUpdatedAt: expected } : {}) });

export const createTask = (body: RecordFields) => send("POST", "/tasks", body);
export const createNote = (body: RecordFields) => send("POST", "/notes", body);
export const linkCompany = (personId: string, companyId: string, role: string) =>
  send("POST", `/people/${personId}/affiliations`, { companyId, role });
export const endCompanyLink = (personId: string, companyId: string, role: string) =>
  send("POST", `/people/${personId}/affiliations/close`, { companyId, role });

/* ── Words ──────────────────────────────────────────────────────────────── */

export function personName(p: { name: { firstName: string; lastName: string } }): string {
  return `${p.name.firstName} ${p.name.lastName}`.trim() || "No name";
}

/** The address as a link the browser may open, or null for anything but the web. */
export function webHref(value: string): string | null {
  const text = value.trim();
  if (!text) return null;
  try {
    const url = new URL(/^[a-z][a-z0-9+.-]*:/i.test(text) ? text : `https://${text}`);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}
