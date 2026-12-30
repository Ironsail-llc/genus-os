"use client";

import { useState, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { useSession } from "next-auth/react";
import { Lock } from "lucide-react";
import { EmptyState } from "@/components/business/empty-state";
import { ListSkeleton } from "@/components/business/list-skeleton";
import { PageHeader } from "@/components/business/page-header";
import { isOperatorRole } from "@/components/layout/nav-config";
import { ROOM_SLOTS_WITH_CONTROLS } from "@/components/rooms/room-controls-lazy";
import { RoomLinkContext } from "@/components/rooms/room-link-context";
import { HUB_ROOM_SLOTS } from "@/components/rooms/room-sections";
import { SurfaceBoundary } from "@/components/surface-boundary";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { WorkSplit } from "@/components/work/work-split";
import { goToWork, useWorkRoute, workLink, workRoomLink, type WorkTab } from "@/components/work/work-route";
import { WorkspacesTab } from "@/components/work/workspaces-tab";
import { useRooms } from "@/hooks/use-rooms";

const Loading = () => <ListSkeleton testId="work-loading" label="Loading" className="p-4" />;
const RoomView = dynamic(() => import("@/components/rooms/room-view").then((m) => m.RoomView), {
  ssr: false,
  loading: Loading,
});
const TasksTab = dynamic(() => import("@/components/work/tasks-tab").then((m) => m.TasksTab), {
  ssr: false,
  loading: Loading,
});
const GoalsView = dynamic(() => import("@/components/views/goals-view").then((m) => m.GoalsView), {
  ssr: false,
  loading: Loading,
});
const SalesView = dynamic(() => import("@/components/views/sales-view").then((m) => m.SalesView), {
  ssr: false,
  loading: Loading,
});

/** Goals and Sales are the operator's, as they were; the bridge checks again. */
const TABS: Array<{ id: WorkTab; label: string; operator?: boolean }> = [
  { id: "workspaces", label: "Workspaces" },
  { id: "tasks", label: "Tasks" },
  { id: "goals", label: "Goals", operator: true },
  { id: "sales", label: "Sales", operator: true },
];

const ROOM_SLOTS = { ...ROOM_SLOTS_WITH_CONTROLS, ...HUB_ROOM_SLOTS };
const LIST_ROUTE = { tab: "workspaces" } as const;
const LEAVE_TO = { label: "Back to workspaces", href: workLink(LIST_ROUTE) };

export interface WorkViewProps {
  visible: boolean;
  /** Saved views, drawn under the workspaces. */
  savedViews?: ReactNode;
}

/**
 * Work: workspaces, tasks, goals and sales in one place. Where it is comes
 * from the URL (`work-route.ts`); a workspace opens over the list, which
 * keeps its filters and scroll for the way back.
 */
export function WorkView({ visible, savedViews }: WorkViewProps) {
  const route = useWorkRoute(visible);
  const { data: session, status } = useSession();
  const operator = isOperatorRole(session?.role);
  const rooms = useRooms({ live: visible });

  // A tab mounts when first opened and then stays, so its filters survive.
  const [opened, setOpened] = useState<ReadonlySet<WorkTab>>(() => new Set([route.tab]));
  if (!opened.has(route.tab)) setOpened(new Set(opened).add(route.tab));

  const content = (tab: WorkTab): ReactNode => {
    const active = visible && route.tab === tab;
    if (tab === "workspaces")
      return (
        <WorkspacesTab
          rooms={rooms.rooms}
          available={rooms.available}
          isLoading={rooms.isLoading}
          error={rooms.error}
          onRetry={() => void rooms.refresh()}
          operator={operator}
          onOpen={(room) => goToWork({ tab, room })}
          savedViews={savedViews}
        />
      );
    if (tab === "tasks")
      return (
        <TasksTab
          active={active}
          taskId={route.task}
          onSelect={(task) => goToWork(task ? { tab, task } : { tab })}
        />
      );
    if (status === "loading") return <Loading />;
    if (!operator)
      return (
        <EmptyState
          testId="work-no-access"
          icon={Lock}
          title="You don't have access to this"
          description="It is for an owner or admin of your company. Ask one of them if you need it."
        />
      );
    return tab === "goals" ? (
      <GoalsView visible={active} embedded />
    ) : (
      <SalesView visible={active} role={session?.role} embedded />
    );
  };

  return (
    <RoomLinkContext.Provider value={workRoomLink}>
      <div className="h-full w-full min-w-0" style={{ display: visible ? undefined : "none" }} data-testid="work-view">
        <WorkSplit
          full
          label="Workspace"
          backLabel="Back to workspaces"
          onClose={() => goToWork(LIST_ROUTE)}
          // Closed while another place shows: a hidden workspace would go on
          // marking messages read that nobody has seen.
          detail={
            route.room && visible ? (
              <SurfaceBoundary name="Workspace" key={route.room}>
                <RoomView
                  roomId={route.room}
                  itemId={route.item}
                  onLeave={() => goToWork(LIST_ROUTE)}
                  leaveTo={LEAVE_TO}
                  markRead={rooms.markRead}
                  slots={ROOM_SLOTS}
                />
              </SurfaceBoundary>
            ) : null
          }
        >
          <PageHeader
            title="Work"
            description="Workspaces, tasks and goals, yours and shared"
            className="shrink-0 px-4 pt-4"
          />
          <Tabs
            value={route.tab}
            onValueChange={(tab) => goToWork({ tab: tab as WorkTab })}
            className="min-h-0 flex-1 gap-0"
          >
            <TabsList variant="line" className="mx-4 mt-2 max-w-full justify-start overflow-x-auto overflow-y-hidden">
              {TABS.filter((tab) => !tab.operator || operator).map((tab) => (
                <TabsTrigger key={tab.id} value={tab.id} className="flex-none">
                  {tab.label}
                </TabsTrigger>
              ))}
            </TabsList>
            {TABS.filter((tab) => opened.has(tab.id)).map((tab) => (
              <TabsContent
                key={tab.id}
                value={tab.id}
                forceMount
                className="flex min-h-0 min-w-0 flex-col border-t border-border data-[state=inactive]:hidden"
              >
                <SurfaceBoundary name={tab.label}>{content(tab.id)}</SurfaceBoundary>
              </TabsContent>
            ))}
          </Tabs>
        </WorkSplit>
      </div>
    </RoomLinkContext.Provider>
  );
}
