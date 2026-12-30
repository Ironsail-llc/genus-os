"use client";

import dynamic from "next/dynamic";
import { withSurfaceBoundary } from "@/components/surface-boundary";
import { ViewLoading } from "./lazy-view";
import { PlaceFrame } from "./place-frame";
import { useShell } from "./shell-context";

const TasksView = withSurfaceBoundary(
  "Tasks",
  dynamic(() => import("@/components/views/tasks-view").then((m) => m.TasksView), { ssr: false, loading: ViewLoading }),
);
const GoalsView = withSurfaceBoundary(
  "Goals",
  dynamic(() => import("@/components/views/goals-view").then((m) => m.GoalsView), { ssr: false, loading: ViewLoading }),
);
const SalesView = withSurfaceBoundary(
  "Sales",
  dynamic(() => import("@/components/views/sales-view").then((m) => m.SalesView), { ssr: false, loading: ViewLoading }),
);
// The workspaces list and the open workspace (the edition renderer, the room
// header) are fetched the first time somebody opens them.
const WorkspacesTab = withSurfaceBoundary(
  "Workspaces",
  dynamic(() => import("./workspaces-tab").then((m) => m.WorkspacesTab), { ssr: false, loading: ViewLoading }),
);

export function WorkHost({ visible }: { visible: boolean }) {
  const { tasks, role } = useShell();
  return (
    <PlaceFrame
      place="work"
      visible={visible}
      views={{
        workspaces: (showing) => <WorkspacesTab visible={showing} />,
        tasks: (showing) => (
          <TasksView
            visible={showing}
            tasks={tasks.tasks}
            isLoading={tasks.isLoading}
            onApprove={tasks.approveTask}
            onReject={tasks.rejectTask}
            onAnswer={tasks.answerQuestion}
          />
        ),
        goals: (showing) => <GoalsView visible={showing} />,
        sales: (showing) => <SalesView visible={showing} role={role} />,
      }}
    />
  );
}
