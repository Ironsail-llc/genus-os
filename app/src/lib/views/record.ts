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

export const refKey = (ref: RecordRef): string => `${ref.type}:${ref.id}`;
