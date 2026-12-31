/**
 * A room's tasks, as its tab shows them.
 *
 * `RoomTask` is the shape this lane reads from `GET /api/rooms/{id}/tasks`
 * (and gets back from accept/dismiss). The contract names the routes, not the
 * row; this is the row, camelCase like the rest of the bridge:
 *
 *   { taskId, title, status, origin, editionId, assignee, acceptedBy, dismissed }
 *
 * `status` is the CRM task's own status. `origin` and `editionId` are the
 * `room_tasks` link (`editionId` null unless the task came from an edition's
 * suggestion). `assignee` is who the CRM task is assigned to; `acceptedBy` who
 * took it in the room (null until someone does). Both name a person, never
 * only an id, so the tab can say who.
 */
export type RoomTaskStatus = "TODO" | "IN_PROGRESS" | "REVIEW" | "DONE";
export type RoomTaskOrigin = "subject" | "suggestion" | "linked";

export interface RoomPerson {
  userId: string;
  displayName: string;
}

export interface RoomTask {
  taskId: string;
  title: string;
  status: RoomTaskStatus;
  origin: RoomTaskOrigin;
  editionId: string | null;
  assignee: RoomPerson | null;
  acceptedBy: RoomPerson | null;
  dismissed: boolean;
}

export const TASK_STATUS_LABELS: Record<RoomTaskStatus, string> = {
  TODO: "To do",
  IN_PROGRESS: "In progress",
  REVIEW: "In review",
  DONE: "Done",
};

/**
 * A room's tasks as the tab shows them: open suggestions (nobody has taken
 * them) and taken work (accepted suggestions, the room's own subject task and
 * linked tasks). Dismissed rows are gone from both; a task is decided once.
 */
export function splitRoomTasks(tasks: RoomTask[]): { suggested: RoomTask[]; taken: RoomTask[] } {
  const live = tasks.filter((task) => !task.dismissed);
  return {
    suggested: live.filter((task) => task.origin === "suggestion" && !task.acceptedBy),
    taken: live.filter((task) => task.origin !== "suggestion" || Boolean(task.acceptedBy)),
  };
}
