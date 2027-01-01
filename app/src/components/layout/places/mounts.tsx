import type { ComponentType } from "react";
import dynamic from "next/dynamic";
import type { PlaceId } from "@/components/layout/nav-config";
import { withSurfaceBoundary } from "@/components/surface-boundary";
import { ViewLoading } from "./lazy-view";

/**
 * The whole contract between the shell and a place: whether it is on screen.
 * A place is mounted the first time it is opened and then stays mounted, so
 * one that polls must stop while `visible` is false. Where it is (the tab, the
 * open record) it reads from the address bar.
 */
export interface PlaceViewProps {
  visible: boolean;
}

const AssistantPlace = withSurfaceBoundary(
  "Assistant",
  dynamic(() => import("@/components/assistant/assistant-place").then((m) => m.AssistantPlace), { ssr: false, loading: ViewLoading }),
);
const InboxView = withSurfaceBoundary(
  "Inbox",
  dynamic(() => import("@/components/views/inbox-view").then((m) => m.InboxView), { ssr: false, loading: ViewLoading }),
);
const WorkView = withSurfaceBoundary(
  "Work",
  dynamic(() => import("@/components/views/work-view").then((m) => m.WorkView), { ssr: false, loading: ViewLoading }),
);
const RecordsView = withSurfaceBoundary(
  "Records",
  dynamic(() => import("@/components/views/records-view").then((m) => m.RecordsView), { ssr: false, loading: ViewLoading }),
);
const AgentsPlace = dynamic(() => import("./agents-place").then((m) => m.AgentsPlace), { ssr: false, loading: ViewLoading });
const AdminPlace = dynamic(() => import("./admin-place").then((m) => m.AdminPlace), { ssr: false, loading: ViewLoading });

/**
 * What the shell draws for each place. Chat is not here: the conversation is
 * the shell's own, mounted once and docked beside every other place. Each
 * place is its own chunk, so the first load carries the opening screen only.
 */
export const PLACE_MOUNTS: Record<Exclude<PlaceId, "chat">, ComponentType<PlaceViewProps>> = {
  assistant: AssistantPlace,
  inbox: InboxView,
  work: WorkView,
  records: RecordsView,
  agents: AgentsPlace,
  admin: AdminPlace,
};
