"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { keepPreviousData, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { ArrowLeft, Copy, FileQuestion, Lock, X } from "lucide-react";

import { isoDate } from "@/components/business/affiliation-dates";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { absoluteTime, relativeTime } from "@/lib/inbox/pending";
import { refusalOf } from "@/lib/query/fetch-refused";
import { useAppQueryClient } from "@/lib/query/query-client";
import {
  defaultQuery,
  endCompanyLink,
  fetchAffiliations,
  fetchDuplicates,
  fetchHistory,
  fetchMessages,
  fetchPeoplePage,
  fetchPerson,
  fetchRecordNotes,
  fetchRecordTasks,
  fetchStructure,
  personName,
  webHref,
  type Activity,
  type Affiliation,
  type CompanyRecord,
  type CompanyStructure,
  type Organization,
  type PersonRecord,
} from "@/lib/records/api";
import { openRecord, recordHref, type RecordRef } from "@/lib/records/ref";
import { AddNoteDialog, AddTaskDialog, EditRecordDialog, LinkCompanyDialog } from "./record-dialogs";
import { DoNotContact, OrganizationTag, ReadFailure, sentence } from "./records-list";
import type { OpenRecord } from "./use-records-route";

const TASK_STATUS: Record<string, string> = {
  TODO: "To do",
  IN_PROGRESS: "In progress",
  REVIEW: "In review",
  DONE: "Done",
};

const ACTIVITY: Record<string, string> = {
  email: "Email",
  sms: "Text message",
  telegram_message: "Telegram message",
  webchat_message: "Chat message",
  conversation_message: "Message",
  voice_call: "Call",
  calendar_event: "Meeting",
  note: "Note",
  task: "Task",
  task_status_change: "Task update",
  agent_run: "Agent run",
  memory_fact: "Remembered",
};

/** A decision on a review list is stored as a note, and is not one anybody wrote. */
const DECISIONS = "room_review_decisions";
/** Rows that name a workspace, which checks who may open it. */
const FROM_A_WORKSPACE = new Set([DECISIONS, "operation_actions"]);

type Show = (type: "person" | "company", id: string) => void;

/** The start of every query key of one record; two organizations never share an answer. */
const keyOf = (open: OpenRecord) => ["records", open.type, open.id, open.org];

/** One part of the panel. It loads, fails and is empty on its own, without the rest. */
function Section<T>({
  title,
  query,
  empty,
  children,
  action,
}: {
  title: string;
  query: UseQueryResult<T[]>;
  empty: string;
  children: (rows: T[]) => ReactNode;
  action?: ReactNode;
}) {
  return (
    <section className="space-y-1.5">
      <div className="flex min-h-7 items-center justify-between gap-2">
        <h4 className="text-xs font-semibold text-foreground">{title}</h4>
        {action}
      </div>
      {query.isPending ? (
        <p role="status" className="text-sm text-muted-foreground">Loading…</p>
      ) : query.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {title} could not be loaded.{" "}
          <button type="button" className="underline" onClick={() => void query.refetch()}>
            Try again
          </button>
        </p>
      ) : query.data.length ? (
        <ul className="divide-y divide-border">{children(query.data)}</ul>
      ) : (
        <p className="text-sm text-muted-foreground">{empty}</p>
      )}
    </section>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 [overflow-wrap:anywhere]">{children}</dd>
    </>
  );
}

/** A web address as a link, or as plain text when a browser should not open it. */
function WebLink({ value }: { value: string }) {
  const href = webHref(value);
  if (!href) return <>{value}</>;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">
      {value}
    </a>
  );
}

function RecordLink({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} className="rounded-sm text-left font-medium text-primary hover:underline">
      {children}
    </button>
  );
}

/** A real link, so it can open in a new tab; a plain click stays in the app. */
/** What a history row is about, when that has a page: a task, a workspace, or an item on its list. */
function aboutRef(a: Activity): RecordRef | null {
  if (a.source_table === "crm_tasks" && a.source_id) return { type: "task", id: a.source_id };
  if (!FROM_A_WORKSPACE.has(a.source_table ?? "") || !a.metadata?.room_id) return null;
  const { room_id: room, item_id: item } = a.metadata;
  return item ? { type: "review_item", id: `${room}:${item}` } : { type: "workspace", id: String(room) };
}

