import { roomLink } from "@/lib/rooms/room-id";
import type { RecordRef, RecordType } from "./types";

/** The source that lists each record type a view can read. */
export const SOURCE_OF: Partial<Record<RecordType, string>> = {
  person: "people",
  company: "companies",
  task: "tasks",
  workspace: "workspaces",
  agent: "agents",
  run: "runs",
};

/**
 * A record's own page, or null where the app has none that opens on one
 * record: a person, company, task or run is read in the detail panel instead.
 */
export function recordLink(ref: RecordRef): string | null {
  if (ref.type === "workspace") return roomLink(ref.id);
  if (ref.type === "agent") return `/?v=agents&agent=${encodeURIComponent(ref.id)}`;
  return null;
}

export const refKey = (ref: RecordRef): string => `${ref.type}:${ref.id}`;
