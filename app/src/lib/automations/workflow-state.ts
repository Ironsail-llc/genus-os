/**
 * What an owner or admin set for each workflow, as `GET /api/workflows/state`
 * reports it from the engine: whether it is paused, how many events wait, and
 * the schedule in force.
 */

import type { WorkflowTextState } from "@/lib/automations/workflow-text";

const BRIDGE = "/api/bridge";

export const STATE_URL = `${BRIDGE}/api/workflows/state`;

/** Who did something, and when. `by` is the account, `by_name` its name if known. */
export type Mark = { by: string; by_name: string; at: string };

export type WorkflowSchedule = {
  cron: string;
  timezone: string;
  /** Sent back with a change of this schedule, which is refused once another is in force. */
  stamp: string;
  /** When the engine will run it next. */
  next_run: string | null;
  /** The deployment sets this schedule, so nobody changes it here. */
  managed: boolean;
  /** Who gave it another schedule than its file does; null when nobody did. */
  set: Mark | null;
  shipped: { cron: string; timezone: string };
};

export type WorkflowState = {
  workflow_id: string;
  name: string;
  /** `reason` is set when the engine holds the workflow itself. */
  paused: (Mark & { reason: string }) | null;
  resumed: Mark | null;
  /** The events that wait, and since when. Null: not known right now. */
  waiting: { count: number; since: string | null } | null;
  /** Null for a workflow that has no schedule. */
  schedule: WorkflowSchedule | null;
  /** Absent from an engine that is too old to keep texts. */
  text?: WorkflowTextState;
};

export type WorkflowStates = { workflows: WorkflowState[]; you: string };

export const NO_STATES: WorkflowStates = { workflows: [], you: "" };

export function normalizeStates(body: unknown): WorkflowStates {
  const { workflows, you } = (body ?? {}) as Partial<WorkflowStates>;
  return { workflows: Array.isArray(workflows) ? workflows : [], you: you ?? "" };
}

export function changeUrl(workflowId: string, action: string): string {
  return `${BRIDGE}/api/workflows/${encodeURIComponent(workflowId)}/${action}`;
}

/** Events still wait although the workflow is not paused: they are running now. */
export function catchingUp(state: WorkflowState): boolean {
  return !state.paused && (state.waiting?.count ?? 0) > 0;
}

/**
 * The person as the page names them. There is no name for an administrator of
 * the parent company, who has no account in this one.
 */
export function person(account: string, name: string | null | undefined, you: string): string {
  if (account && account === you) return "you";
  return name || "an administrator";
}
