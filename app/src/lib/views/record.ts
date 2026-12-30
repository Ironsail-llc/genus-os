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

/** A record's own page. The one shape every place uses for a link to a record. */
export function recordLink(ref: RecordRef): string | null {
  const id = encodeURIComponent(ref.id);
  switch (ref.type) {
    case "person":
    case "company":
      return `/?v=records&type=${ref.type}&id=${id}`;
    case "task":
      return `/?v=work&tab=tasks&task=${id}`;
    case "workspace":
      return `/?v=work&room=${id}`;
    case "decision":
      return `/?v=inbox&item=${id}`;
    case "agent":
      return `/?v=agents&agent=${id}`;
    case "run":
      return `/?v=admin&tab=runs&run=${id}`;
    default:
      return null; // a review item's link needs its workspace
  }
}

export const refKey = (ref: RecordRef): string => `${ref.type}:${ref.id}`;
