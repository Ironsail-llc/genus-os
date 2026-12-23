/**
 * A workflow's text as the engine keeps it: the one in use, the one it ships
 * with, and every version saved here. Its routes are below
 * `/api/workflows/{id}/text`, and `useKeptText` reads and changes it.
 */

import type { Mark } from "@/lib/automations/workflow-state";
import type { KeptText, KeptVersion } from "@/lib/bridge/kept-text";
import type { Refusal } from "@/lib/bridge/read-reply";

/** The engine takes no longer one. */
export const WORKFLOW_MAX_CHARS = 200_000;

/** One version, from `.../text/history`. */
export interface WorkflowVersion extends KeptVersion {
  /** What the person told the main agent, or that an earlier version was restored. */
  reason: string;
  /** The text the workflow ships with. */
  shipped: boolean;
  /** The next run uses it. */
  in_force: boolean;
}

/** `GET .../text`, and the answer to every change of it. */
export interface WorkflowTextDoc extends KeptText {
  workflow_id: string;
  /** Somebody's edit is in use, not the shipped text. */
  edited: boolean;
  last_change: WorkflowVersion | null;
  shipped_text: string;
  /** An update brought another shipped text after the edit was saved. */
  newer_shipped: boolean;
  /** What to know about the text; the workflow runs all the same. */
  problems: string[];
  /** Why the saved text does not load. Nothing starts the workflow until one does. */
  error: Refusal | null;
  /** Why it cannot be changed here; empty when it can. */
  locked: string;
}

/** What the list of workflows says about the text, for the row. */
export interface WorkflowTextState
  extends Pick<WorkflowTextDoc, "newer_shipped" | "error" | "locked"> {
  /** Null while the shipped text is in use. `by` is empty for a change outside Genus. */
  edited: (Mark & { reason: string }) | null;
}
