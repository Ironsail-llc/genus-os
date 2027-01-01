"use client";

import { useEffect, useState, type ReactNode } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Ban, Building2, Copy, Lock, Network, TriangleAlert, Users, X } from "lucide-react";

import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { absoluteTime, relativeTime } from "@/lib/inbox/pending";
import { refusalOf } from "@/lib/query/fetch-refused";
import { useAppQueryClient } from "@/lib/query/query-client";
import {
  PAGE_SIZE,
  defaultQuery,
  fetchCompaniesPage,
  fetchPeoplePage,
  fetchRoles,
  personName,
  type CompanyRow,
  type Organization,
  type Page,
  type PersonRow,
  type RecordsQuery,
} from "@/lib/records/api";
import { cn } from "@/lib/utils";
import { useSettled } from "./company-picker";
import { PickCompanyDialog } from "./record-dialogs";

/** Stored words such as a role, with a capital for the screen. */
export const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

export function DoNotContact() {
  return (
    <Badge variant="outline" className="border-destructive/40 bg-destructive/10 text-destructive">
      <Ban aria-hidden /> Do not contact
    </Badge>
  );
}

export function PossibleDuplicate() {
  return (
    <Badge variant="outline" className="border-warning/40 bg-warning/10">
      <Copy aria-hidden /> Possible duplicate
    </Badge>
  );
}

/** Which organization holds a record: never drawn like the company a person works for. */
export function OrganizationTag({ organization }: { organization: Organization }) {
  const where = organization.kind === "federated" ? ", on a connected server" : "";
  return (
    <Badge variant="secondary" className="max-w-full shrink" title={`Organization: ${organization.name}${where}`}>
      <Network aria-hidden />
      <span className="truncate">
        <span className="sr-only">Organization: </span>
        {organization.name}
      </span>
    </Badge>
  );
}

/** Why a read failed, in words, and the way out of it. */
export function ReadFailure({ what, error, onRetry }: { what: string; error: unknown; onRetry: () => void }) {
  if (refusalOf(error)?.status === 403) {
    return (
      <EmptyState
        icon={Lock}
        title={`You do not have access to ${what}`}
        description="Ask an owner or admin if you need it."
      />
    );
  }
  return (
    <EmptyState
      icon={TriangleAlert}
      title={`${sentence(what)} could not be loaded`}
      description="Nothing was changed. Check your connection and try again."
      action={{ label: "Try again", onClick: onRetry }}
    />
  );
}

interface Column<T> {
  label: string;
  /** The server's sort key; a column without one does not sort. */
  sort?: string;
  /** Hidden until the list is this wide. */
  className?: string;
  cell: (row: T) => ReactNode;
}

function Ago({ at, never }: { at: string | null; never: string }) {
  return at ? <span title={absoluteTime(at)}>{relativeTime(at)}</span> : <>{never}</>;
}

/** Where a person belongs: their links, else the company on their own row. */
function companiesOf(p: PersonRow): string {
  const names = [...new Set(p.affiliations.map((a) => a.companyName))];
  if (!names.length) return p.company?.name ?? "";
  return names.length > 2 ? `${names[0]} and ${names.length - 1} more` : names.join(", ");
}

const WIDE = "hidden @2xl:table-cell";
const WIDER = "hidden @4xl:table-cell";

const PEOPLE_COLUMNS: Column<PersonRow>[] = [
  {
    label: "Name",
    sort: "name",
    cell: (p) => (
      <Named name={personName(p)} detail={companiesOf(p) || p.emails.primaryEmail}>
        {p.doNotContact && <DoNotContact />}
        {p.possibleDuplicate && <PossibleDuplicate />}
      </Named>
    ),
  },
  { label: "Company", sort: "company", className: WIDE, cell: companiesOf },
  {
    label: "Role",
    className: WIDE,
    cell: (p) => [...new Set(p.affiliations.map((a) => sentence(a.role)))].join(", ") || p.jobTitle,
  },
  { label: "Email", className: WIDER, cell: (p) => p.emails.primaryEmail },
  {
    label: "Last activity",
    sort: "lastActivity",
    className: WIDE,
    cell: (p) => <Ago at={p.lastActivityAt} never="None yet" />,
  },
];

