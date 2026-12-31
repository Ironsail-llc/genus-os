/**
 * The Records screen's reads and writes on the bridge, through the BFF proxy.
 *
 * A refused read throws `FetchRefused`, so the screen can tell "no access" from
 * "nothing there". A write never throws: it answers with an outcome the form
 * shows, because a form that loses what was typed is worse than a failed save.
 *
 * "Organization" is the part of the business (the tenant) that holds a record;
 * "company" is where a person works. A parent organization's list may hold the
 * records of those below it. Everything about one record goes to its own
 * organization: `org` names it when it is not the one acted in.
 */
import { ORGANIZATION_HEADER } from "@/lib/bridge/organization";
import { FetchRefused } from "@/lib/query/fetch-refused";
import { readBridgeReply } from "@/lib/bridge/read-reply";

const BASE = "/api/bridge/api";

export interface Organization {
  id: string;
  name: string;
  /** `federated`: held by a connected installation, not by this one. */
  kind: "local" | "federated";
}

/** One record, and the organization to ask when it is not the one acted in. */
export interface RecordAt {
  type: "person" | "company";
  id: string;
  org?: string;
}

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
  organization?: Organization;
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
  organization?: Organization;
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
  organization?: Organization;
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
  /** The one acted in first, then those below it. More than one makes a list of several. */
  organizations: Organization[];
  /** Those that could not be read: their rows are missing here and from the total. */
  unreadable: Organization[];
  /** Set when the list is longer than pages over several organizations can reach. */
  depthLimit?: number;
}

export type RecordKind = "people" | "companies";

/** What a list shows: everything a saved view has to remember. */
export interface RecordsQuery {
  kind: RecordKind;
  search: string;
  /** One organization of several to narrow to, or null for all of them. */
  organization: { id: string; name: string } | null;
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
    organization: null,
    role: "",
    company: null,
    activeWithinDays: null,
    withoutPeople: false,
    sort: "updated",
    direction: "desc",
  };
}

const organizationHeader = (org?: string): Record<string, string> =>
  org ? { [ORGANIZATION_HEADER]: encodeURIComponent(org) } : {};

