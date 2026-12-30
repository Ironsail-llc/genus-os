import type { ComponentType } from "react";
import dynamic from "next/dynamic";
import type { PlaceId } from "@/components/layout/nav-config";
import { ViewLoading } from "./lazy-view";

/**
 * The whole contract between the shell and a place: whether it is on screen.
 * A place is mounted the first time it is opened and then stays mounted, so
 * one that polls must stop while `visible` is false. Where it is (the tab, the
 * open record) it reads from `useViewRoute`.
 */
export interface PlaceViewProps {
  visible: boolean;
}

const InboxHost = dynamic(() => import("./inbox-host").then((m) => m.InboxHost), { ssr: false, loading: ViewLoading });
const WorkHost = dynamic(() => import("./work-host").then((m) => m.WorkHost), { ssr: false, loading: ViewLoading });
const RecordsHost = dynamic(() => import("./records-host").then((m) => m.RecordsHost), { ssr: false, loading: ViewLoading });
const AgentsPlace = dynamic(() => import("./agents-place").then((m) => m.AgentsPlace), { ssr: false, loading: ViewLoading });
const AdminPlace = dynamic(() => import("./admin-place").then((m) => m.AdminPlace), { ssr: false, loading: ViewLoading });

/**
 * What the shell draws for each place. Chat is not here: the conversation is
 * the shell's own, mounted once and docked beside every other place. Each
 * place is its own chunk, so the first load carries the opening screen only.
 *
 * Inbox, Work and Records are thin hosts over the screens that existed before
 * the places. A view that takes `PlaceViewProps` replaces its host on its line.
 */
export const PLACE_MOUNTS: Record<Exclude<PlaceId, "chat">, ComponentType<PlaceViewProps>> = {
  inbox: InboxHost,
  work: WorkHost,
  records: RecordsHost,
  agents: AgentsPlace,
  admin: AdminPlace,
};