const COMPANY_COLUMNS: Column<CompanyRow>[] = [
  {
    label: "Name",
    sort: "name",
    cell: (c) => (
      <Named name={c.name} detail={`${c.peopleCount} ${c.peopleCount === 1 ? "person" : "people"}`}>
        {c.possibleDuplicate && <PossibleDuplicate />}
      </Named>
    ),
  },
  { label: "Part of", className: WIDE, cell: (c) => c.parentName },
  { label: "Website", className: WIDER, cell: (c) => c.domainName },
  { label: "People", sort: "people", className: WIDE, cell: (c) => c.peopleCount.toLocaleString() },
  { label: "Updated", sort: "updated", className: WIDE, cell: (c) => <Ago at={c.updatedAt} never="" /> },
];

const ORGANIZATION_COLUMN: Column<PersonRow | CompanyRow> = {
  label: "Organization",
  className: WIDE,
  cell: (r) => r.organization && <OrganizationTag organization={r.organization} />,
};

/** The row's one button: a click anywhere on the row lands on the same handler. */
function Named({ name, detail, children }: { name: string; detail: string; children: ReactNode }) {
  return (
    <div className="min-w-0 space-y-0.5">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <button type="button" className="rounded-sm text-left font-medium [overflow-wrap:anywhere]">
          {name}
        </button>
        {children}
      </div>
      {detail && <p className="truncate text-xs text-muted-foreground @2xl:hidden">{detail}</p>}
    </div>
  );
}

const SORTS: Record<RecordsQuery["kind"], { value: string; label: string }[]> = {
  people: [
    { value: "updated:desc", label: "Recently updated" },
    { value: "lastActivity:desc", label: "Last activity" },
    { value: "created:desc", label: "Recently added" },
    { value: "name:asc", label: "Name" },
    { value: "company:asc", label: "Company" },
  ],
  companies: [
    { value: "updated:desc", label: "Recently updated" },
    { value: "people:desc", label: "Most people" },
    { value: "created:desc", label: "Recently added" },
    { value: "name:asc", label: "Name" },
  ],
};
/** The direction a column starts in; choosing it again turns it round. */
const STARTS_UP = new Set(["name", "company"]);

