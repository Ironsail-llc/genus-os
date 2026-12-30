"use client";

import { createElement, useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Archive, Layers, PauseCircle } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { NewWorkspaceButton } from "@/components/rooms/open-as-workspace";
import { ALL_ROOMS_QUERY_KEY } from "@/components/rooms/all-rooms-admin";
import { RailAdminEntry } from "@/components/rooms/room-controls-lazy";
import { Badge } from "@/components/ui/badge";
import { FilterSelect, WorkError, WorkToolbar } from "@/components/work/work-toolbar";
import { ROOMS_QUERY_KEY } from "@/hooks/use-rooms";
import { useAppQueryClient } from "@/lib/query/query-client";
import { fetchAllRooms, fetchRooms, type AdminRoomRow } from "@/lib/rooms/api";
import { formatWhen } from "@/lib/rooms/format";
import { kindGroupLabel, kindIcon, kindLabel, kindsOf } from "@/lib/rooms/kinds";
import type { RoomSummary } from "@/lib/rooms/types";

/** A row of the caller's own list, or of the company's, which also names who is assigned. */
type Row = RoomSummary & Pick<AdminRoomRow, "assigned">;

const NO_FILTERS = { search: "", kind: "", owner: "", state: "" };
type Filters = typeof NO_FILTERS;

const OWNERS = [
  { value: "", label: "Mine and shared" },
  { value: "mine", label: "Mine" },
  { value: "shared", label: "Shared with me" },
];
const COMPANY = { value: "company", label: "Everyone in the company" };
const STATES = [
  { value: "", label: "Any state" },
  { value: "paused", label: "Paused" },
  { value: "failing", label: "Failing" },
  { value: "archived", label: "Archived" },
];

const failing = (room: RoomSummary) => (room.failedRuns ?? 0) > 0;

function matches(room: RoomSummary, { search, kind, owner, state }: Filters): boolean {
  const words = search.trim().toLowerCase();
  if (words && !`${room.title} ${room.latestEdition?.title ?? ""}`.toLowerCase().includes(words)) return false;
  if (kind && room.kind !== kind) return false;
  if ((owner === "mine" || owner === "shared") && room.mine !== (owner === "mine")) return false;
  if (state === "paused" && !room.paused) return false;
  if (state === "failing" && !failing(room)) return false;
  if (state === "archived" && !room.archived) return false;
  return true;
}

export interface WorkspacesTabProps {
  /** The caller's own list, as the bridge answered it (`useRooms`). */
  rooms: RoomSummary[];
  available: boolean;
  isLoading: boolean;
  error: { status: number } | null;
  onRetry: () => void;
  /** An owner or admin: may also look through every workspace of the company. */
  operator: boolean;
  onOpen: (roomId: string) => void;
  /** Saved views, drawn under the workspaces. */
  savedViews?: ReactNode;
}

