"use client";

import { createContext, useContext } from "react";
import type { NavContext, TabId } from "@/components/layout/nav-config";
import type { useAgents } from "@/hooks/use-agents";
import type { UseInboxApi } from "@/hooks/use-inbox";
import type { ScreenSize } from "@/hooks/use-mobile";
import type { useRooms } from "@/hooks/use-rooms";
import type { useTasks } from "@/hooks/use-tasks";
import type { ViewRoute, ViewRouteApi } from "@/hooks/use-view-route";

/**
 * What the shell already reads for its badges, handed to the places so no
 * screen asks for the same listing twice. A place that reads its own data
 * needs none of this: its contract is `{ visible }` (see `mounts.tsx`).
 */
export interface ShellValue extends Pick<ViewRouteApi, "navigate" | "openRoom" | "openLogs"> {
  route: ViewRoute;
  screenSize: ScreenSize;
  /** Session role. UX only: the bridge authorizes every request itself. */
  role?: string | null;
  /** The session has not resolved yet, so the role is unknown — not "denied". */
  roleLoading: boolean;
  /** The person's first name, when the session has one. */
  ownerName?: string;
  /** The root tenant's session, at home (`isRootAtHome`). */
  rootAtHome: boolean;
  navContext: NavContext;
  tabBadges: Partial<Record<TabId, number>>;
  /** Tasks to review, less those the Inbox counts (`tasksToReview`). */
  reviewCount: number;
  inbox: UseInboxApi;
  tasks: ReturnType<typeof useTasks>;
  agents: ReturnType<typeof useAgents>;
  rooms: ReturnType<typeof useRooms>;
}

export const ShellContext = createContext<ShellValue | null>(null);

export function useShell(): ShellValue {
  const value = useContext(ShellContext);
  if (!value) throw new Error("useShell must be used inside the app shell");
  return value;
}
