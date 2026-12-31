"use client";

import { useContext, useState, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { useSession } from "next-auth/react";
import { isOperatorRole, offersTab, visiblePlaces, type PlaceTab } from "@/components/layout/nav-config";
import { ViewBoundary, ViewLoading } from "@/components/layout/places/lazy-view";
import { NoAccess } from "@/components/layout/places/no-access";
import { PlaceTabs } from "@/components/layout/places/place-tabs";
import { ShellContext } from "@/components/layout/places/shell-context";
import { ROOM_SLOTS_WITH_CONTROLS } from "@/components/rooms/room-controls-lazy";
import { HUB_ROOM_SLOTS } from "@/components/rooms/room-sections";
import { SurfaceBoundary } from "@/components/surface-boundary";
import { WorkSplit } from "@/components/work/work-split";
import { goToWork, useWorkRoute, workLink, WORK_TABS, type WorkTab } from "@/components/work/work-route";
import { WorkspacesTab } from "@/components/work/workspaces-tab";
import { useRooms } from "@/hooks/use-rooms";

const RoomView = dynamic(() => import("@/components/rooms/room-view").then((m) => m.RoomView), {
  ssr: false,
  loading: ViewLoading,
});
const TasksTab = dynamic(() => import("@/components/work/tasks-tab").then((m) => m.TasksTab), {
  ssr: false,
  loading: ViewLoading,
});
const GoalsView = dynamic(() => import("@/components/views/goals-view").then((m) => m.GoalsView), {
  ssr: false,
  loading: ViewLoading,
});
const SavedViewsTab = dynamic(() => import("@/components/work/saved-views-tab").then((m) => m.SavedViewsTab), {
  ssr: false,
  loading: ViewLoading,
});
const SavedViewPane = dynamic(() => import("@/components/work/saved-views-tab").then((m) => m.SavedViewPane), {
  ssr: false,
  loading: ViewLoading,
});
const SalesView = dynamic(() => import("@/components/views/sales-view").then((m) => m.SalesView), {
  ssr: false,
  loading: ViewLoading,
});

const ROOM_SLOTS = { ...ROOM_SLOTS_WITH_CONTROLS, ...HUB_ROOM_SLOTS };
const LEAVE_TO = { label: "Back to workspaces", href: workLink({ tab: "workspaces" }) };
const LABELS: Record<WorkTab, string> = {
  workspaces: "Workspaces",
  tasks: "Tasks",
  goals: "Goals",
  sales: "Sales",
  views: "Saved views",
};

/**
 * Work: workspaces, tasks, goals, sales and saved views in one place. Where it
 * is comes from the URL (`work-route.ts`); a workspace or a saved view opens
 * over the list, which keeps its filters and scroll for the way back.
 */
export function WorkView({ visible }: { visible: boolean }) {
  const route = useWorkRoute(visible);
  const { data: session, status } = useSession();
  const operator = isOperatorRole(session?.role);
  const rooms = useRooms({ live: visible, role: status === "loading" ? null : session?.role });

  const place = visiblePlaces(session?.role, { workspacesServed: rooms.available }).find((p) => p.id === "work")!;
  const refused = (tab: WorkTab) => !offersTab("work", tab, session?.role, { workspacesServed: rooms.available });
  const badges = useContext(ShellContext)?.tabBadges;
  // Nothing serves workspaces here: Work opens on the tasks.
  const shown: WorkTab = route.tab === "workspaces" && !route.room && !rooms.available ? "tasks" : route.tab;

  // A tab mounts when first opened and then stays, so its filters survive.
  const [opened, setOpened] = useState<ReadonlySet<WorkTab>>(() => new Set([shown]));
  if (!opened.has(shown)) setOpened(new Set(opened).add(shown));

  const content = (tab: WorkTab): ReactNode => {
    const active = visible && shown === tab;
    // Goals and sales wait for the role; until then nobody is told no.
    if (status === "loading" && (tab === "goals" || tab === "sales")) return <ViewLoading />;
    if (status !== "loading" && refused(tab)) return <NoAccess testId="work-no-access" />;
    if (tab === "workspaces")
      return (
        <WorkspacesTab
          rooms={rooms.rooms}
          isLoading={rooms.isLoading}
          error={rooms.error}
          onRetry={() => void rooms.refresh()}
          operator={operator}
          onOpen={(room) => goToWork({ tab, room })}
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
    if (tab === "views")
      return <SavedViewsTab active={active} onOpen={(view) => goToWork({ tab, view })} />;
    return tab === "goals" ? (
      <GoalsView visible={active} embedded />
    ) : (
      <SalesView visible={active} role={session?.role} embedded />
    );
  };

  const back = (tab: WorkTab) => () => goToWork({ tab });
  // A workspace closes while another place shows: hidden, it would go on
  // marking messages read that nobody has seen. A saved view keeps its filters.
  const detail = refused(route.tab)
    ? null
    : route.room
    ? visible && (
        <SurfaceBoundary name="Workspace" key={route.room}>
          <RoomView
            roomId={route.room}
            itemId={route.item}
            onLeave={back("workspaces")}
            leaveTo={LEAVE_TO}
            markRead={rooms.markRead}
            slots={ROOM_SLOTS}
          />
        </SurfaceBoundary>
      )
    : route.view && (
        <SurfaceBoundary name="Saved view" key="view">
          <SavedViewPane active={visible} viewId={route.view} onView={(view) => goToWork({ tab: "views", view })} onClose={back("views")} />
        </SurfaceBoundary>
      );

  return (
    <div className="h-full w-full min-w-0" style={{ display: visible ? undefined : "none" }} data-testid="work-view">
      <WorkSplit
        full
        label={route.view ? "Saved view" : "Workspace"}
        backLabel={route.view ? "Back to saved views" : "Back to workspaces"}
        onClose={back(route.tab)}
        detail={detail || null}
      >
        <PlaceTabs
          label="Work"
          tabs={place.tabs as Array<PlaceTab & { id: WorkTab }>}
          active={shown}
          onSelect={(tab) => goToWork({ tab })}
          badges={badges}
        />
        {WORK_TABS.filter((tab) => opened.has(tab)).map((tab) => (
          <div key={tab} className="flex min-h-0 min-w-0 flex-1 flex-col" hidden={tab !== shown} data-testid={`work-${tab}`}>
            <ViewBoundary visible={visible && tab === shown}>
              <SurfaceBoundary name={LABELS[tab]} visible={visible && tab === shown}>
                {content(tab)}
              </SurfaceBoundary>
            </ViewBoundary>
          </div>
        ))}
      </WorkSplit>
    </div>
  );
}