export function WorkspacesTab({ operator, onOpen, savedViews, ...own }: WorkspacesTabProps) {
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const set = (key: keyof Filters) => (value: string) => setFilters((now) => ({ ...now, [key]: value }));

  // The everyday list is the caller's live workspaces, as the rail has it. The
  // two wider ones are read only when asked for; the bridge decides both.
  const company = operator && filters.owner === COMPANY.value;
  const wide = company || filters.state === "archived";
  const wider = useQuery<Row[]>(
    {
      queryKey: company ? ALL_ROOMS_QUERY_KEY : [...ROOMS_QUERY_KEY, "archived"],
      queryFn: ({ signal }) => (company ? fetchAllRooms(signal) : fetchRooms(signal, "?archived=true")),
      enabled: wide,
      staleTime: 15_000,
    },
    useAppQueryClient(),
  );
  const { available } = own;
  const rooms: Row[] = useMemo(() => (wide ? (wider.data ?? []) : own.rooms), [wide, wider.data, own.rooms]);
  const isLoading = wide ? wider.isPending : own.isLoading;
  const error = wide ? wider.error : own.error;
  const onRetry = wide ? () => void wider.refetch() : own.onRetry;

  const kinds = useMemo(() => kindsOf(rooms), [rooms]);
  const shown = rooms.filter((room) => matches(room, filters));
  const live = shown.filter((room) => !room.archived);
  const groups = [
    ...kindsOf(live).map((kind) => ({
      id: kind,
      label: kindGroupLabel(kind),
      rooms: live.filter((room) => room.kind === kind),
    })),
    { id: "archived", label: "Archived", rooms: shown.filter((room) => room.archived) },
  ].filter((group) => group.rooms.length > 0);
  // An older bridge does not say whose a workspace is: no filter that guesses.
  const knowsOwner = own.rooms.some((room) => room.mine !== undefined);
  const owners = [...OWNERS.slice(0, knowsOwner ? undefined : 1), ...(operator ? [COMPANY] : [])];

  return (
    <>
      <WorkToolbar
        search={filters.search}
        onSearch={set("search")}
        searchLabel="Search workspaces"
        actions={<NewWorkspaceButton />}
      >
        <FilterSelect
          label="Kind"
          value={filters.kind}
          onChange={set("kind")}
          options={[
            { value: "", label: "Every kind" },
            ...kinds.map((kind) => ({ value: kind, label: kindGroupLabel(kind) })),
          ]}
        />
        {owners.length > 1 && (
          <FilterSelect label="Whose" value={filters.owner} onChange={set("owner")} options={owners} />
        )}
        <FilterSelect label="State" value={filters.state} onChange={set("state")} options={STATES} />
      </WorkToolbar>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto pb-6">
        {!available ? (
          <EmptyState
            icon={Layers}
            title="Workspaces are not set up here"
            description="Ask whoever runs this server to turn them on."
          />
        ) : error ? (
          <WorkError what="Workspaces" onRetry={onRetry} />
        ) : isLoading && rooms.length === 0 ? (
          <ListSkeleton testId="workspaces-loading" label="Loading workspaces" className="px-4" />
        ) : rooms.length === 0 && !wide ? (
          <EmptyState
            icon={Layers}
            title="No workspaces yet"
            description="Start one with New workspace, or ask the agent in Chat to set up a report."
          />
        ) : groups.length === 0 ? (
          <EmptyState
            title="Nothing matches these filters"
            action={{ label: "Clear filters", onClick: () => setFilters(NO_FILTERS) }}
          />
        ) : (
          groups.map((group) => (
            <section key={group.id} className="px-4" aria-labelledby={`work-group-${group.id}`}>
              <h3 id={`work-group-${group.id}`} className="pb-1.5 text-xs font-medium text-muted-foreground">
                {group.label}
              </h3>
              <ul className="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
                {group.rooms.map((room) => (
                  <li key={room.id}>
                    <WorkspaceRow room={room} onOpen={onOpen} />
                  </li>
                ))}
              </ul>
            </section>
          ))
        )}
        {savedViews && <div data-slot="saved-views">{savedViews}</div>}
        <div className="px-4">
          <RailAdminEntry onOpenRoom={onOpen} />
        </div>
      </div>
    </>
  );
}

function WorkspaceRow({ room, onOpen }: { room: Row; onOpen: (roomId: string) => void }) {
  const about = [
    kindLabel(room.kind),
    room.assigned
      ? `Assigned: ${room.assigned.map((person) => person.displayName).join(", ") || "nobody"}`
      : room.mine === false
        ? "Shared with you"
        : null,
    room.latestEdition ? `Latest: ${room.latestEdition.title}` : null,
  ].filter(Boolean);
  const when = formatWhen(room.lastActivityAt);
  return (
    <button
      type="button"
      onClick={() => onOpen(room.id)}
      data-testid={`workspace-${room.id}`}
      className="flex min-h-11 w-full flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-left transition-colors hover:bg-muted/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    >
      {createElement(kindIcon(room.kind), { className: "size-4 shrink-0 text-muted-foreground", "aria-hidden": true })}
      <span className="min-w-0 flex-1 basis-40">
        <span className="block truncate text-sm font-medium text-foreground">{room.title}</span>
        <span className="block truncate text-xs text-muted-foreground">{about.join(" · ")}</span>
      </span>
      <RoomState room={room} />
      {room.unread > 0 && !room.archived && (
        <Badge aria-label={`${room.unread} unread`}>{room.unread > 99 ? "99+" : room.unread}</Badge>
      )}
      {when && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{when}</span>}
    </button>
  );
}

function RoomState({ room }: { room: RoomSummary }) {
  const failed = room.failedRuns ?? 0;
  const states = [
    room.archived && { icon: Archive, text: "Archived", className: "text-muted-foreground" },
    room.paused && !room.archived && { icon: PauseCircle, text: "Paused", className: "text-warning" },
    failed > 0 && {
      icon: AlertTriangle,
      text: failed === 1 ? "Last run failed" : `Last ${failed} runs failed`,
      className: "text-destructive",
    },
  ].filter((state) => state !== false);
  return states.map(({ icon: Icon, text, className }) => (
    <span key={text} className={`inline-flex shrink-0 items-center gap-1 text-xs ${className}`}>
      <Icon className="size-3.5" aria-hidden />
      {text}
    </span>
  ));
}