export function RecordsList({
  query,
  offset,
  onQuery,
  onOffset,
  openId,
  onOpen,
  onOrganizations,
  onAdd,
  enabled,
  actions,
}: {
  query: RecordsQuery;
  offset: number;
  /** A changed list; it always starts at its first page. */
  onQuery: (query: RecordsQuery) => void;
  onOffset: (offset: number) => void;
  openId: string | null;
  /** `org` is set when another organization than the one acted in holds the record. */
  onOpen: (id: string, org?: string) => void;
  /** The organizations this list covers, the one acted in first. */
  onOrganizations: (organizations: Organization[]) => void;
  /** Absent for a role that may only read. */
  onAdd?: () => void;
  enabled: boolean;
  actions?: ReactNode;
}) {
  const client = useAppQueryClient();
  const { kind } = query;
  const people = kind === "people";
  const [picking, setPicking] = useState(false);
  const search = useSettled(query.search);
  const asked = { ...query, search };
  const list = useQuery<Page<PersonRow | CompanyRow>>(
    {
      queryKey: ["records", kind, "page", asked, offset],
      queryFn: ({ signal }) =>
        (people ? fetchPeoplePage : fetchCompaniesPage)(asked, offset, signal, undefined, { below: true }),
      placeholderData: keepPreviousData,
      staleTime: 15_000,
      enabled,
    },
    client,
  );
  const roles = useQuery(
    {
      queryKey: ["records", "roles", query.organization?.id],
      queryFn: ({ signal }) => fetchRoles(query.organization, signal),
      staleTime: 300_000,
      enabled: enabled && people,
    },
    client,
  );

  const set = (change: Partial<RecordsQuery>) => onQuery({ ...query, ...change });
  const page = list.data;
  const organizations = page?.organizations;
  useEffect(() => {
    if (organizations) onOrganizations(organizations);
  }, [organizations, onOrganizations]);
  // With one organization there is nothing to tell apart, and nothing is said.
  const several = (organizations?.length ?? 0) > 1;
  const own = organizations?.[0]?.id;
  const [name, ...rest] = (people ? PEOPLE_COLUMNS : COMPANY_COLUMNS) as Column<PersonRow | CompanyRow>[];
  const columns = several ? [name, ORGANIZATION_COLUMN, ...rest] : [name, ...rest];
  const filtered = Boolean(
    query.organization ||
    query.search.trim() || query.role || query.company || query.activeWithinDays || query.withoutPeople,
  );
  const sortBy = (sort: string) =>
    set({
      sort,
      direction:
        query.sort === sort ? (query.direction === "asc" ? "desc" : "asc") : STARTS_UP.has(sort) ? "asc" : "desc",
    });
  const sortValue = `${query.sort}:${query.direction}`;
  const companyValue = query.company === "none" ? "none" : (query.company?.id ?? "");

  return (
    <div className="@container flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 px-4 py-3">
        <Input
          type="search"
          aria-label={people ? "Search people" : "Search companies"}
          placeholder={people ? "Search name, email or company" : "Search name, website or city"}
          className="h-8 w-full @md:w-64"
          maxLength={200}
          value={query.search}
          onChange={(e) => set({ search: e.target.value })}
        />
        {(several || query.organization) && (
          <NativeSelect
            aria-label="Organization"
            className="max-w-52 truncate"
            value={query.organization?.id ?? ""}
            onChange={(e) => {
              const picked = organizations?.find((o) => o.id === e.target.value) ?? null;
              // A company belongs to one organization, so it does not outlive the choice.
              set({ organization: picked, ...(query.company === "none" ? {} : { company: null }) });
            }}
          >
            <option value="">All organizations</option>
            {(organizations ?? []).map((o) => (
              <option key={o.id} value={o.id}>
                {o.name}
              </option>
            ))}
          </NativeSelect>
        )}
        {people && (
          <>
            <NativeSelect aria-label="Role" value={query.role} onChange={(e) => set({ role: e.target.value, ...(query.company === "none" ? { company: null } : {}) })}>
              <option value="">Any role</option>
              {query.role && !roles.data?.some((r) => r.role === query.role) && (
                <option value={query.role}>{sentence(query.role)}</option>
              )}
              {roles.data?.map((r) => (
                <option key={r.role} value={r.role}>{`${sentence(r.role)} (${r.count})`}</option>
              ))}
            </NativeSelect>
            <NativeSelect
              aria-label="Company"
              className="max-w-52 truncate"
              value={companyValue}
              onChange={(e) => {
                if (e.target.value === "pick") setPicking(true);
                else if (e.target.value === "none") set({ company: "none", role: "" });
                else if (!e.target.value) set({ company: null });
              }}
            >
              <option value="">Any company</option>
              <option value="none">Not linked to a company</option>
              {query.company && query.company !== "none" && (
                <option value={query.company.id}>{query.company.name}</option>
              )}
              <option value="pick">Choose a company…</option>
            </NativeSelect>
            <NativeSelect
              aria-label="Activity"
              value={query.activeWithinDays ?? ""}
              onChange={(e) => set({ activeWithinDays: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">Any activity</option>
              {[...new Set([7, 30, 90, ...(query.activeWithinDays ? [query.activeWithinDays] : [])])].map((d) => (
                <option key={d} value={d}>{`Active in the last ${d} days`}</option>
              ))}
            </NativeSelect>
          </>
        )}
        {!people && (
          <NativeSelect
            aria-label="People"
            value={query.withoutPeople ? "none" : ""}
            onChange={(e) => set({ withoutPeople: e.target.value === "none" })}
          >
            <option value="">With or without people</option>
            <option value="none">Without people</option>
          </NativeSelect>
        )}
        <NativeSelect
          aria-label="Sort"
          wrapperClassName="@2xl:hidden"
          value={sortValue}
          onChange={(e) => {
            const [sort, direction] = e.target.value.split(":");
            set({ sort, direction: direction as RecordsQuery["direction"] });
          }}
        >
          {!SORTS[kind].some((s) => s.value === sortValue) && <option value={sortValue}>Custom order</option>}
          {SORTS[kind].map((s) => (
            <option key={s.value} value={s.value}>
              {s.label}
            </option>
          ))}
        </NativeSelect>
        {filtered && (
          <Button size="sm" variant="ghost" onClick={() => onQuery({ ...defaultQuery(kind), sort: query.sort, direction: query.direction })}>
            <X aria-hidden /> Clear
          </Button>
        )}
        <div className="ml-auto flex items-center gap-2">{actions}</div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4" aria-busy={list.isFetching}>
        {Boolean(page?.unreadable.length) && !list.isError && (
          <div role="alert" className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
            <span>
              {page!.unreadable.map((o) => o.name).join(", ")} could not be read, so{" "}
              {page!.unreadable.length === 1 ? "its" : "their"} {kind} are missing from this list and its total.
            </span>
            <Button size="sm" variant="outline" onClick={() => void list.refetch()}>
              Try again
            </Button>
          </div>
        )}
        {list.isPending ? (
          <ListSkeleton testId="records-loading" label={`Loading ${kind}`} rows={6} />
        ) : list.isError ? (
          <ReadFailure what={kind} error={list.error} onRetry={() => void list.refetch()} />
        ) : !page?.rows.length ? (
          <EmptyState
            icon={people ? Users : Building2}
            title={filtered ? "Nothing matches" : offset ? "Nothing on this page" : `No ${kind} yet`}
            description={
              filtered
                ? "Clear a filter or change the search to see more."
                : onAdd
                  ? `Add the first ${people ? "person" : "company"}, or let your agents add them as they work.`
                  : "They appear here as your team and agents add them."
            }
            action={
              filtered
                ? { label: "Clear filters", onClick: () => onQuery(defaultQuery(kind)) }
                : offset
                  ? { label: "Go to the first page", onClick: () => onOffset(0) }
                  : undefined
            }
          />
        ) : (
          <>
            <Table>
              <TableHeader className="hidden @2xl:table-header-group">
                <TableRow>
                  {columns.map((c) => {
                    const on = c.sort && query.sort === c.sort;
                    return (
                      <TableHead
                        key={c.label}
                        className={c.className}
                        aria-sort={on ? (query.direction === "asc" ? "ascending" : "descending") : undefined}
                      >
                        {c.sort ? (
                          <button
                            type="button"
                            className="inline-flex items-center gap-1 rounded-sm hover:text-foreground"
                            onClick={() => sortBy(c.sort!)}
                          >
                            {c.label}
                            {on &&
                              (query.direction === "asc" ? (
                                <ArrowUp aria-hidden className="size-3" />
                              ) : (
                                <ArrowDown aria-hidden className="size-3" />
                              ))}
                          </button>
                        ) : (
                          c.label
                        )}
                      </TableHead>
                    );
                  })}
                </TableRow>
              </TableHeader>
              <TableBody>
                {page.rows.map((row) => (
                  <TableRow
                    key={row.id}
                    data-record-id={row.id}
                    data-state={openId === row.id ? "selected" : undefined}
                    className="cursor-pointer data-[state=selected]:bg-primary/10"
                    onClick={() => onOpen(row.id, row.organization?.id === own ? undefined : row.organization?.id)}
                  >
                    {columns.map((c) => (
                      <TableCell
                        key={c.label}
                        className={cn("max-w-64 truncate", c.label === "Name" && "max-w-0 w-2/5 whitespace-normal", c.className)}
                      >
                        {c.cell(row)}
                        {several && c.label === "Name" && row.organization && (
                          <div className="mt-1 @2xl:hidden">
                            <OrganizationTag organization={row.organization} />
                          </div>
                        )}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            {page.depthLimit && !page.hasMore && (
              <p className="pt-3 text-xs text-muted-foreground">
                {`Pages reach the first ${page.depthLimit.toLocaleString()}. Choose one organization, or search, to see the rest.`}
              </p>
            )}
            <div className="flex items-center justify-between gap-2 pt-3 text-xs text-muted-foreground">
              <span role="status">
                {`${(page.offset + 1).toLocaleString()} to ${(page.offset + page.rows.length).toLocaleString()} of ${page.total.toLocaleString()}`}
              </span>
              <span className="flex gap-2">
                <Button size="sm" variant="outline" disabled={!page.offset} aria-label="Previous page" onClick={() => onOffset(Math.max(0, page.offset - PAGE_SIZE))}>
                  Previous
                </Button>
                <Button size="sm" variant="outline" disabled={!page.hasMore} aria-label="Next page" onClick={() => onOffset(page.offset + PAGE_SIZE)}>
                  Next
                </Button>
              </span>
            </div>
          </>
        )}
      </div>
      {picking && (
        <PickCompanyDialog
          organization={query.organization}
          onClose={() => setPicking(false)}
          onPick={(company) => {
            setPicking(false);
            set({ company });
          }}
        />
      )}
    </div>
  );
}