function RefLink({ to, children }: { to: RecordRef; children: ReactNode }) {
  return (
    <a
      className="font-medium text-primary hover:underline [overflow-wrap:anywhere]"
      href={recordHref(to)}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        openRecord(to);
      }}
    >
      {children}
    </a>
  );
}

function When({ at }: { at?: string | null }) {
  return at ? (
    <time dateTime={at} title={absoluteTime(at)} className="shrink-0 text-xs text-muted-foreground">
      {relativeTime(at)}
    </time>
  ) : null;
}

function DuplicateNotice({ open, enabled, show }: { open: OpenRecord; enabled: boolean; show: Show }) {
  const found = useQuery(
    {
      queryKey: [...keyOf(open), "duplicates"],
      queryFn: ({ signal }) => fetchDuplicates(open, signal),
      staleTime: 60_000,
      enabled,
    },
    useAppQueryClient(),
  );
  if (!found.data?.length) return null;
  return (
    <div role="note" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
      <p className="flex items-center gap-1.5">
        <Copy aria-hidden className="size-3.5" />
        <span>{open.type === "person" ? "This may be the same person as" : "This may be the same company as"}</span>
      </p>
      <ul className="mt-1 space-y-0.5">
        {found.data.map((d) => (
          <li key={d.id}>
            <RecordLink onClick={() => show(open.type, d.id)}>{d.name || "No name"}</RecordLink>
            <span className="text-muted-foreground"> (same {d.reasons.join(" and ")})</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

const HISTORY_STEPS = [50, 200, 500];

function History({ open, enabled, show }: { open: OpenRecord; enabled: boolean; show: Show }) {
  const [step, setStep] = useState(0);
  const limit = HISTORY_STEPS[step];
  const client = useAppQueryClient();
  const history = useQuery<{ rows: Activity[]; limited: boolean }>(
    {
      queryKey: [...keyOf(open), "history", limit],
      queryFn: ({ signal }) => fetchHistory(open, limit, signal),
      placeholderData: keepPreviousData,
      enabled,
    },
    client,
  );
  if (history.isPending) return <ListSkeleton testId="history-loading" label="Loading history" />;
  if (history.isError) return <ReadFailure what="history" error={history.error} onRetry={() => void history.refetch()} />;
  const { rows, limited } = history.data;
  return (
    <div className="space-y-3">
      {rows.length ? (
        <ul className="divide-y divide-border">
          {rows.map((a) => {
            // Tasks and workspaces open in the organization acted in, which is not where this one is.
            const about = open.org ? null : aboutRef(a);
            return (
              <li key={a.id} className="space-y-0.5 py-2 text-sm">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="text-xs text-muted-foreground">
                    {a.source_table === DECISIONS ? "Decision" : (ACTIVITY[a.activity_type] ?? "Activity")}
                    {a.direction === "inbound" ? " received" : a.direction === "outbound" ? " sent" : ""}
                    {open.type === "company" && a.person_id && (
                      <>
                        {" · "}
                        <RecordLink onClick={() => show("person", a.person_id!)}>{a.person_name || "No name"}</RecordLink>
                      </>
                    )}
                  </span>
                  <When at={a.occurred_at} />
                </div>
                {a.title &&
                  (about ? (
                    <RefLink to={about}>{a.title}</RefLink>
                  ) : (
                    <p className="font-medium [overflow-wrap:anywhere]">{a.title}</p>
                  ))}
                {a.snippet && <p className="line-clamp-3 text-muted-foreground [overflow-wrap:anywhere]">{a.snippet}</p>}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">
          Nothing yet. Emails, calls, meetings, notes and tasks appear here.
        </p>
      )}
      {rows.length >= limit && step < HISTORY_STEPS.length - 1 && (
        <Button size="sm" variant="outline" disabled={history.isFetching} onClick={() => setStep(step + 1)}>
          Show older
        </Button>
      )}
      {rows.length >= limit && step === HISTORY_STEPS.length - 1 && (
        <p className="text-xs text-muted-foreground">Showing the latest {limit}.</p>
      )}
      {limited && (
        <p className="text-xs text-muted-foreground">Private chats and agent runs are shown to admins only.</p>
      )}
    </div>
  );
}

const MESSAGE_LIMIT = 100;

function Messages({ open, enabled }: { open: OpenRecord; enabled: boolean }) {
  const messages = useQuery(
    {
      queryKey: [...keyOf(open), "messages"],
      queryFn: ({ signal }) => fetchMessages(open, MESSAGE_LIMIT, signal),
      enabled,
    },
    useAppQueryClient(),
  );
  if (messages.isPending) return <ListSkeleton testId="messages-loading" label="Loading messages" />;
  if (messages.isError)
    return <ReadFailure what="messages" error={messages.error} onRetry={() => void messages.refetch()} />;
  if (!messages.data.length) return <p className="text-sm text-muted-foreground">No messages with this person yet.</p>;
  return (
    <>
      <ul className="space-y-2">
        {messages.data.map((m) => (
          <li key={m.id} className="space-y-1 rounded-md border border-border p-3 text-sm">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-xs text-muted-foreground">
                {sentence(m.channel)} {m.direction === "outbound" ? "sent" : "received"}
              </span>
              <When at={m.occurred_at} />
            </div>
            {m.subject && <p className="font-medium [overflow-wrap:anywhere]">{m.subject}</p>}
            <p className="max-h-60 overflow-y-auto whitespace-pre-wrap [overflow-wrap:anywhere]">
              {m.body_text || m.snippet || "No text"}
            </p>
          </li>
        ))}
      </ul>
      {messages.data.length >= MESSAGE_LIMIT && (
        <p className="pt-2 text-xs text-muted-foreground">Showing the latest {MESSAGE_LIMIT}.</p>
      )}
    </>
  );
}

function TasksAndNotes({
  open,
  enabled,
  onAdd,
}: {
  open: OpenRecord;
  enabled: boolean;
  onAdd?: (what: "task" | "note") => void;
}) {
  const client = useAppQueryClient();
  const tasks = useQuery(
    {
      queryKey: [...keyOf(open), "tasks"],
      queryFn: ({ signal }) => fetchRecordTasks(open, signal),
      enabled,
    },
    client,
  );
  const notes = useQuery(
    {
      queryKey: [...keyOf(open), "notes"],
      queryFn: ({ signal }) => fetchRecordNotes(open, signal),
      enabled,
    },
    client,
  );
  const add = (what: "task" | "note") =>
    onAdd && (
      <Button size="sm" variant="ghost" onClick={() => onAdd(what)}>
        Add {what}
      </Button>
    );
  return (
    <>
      <Section title="Tasks" query={tasks} empty="No tasks." action={add("task")}>
        {(rows) =>
          rows.map((t) => (
            <li key={t.id} className="flex items-baseline justify-between gap-2 py-1.5 text-sm">
              {open.org ? (
                <span className="font-medium [overflow-wrap:anywhere]">{t.title}</span>
              ) : (
                <RefLink to={{ type: "task", id: t.id }}>{t.title}</RefLink>
              )}
              <span className="shrink-0 text-xs text-muted-foreground">
                {TASK_STATUS[t.status] ?? t.status}
                {t.due_at && t.status !== "DONE" ? `, due ${isoDate(t.due_at)}` : ""}
              </span>
            </li>
          ))
        }
      </Section>
      <Section title="Notes" query={notes} empty="No notes." action={add("note")}>
        {(rows) =>
          rows.map((n) => (
            <li key={n.id} className="py-1.5 text-sm">
              <div className="flex items-baseline justify-between gap-2">
                <span className="font-medium [overflow-wrap:anywhere]">{n.title}</span>
                <When at={n.updated_at ?? n.updatedAt} />
              </div>
              {n.body && <p className="whitespace-pre-wrap text-muted-foreground [overflow-wrap:anywhere]">{n.body}</p>}
            </li>
          ))
        }
      </Section>
    </>
  );
}

function PersonDetails({
  person,
  open,
  enabled,
  canWrite,
  show,
  onAdd,
  onLink,
}: {
  person: PersonRecord;
  open: OpenRecord;
  enabled: boolean;
  canWrite: boolean;
  show: Show;
  onAdd?: (what: "task" | "note") => void;
  onLink: () => void;
}) {
  const client = useAppQueryClient();
  const [ending, setEnding] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const links = useQuery(
    {
      queryKey: [...keyOf(open), "affiliations"],
      queryFn: ({ signal }) => fetchAffiliations(open, signal),
      enabled,
    },
    client,
  );
  async function end(link: Affiliation) {
    setEnding(link.id);
    setProblem(null);
    const outcome = await endCompanyLink(open, link.companyId, link.role);
    setEnding(null);
    if (!outcome.ok) setProblem(outcome.message);
    await client.invalidateQueries({ queryKey: ["records"] });
  }
  const email = person.emails.primaryEmail;
  const phone = person.phones.primaryPhoneNumber;
  return (
    <>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        <Fact label="Email">{email && <a href={`mailto:${email}`} className="text-primary hover:underline">{email}</a>}</Fact>
        <Fact label="Phone">{phone && <a href={`tel:${phone}`} className="text-primary hover:underline">{phone}</a>}</Fact>
        <Fact label="Job title">{person.jobTitle}</Fact>
        <Fact label="City">{person.city}</Fact>
        <Fact label="LinkedIn">{person.linkedinUrl && <WebLink value={person.linkedinUrl} />}</Fact>
        <Fact label="Main company">
          {person.company?.id && (
            <RecordLink onClick={() => show("company", person.company!.id!)}>{person.company.name}</RecordLink>
          )}
        </Fact>
        <Fact label="Added">{isoDate(person.createdAt)}</Fact>
      </dl>
      <Section
        title="Companies"
        query={links}
        empty="Not linked to a company."
        action={
          canWrite && (
            <Button size="sm" variant="ghost" onClick={onLink}>
              Link to a company
            </Button>
          )
        }
      >
        {(rows) =>
          rows.map((a) => (
            <li key={a.id} className="flex items-center justify-between gap-2 py-1.5 text-sm">
              <span className="min-w-0">
                <RecordLink onClick={() => show("company", a.companyId)}>{a.companyName || "No name"}</RecordLink>
                <span className="block text-xs text-muted-foreground">
                  {sentence(a.role)}
                  {a.isActive ? (a.since ? `, since ${isoDate(a.since)}` : "") : `, ended ${isoDate(a.until)}`}
                </span>
              </span>
              {canWrite && a.isActive && (
                <Button size="sm" variant="ghost" disabled={ending !== null} title={`End the link to ${a.companyName}`} onClick={() => void end(a)}>
                  End link
                </Button>
              )}
            </li>
          ))
        }
      </Section>
      {problem && <p role="alert" className="text-sm text-destructive">{problem}</p>}
      <TasksAndNotes open={open} enabled={enabled} onAdd={onAdd} />
    </>
  );
}

function CompanyDetails({
  structure,
  open,
  enabled,
  show,
  onAdd,
  onSeePeople,
}: {
  structure: CompanyStructure;
  open: OpenRecord;
  enabled: boolean;
  show: Show;
  onAdd?: (what: "task" | "note") => void;
  onSeePeople: (company: { id: string; name: string }) => void;
}) {
  const { company, parent, children } = structure;
  const people = useQuery(
    {
      queryKey: [...keyOf(open), "people"],
      queryFn: ({ signal }) =>
        fetchPeoplePage(
          { ...defaultQuery("people"), company: { id: open.id, name: company.name }, sort: "name", direction: "asc" },
          0,
          signal,
          10,
          { org: open.org },
        ),
      enabled,
    },
    useAppQueryClient(),
  );
  const total = people.data?.total ?? 0;
  return (
    <>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        <Fact label="Website">{company.domainName && <WebLink value={company.domainName} />}</Fact>
        <Fact label="Address">{company.address}</Fact>
        <Fact label="Employees">{company.employees?.toLocaleString()}</Fact>
        <Fact label="LinkedIn">{company.linkedinUrl && <WebLink value={company.linkedinUrl} />}</Fact>
        <Fact label="Part of">
          {parent && <RecordLink onClick={() => show("company", parent.id)}>{parent.name}</RecordLink>}
        </Fact>
        <Fact label="Added">{isoDate(company.createdAt)}</Fact>
      </dl>
      {children.length > 0 && (
        <section className="space-y-1.5">
          <h4 className="text-xs font-semibold">Companies in it</h4>
          <ul className="space-y-1 text-sm">
            {children.map((c) => (
              <li key={c.id}>
                <RecordLink onClick={() => show("company", c.id)}>{c.name}</RecordLink>
              </li>
            ))}
          </ul>
        </section>
      )}
      <Section
        title={total ? `People (${total.toLocaleString()})` : "People"}
        query={{ ...people, data: people.data?.rows } as UseQueryResult<NonNullable<typeof people.data>["rows"]>}
        empty="Nobody is linked to this company."
        action={
          total > 0 && (
            <Button size="sm" variant="ghost" onClick={() => onSeePeople({ id: company.id, name: company.name })}>
              See all
            </Button>
          )
        }
      >
        {(rows) =>
          rows.map((p) => (
            <li key={p.id} className="flex items-baseline justify-between gap-2 py-1.5 text-sm">
              <RecordLink onClick={() => show("person", p.id)}>{personName(p)}</RecordLink>
              <span className="text-xs text-muted-foreground">
                {p.affiliations.filter((a) => a.companyId === open.id).map((a) => sentence(a.role)).join(", ") || p.jobTitle}
              </span>
            </li>
          ))
        }
      </Section>
      <TasksAndNotes open={open} enabled={enabled} onAdd={onAdd} />
    </>
  );
}

/**
 * One record: facts, companies or people, tasks and notes first, then its
 * history and messages. Mounted with the record's id as its key, so nothing of
 * one record is ever drawn under another's name.
 */
export function RecordPanel({
  open,
  enabled,
  canWrite,
  covering,
  onClose,
  show,
  onSeePeople,
  organizations,
}: {
  open: OpenRecord;
  enabled: boolean;
  canWrite: boolean;
  /** Those the list covers; with more than one, the record says which is its own. */
  organizations: Organization[];
  /** True while the panel stands in the list's place. */
  covering: boolean;
  onClose: () => void;
  show: Show;
  onSeePeople: (company: { id: string; name: string }) => void;
}) {
  const client = useAppQueryClient();
  const [dialog, setDialog] = useState<"edit" | "task" | "note" | "link" | null>(null);
  const [tab, setTab] = useState("details");
  const asideRef = useRef<HTMLElement>(null);
  useEffect(() => asideRef.current?.focus({ preventScroll: true }), []);

  const person = open.type === "person";
  const record = useQuery<PersonRecord | CompanyStructure>(
    {
      queryKey: [...keyOf(open), "record"],
      queryFn: ({ signal }) => (person ? fetchPerson(open, signal) : fetchStructure(open, signal)),
      enabled,
    },
    client,
  );
  const loaded: PersonRecord | CompanyRecord | undefined = record.data
    ? person
      ? (record.data as PersonRecord)
      : (record.data as CompanyStructure).company
    : undefined;
  const name = loaded ? (person ? personName(loaded as PersonRecord) : (loaded as CompanyRecord).name) : "";
  const organization =
    record.data?.organization ??
    organizations.find((o) => o.id === open.org) ??
    (open.org ? { id: open.org, name: open.org, kind: "local" as const } : undefined);
  const closed = open.org !== undefined && refusalOf(record.error)?.status === 403;
  const missing = [400, 404].includes(refusalOf(record.error)?.status ?? 0);
  const saved = () => {
    setDialog(null);
    void client.invalidateQueries({ queryKey: ["records"] });
  };
  const target = { ...open, name };
  const add = canWrite ? (what: "task" | "note") => setDialog(what) : undefined;

  return (
    <aside
      ref={asideRef}
      tabIndex={-1}
      aria-label={name || "Record"}
      className="flex h-full min-h-0 flex-col bg-card outline-none"
    >
      <header className="flex items-start gap-2 border-b border-border p-4">
        {covering && (
          <Button size="sm" variant="ghost" onClick={onClose}>
            <ArrowLeft aria-hidden /> Back
          </Button>
        )}
        <div className="min-w-0 flex-1 space-y-1">
          <h3 className="text-base font-semibold [overflow-wrap:anywhere]">{name}</h3>
          {organization && (open.org || organizations.length > 1) && <OrganizationTag organization={organization} />}
          {person && (loaded as PersonRecord | undefined)?.doNotContact && <DoNotContact />}
          {open.org && loaded && canWrite && (
            <p className="text-xs text-muted-foreground">Changes you make here are saved in that organization.</p>
          )}
        </div>
        {loaded && canWrite && (
          <Button size="sm" variant="outline" onClick={() => setDialog("edit")}>
            Edit
          </Button>
        )}
        {!covering && (
          <Button size="icon-sm" variant="ghost" aria-label="Close" onClick={onClose}>
            <X aria-hidden />
          </Button>
        )}
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {record.isPending ? (
          <ListSkeleton testId="record-loading" label="Loading the record" />
        ) : missing ? (
          <EmptyState
            icon={FileQuestion}
            title="This record is not here"
            description="It may have been removed, merged into another, or belong to another organization."
          />
        ) : closed ? (
          <EmptyState
            icon={Lock}
            title={`Records of ${organization?.name} cannot be opened from here`}
            description="Switching into another organization is off on this server, or not allowed for you. The list still shows what it holds."
          />
        ) : !loaded ? (
          <ReadFailure what="this record" error={record.error} onRetry={() => void record.refetch()} />
        ) : (
          <div className="space-y-4">
            <DuplicateNotice open={open} enabled={enabled} show={show} />
            <Tabs value={tab} onValueChange={setTab} className="gap-4">
              <TabsList aria-label="Parts of this record">
                <TabsTrigger value="details">Details</TabsTrigger>
                <TabsTrigger value="history">History</TabsTrigger>
                {person && <TabsTrigger value="messages">Messages</TabsTrigger>}
              </TabsList>
              <TabsContent value="details" className="space-y-5">
                {person ? (
                  <PersonDetails
                    person={loaded as PersonRecord}
                    open={open}
                    enabled={enabled}
                    canWrite={canWrite}
                    show={show}
                    onAdd={add}
                    onLink={() => setDialog("link")}
                  />
                ) : (
                  <CompanyDetails
                    structure={record.data as CompanyStructure}
                    open={open}
                    enabled={enabled}
                    show={show}
                    onAdd={add}
                    onSeePeople={onSeePeople}
                  />
                )}
              </TabsContent>
              <TabsContent value="history">
                <History open={open} enabled={enabled} show={show} />
              </TabsContent>
              {person && (
                <TabsContent value="messages">
                  <Messages open={open} enabled={enabled} />
                </TabsContent>
              )}
            </Tabs>
          </div>
        )}
      </div>
      {loaded && dialog === "edit" && (
        <EditRecordDialog
          at={open}
          record={loaded}
          onSaved={saved}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog === "task" && <AddTaskDialog target={target} onSaved={saved} onClose={() => setDialog(null)} />}
      {dialog === "note" && <AddNoteDialog target={target} onSaved={saved} onClose={() => setDialog(null)} />}
      {dialog === "link" && <LinkCompanyDialog target={target} onSaved={saved} onClose={() => setDialog(null)} />}
    </aside>
  );
}
