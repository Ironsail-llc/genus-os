"use client";

import { BarChart3, Bot, ClipboardCheck, ListChecks, MessageSquare } from "lucide-react";
import { useRooms } from "@/hooks/use-rooms";
import { unreadRooms } from "@/lib/rooms/hub";
import { formatPeriod } from "@/lib/rooms/format";
import { ROOM_LABEL } from "@/lib/rooms/labels";
import { navigateTo } from "@/lib/rooms/navigate";
import { roomLink } from "@/lib/rooms/room-id";
import type { RoomSummary } from "@/lib/rooms/types";

const KIND_ICONS = { report: BarChart3, agent: Bot, task: ListChecks, review: ClipboardCheck } as const;
const HEADING = `New in your ${ROOM_LABEL.plural.toLowerCase()}`;

export interface NewInWorkspacesProps {
  rooms: RoomSummary[];
  onOpen: (roomId: string) => void;
  isLoading?: boolean;
  error?: { endpoint: string; status: number } | null;
}

/**
 * The workspaces with unread activity (new messages, a new edition), newest
 * first. Says plainly when nothing is new; says nothing while the list is
 * loading, and names the failure when it could not be read, so an empty list
 * is never a guess.
 */
export function NewInWorkspaces({
  rooms,
  onOpen,
  isLoading = false,
  error = null,
}: NewInWorkspacesProps) {
  const fresh = unreadRooms(rooms);

  return (
    <section
      aria-labelledby="new-in-workspaces-label"
      data-testid="new-in-workspaces"
      className="flex flex-col gap-2"
    >
      <h3
        id="new-in-workspaces-label"
        className="text-[11px] font-medium uppercase tracking-[0.07em] text-muted-foreground/80"
      >
        {HEADING}
      </h3>
      {error ? (
        <p className="text-xs text-muted-foreground" data-testid="new-in-workspaces-error">
          {ROOM_LABEL.plural} unavailable ({error.status})
        </p>
      ) : isLoading && rooms.length === 0 ? null : fresh.length === 0 ? (
        <p
          className="text-xs text-muted-foreground"
          data-testid="new-in-workspaces-empty"
        >
          Nothing new since you last looked.
        </p>
      ) : (
        <ul className="glass-panel divide-y divide-border overflow-hidden p-0">
          {fresh.map((room) => (
            <li key={room.id}>
              <FreshRoom room={room} onOpen={onOpen} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function FreshRoom({ room, onOpen }: { room: RoomSummary; onOpen: (id: string) => void }) {
  const Icon = KIND_ICONS[room.kind] ?? MessageSquare;
  const edition = room.latestEdition;
  const period = edition ? formatPeriod(edition.periodStart, edition.periodEnd) : "";
  const count = room.unread > 99 ? "99+" : String(room.unread);
  return (
    <button
      type="button"
      onClick={() => onOpen(room.id)}
      data-testid={`new-in-workspaces-item-${room.id}`}
      className="flex min-h-[44px] w-full items-center gap-3 px-3 py-2 text-left transition-colors hover:bg-accent/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring"
    >
      <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium text-foreground">{room.title}</span>
        {edition && (
          <span className="block truncate text-xs text-muted-foreground">
            {edition.title}
            {period ? ` · ${period}` : ""}
          </span>
        )}
      </span>
      <span
        className="ml-auto flex h-4 min-w-[16px] shrink-0 items-center justify-center rounded-full bg-primary px-1 font-mono text-[10px] font-medium text-primary-foreground"
        aria-label={`${room.unread} unread`}
      >
        {count}
      </span>
    </button>
  );
}

/** The chat landing's copy, reading the shared rooms cache and opening in place. */
export function LandingNewInWorkspaces() {
  const { rooms, isLoading, error, available } = useRooms();
  // Where nothing serves workspaces (the list answers 404) the landing says
  // nothing about them, as Work shows no Workspaces tab.
  if (!available) return null;
  return (
    <NewInWorkspaces
      rooms={rooms}
      isLoading={isLoading}
      error={error}
      onOpen={(roomId) => navigateTo(roomLink(roomId))}
    />
  );
}
