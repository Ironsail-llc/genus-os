import { isOperatorRole } from "@/components/layout/nav-config";
import type { Task } from "@/hooks/use-tasks";

/**
 * Tasks in review that nothing else counts: the one number on the Work badge,
 * on the Tasks tab and in Today. Only an owner or admin can approve one, so
 * nobody else is told to. Their Inbox already counts the tasks that need a
 * person, so those are left to it.
 */
export function tasksToReview(tasks: Task[], role: string | null | undefined): number {
  if (!isOperatorRole(role)) return 0;
  return tasks.filter((task) => task.status === "REVIEW" && !task.requiresHuman).length;
}

/** "1 service needs a look", in Today and in the header alike. */
export const needsALook = (count: number, what: "service" | "agent"): string =>
  `${count} ${what}${count === 1 ? " needs" : "s need"} a look`;

export interface SystemStatus {
  text: string;
  tone: "good" | "look" | "unknown";
}

/** The header's one line. It never says "All good" while Today names something. */
export function systemStatus(now: {
  /** Services and agents in trouble. */
  services: number;
  agents: number;
  /** Both have been read at least once. */
  known: boolean;
  /** The last read of either failed. */
  failed: boolean;
}): SystemStatus {
  if (now.services > 0) return { text: needsALook(now.services, "service"), tone: "look" };
  if (now.agents > 0) return { text: needsALook(now.agents, "agent"), tone: "look" };
  if (now.failed) return { text: "Status not known", tone: "unknown" };
  return now.known ? { text: "All good", tone: "good" } : { text: "Checking", tone: "unknown" };
}