async function getJson<T>(path: string, signal?: AbortSignal, org?: string): Promise<T> {
  const endpoint = `${BASE}${path}`;
  let res: Response;
  try {
    res = await fetch(endpoint, { signal, cache: "no-store", headers: organizationHeader(org) });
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

type RawPage<K extends string, T> = Record<K, T[]> & Omit<Page<T>, "rows" | "organizations" | "unreadable"> & {
    organizations?: Organization[];
    unreadable?: Organization[];
  };

/** Which organizations a list covers: those below the one acted in as well, or a record's own. */
export interface ListScope {
  below?: boolean;
  org?: string;
}

/** The parameters that widen a read to the organizations below, or pick one of them. */
function scoped(params: URLSearchParams, below: boolean | undefined, organization: { id: string } | null): string {
  if (below) params.set("includeBelow", "true");
  if (below && organization) params.set("organization", organization.id);
  return params.size ? `?${params}` : "";
}

const pageOf = <T,>(rows: T[], reply: Omit<RawPage<never, T>, never>): Page<T> => ({
  rows,
  total: reply.total,
  offset: reply.offset,
  hasMore: reply.hasMore,
  organizations: reply.organizations ?? [],
  unreadable: reply.unreadable ?? [],
  depthLimit: reply.depthLimit,
});

export async function fetchPeoplePage(
  query: RecordsQuery,
  offset: number,
  signal?: AbortSignal,
  limit?: number,
  scope: ListScope = {},
): Promise<Page<PersonRow>> {
  const reply = await getJson<RawPage<"people", PersonRow>>(
    `/people/page${scoped(pageParams(query, offset, limit), scope.below, query.organization)}`,
    signal,
    scope.org,
  );
  return pageOf(reply.people, reply);
}

export async function fetchCompaniesPage(
  query: RecordsQuery,
  offset: number,
  signal?: AbortSignal,
  limit?: number,
  scope: ListScope = {},
): Promise<Page<CompanyRow>> {
  const reply = await getJson<RawPage<"companies", CompanyRow>>(
    `/companies/page${scoped(pageParams(query, offset, limit), scope.below, query.organization)}`,
    signal,
    scope.org,
  );
  return pageOf(reply.companies, reply);
}

export const fetchRoles = async (organization: { id: string } | null, signal?: AbortSignal) =>
  (
    await getJson<{ roles?: { role: string; count: number }[] }>(
      `/affiliations/roles${scoped(new URLSearchParams(), true, organization)}`,
      signal,
    )
  ).roles ?? [];

export const fetchPerson = (at: RecordAt, signal?: AbortSignal) =>
  getJson<PersonRecord>(`/people/${at.id}`, signal, at.org);

export const fetchStructure = (at: RecordAt, signal?: AbortSignal) =>
  getJson<CompanyStructure>(`/companies/${at.id}/structure`, signal, at.org);

export const fetchAffiliations = async (at: RecordAt, signal?: AbortSignal) =>
  (await getJson<{ affiliations?: Affiliation[] }>(`/people/${at.id}/affiliations?activeOnly=false`, signal, at.org))
    .affiliations ?? [];

const pathOf = (at: RecordAt) => `/${at.type === "person" ? "people" : "companies"}/${at.id}`;

export const fetchDuplicates = async (at: RecordAt, signal?: AbortSignal) =>
  (await getJson<{ duplicates?: Duplicate[] }>(`${pathOf(at)}/duplicates`, signal, at.org)).duplicates ?? [];

export const fetchRecordTasks = async (at: RecordAt, signal?: AbortSignal) =>
  (await getJson<{ tasks?: RecordTask[] }>(`${pathOf(at)}/tasks`, signal, at.org)).tasks ?? [];

export const fetchRecordNotes = async (at: RecordAt, signal?: AbortSignal) =>
  (
    await getJson<{ notes?: RecordNote[] }>(
      at.type === "person" ? `/people/${at.id}/notes` : `/notes?companyId=${at.id}`,
      signal,
      at.org,
    )
  ).notes ?? [];

export async function fetchHistory(
  at: RecordAt,
  limit: number,
  signal?: AbortSignal,
): Promise<{ rows: Activity[]; limited: boolean }> {
  const reply = await getJson<{ activities?: Activity[]; limited?: boolean }>(
    `${pathOf(at)}/timeline?limit=${limit}`,
    signal,
    at.org,
  );
  return { rows: reply.activities ?? [], limited: reply.limited === true };
}

export const fetchMessages = async (at: RecordAt, limit: number, signal?: AbortSignal) =>
  (await getJson<{ messages?: RecordMessage[] }>(`/people/${at.id}/messages?limit=${limit}`, signal, at.org))
    .messages ?? [];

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

/** Nothing was written: the service would not act in that organization at all. */
export const ORGANIZATION_CLOSED =
  "This organization's records cannot be changed from here. Switching into it is off on this server, or not allowed for you.";

async function send(method: "POST" | "PATCH", path: string, body: object, org?: string): Promise<SaveOutcome> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      method,
      headers: { "Content-Type": "application/json", ...organizationHeader(org) },
      body: JSON.stringify(body),
    });
  } catch {
    return { ok: false, message: UNCONFIRMED };
  }
  const reply = (await res.clone().json().catch(() => null)) as Record<string, unknown> | null;
  if (res.ok) return { ok: true, id: String(reply?.id ?? "") };
  if (res.status === 403 && org) return { ok: false, message: ORGANIZATION_CLOSED };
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

export const createRecord = (kind: RecordKind, body: RecordFields, org?: string) =>
  send("POST", `/${kind}`, body, org);

/** Send only the fields that changed, and the copy they were changed from. */
export const updateRecord = (at: RecordAt, changes: RecordFields, expected: string | null) =>
  send("PATCH", pathOf(at), { ...changes, ...(expected ? { expectedUpdatedAt: expected } : {}) }, at.org);

export const createTask = (body: RecordFields, org?: string) => send("POST", "/tasks", body, org);
export const createNote = (body: RecordFields, org?: string) => send("POST", "/notes", body, org);
export const linkCompany = (at: RecordAt, companyId: string, role: string) =>
  send("POST", `/people/${at.id}/affiliations`, { companyId, role }, at.org);
export const endCompanyLink = (at: RecordAt, companyId: string, role: string) =>
  send("POST", `/people/${at.id}/affiliations/close`, { companyId, role }, at.org);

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
